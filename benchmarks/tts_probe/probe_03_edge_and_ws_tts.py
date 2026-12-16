"""Benchmark edge-tts (streaming Neural voices) + MP3 decoding + DeepSeek WebSocket TTS.

SILENT ONLY: Never plays audio through speakers (user is sleeping).
Run via ephemeral uv env:
  uv run --with edge-tts --with websockets python benchmarks/tts_probe/probe_03_edge_and_ws_tts.py
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time
from pathlib import Path

OUT_DIR = Path("benchmarks/tts_probe")
OUT_DIR.mkdir(parents=True, exist_ok=True)

PHRASES = [
    ("zh_short", "后台已核实无误"),
    ("zh_mid", "好，我先打开浏览器帮你查天气"),
    ("zh_long", "检测到弹窗遮挡，我先帮你按 Esc 关掉再继续。"),
    ("en_mid", "Opening browser to check today's weather."),
]


def load_deepseek_key() -> str:
    k = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if k:
        return k
    p = Path(".env")
    if p.is_file():
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("DEEPSEEK_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


async def bench_edge_tts() -> list[dict]:
    import edge_tts

    print("=== 1. edge-tts Streaming Benchmark (zh-CN-XiaoxiaoNeural / zh-CN-YunxiNeural) ===")
    rows = []
    configs = [
        ("zh-CN-XiaoxiaoNeural", "+10%", "zh_short", "后台已核实无误"),
        ("zh-CN-XiaoxiaoNeural", "+10%", "zh_mid", "好，我先打开浏览器帮你查天气"),
        ("zh-CN-YunxiNeural", "+10%", "zh_mid", "好，我先打开浏览器帮你查天气"),
        ("zh-CN-XiaoxiaoNeural", "+10%", "zh_long", "检测到弹窗遮挡，我先帮你按 Esc 关掉再继续。"),
        ("zh-CN-XiaoxiaoNeural", "+10%", "en_mid", "Opening browser to check today's weather."),
    ]
    for voice, rate, tag, text in configs:
        t0 = time.perf_counter()
        ttfa_ms = None
        mp3 = bytearray()
        chunks = 0
        try:
            comm = edge_tts.Communicate(text, voice, rate=rate)
            async for ch in comm.stream():
                if ch["type"] == "audio":
                    if ttfa_ms is None:
                        ttfa_ms = (time.perf_counter() - t0) * 1000.0
                    mp3.extend(ch["data"])
                    chunks += 1
            total_ms = (time.perf_counter() - t0) * 1000.0

            # Measure pure-memory MP3 -> PCM16 decode via miniaudio if installed, else ffmpeg pipe
            decode_info = {}
            try:
                import miniaudio

                td0 = time.perf_counter()
                dec = miniaudio.decode(bytes(mp3), output_format=miniaudio.SampleFormat.SIGNED16, nchannels=1, sample_rate=24000)
                decode_info = {
                    "decoder": "miniaudio",
                    "decode_ms": round((time.perf_counter() - td0) * 1000.0, 2),
                    "pcm_bytes": len(dec.samples) * 2,
                    "duration_ms": round(dec.num_frames / dec.sample_rate * 1000.0, 1),
                }
            except ImportError:
                td0 = time.perf_counter()
                proc = subprocess.run(
                    ["ffmpeg", "-loglevel", "error", "-f", "mp3", "-i", "pipe:0", "-f", "s16le", "-ar", "24000", "-ac", "1", "pipe:1"],
                    input=bytes(mp3),
                    capture_output=True,
                )
                decode_info = {
                    "decoder": "ffmpeg_subprocess",
                    "decode_ms": round((time.perf_counter() - td0) * 1000.0, 2),
                    "pcm_bytes": len(proc.stdout),
                    "duration_ms": round((len(proc.stdout) // 2) / 24000.0 * 1000.0, 1),
                }

            row = {
                "ok": True,
                "voice": voice,
                "rate": rate,
                "tag": tag,
                "chars": len(text),
                "ttfa_ms": round(ttfa_ms or total_ms, 1),
                "total_ms": round(total_ms, 1),
                "mp3_kb": round(len(mp3) / 1024.0, 1),
                "chunks": chunks,
                "decode": decode_info,
            }
            print(
                f"  [{voice:21s}] {tag:8s} len={len(text):2d} | TTFA={row['ttfa_ms']:6.1f}ms | "
                f"tot={row['total_ms']:6.1f}ms | mp3={row['mp3_kb']:4.1f}KB ({chunks:2d} ch) | "
                f"dec({decode_info['decoder']})={decode_info['decode_ms']:.2f}ms dur={decode_info['duration_ms']}ms"
            )
        except Exception as exc:
            row = {"ok": False, "voice": voice, "tag": tag, "error": str(exc)[:300]}
            print(f"  [{voice}] {tag} ERROR: {exc}")
        rows.append(row)
    return rows


async def bench_deepseek_ws_tts() -> list[dict]:
    import websockets

    key = load_deepseek_key()
    if not key:
        return [{"ok": False, "error": "missing key"}]

    print("\n=== 2. DeepSeek WebSocket TTS Benchmark (wss://api.deepseek.com/v1/tools/tts?format=pcm) ===")
    rows = []
    url = "wss://api.deepseek.com/v1/tools/tts?voice_id=stella&format=pcm&filter_markdown=true"
    headers = {"Authorization": f"Bearer {key}"}

    for tag, text in PHRASES[:3]:
        t0 = time.perf_counter()
        connect_ms = None
        ttfa_ms = None
        pcm = bytearray()
        chunks = 0
        text_events = []
        try:
            async with websockets.connect(url, additional_headers=headers, open_timeout=15) as ws:
                connect_ms = (time.perf_counter() - t0) * 1000.0
                t_send = time.perf_counter()
                await ws.send(json.dumps({"event": "text", "text": text}))
                await ws.send(json.dumps({"event": "finish_text"}))
                async for msg in ws:
                    if isinstance(msg, bytes):
                        if ttfa_ms is None:
                            ttfa_ms = (time.perf_counter() - t_send) * 1000.0
                        pcm.extend(msg)
                        chunks += 1
                    else:
                        text_events.append(msg[:120])
            total_after_send = (time.perf_counter() - t_send) * 1000.0
            total_all = (time.perf_counter() - t0) * 1000.0
            dur_ms = round((len(pcm) // 2) / 24000.0 * 1000.0, 1)
            row = {
                "ok": True,
                "tag": tag,
                "chars": len(text),
                "ws_connect_ms": round(connect_ms, 1),
                "ttfa_after_send_ms": round(ttfa_ms or total_after_send, 1),
                "total_after_send_ms": round(total_after_send, 1),
                "total_with_connect_ms": round(total_all, 1),
                "pcm_kb": round(len(pcm) / 1024.0, 1),
                "duration_ms": dur_ms,
                "chunks": chunks,
                "events": text_events[:5],
            }
            print(
                f"  [ws stella pcm] {tag:8s} len={len(text):2d} | conn={row['ws_connect_ms']:6.1f}ms | "
                f"TTFA(after send)={row['ttfa_after_send_ms']:6.1f}ms | tot(after send)={row['total_after_send_ms']:6.1f}ms | "
                f"dur={dur_ms:6.1f}ms | {row['pcm_kb']:5.1f}KB ({chunks} ch) | events={text_events[:2]}"
            )
        except Exception as exc:
            row = {"ok": False, "tag": tag, "error": str(exc)[:300]}
            print(f"  [ws] {tag} ERROR: {exc}")
        rows.append(row)
    return rows


async def main() -> None:
    res = {
        "edge_tts": await bench_edge_tts(),
        "deepseek_ws_tts": await bench_deepseek_ws_tts(),
    }
    out = OUT_DIR / "out_03_edge_and_ws_tts.json"
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved -> {out}")


if __name__ == "__main__":
    asyncio.run(main())
