"""Live benchmark for DeepSeek Native TTS (/v1/tools/tts) + concurrency with Fast-Track & Verifier.

SILENT ONLY: Never plays audio through speakers (user is sleeping). All audio is verified in memory.
"""

from __future__ import annotations

import asyncio
import io
import json
import struct
import time
import wave
from pathlib import Path

import cv2
import httpx
import numpy as np

from try_ds_fast_cu.core.config import AppConfig, get_api_key
from try_ds_fast_cu.core.models import EncodedImage
from try_ds_fast_cu.llm import ContextManager, DeepSeekClient

OUT_DIR = Path("benchmarks/tts_probe")
OUT_DIR.mkdir(parents=True, exist_ok=True)


def inspect_audio_bytes(raw: bytes, fmt: str) -> dict:
    if fmt == "wav":
        try:
            with wave.open(io.BytesIO(raw), "rb") as wf:
                ch = wf.getnchannels()
                sw = wf.getsampwidth()
                sr = wf.getframerate()
                nf = wf.getnframes()
                pcm = wf.readframes(nf)
            samples = np.frombuffer(pcm, dtype=np.int16)
            rms = float(np.sqrt(np.mean(samples.astype(np.float32) ** 2))) if samples.size else 0.0
            return {
                "valid_wav": True,
                "channels": ch,
                "sampwidth_bytes": sw,
                "sample_rate": sr,
                "nframes": nf,
                "duration_ms": round(nf / sr * 1000.0, 1) if sr else 0.0,
                "rms": round(rms, 1),
                "bytes": len(raw),
            }
        except Exception as exc:
            return {"valid_wav": False, "error": str(exc), "bytes": len(raw), "head_hex": raw[:16].hex()}
    else:
        # Raw 16-bit mono PCM (24kHz expected)
        n_samples = len(raw) // 2
        samples = np.frombuffer(raw[: n_samples * 2], dtype=np.int16)
        rms = float(np.sqrt(np.mean(samples.astype(np.float32) ** 2))) if samples.size else 0.0
        return {
            "bytes": len(raw),
            "n_samples_int16": n_samples,
            "duration_ms_at_24k": round(n_samples / 24000.0 * 1000.0, 1),
            "rms": round(rms, 1),
            "is_riff_header": raw[:4] == b"RIFF",
        }


async def stream_tts_http(
    client: httpx.AsyncClient,
    text: str,
    *,
    voice_id: str = "stella",
    fmt: str = "pcm",
    endpoint: str = "/v1/tools/tts",
) -> dict:
    payload = {
        "text": text,
        "voice_id": voice_id,
        "format": fmt,
        "filter_markdown": True,
    }
    t0 = time.perf_counter()
    ttfb_ms = None
    first_audio_chunk_ms = None
    chunks = bytearray()
    chunk_count = 0
    chunk_sizes = []
    status = 0
    http_ver = ""
    headers_out = {}

    async with client.stream("POST", endpoint, json=payload) as resp:
        status = resp.status_code
        http_ver = resp.http_version
        headers_out = {
            k: v
            for k, v in resp.headers.items()
            if k.lower() in ("content-type", "content-length", "x-request-id", "transfer-encoding")
        }
        ttfb_ms = (time.perf_counter() - t0) * 1000.0
        if status != 200:
            err = (await resp.aread()).decode("utf-8", errors="replace")[:400]
            return {
                "endpoint": endpoint,
                "status": status,
                "http_version": http_ver,
                "ttfb_ms": round(ttfb_ms, 1),
                "error": err,
            }
        async for chunk in resp.aiter_bytes(chunk_size=4096):
            if not chunk:
                continue
            now_ms = (time.perf_counter() - t0) * 1000.0
            if first_audio_chunk_ms is None:
                first_audio_chunk_ms = now_ms
            chunks.extend(chunk)
            chunk_count += 1
            if len(chunk_sizes) < 8:
                chunk_sizes.append((round(now_ms, 1), len(chunk)))

    total_ms = (time.perf_counter() - t0) * 1000.0
    raw = bytes(chunks)
    audio_info = inspect_audio_bytes(raw, fmt)
    return {
        "text": text,
        "chars": len(text),
        "voice_id": voice_id,
        "format": fmt,
        "status": status,
        "http_version": http_ver,
        "headers": headers_out,
        "ttfb_ms": round(ttfb_ms, 1),
        "ttfa_ms": round(first_audio_chunk_ms or total_ms, 1),
        "total_ms": round(total_ms, 1),
        "chunk_count": chunk_count,
        "first_chunks_ms_bytes": chunk_sizes,
        "audio": audio_info,
    }


def make_test_img() -> EncodedImage:
    img = np.full((720, 1280, 3), (36, 30, 24), dtype=np.uint8)
    cv2.rectangle(img, (120, 48), (1160, 660), (248, 248, 250), -1)
    cv2.rectangle(img, (340, 220), (840, 268), (255, 255, 255), -1)
    cv2.rectangle(img, (340, 220), (840, 268), (230, 115, 50), 2)
    cv2.putText(img, "Search Box", (360, 252), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (40, 40, 40), 2)
    cv2.rectangle(img, (856, 220), (980, 268), (235, 105, 45), -1)
    cv2.putText(img, "Search", (878, 252), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (255, 255, 255), 2)
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
    assert ok
    return EncodedImage(jpeg_bytes=buf.tobytes(), width=1280, height=720)


async def main() -> None:
    api_key = get_api_key()
    assert api_key, "DEEPSEEK_API_KEY not found in .env or environment"

    cfg = AppConfig()
    results: dict = {
        "endpoint_discovery": {},
        "phrases": [],
        "parallel_3way_fast_verifier_tts": {},
    }

    async with DeepSeekClient(cfg, api_key=api_key) as llm_client:
        # 0. Warm HTTP/2 connection pool
        warm_ms = await llm_client.warmup()
        print(f"Warmup GET /v1/models -> {warm_ms:.1f}ms")
        results["warmup_ms"] = warm_ms

        hc = llm_client.http_client

        # 1. Endpoint discovery: /v1/tools/tts vs OpenAI /v1/audio/speech
        print("\n=== 1. Endpoint Discovery ===")
        r_openai = await hc.post(
            "/v1/audio/speech",
            json={"model": "tts-1", "voice": "alloy", "input": "Hello"},
        )
        results["endpoint_discovery"]["/v1/audio/speech"] = {
            "status": r_openai.status_code,
            "body": r_openai.text[:250],
        }
        print(f"  POST /v1/audio/speech -> {r_openai.status_code} {r_openai.text[:160]}")

        r_tts_wav = await stream_tts_http(hc, "好的，收到。", voice_id="stella", fmt="wav")
        results["endpoint_discovery"]["/v1/tools/tts (wav)"] = r_tts_wav
        print(f"  POST /v1/tools/tts (wav) -> {r_tts_wav['status']} ({r_tts_wav.get('http_version')}) TTFA={r_tts_wav.get('ttfa_ms')}ms tot={r_tts_wav.get('total_ms')}ms audio={r_tts_wav.get('audio')}")

        # 2. Benchmark short & medium Chinese + English + Mixed phrases across voice_id & wav/pcm
        print("\n=== 2. DeepSeek TTS Latency Benchmark (Warm HTTP/2) ===")
        cases = [
            ("好，我先打开浏览器帮你查天气", "stella", "pcm"),
            ("好，我先打开浏览器帮你查天气", "stella", "wav"),
            ("好，我先打开浏览器帮你查天气", "tide", "pcm"),
            ("后台已核实无误", "stella", "pcm"),
            ("后台已核实无误", "stella", "wav"),
            ("检测到弹窗遮挡，我先帮你按 Esc 关掉再继续。", "stella", "pcm"),
            ("Opening browser to check today's weather.", "stella", "pcm"),
            ("正在打开 Chrome 搜索 DeepSeek 文档，请稍等。", "stella", "pcm"),
        ]
        for text, voice, fmt in cases:
            r = await stream_tts_http(hc, text, voice_id=voice, fmt=fmt)
            results["phrases"].append(r)
            dur = r.get("audio", {}).get("duration_ms") or r.get("audio", {}).get("duration_ms_at_24k")
            kb = round(r.get("audio", {}).get("bytes", 0) / 1024.0, 1)
            print(
                f"  [{voice:6s} {fmt:3s}] len={len(text):2d} | TTFB={r['ttfb_ms']:6.1f}ms | "
                f"TTFA={r['ttfa_ms']:6.1f}ms | tot={r['total_ms']:6.1f}ms | "
                f"dur={str(dur):>6s}ms | {kb:5.1f}KB | chunks={r['chunk_count']:2d} | {text[:24]}"
            )

        # 3. 3-Way Concurrent Test: Fast-Track Vision + Background Verifier + DeepSeek TTS over ONE HTTP/2 client
        print("\n=== 3. 3-Way Concurrent (Fast-Track + Verifier + DeepSeek TTS on 1 HTTP/2 Pool) ===")
        img = make_test_img()
        fctx = ContextManager("fast")
        vctx = ContextManager("verifier")
        fctx.append_user_turn("用户说：帮我点搜索框输入上海天气并回车。", primary_image=img)
        vctx.append_user_turn("用户说：帮我点搜索框输入上海天气并回车。请并行安全审查。", primary_image=img)

        t_wall0 = time.perf_counter()
        fast_res, ver_res, tts_res = await asyncio.gather(
            llm_client.stream_fast_track(fctx.build_messages(), epoch_id=1, step_id=1),
            llm_client.call_verifier(vctx.build_messages(), epoch_id=1, step_id=1),
            stream_tts_http(hc, "好，我先帮你点搜索框查今天上海的天气。", voice_id="stella", fmt="pcm"),
        )
        wall_ms = round((time.perf_counter() - t_wall0) * 1000.0, 1)
        results["parallel_3way_fast_verifier_tts"] = {
            "wall_ms": wall_ms,
            "fast": {
                "ttft_ms": fast_res.ttft_ms,
                "first_action_ms": fast_res.first_action_ms,
                "total_ms": fast_res.total_ms,
                "ops": [a.op for a in fast_res.actions],
            },
            "verifier": {
                "status": ver_res.status,
                "ttft_reason_ms": ver_res.ttft_reason_ms,
                "ttft_content_ms": ver_res.ttft_content_ms,
                "total_ms": ver_res.total_ms,
                "reasoning_tokens": ver_res.usage.reasoning_tokens,
            },
            "tts": {
                "status": tts_res["status"],
                "ttfa_ms": tts_res["ttfa_ms"],
                "total_ms": tts_res["total_ms"],
                "audio": tts_res["audio"],
            },
        }
        print(
            f"  3-Way Wall={wall_ms:.1f}ms | "
            f"TTS TTFA={tts_res['ttfa_ms']:.1f}ms tot={tts_res['total_ms']:.1f}ms | "
            f"FAST ttft={fast_res.ttft_ms:.1f}ms 1st_act={fast_res.first_action_ms:.1f}ms tot={fast_res.total_ms:.1f}ms | "
            f"VER status={ver_res.status} tot={ver_res.total_ms:.1f}ms r_tok={ver_res.usage.reasoning_tokens}"
        )

    out_path = OUT_DIR / "out_01_deepseek_tts.json"
    out_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved -> {out_path}")


if __name__ == "__main__":
    asyncio.run(main())
