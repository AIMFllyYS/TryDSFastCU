import asyncio
import json
import os
import time
from pathlib import Path
import httpx

API_KEY = os.environ["DEEPSEEK_API_KEY"]
HEADERS = {"Authorization": f"Bearer {API_KEY}"}
AUDIO_DIR = Path("benchmarks/api_probe/assets/audio")


async def call_asr(client: httpx.AsyncClient, url: str, filepath: Path, mime: str, extra_data: dict | None = None):
    raw = filepath.read_bytes()
    files = {"file": (filepath.name, raw, mime)}
    t0 = time.perf_counter()
    r = await client.post(url, headers=HEADERS, files=files, data=extra_data or {})
    dt = (time.perf_counter() - t0) * 1000
    try:
        body = r.json()
    except Exception:
        body = r.text[:400]
    return {
        "file": filepath.name,
        "bytes": len(raw),
        "status": r.status_code,
        "http_version": r.http_version,
        "rtt_ms": round(dt, 1),
        "response": body,
    }


async def main():
    results = {"endpoint_discovery": {}, "wav_vs_opus": [], "incremental_stream_prefixes": [], "concurrency_burst": []}

    async with httpx.AsyncClient(http2=True, timeout=60.0) as client:
        # 1. Endpoint discovery: /v1/tools/asr vs OpenAI-compatible /v1/audio/transcriptions
        print("=== 1. ASR Endpoint Discovery ===")
        sample_wav = AUDIO_DIR / "zh_seg1_short.wav"
        for label, url, extra in [
            ("POST /v1/tools/asr", "https://api.deepseek.com/v1/tools/asr", None),
            ("POST /v1/audio/transcriptions (no model)", "https://api.deepseek.com/v1/audio/transcriptions", None),
            ("POST /v1/audio/transcriptions (model=deepseek-asr)", "https://api.deepseek.com/v1/audio/transcriptions", {"model": "deepseek-asr"}),
        ]:
            res = await call_asr(client, url, sample_wav, "audio/wav", extra)
            results["endpoint_discovery"][label] = res
            print(f"  {label:52s} -> {res['status']} ({res['rtt_ms']:6.1f}ms, {res['http_version']}) {json.dumps(res['response'], ensure_ascii=False)[:180]}")

        asr_url = "https://api.deepseek.com/v1/tools/asr"

        # 2. WAV vs Ogg Opus across durations and languages (2nd run warm!)
        print("\n=== 2. DeepSeek ASR: WAV vs Ogg Opus across durations & languages ===")
        clip_specs = [
            ("zh_seg1_short", "帮我打开"),
            ("zh_seg2_mid", "帮我打开浏览器"),
            ("zh_seg3_full", "帮我打开浏览器搜索今天的天气"),
            ("zh_long_cmd", "帮我打开浏览器搜索今天上海的天气，然后查看未来七天预报并把结果复制下来"),
            ("en_short", "Open browser"),
            ("en_mid", "Open Chrome and search for today weather in Shanghai"),
            ("zh_en_mixed", "帮我打开 Chrome 浏览器，搜索 DeepSeek API 文档"),
        ]
        for name, expected in clip_specs:
            for ext, mime in [("wav", "audio/wav"), ("ogg", "audio/ogg")]:
                p = AUDIO_DIR / f"{name}.{ext}"
                if not p.exists():
                    continue
                res = await call_asr(client, asr_url, p, mime)
                res["expected"] = expected
                res["clip"] = name
                res["fmt"] = ext
                results["wav_vs_opus"].append(res)
                txt = res["response"].get("text") if isinstance(res["response"], dict) else str(res["response"])[:80]
                dur_ms = res["response"].get("duration_ms") if isinstance(res["response"], dict) else None
                print(
                    f"  {name:15s} .{ext:3s} | {res['bytes']/1024:5.1f}KB | dur={str(dur_ms):>5s}ms | "
                    f"RTT={res['rtt_ms']:6.1f}ms | status={res['status']} | text={txt}"
                )

        # 3. Incremental Streaming Prefix Slices (0.2s -> 0.6s -> 1.2s -> 1.8s -> full 3.65s)
        print("\n=== 3. Incremental Streaming Prefix Slices (continuous utterance) ===")
        prefix_files = [
            "stream_prefix_0p2s",
            "stream_prefix_0p6s",
            "stream_prefix_1p2s",
            "stream_prefix_1p8s",
            "zh_seg3_full",
        ]
        for pf in prefix_files:
            for ext, mime in [("ogg", "audio/ogg"), ("wav", "audio/wav")]:
                p = AUDIO_DIR / f"{pf}.{ext}"
                if not p.exists():
                    continue
                res = await call_asr(client, asr_url, p, mime)
                res["clip"] = pf
                res["fmt"] = ext
                results["incremental_stream_prefixes"].append(res)
                txt = res["response"].get("text") if isinstance(res["response"], dict) else str(res["response"])[:80]
                dur_ms = res["response"].get("duration_ms") if isinstance(res["response"], dict) else None
                print(
                    f"  {pf:20s} .{ext:3s} | {res['bytes']/1024:5.1f}KB | dur={str(dur_ms):>5s}ms | "
                    f"RTT={res['rtt_ms']:6.1f}ms | text={txt}"
                )

        # 4. Parallel burst test (3 overlapping incremental ASR calls at once)
        print("\n=== 4. Parallel ASR Burst (3 concurrent calls) ===")
        t0 = time.perf_counter()
        burst = await asyncio.gather(
            call_asr(client, asr_url, AUDIO_DIR / "stream_prefix_0p6s.ogg", "audio/ogg"),
            call_asr(client, asr_url, AUDIO_DIR / "stream_prefix_1p2s.ogg", "audio/ogg"),
            call_asr(client, asr_url, AUDIO_DIR / "zh_seg3_full.ogg", "audio/ogg"),
        )
        wall = round((time.perf_counter() - t0) * 1000, 1)
        results["concurrency_burst"] = {"wall_ms": wall, "calls": burst}
        print(f"  3-way parallel burst wall={wall}ms | individual RTTs={[b['rtt_ms'] for b in burst]} | statuses={[b['status'] for b in burst]}")

    with open("benchmarks/api_probe/out_04_asr.json", "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    asyncio.run(main())
