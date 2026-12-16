"""06_audio_vad_bench.py — Inspect microphones via sounddevice/WASAPI, live-capture test,
and benchmark chunking + RMS / WebRTC VAD + in-memory WAV / Ogg Opus encoding latency."""
from __future__ import annotations

import io
import json
import statistics
import time
import wave
from pathlib import Path

import numpy as np
import sounddevice as sd


def inspect_devices() -> dict:
    hostapis = list(sd.query_hostapis())
    devices = list(sd.query_devices())
    default_in, default_out = sd.default.device
    inputs = []
    for idx, d in enumerate(devices):
        if d["max_input_channels"] > 0:
            api_name = hostapis[d["hostapi"]]["name"]
            inputs.append({
                "index": idx,
                "name": d["name"],
                "hostapi": api_name,
                "max_in_ch": d["max_input_channels"],
                "default_sr": d["default_samplerate"],
                "default_low_input_latency_ms": round(d["default_low_input_latency"] * 1000.0, 2),
                "is_default": idx == default_in,
            })
    return {
        "default_input_index": int(default_in) if default_in is not None else None,
        "hostapis": [h["name"] for h in hostapis],
        "input_devices": inputs,
    }


def test_live_capture(device_idx: int | None, sr: int = 16000, frame_ms: int = 20, duration_s: float = 1.2) -> dict:
    blocksize = int(sr * frame_ms / 1000)
    chunks: list[np.ndarray] = []
    timestamps: list[float] = []
    overflows = 0

    def cb(indata, frames, time_info, status):
        nonlocal overflows
        if status.input_overflow:
            overflows += 1
        timestamps.append(time.perf_counter())
        chunks.append(indata[:, 0].copy())

    t_open0 = time.perf_counter()
    try:
        with sd.InputStream(
            device=device_idx,
            samplerate=sr,
            channels=1,
            dtype="int16",
            blocksize=blocksize,
            latency="low",
            callback=cb,
        ) as stream:
            open_ms = (time.perf_counter() - t_open0) * 1000.0
            actual_sr = stream.samplerate
            actual_lat_ms = stream.latency * 1000.0
            time.sleep(duration_s)
    except Exception as e:
        return {"ok": False, "requested_sr": sr, "error": f"{type(e).__name__}: {e}"}

    intervals_ms = [(timestamps[i] - timestamps[i - 1]) * 1000.0 for i in range(1, len(timestamps))]
    if chunks:
        all_pcm = np.concatenate(chunks)
        rms = float(np.sqrt(np.mean(all_pcm.astype(np.float32) ** 2)))
        peak = int(np.max(np.abs(all_pcm)))
    else:
        rms, peak = 0.0, 0

    return {
        "ok": True,
        "device_idx": device_idx,
        "requested_sr": sr,
        "actual_sr": actual_sr,
        "frame_ms": frame_ms,
        "open_ms": round(open_ms, 2),
        "reported_stream_latency_ms": round(actual_lat_ms, 2),
        "chunks_received": len(chunks),
        "overflows": overflows,
        "callback_interval_mean_ms": round(statistics.mean(intervals_ms), 2) if intervals_ms else None,
        "callback_interval_p95_ms": round(sorted(intervals_ms)[int(len(intervals_ms) * 0.95)], 2) if intervals_ms else None,
        "ambient_rms": round(rms, 2),
        "ambient_peak_int16": peak,
    }


def make_synthetic_speech_pcm(duration_s: float, sr: int = 16000) -> np.ndarray:
    """Synthetic speech-like modulated harmonic signal (realistic VAD & Opus complexity)."""
    n = int(duration_s * sr)
    t = np.arange(n, dtype=np.float32) / sr
    # Pitch + formants + syllable envelope
    env = 0.5 * (1.0 + np.sin(2 * np.pi * 4.0 * t))
    sig = env * (
        0.45 * np.sin(2 * np.pi * 180.0 * t)
        + 0.30 * np.sin(2 * np.pi * 540.0 * t)
        + 0.15 * np.sin(2 * np.pi * 1200.0 * t)
    )
    rng = np.random.default_rng(42)
    sig += 0.03 * rng.standard_normal(n).astype(np.float32)
    return np.clip(sig * 18000.0, -32768, 32767).astype(np.int16)


def bench_vad(pcm_16k: np.ndarray) -> dict:
    res: dict = {}
    for frame_ms in (20, 30):
        step = int(16000 * frame_ms / 1000)
        frames = [pcm_16k[i : i + step] for i in range(0, len(pcm_16k) - step + 1, step)]
        frames_bytes = [f.tobytes() for f in frames]

        # 1) NumPy RMS energy gate
        lats = []
        active = 0
        for f in frames:
            t0 = time.perf_counter()
            rms = float(np.sqrt(np.mean(f.astype(np.float32) ** 2)))
            if rms > 500.0:
                active += 1
            lats.append((time.perf_counter() - t0) * 1000.0)
        lats.sort()
        res[f"rms_gate_{frame_ms}ms"] = {
            "frames": len(frames),
            "speech_frames": active,
            "mean_us": round(statistics.mean(lats) * 1000.0, 2),
            "p95_us": round(lats[int(len(lats) * 0.95)] * 1000.0, 2),
        }

        # 2) WebRTC VAD (webrtcvad)
        try:
            import webrtcvad
            vad = webrtcvad.Vad(2)
            lats = []
            active = 0
            for fb in frames_bytes:
                t0 = time.perf_counter()
                if vad.is_speech(fb, 16000):
                    active += 1
                lats.append((time.perf_counter() - t0) * 1000.0)
            lats.sort()
            res[f"webrtcvad_mode2_{frame_ms}ms"] = {
                "frames": len(frames_bytes),
                "speech_frames": active,
                "mean_us": round(statistics.mean(lats) * 1000.0, 2),
                "p95_us": round(lats[int(len(lats) * 0.95)] * 1000.0, 2),
            }
        except Exception as e:
            res[f"webrtcvad_mode2_{frame_ms}ms"] = {"available": False, "error": str(e)}

    return res


def encode_wav_bytes(pcm_int16: np.ndarray, sr: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm_int16.tobytes())
    return buf.getvalue()


def encode_opus_pyav(pcm_int16: np.ndarray, sr: int = 16000, bitrate: int = 24000) -> bytes:
    import av
    buf = io.BytesIO()
    with av.open(buf, mode="w", format="ogg") as container:
        stream = container.add_stream("libopus", rate=sr)
        stream.bit_rate = bitrate
        # Resampler ensures exact sample format/layout (s16 -> fltp / s16 mono)
        frame = av.AudioFrame.from_ndarray(pcm_int16.reshape(1, -1), format="s16", layout="mono")
        frame.sample_rate = sr
        for packet in stream.encode(frame):
            container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)
    return buf.getvalue()


def encode_opus_soundfile(pcm_int16: np.ndarray, sr: int = 16000) -> bytes:
    import soundfile as sf
    buf = io.BytesIO()
    sf.write(buf, pcm_int16, sr, format="OGG", subtype="OPUS")
    return buf.getvalue()


def bench_encoding() -> dict:
    durations = [0.6, 1.2, 2.5, 4.0]
    res: dict = {}

    has_av = False
    try:
        import av  # noqa: F401
        has_av = True
    except Exception:
        pass

    has_sf = False
    try:
        import soundfile  # noqa: F401
        has_sf = True
    except Exception:
        pass

    for dur in durations:
        pcm = make_synthetic_speech_pcm(dur, 16000)
        key = f"{dur:.1f}s"
        entry: dict = {"samples": len(pcm)}

        # WAV (stdlib)
        lats = []
        data = b""
        for _ in range(30):
            t0 = time.perf_counter()
            data = encode_wav_bytes(pcm, 16000)
            lats.append((time.perf_counter() - t0) * 1000.0)
        lats.sort()
        entry["wav_16k_mono"] = {
            "mean_ms": round(statistics.mean(lats), 3),
            "p95_ms": round(lats[int(len(lats) * 0.95)], 3),
            "size_kb": round(len(data) / 1024.0, 2),
        }

        # Ogg Opus via PyAV
        if has_av:
            try:
                _ = encode_opus_pyav(pcm, 16000)
                lats = []
                for _ in range(15):
                    t0 = time.perf_counter()
                    data = encode_opus_pyav(pcm, 16000)
                    lats.append((time.perf_counter() - t0) * 1000.0)
                lats.sort()
                entry["ogg_opus_pyav_24k"] = {
                    "mean_ms": round(statistics.mean(lats), 3),
                    "p95_ms": round(lats[int(len(lats) * 0.95)], 3),
                    "size_kb": round(len(data) / 1024.0, 2),
                }
            except Exception as e:
                entry["ogg_opus_pyav_24k"] = {"error": str(e)}

        # Ogg Opus via soundfile (libsndfile)
        if has_sf:
            try:
                _ = encode_opus_soundfile(pcm, 16000)
                lats = []
                for _ in range(15):
                    t0 = time.perf_counter()
                    data = encode_opus_soundfile(pcm, 16000)
                    lats.append((time.perf_counter() - t0) * 1000.0)
                lats.sort()
                entry["ogg_opus_soundfile"] = {
                    "mean_ms": round(statistics.mean(lats), 3),
                    "p95_ms": round(lats[int(len(lats) * 0.95)], 3),
                    "size_kb": round(len(data) / 1024.0, 2),
                }
            except Exception as e:
                entry["ogg_opus_soundfile"] = {"error": str(e)}

        res[key] = entry
        print(f"  encode {key}:", entry)

    return res


def main() -> None:
    results: dict = {}

    print("=== 1) Inspect Audio Input Devices ===")
    dev_info = inspect_devices()
    results["devices"] = dev_info
    print(f"Found {len(dev_info['input_devices'])} input endpoints across {dev_info['hostapis']}")
    for d in dev_info["input_devices"]:
        tag = " [DEFAULT]" if d["is_default"] else ""
        print(f"  [{d['index']:2d}] {d['hostapi']:18s} | {d['name']} | sr={d['default_sr']} | lat={d['default_low_input_latency_ms']}ms{tag}")

    print("\n=== 2) Live Capture Test (Default Device + WASAPI Direct) ===")
    live: dict = {}
    default_idx = dev_info["default_input_index"]
    if default_idx is not None:
        live["default_16k_20ms"] = test_live_capture(default_idx, sr=16000, frame_ms=20, duration_s=1.0)
        print("  default 16k/20ms:", live["default_16k_20ms"])
    # Also find the WASAPI Senary microphone specifically!
    wasapi_mics = [d for d in dev_info["input_devices"] if "WASAPI" in d["hostapi"]]
    if wasapi_mics:
        w_idx = wasapi_mics[0]["index"]
        w_sr = int(wasapi_mics[0]["default_sr"])
        live["wasapi_16k_20ms"] = test_live_capture(w_idx, sr=16000, frame_ms=20, duration_s=0.8)
        print("  wasapi 16k/20ms:", live["wasapi_16k_20ms"])
        if not live["wasapi_16k_20ms"]["ok"] or w_sr != 16000:
            live[f"wasapi_native_{w_sr}_20ms"] = test_live_capture(w_idx, sr=w_sr, frame_ms=20, duration_s=0.8)
            print(f"  wasapi native {w_sr}/20ms:", live[f"wasapi_native_{w_sr}_20ms"])
    results["live_capture"] = live

    print("\n=== 3) VAD Segmentation Benchmark (4.0s clip) ===")
    pcm_4s = make_synthetic_speech_pcm(4.0, 16000)
    results["vad"] = bench_vad(pcm_4s)
    for k, v in results["vad"].items():
        print(f"  {k}: {v}")

    print("\n=== 4) In-Memory Audio Encoding Benchmark (WAV vs Ogg/Opus) ===")
    results["encoding"] = bench_encoding()

    # Also test 48kHz -> 16kHz fast downsample (3x decimate) latency for WASAPI native streams
    pcm_48k_20ms = np.zeros(960, dtype=np.int16)
    lats = []
    for _ in range(500):
        t0 = time.perf_counter()
        # Simple 3-tap boxcar + decimate by 3 (zero scipy dependency!)
        _ = pcm_48k_20ms.reshape(-1, 3).mean(axis=1).astype(np.int16)
        lats.append((time.perf_counter() - t0) * 1000.0)
    lats.sort()
    results["downsample_48k_to_16k_20ms_chunk"] = {
        "mean_us": round(statistics.mean(lats) * 1000.0, 2),
        "p95_us": round(lats[int(len(lats) * 0.95)] * 1000.0, 2),
    }
    print("  48k->16k 20ms downsample:", results["downsample_48k_to_16k_20ms_chunk"])

    out_path = Path(__file__).parent / "06_audio_results.json"
    out_path.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nSaved to {out_path}")


if __name__ == "__main__":
    main()
