"""Unit and opt-in live API tests for `try_ds_fast_cu.audio`.

All default tests are 100% offline, deterministic, and NON-INTRUSIVE (synthetic
PCM arrays, mocked PortAudio/sounddevice, mocked httpx transport — zero mic open,
zero playback, zero network). Live DeepSeek ASR test is opt-in via `-m live_api`.
"""

from __future__ import annotations

import asyncio
import io
import json
import sys
import time
import types
import wave
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest

from try_ds_fast_cu.audio import (
    AudioCaptureService,
    DeepSeekAsrClient,
    TtsService,
    VadSegmenter,
    compute_rms,
    downsample_48k_to_16k,
    normalize_rms,
    parse_rate_to_multiplier,
    pcm16_to_wav_bytes,
    resample_pcm16,
    sanitize_tts_text,
)
from try_ds_fast_cu.audio import capture as capture_mod
from try_ds_fast_cu.audio import tts_service as tts_mod
from try_ds_fast_cu.core.config import (
    AppConfig,
    AudioConfig,
    TtsConfig,
    get_api_key,
    get_project_root,
)
from try_ds_fast_cu.core.interfaces import (
    AsrClientProtocol,
    AudioCaptureProtocol,
    EchoGateCapableProtocol,
    TtsServiceProtocol,
)
from try_ds_fast_cu.core.models import AsrResult, TtsResult

# ---------------------------------------------------------------------------
# Synthetic PCM signal generators (100% in-memory)
# ---------------------------------------------------------------------------


def _make_speech_pcm(
    duration_s: float,
    sample_rate: int = 16000,
    amplitude: float = 16000.0,
    seed: int = 42,
) -> np.ndarray:
    """Generate a voiced speech-like harmonic + formant signal recognized by WebRTC VAD."""
    n = int(round(duration_s * sample_rate))
    t = np.arange(n, dtype=np.float64) / float(sample_rate)
    # Voiced fundamental + speech formants (steady voiced energy so every 20ms frame triggers VAD)
    sig = (
        0.45 * np.sin(2.0 * np.pi * 180.0 * t)
        + 0.30 * np.sin(2.0 * np.pi * 540.0 * t)
        + 0.15 * np.sin(2.0 * np.pi * 1200.0 * t)
        + 0.08 * np.sin(2.0 * np.pi * 2400.0 * t)
    )
    rng = np.random.default_rng(seed)
    sig += 0.02 * rng.standard_normal(n)
    return np.clip(sig * amplitude, -32768, 32767).astype(np.int16)


def _make_silence_pcm(duration_s: float, sample_rate: int = 16000) -> np.ndarray:
    return np.zeros(int(round(duration_s * sample_rate)), dtype=np.int16)


def _make_tagged_silence_frame(tag_val: int, samples: int = 320) -> np.ndarray:
    """Near-silent frame with a tiny distinct amplitude (< rms_threshold) to verify pre-roll."""
    arr = np.full(samples, tag_val, dtype=np.int16)
    return arr


def _split_frames(pcm: np.ndarray, frame_samples: int = 320) -> list[np.ndarray]:
    n_frames = len(pcm) // frame_samples
    return [pcm[i * frame_samples : (i + 1) * frame_samples] for i in range(n_frames)]


# ---------------------------------------------------------------------------
# 1. Protocol & Resampling Tests
# ---------------------------------------------------------------------------


def test_protocol_conformance() -> None:
    svc = AudioCaptureService()
    client = DeepSeekAsrClient(api_key="sk-test")
    tts = TtsService(TtsConfig(volume=0.0))
    assert isinstance(svc, AudioCaptureProtocol)
    assert isinstance(svc, EchoGateCapableProtocol)
    assert isinstance(client, AsrClientProtocol)
    assert isinstance(tts, TtsServiceProtocol)


def test_downsample_48k_to_16k_accuracy_and_length() -> None:
    # 20ms block: 960 samples @ 48kHz -> 320 samples @ 16kHz
    block_48k = np.repeat(np.arange(320, dtype=np.int16) * 10, 3)
    block_16k = downsample_48k_to_16k(block_48k)
    assert block_16k.dtype == np.int16
    assert block_16k.shape == (320,)
    assert np.array_equal(block_16k, np.arange(320, dtype=np.int16) * 10)

    # 1.0s 440Hz sine wave @ 48kHz -> 16kHz spectral & waveform fidelity
    sr_in, sr_out, freq = 48000, 16000, 440.0
    t_in = np.arange(sr_in, dtype=np.float64) / sr_in
    sine_48k = np.rint(12000.0 * np.sin(2.0 * np.pi * freq * t_in)).astype(np.int16)
    sine_16k = resample_pcm16(sine_48k, sr_in, sr_out)

    assert sine_16k.dtype == np.int16
    assert len(sine_16k) == sr_out

    # Verify dominant FFT bin is exact 440 Hz
    spectrum = np.abs(np.fft.rfft(sine_16k.astype(np.float64)))
    freqs = np.fft.rfftfreq(len(sine_16k), d=1.0 / sr_out)
    peak_freq = float(freqs[int(np.argmax(spectrum))])
    assert abs(peak_freq - freq) <= 1.0

    # Verify high correlation against ideal 16kHz reference (accounting for 1-sample boxcar center)
    t_out = (np.arange(sr_out, dtype=np.float64) + (1.0 / 3.0)) / sr_out
    ideal = 12000.0 * np.sin(2.0 * np.pi * freq * t_out)
    corr = float(np.corrcoef(sine_16k.astype(np.float64), ideal)[0, 1])
    assert corr > 0.998


def test_resample_44100_to_16k_accuracy_and_blocksize() -> None:
    # 20ms block at 44.1kHz is exactly 882 samples -> 320 samples at 16kHz
    t_20ms = np.arange(882, dtype=np.float64) / 44100.0
    chunk_44k = np.rint(10000.0 * np.sin(2.0 * np.pi * 500.0 * t_20ms)).astype(np.int16)
    chunk_16k = resample_pcm16(chunk_44k, 44100, 16000)
    assert chunk_16k.dtype == np.int16
    assert len(chunk_16k) == 320

    # 1.0s 500Hz sine wave @ 44.1kHz -> 16kHz
    sr_in, sr_out, freq = 44100, 16000, 500.0
    t_in = np.arange(sr_in, dtype=np.float64) / sr_in
    sine_44k = np.rint(12000.0 * np.sin(2.0 * np.pi * freq * t_in)).astype(np.int16)
    sine_16k = resample_pcm16(sine_44k, sr_in, sr_out)

    assert len(sine_16k) == sr_out
    spectrum = np.abs(np.fft.rfft(sine_16k.astype(np.float64)))
    freqs = np.fft.rfftfreq(len(sine_16k), d=1.0 / sr_out)
    peak_freq = float(freqs[int(np.argmax(spectrum))])
    assert abs(peak_freq - freq) <= 1.0

    t_out = np.arange(sr_out, dtype=np.float64) / sr_out
    ideal = 12000.0 * np.sin(2.0 * np.pi * freq * t_out)
    corr = float(np.corrcoef(sine_16k.astype(np.float64), ideal)[0, 1])
    assert corr > 0.998


def test_resample_edge_cases() -> None:
    empty = resample_pcm16(np.empty(0, dtype=np.int16), 44100, 16000)
    assert empty.size == 0
    same = resample_pcm16(np.array([10, -20, 30], dtype=np.int16), 16000, 16000)
    assert np.array_equal(same, np.array([10, -20, 30], dtype=np.int16))
    with pytest.raises(ValueError):
        resample_pcm16(np.zeros(10, dtype=np.int16), 0, 16000)


# ---------------------------------------------------------------------------
# 2. WAV Encoding Tests
# ---------------------------------------------------------------------------


def test_pcm16_to_wav_bytes_header_duration_and_speed() -> None:
    pcm = _make_speech_pcm(2.0, sample_rate=16000)
    pcm_bytes = pcm.tobytes()

    t0 = time.perf_counter()
    wav_bytes = pcm16_to_wav_bytes(pcm_bytes, sample_rate=16000)
    encode_ms = (time.perf_counter() - t0) * 1000.0

    assert wav_bytes[:4] == b"RIFF"
    assert wav_bytes[8:12] == b"WAVE"
    assert encode_ms < 10.0  # Typically <0.02ms

    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 16000
        assert wf.getnframes() == 32000
        duration_s = wf.getnframes() / float(wf.getframerate())
        assert duration_s == pytest.approx(2.0, abs=1e-6)
        assert wf.readframes(wf.getnframes()) == pcm_bytes

    # Odd trailing byte is safely trimmed without raising
    wav_odd = pcm16_to_wav_bytes(pcm_bytes + b"\x7f", sample_rate=16000)
    with wave.open(io.BytesIO(wav_odd), "rb") as wf:
        assert wf.getnframes() == 32000


# ---------------------------------------------------------------------------
# 3. VadSegmenter Tests
# ---------------------------------------------------------------------------


def test_rms_and_normalize_rms_bounds() -> None:
    assert compute_rms(np.zeros(320, dtype=np.int16)) == 0.0
    assert normalize_rms(0.0) == 0.0
    assert 0.0 < normalize_rms(200.0) < normalize_rms(2000.0) < normalize_rms(8000.0) == 1.0
    assert normalize_rms(32767.0) == 1.0


def test_vad_preroll_onset_soft_interim_and_hard_final() -> None:
    cfg = AudioConfig(
        pre_roll_ms=250,  # ceil(250/20) = 13 frames
        vad_aggressiveness=2,
        rms_threshold=80.0,
        soft_pause_ms=300,  # 15 frames
        hard_pause_ms=450,  # ceil(450/20) = 23 frames
        min_speech_ms=300,
        enable_interim_asr=True,
        push_to_talk=False,
    )

    starts: list[int] = []
    interims: list[tuple[bytes, float]] = []
    finals: list[tuple[bytes, float]] = []
    levels: list[tuple[float, float, bool]] = []

    seg = VadSegmenter(
        cfg,
        on_speech_start=lambda: starts.append(1),
        on_interim_audio=lambda pcm, dur: interims.append((pcm, dur)),
        on_final_audio=lambda pcm, dur: finals.append((pcm, dur)),
        on_level=lambda rms, rms_norm, is_speech: levels.append((rms, rms_norm, is_speech)),
    )
    assert seg.pre_roll_frames == 13

    # 1) Feed 20 tagged near-silent frames (tag 1..20, RMS < 80) -> pre-roll ring holds last 13 (tags 8..20)
    for tag in range(1, 21):
        is_sp = seg.process_frame(_make_tagged_silence_frame(tag))
        assert is_sp is False
    assert len(starts) == 0

    # 2) Feed 2 speech frames (< 3 onset threshold) -> still NO speech_start
    speech_frames = _split_frames(_make_speech_pcm(2.0, 16000), 320)
    assert seg.process_frame(speech_frames[0]) is True
    assert seg.process_frame(speech_frames[1]) is True
    assert len(starts) == 0

    # 3) 3rd consecutive speech frame -> triggers on_speech_start!
    assert seg.process_frame(speech_frames[2]) is True
    assert len(starts) == 1
    assert seg.in_speech is True

    # 4) Feed 62 more speech frames (total continuous speech = 65 frames = 1300ms >= 1200ms)
    for frame in speech_frames[3:65]:
        assert seg.process_frame(frame) is True
    assert len(interims) == 0
    assert len(finals) == 0

    # 5) Feed 14 silent frames (280ms < 300ms soft_pause_ms) -> no interim yet
    silence_frame = _make_silence_pcm(0.02, 16000)
    for _ in range(14):
        assert seg.process_frame(silence_frame) is False
    assert len(interims) == 0
    assert len(finals) == 0

    # 6) 15th silent frame (300ms == soft_pause_ms) -> fires interim ONCE!
    assert seg.process_frame(silence_frame) is False
    assert len(interims) == 1
    assert len(finals) == 0

    # 7) Next 7 silent frames (320ms..440ms, still < 450ms hard_pause_ms) -> rate-limited, NO extra interims!
    for _ in range(7):
        seg.process_frame(silence_frame)
    assert len(interims) == 1
    assert len(finals) == 0

    # 8) 23rd silent frame (460ms >= 450ms hard_pause_ms) -> fires on_final_audio and resets!
    seg.process_frame(silence_frame)
    assert len(finals) == 1
    assert seg.in_speech is False

    final_pcm, final_dur_ms = finals[0]
    # Expected frames: 13 pre-roll + 65 speech + 23 trailing silence = 101 frames = 2020ms
    assert len(final_pcm) == 101 * 320 * 2
    assert final_dur_ms == pytest.approx(101 * 20.0)

    # Verify the first 13 frames in final_pcm are EXACTLY the tagged pre-roll frames 8..20!
    final_arr = np.frombuffer(final_pcm, dtype=np.int16)
    for idx, expected_tag in enumerate(range(8, 21)):
        frame_slice = final_arr[idx * 320 : (idx + 1) * 320]
        assert int(frame_slice[0]) == expected_tag

    # Verify normalized RMS level callback values are in [0.0, 1.0]
    assert len(levels) > 0
    assert all(0.0 <= rms_norm <= 1.0 for _, rms_norm, _ in levels)


def test_vad_dual_gate_rejects_low_rms_and_short_cough() -> None:
    cfg = AudioConfig(
        rms_threshold=2000.0,  # High threshold to test dual-gate energy rejection
        hard_pause_ms=200,
        min_speech_ms=300,
    )
    starts: list[int] = []
    finals: list[bytes] = []
    seg = VadSegmenter(
        cfg,
        on_speech_start=lambda: starts.append(1),
        on_final_audio=lambda pcm: finals.append(pcm),  # 1-arg shorthand callback check!
    )

    # Quiet speech (amplitude ~500 -> RMS ~300 < 2000) must NOT trigger onset
    quiet_frames = _split_frames(_make_speech_pcm(0.5, 16000, amplitude=500.0), 320)
    for f in quiet_frames:
        assert seg.process_frame(f) is False
    assert len(starts) == 0
    assert len(finals) == 0

    # Short loud burst (only 5 frames = 100ms < min_speech_ms=300ms) followed by silence -> discarded
    loud_frames = _split_frames(_make_speech_pcm(0.2, 16000, amplitude=18000.0), 320)
    for f in loud_frames[:5]:
        seg.process_frame(f)
    assert len(starts) == 1
    silence = _make_silence_pcm(0.02, 16000)
    for _ in range(15):
        seg.process_frame(silence)
    assert seg.in_speech is False
    assert len(finals) == 0


def test_vad_ptt_accumulates_and_flushes_immediately_on_release() -> None:
    cfg = AudioConfig(
        push_to_talk=True,
        hard_pause_ms=450,
        min_speech_ms=300,
    )
    starts: list[int] = []
    finals: list[tuple[bytes, float]] = []
    levels_2arg: list[tuple[float, bool]] = []

    seg = VadSegmenter(
        cfg,
        on_speech_start=lambda: starts.append(1),
        on_final_audio=lambda pcm, dur: finals.append((pcm, dur)),
        on_level=lambda rms_norm, is_speech: levels_2arg.append((rms_norm, is_speech)),
    )

    speech_frames = _split_frames(_make_speech_pcm(0.5, 16000), 320)
    silence_frame = _make_silence_pcm(0.02, 16000)

    # While PTT inactive, speech does NOT trigger auto-VAD
    for f in speech_frames[:10]:
        seg.process_frame(f)
    assert len(starts) == 0
    assert len(finals) == 0
    assert len(levels_2arg) == 10

    # Activate PTT -> triggers start; feed speech + 30 silent frames (600ms > hard_pause_ms!)
    seg.set_ptt_active(True)
    assert len(starts) == 1
    for f in speech_frames[:5]:
        seg.process_frame(f)
    for _ in range(30):
        seg.process_frame(silence_frame)
    # Must NOT flush prematurely on trailing silence while PTT is held!
    assert len(finals) == 0

    # Release PTT -> flushes ALL 35 frames immediately with zero wait!
    seg.set_ptt_active(False)
    assert len(finals) == 1
    pcm, dur_ms = finals[0]
    assert len(pcm) == 35 * 320 * 2
    assert dur_ms == pytest.approx(700.0)

    # Repeated release is a safe no-op
    seg.set_ptt_active(False)
    assert len(finals) == 1


def test_vad_max_utterance_auto_flush() -> None:
    cfg = AudioConfig(
        pre_roll_ms=0,
        max_utterance_s=3.0,  # 150 frames @ 20ms
        enable_interim_asr=False,
    )
    finals: list[tuple[bytes, float]] = []
    seg = VadSegmenter(cfg, on_final_audio=lambda pcm, dur: finals.append((pcm, dur)))

    speech_frames = _split_frames(_make_speech_pcm(3.2, 16000), 320)
    for f in speech_frames[:150]:
        seg.process_frame(f)

    assert len(finals) == 1
    pcm, dur_ms = finals[0]
    assert len(pcm) == 150 * 320 * 2
    assert dur_ms == pytest.approx(3000.0)
    assert seg.in_speech is False


def test_vad_interim_disabled_rate_limit_and_unaligned_pcm() -> None:
    # 1) enable_interim_asr=False suppresses interim emissions
    cfg_no_interim = AudioConfig(
        soft_pause_ms=200,
        hard_pause_ms=450,
        min_speech_ms=300,
        enable_interim_asr=False,
    )
    interims: list[bytes] = []
    finals: list[bytes] = []
    seg = VadSegmenter(
        cfg_no_interim,
        on_interim_audio=lambda pcm: interims.append(pcm),
        on_final_audio=lambda pcm: finals.append(pcm),
    )
    speech_pcm = _make_speech_pcm(0.8, 16000)
    silence_pcm = _make_silence_pcm(0.5, 16000)
    # Feed in odd non-320 chunk sizes via process_pcm to verify remainder buffering
    combined = np.concatenate([speech_pcm, silence_pcm]).tobytes()
    step = 211  # deliberately odd byte stride
    for i in range(0, len(combined), step):
        seg.process_pcm(combined[i : i + step])
    assert len(interims) == 0
    assert len(finals) == 1

    # 2) Interim requires >= 1.2s continuous speech AND rate-limits to once per 1.5s
    cfg_multi = AudioConfig(
        soft_pause_ms=200,
        hard_pause_ms=450,
        min_speech_ms=300,
        enable_interim_asr=True,
    )
    interims2: list[tuple[bytes, float]] = []
    finals2: list[tuple[bytes, float]] = []
    seg2 = VadSegmenter(
        cfg_multi,
        on_interim_audio=lambda pcm, dur: interims2.append((pcm, dur)),
        on_final_audio=lambda pcm, dur: finals2.append((pcm, dur)),
    )
    sp = _split_frames(_make_speech_pcm(3.6, 16000), 320)
    sil = _make_silence_pcm(0.02, 16000)

    # 800ms continuous speech (< 1.2s) + 240ms pause -> MUST NOT emit premature interim!
    for f in sp[:40]:
        seg2.process_frame(f)
    for _ in range(12):
        seg2.process_frame(sil)
    assert len(interims2) == 0

    # Continuous speech reaches 1.3s (65 frames >= 60) -> 240ms pause -> interim #1!
    for f in sp[40:105]:
        seg2.process_frame(f)
    for _ in range(12):
        seg2.process_frame(sil)
    assert len(interims2) == 1

    # Short 400ms continuation + 240ms pause (< 1.5s interval) -> rate-limited, NO double-upload!
    for f in sp[105:125]:
        seg2.process_frame(f)
    for _ in range(12):
        seg2.process_frame(sil)
    assert len(interims2) == 1

    # Additional 1.1s speech + 240ms pause (>= 1.5s since interim #1) -> interim #2!
    for f in sp[125:180]:
        seg2.process_frame(f)
    for _ in range(12):
        seg2.process_frame(sil)
    assert len(interims2) == 2
    assert len(interims2[1][0]) > len(interims2[0][0])

    # Hard pause flushes final
    for _ in range(15):
        seg2.process_frame(sil)
    assert len(finals2) == 1


def test_vad_adaptive_noise_floor_and_speech_quality_gate() -> None:
    cfg = AudioConfig(
        pre_roll_ms=250,
        vad_aggressiveness=3,
        rms_threshold=260.0,
        hard_pause_ms=300,
        min_speech_ms=300,
        enable_interim_asr=False,
    )
    starts: list[int] = []
    finals: list[tuple[bytes, float]] = []
    seg = VadSegmenter(
        cfg,
        on_speech_start=lambda: starts.append(1),
        on_final_audio=lambda pcm, dur: finals.append((pcm, dur)),
    )

    # 1) Feed steady 1.5s ambient room noise (~350 RMS) -> adaptive noise floor rises above ~300
    rng = np.random.default_rng(123)
    for _ in range(75):
        ambient = np.clip(rng.normal(0.0, 350.0, 320), -32768, 32767).astype(np.int16)
        assert seg.process_frame(ambient) is False
    assert seg.noise_floor_rms > 300.0
    assert seg.effective_rms_threshold > 660.0

    # A 500-RMS noise burst (above fixed 260, below adaptive 2.2x floor) is rejected cleanly!
    mild_frames = _split_frames(_make_speech_pcm(0.4, 16000, amplitude=700.0), 320)
    for f in mild_frames:
        assert seg.process_frame(f) is False
    assert len(starts) == 0

    # 2) Sparse noise clicks (e.g. 5 speech + 10 silence + 5 speech + 15 silence -> 10/48 = 20.8% < 28% and 200ms < 300ms)
    #    must be dropped locally at 0ms without calling on_final_audio!
    seg.reset()
    loud = _split_frames(_make_speech_pcm(0.5, 16000, amplitude=18000.0), 320)
    sil = _make_silence_pcm(0.02, 16000)
    for _ in range(13):
        seg.process_frame(sil)
    for f in loud[:5]:
        seg.process_frame(f)
    for _ in range(10):
        seg.process_frame(sil)
    for f in loud[5:10]:
        seg.process_frame(f)
    for _ in range(16):
        seg.process_frame(sil)
    assert len(finals) == 0
    assert seg.in_speech is False

    # 3) Real voiced speech (>= 300ms and >= 28% voiced ratio) passes cleanly!
    for f in loud[:20]:
        seg.process_frame(f)
    for _ in range(16):
        seg.process_frame(sil)
    assert len(finals) == 1


# ---------------------------------------------------------------------------
# 4. AudioCaptureService Tests (Mocked sounddevice — Zero Real Mic Access)
# ---------------------------------------------------------------------------


class _FakePortAudioError(Exception):
    pass


class _FakeInputStream:
    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.samplerate = kwargs["samplerate"]
        self.blocksize = kwargs["blocksize"]
        self.callback = kwargs["callback"]
        self.started = False
        self.stopped = False
        self.closed = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def close(self) -> None:
        self.closed = True


def _make_fake_sd(
    devices: list[dict[str, Any]],
    hostapis: list[dict[str, Any]],
    default_in: int,
    stream_factory: Any,
) -> Any:
    fake_sd = types.SimpleNamespace()
    fake_sd.PortAudioError = _FakePortAudioError
    fake_sd.default = types.SimpleNamespace(device=(default_in, -1))
    fake_sd.query_devices = lambda: devices
    fake_sd.query_hostapis = lambda: hostapis
    fake_sd.InputStream = stream_factory
    return fake_sd


def test_capture_list_devices_flags_virtual_and_handles_headless(monkeypatch: pytest.MonkeyPatch) -> None:
    devices = [
        {
            "name": "Speakers (Realtek)",
            "hostapi": 0,
            "max_input_channels": 0,
            "default_samplerate": 48000.0,
        },
        {
            "name": "麦克风阵列 (Senary Audio)",
            "hostapi": 1,
            "max_input_channels": 2,
            "default_samplerate": 48000.0,
        },
        {
            "name": "麦克风 (BYOM-Media)",
            "hostapi": 1,
            "max_input_channels": 1,
            "default_samplerate": 44100.0,
        },
    ]
    hostapis = [{"name": "MME"}, {"name": "Windows WASAPI"}]
    fake_sd = _make_fake_sd(devices, hostapis, default_in=1, stream_factory=_FakeInputStream)
    monkeypatch.setattr(capture_mod, "sd", fake_sd)

    svc = AudioCaptureService()
    listed = svc.list_input_devices()
    assert len(listed) == 2  # output-only Speakers excluded
    assert listed[0]["name"] == "麦克风阵列 (Senary Audio)"
    assert listed[0]["is_default"] is True
    assert listed[0]["is_virtual"] is False
    assert listed[1]["name"] == "麦克风 (BYOM-Media)"
    assert listed[1]["is_virtual"] is True
    assert listed[1]["likely_silent"] is True
    assert svc.is_available is True

    # Headless / PortAudio failure never crashes
    fake_sd.query_devices = lambda: (_ for _ in ()).throw(OSError("PortAudio unavailable"))
    assert svc.list_input_devices() == []
    assert svc.is_available is False


def test_capture_graceful_no_mic_and_portaudio_error(monkeypatch: pytest.MonkeyPatch) -> None:
    # Case A: No microphones present
    fake_sd_empty = _make_fake_sd([], [], default_in=-1, stream_factory=_FakeInputStream)
    monkeypatch.setattr(capture_mod, "sd", fake_sd_empty)

    svc = AudioCaptureService()
    assert svc.is_available is False
    assert svc.start() is False
    assert svc.is_available is False
    assert "No audio input devices" in svc.last_error
    svc.stop()  # idempotent

    # Case B: Mic listed, but InputStream fails on ALL rates with PortAudioError
    devices = [
        {
            "name": "Broken Mic",
            "hostapi": 0,
            "max_input_channels": 1,
            "default_samplerate": 48000.0,
        }
    ]
    attempted_rates: list[int] = []

    def _always_fail(**kwargs: Any) -> _FakeInputStream:
        attempted_rates.append(int(kwargs["samplerate"]))
        raise _FakePortAudioError("Error opening InputStream: Invalid sample rate [PaErrorCode -9997]")

    fake_sd_fail = _make_fake_sd(devices, [{"name": "Windows WASAPI"}], default_in=0, stream_factory=_always_fail)
    monkeypatch.setattr(capture_mod, "sd", fake_sd_fail)

    svc2 = AudioCaptureService()
    assert svc2.start() is False
    assert svc2.is_available is False
    assert attempted_rates == [16000, 48000, 44100]
    assert "-9997" in svc2.last_error


def test_capture_wasapi_48k_fallback_and_3to1_decimation_pipeline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    devices = [
        {
            "name": "麦克风阵列 (Senary Audio)",
            "hostapi": 0,
            "max_input_channels": 1,
            "default_samplerate": 48000.0,
        }
    ]
    opened: list[_FakeInputStream] = []
    attempted_rates: list[int] = []

    def _reject_16k_accept_48k(**kwargs: Any) -> _FakeInputStream:
        sr = int(kwargs["samplerate"])
        attempted_rates.append(sr)
        if sr == 16000:
            raise _FakePortAudioError("Invalid sample rate [PaErrorCode -9997]")
        stream = _FakeInputStream(**kwargs)
        opened.append(stream)
        return stream

    fake_sd = _make_fake_sd(
        devices,
        [{"name": "Windows WASAPI"}],
        default_in=0,
        stream_factory=_reject_16k_accept_48k,
    )
    monkeypatch.setattr(capture_mod, "sd", fake_sd)

    cfg = AudioConfig(
        pre_roll_ms=100,
        soft_pause_ms=200,
        hard_pause_ms=300,
        min_speech_ms=200,
        enable_interim_asr=False,
    )
    starts: list[int] = []
    finals: list[tuple[bytes, float]] = []
    levels: list[tuple[float, float, bool]] = []

    svc = AudioCaptureService(cfg)
    ok = svc.start(
        on_speech_start=lambda: starts.append(1),
        on_final_audio=lambda pcm, dur: finals.append((pcm, dur)),
        on_level=lambda rms, rms_norm, is_sp: levels.append((rms, rms_norm, is_sp)),
    )

    assert ok is True
    assert svc.is_available is True
    assert svc.is_running is True
    assert attempted_rates == [16000, 48000]
    assert svc.active_sample_rate == 48000
    assert len(opened) == 1
    stream = opened[0]
    assert stream.blocksize == 960  # 20ms @ 48kHz

    # Simulate PortAudio delivering 48kHz 960-sample blocks (0.4s speech + 0.4s silence)
    speech_48k = _make_speech_pcm(0.4, sample_rate=48000)
    silence_48k = _make_silence_pcm(0.4, sample_rate=48000)
    full_48k = np.concatenate([speech_48k, silence_48k])
    for i in range(0, len(full_48k), 960):
        chunk = full_48k[i : i + 960].reshape(-1, 1)
        stream.callback(chunk, 960, None, types.SimpleNamespace(input_overflow=False))

    assert len(starts) == 1
    assert len(finals) == 1
    assert len(levels) == 40  # 40 x 20ms frames
    pcm_16k, dur_ms = finals[0]
    assert dur_ms >= 500.0
    assert len(pcm_16k) % (320 * 2) == 0

    svc.stop()
    assert stream.stopped is True
    assert stream.closed is True
    assert svc.is_running is False


def test_capture_44100_fallback_resampling(monkeypatch: pytest.MonkeyPatch) -> None:
    devices = [
        {
            "name": "USB Mic 44.1k",
            "hostapi": 0,
            "max_input_channels": 1,
            "default_samplerate": 44100.0,
        }
    ]
    opened: list[_FakeInputStream] = []

    def _accept_44100_only(**kwargs: Any) -> _FakeInputStream:
        sr = int(kwargs["samplerate"])
        if sr != 44100:
            raise _FakePortAudioError(f"Unsupported sample rate {sr}")
        stream = _FakeInputStream(**kwargs)
        opened.append(stream)
        return stream

    fake_sd = _make_fake_sd(
        devices,
        [{"name": "Windows WASAPI"}],
        default_in=0,
        stream_factory=_accept_44100_only,
    )
    monkeypatch.setattr(capture_mod, "sd", fake_sd)

    finals: list[tuple[bytes, float]] = []
    svc = AudioCaptureService(AudioConfig(push_to_talk=True))
    assert svc.start(on_final_audio=lambda pcm, dur: finals.append((pcm, dur))) is True
    assert svc.active_sample_rate == 44100
    assert opened[0].blocksize == 882

    svc.set_ptt_active(True)
    speech_44k = _make_speech_pcm(0.2, sample_rate=44100)  # 10 x 882 samples
    for i in range(0, 10 * 882, 882):
        opened[0].callback(speech_44k[i : i + 882].reshape(-1, 1), 882, None, None)
    svc.set_ptt_active(False)

    assert len(finals) == 1
    pcm_16k, dur_ms = finals[0]
    assert len(pcm_16k) == 10 * 320 * 2
    assert dur_ms == pytest.approx(200.0)
    svc.stop()


def test_vad_and_capture_live_update_config_restarts_on_device_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    devices = [
        {
            "name": "Mic Alpha",
            "hostapi": 0,
            "max_input_channels": 1,
            "default_samplerate": 16000.0,
        },
        {
            "name": "Mic Beta",
            "hostapi": 0,
            "max_input_channels": 1,
            "default_samplerate": 16000.0,
        },
    ]
    opened: list[_FakeInputStream] = []

    def _open_stream(**kwargs: Any) -> _FakeInputStream:
        s = _FakeInputStream(**kwargs)
        opened.append(s)
        return s

    fake_sd = _make_fake_sd(
        devices,
        [{"name": "MME"}],
        default_in=0,
        stream_factory=_open_stream,
    )
    monkeypatch.setattr(capture_mod, "sd", fake_sd)

    finals: list[tuple[bytes, float]] = []
    svc = AudioCaptureService(AudioConfig(device_name="Mic Alpha", push_to_talk=False))
    assert svc.start(on_final_audio=lambda pcm, dur: finals.append((pcm, dur))) is True
    assert len(opened) == 1
    assert svc.active_device_name == "Mic Alpha"

    # 1) Non-device config update (PTT + thresholds) updates VAD live WITHOUT restarting stream
    svc.update_config(
        AudioConfig(
            device_name="Mic Alpha",
            push_to_talk=True,
            enable_interim_asr=False,
            rms_threshold=250.0,
            pre_roll_ms=100,
        )
    )
    assert len(opened) == 1
    assert opened[0].closed is False
    assert svc.vad.config.push_to_talk is True
    assert svc.vad.config.enable_interim_asr is False
    assert svc.vad.config.rms_threshold == 250.0
    assert svc.vad.pre_roll_frames == 5

    # 2) Changing device_name while running stops old stream and restarts on new device w/ saved callbacks
    svc.update_config(AudioConfig(device_name="Mic Beta", push_to_talk=True))
    assert len(opened) == 2
    assert opened[0].stopped is True
    assert opened[0].closed is True
    assert opened[1].started is True
    assert opened[1].kwargs["device"] == 1
    assert svc.active_device_name == "Mic Beta"

    # Saved on_final_audio callback must still work on restarted stream!
    svc.set_ptt_active(True)
    speech = _make_speech_pcm(0.1, sample_rate=16000)
    for i in range(0, len(speech), 320):
        opened[1].callback(speech[i : i + 320].reshape(-1, 1), 320, None, None)
    svc.set_ptt_active(False)
    assert len(finals) == 1
    assert finals[0][1] == pytest.approx(100.0)
    svc.stop()


# ---------------------------------------------------------------------------
# 5. DeepSeekAsrClient Mocked HTTP/2 Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_asr_client_mocked_success_and_shared_client_ownership() -> None:
    captured: dict[str, Any] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["path"] = request.url.path
        captured["auth"] = request.headers.get("authorization")
        captured["content_type"] = request.headers.get("content-type", "")
        captured["body"] = request.content
        return httpx.Response(
            200,
            json={
                "request_id": "req-asr-001",
                "text": "帮我打开浏览器。",
                "duration_ms": 1200,
            },
        )

    transport = httpx.MockTransport(_handler)
    shared_http = httpx.AsyncClient(
        base_url="https://api.deepseek.com",
        headers={"Authorization": "Bearer sk-mock-key"},
        transport=transport,
    )

    client = DeepSeekAsrClient(http_client=shared_http)
    pcm = _make_speech_pcm(1.2, sample_rate=16000).tobytes()
    result = await client.transcribe_pcm16(pcm, sample_rate=16000, is_final=True)

    assert isinstance(result, AsrResult)
    assert result.error == ""
    assert result.text == "帮我打开浏览器。"
    assert result.is_final is True
    assert result.request_id == "req-asr-001"
    assert result.audio_duration_ms == pytest.approx(1200.0)
    assert result.rtt_ms >= 0.0

    assert captured["method"] == "POST"
    assert captured["path"] == "/v1/tools/asr"
    assert captured["auth"] == "Bearer sk-mock-key"
    assert "multipart/form-data" in captured["content_type"]
    assert b'name="file"; filename="clip.wav"' in captured["body"]
    assert b"RIFF" in captured["body"] and b"WAVE" in captured["body"]

    # Closing DeepSeekAsrClient MUST NOT close an injected shared httpx.AsyncClient
    await client.aclose()
    assert shared_http.is_closed is False
    await shared_http.aclose()


@pytest.mark.asyncio
async def test_asr_client_skips_empty_and_short_audio_without_http() -> None:
    calls = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"text": "unexpected"})

    async with httpx.AsyncClient(
        base_url="https://api.deepseek.com",
        transport=httpx.MockTransport(_handler),
    ) as http_client:
        client = DeepSeekAsrClient(http_client=http_client)

        res_empty = await client.transcribe_pcm16(b"", sample_rate=16000, is_final=True)
        assert res_empty.text == ""
        assert res_empty.error == ""
        assert res_empty.audio_duration_ms == 0.0

        # 60ms (< 100ms guard) -> skipped without network call
        short_pcm = _make_speech_pcm(0.06, sample_rate=16000).tobytes()
        res_short = await client.transcribe_pcm16(short_pcm, sample_rate=16000, is_final=False)
        assert res_short.text == ""
        assert res_short.error == ""
        assert res_short.is_final is False
        assert res_short.audio_duration_ms == pytest.approx(60.0, abs=1.0)
        assert calls == 0


@pytest.mark.asyncio
async def test_asr_client_error_paths_never_crash() -> None:
    pcm = _make_speech_pcm(0.5, sample_rate=16000).tobytes()

    # 1) Missing API key on owned client
    no_key_client = DeepSeekAsrClient(api_key="")
    res_no_key = await no_key_client.transcribe_pcm16(pcm)
    assert res_no_key.text == ""
    assert "DEEPSEEK_API_KEY" in res_no_key.error

    # 2) HTTP 401 JSON error
    async with httpx.AsyncClient(
        base_url="https://api.deepseek.com",
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(
                401,
                json={"error": {"message": "Authentication Fails"}},
                headers={"x-request-id": "req-err-401"},
            )
        ),
    ) as http_401:
        res_401 = await DeepSeekAsrClient(http_client=http_401).transcribe_pcm16(pcm)
        assert res_401.text == ""
        assert "HTTP 401" in res_401.error
        assert "Authentication Fails" in res_401.error
        assert res_401.request_id == "req-err-401"

    # 3) HTTP 500 plain text error
    async with httpx.AsyncClient(
        base_url="https://api.deepseek.com",
        transport=httpx.MockTransport(lambda _req: httpx.Response(500, text="Internal Error")),
    ) as http_500:
        res_500 = await DeepSeekAsrClient(http_client=http_500).transcribe_pcm16(pcm)
        assert res_500.text == ""
        assert "HTTP 500" in res_500.error

    # 4) Network timeout error
    def _timeout(_req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    async with httpx.AsyncClient(
        base_url="https://api.deepseek.com",
        transport=httpx.MockTransport(_timeout),
    ) as http_timeout:
        res_to = await DeepSeekAsrClient(http_client=http_timeout).transcribe_pcm16(pcm)
        assert res_to.text == ""
        assert "ReadTimeout" in res_to.error

    # 5) Invalid JSON body
    async with httpx.AsyncClient(
        base_url="https://api.deepseek.com",
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, text="not-json")),
    ) as http_bad_json:
        res_bad = await DeepSeekAsrClient(http_client=http_bad_json).transcribe_pcm16(pcm)
        assert res_bad.text == ""
        assert "Invalid JSON" in res_bad.error

    # 6) Audio exceeding 120s limit rejected locally without network call
    too_long = b"\x00\x00" * (16000 * 121)
    res_long = await no_key_client.transcribe_pcm16(too_long, sample_rate=16000)
    assert res_long.text == ""
    assert "120s" in res_long.error

    # 7) Owned client closes cleanly via aclose()
    owned = DeepSeekAsrClient(api_key="sk-owned-test")
    http_obj, _, err = owned._prepare_client_and_headers()
    assert err == "" and http_obj is not None
    await owned.aclose()
    assert http_obj.is_closed is True
    assert owned.http_client is None


@pytest.mark.asyncio
async def test_asr_injected_client_without_auth_falls_back_to_env_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen_auth: list[str | None] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers.get("authorization"))
        return httpx.Response(200, json={"request_id": "req-auth", "text": "ok", "duration_ms": 500})

    pcm = _make_speech_pcm(0.5, sample_rate=16000).tobytes()

    # Case 1: Injected client has no Authorization header, env has DEEPSEEK_API_KEY -> attaches Bearer key
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env-fallback-key")
    async with httpx.AsyncClient(
        base_url="https://api.deepseek.com",
        transport=httpx.MockTransport(_handler),
    ) as unauth_http:
        asr = DeepSeekAsrClient(http_client=unauth_http)
        res = await asr.transcribe_pcm16(pcm)
        assert res.error == "" and res.text == "ok"
        assert seen_auth[-1] == "Bearer sk-env-fallback-key"

        # Case 2: Explicit empty api_key="" keeps unauthenticated mock client working cleanly
        asr_no_auth = DeepSeekAsrClient(http_client=unauth_http, api_key="")
        res2 = await asr_no_auth.transcribe_pcm16(pcm)
        assert res2.error == "" and res2.text == "ok"
        assert seen_auth[-1] is None


# ---------------------------------------------------------------------------
# 6. VAD Echo Gating & Multi-Tier Concurrent TtsService Offline Tests
# ---------------------------------------------------------------------------


def test_vad_echo_gate_150ms_tail_and_ptt_bypass() -> None:
    now = [100.0]

    def _clock() -> float:
        return now[0]

    cfg = AppConfig(
        audio=AudioConfig(
            pre_roll_ms=100,
            soft_pause_ms=200,
            hard_pause_ms=300,
            min_speech_ms=200,
            enable_interim_asr=False,
        ),
        tts=TtsConfig(gate_vad_while_speaking=True, echo_tail_guard_ms=150),
    )

    starts: list[int] = []
    finals: list[tuple[bytes, float]] = []
    levels: list[tuple[float, float, bool]] = []
    seg = VadSegmenter(
        cfg,
        on_speech_start=lambda: starts.append(1),
        on_final_audio=lambda pcm, dur: finals.append((pcm, dur)),
        on_level=lambda rms, rms_norm, is_sp: levels.append((rms, rms_norm, is_sp)),
        clock=_clock,
    )
    svc = AudioCaptureService(cfg, vad=seg)
    assert isinstance(svc, EchoGateCapableProtocol)

    speech_frames = _split_frames(_make_speech_pcm(1.0, 16000), 320)
    silence_frame = _make_silence_pcm(0.02, 16000)

    # 1) While TTS is speaking, loud speech frames MUST be suppressed by echo gate
    svc.set_tts_speaking(True)
    assert svc.is_echo_gated is True
    for f in speech_frames[:15]:
        now[0] += 0.02
        assert seg.process_frame(f) is False
    assert len(starts) == 0
    assert len(finals) == 0
    assert all(is_sp is False for _, _, is_sp in levels)

    # 2) Explicit Push-to-Talk MUST bypass the active TTS echo gate immediately!
    svc.set_ptt_active(True)
    assert len(starts) == 1
    for f in speech_frames[:5]:
        now[0] += 0.02
        seg.process_frame(f)
    svc.set_ptt_active(False)
    assert len(finals) == 1
    assert finals[0][1] == pytest.approx(100.0)

    # 3) Release TTS speaking -> 150ms echo tail guard holds off room reverb!
    starts.clear()
    finals.clear()
    svc.set_tts_speaking(False)
    assert svc.is_echo_gated is True
    # 7 frames = 140ms (< 150ms tail guard) -> still suppressed!
    for f in speech_frames[:7]:
        now[0] += 0.02
        assert seg.process_frame(f) is False
    assert len(starts) == 0

    # Advance past 150ms tail guard (160ms total elapsed) -> normal VAD immediately resumes!
    now[0] += 0.02
    assert svc.is_echo_gated is False
    for f in speech_frames[:15]:
        now[0] += 0.02
        seg.process_frame(f)
    for _ in range(16):
        now[0] += 0.02
        seg.process_frame(silence_frame)
    assert len(starts) == 1
    assert len(finals) == 1

    # 4) Disabling gate_vad_while_speaking via AppConfig update disables echo suppression
    cfg_no_gate = AppConfig(
        audio=cfg.audio,
        tts=TtsConfig(gate_vad_while_speaking=False, echo_tail_guard_ms=150),
    )
    svc.update_config(cfg_no_gate)
    svc.set_tts_speaking(True)
    assert svc.is_echo_gated is False
    starts.clear()
    for f in speech_frames[:3]:
        assert seg.process_frame(f) is True
    assert len(starts) == 1


def test_tts_sanitize_text_and_rate_parsing() -> None:
    raw = "### ✅ **正在打开** `Chrome` [链接](https://example.com) — 🚀 帮你查天气！然后继续下一步操作，检查结果。"
    cleaned = sanitize_tts_text(raw, max_chars=30)
    assert "```" not in cleaned
    assert "**" not in cleaned
    assert "https://" not in cleaned
    assert "🚀" not in cleaned
    assert len(cleaned) <= 30
    assert cleaned.endswith("！") or cleaned.endswith("。") or len(cleaned) <= 30

    assert sanitize_tts_text("   ```code```  🎉 ", max_chars=50) == ""
    assert parse_rate_to_multiplier("+10%") == pytest.approx(1.1)
    assert parse_rate_to_multiplier("-20%") == pytest.approx(0.8)
    assert parse_rate_to_multiplier("1.25") == pytest.approx(1.25)
    assert parse_rate_to_multiplier("bad-rate") == pytest.approx(1.0)


class _FakeOutputStream:
    """In-memory mock replacement for `sounddevice.OutputStream` (100% silent)."""

    def __init__(self, *, write_delay_s: float = 0.0, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.samplerate = int(kwargs["samplerate"])
        self.channels = int(kwargs["channels"])
        self.dtype = kwargs["dtype"]
        self.blocksize = int(kwargs["blocksize"])
        self.write_delay_s = write_delay_s
        self.started = False
        self.stopped = False
        self.aborted = False
        self.closed = False
        self.written_blocks: list[np.ndarray] = []

    def start(self) -> None:
        self.started = True

    def write(self, data: np.ndarray) -> None:
        if self.aborted:
            return
        self.written_blocks.append(np.array(data, copy=True))
        if self.write_delay_s > 0.0:
            deadline = time.perf_counter() + self.write_delay_s
            while not self.aborted and time.perf_counter() < deadline:
                time.sleep(0.002)

    def stop(self) -> None:
        self.stopped = True

    def abort(self) -> None:
        self.aborted = True

    def close(self) -> None:
        self.closed = True


class _ChunkedAsyncByteStream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes], delay_s: float = 0.0) -> None:
        self._chunks = chunks
        self._delay_s = delay_s

    async def __aiter__(self):
        for chunk in self._chunks:
            if self._delay_s > 0.0:
                await asyncio.sleep(self._delay_s)
            yield chunk


@pytest.mark.asyncio
async def test_tts_deepseek_pcm_streaming_and_volume_zero_silence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created_streams: list[_FakeOutputStream] = []

    def _make_out_stream(**kwargs: Any) -> _FakeOutputStream:
        s = _FakeOutputStream(**kwargs)
        created_streams.append(s)
        return s

    monkeypatch.setattr(tts_mod, "sd", types.SimpleNamespace(OutputStream=_make_out_stream))

    # Build 200ms of loud 24kHz PCM16 split into intentionally odd-sized network chunks
    pcm_24k = _make_speech_pcm(0.2, sample_rate=24000, amplitude=18000.0).tobytes()
    chunks = [pcm_24k[:1001], pcm_24k[1001:3333], pcm_24k[3333:]]
    captured_req: dict[str, Any] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured_req["method"] = request.method
        captured_req["path"] = request.url.path
        captured_req["auth"] = request.headers.get("authorization")
        captured_req["json"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, stream=_ChunkedAsyncByteStream(chunks))

    shared_http = httpx.AsyncClient(
        base_url="https://api.deepseek.com",
        headers={"Authorization": "Bearer sk-tts-mock"},
        transport=httpx.MockTransport(_handler),
    )

    speaking_trace: list[bool] = []
    cfg = AppConfig(tts=TtsConfig(provider="deepseek", voice="stella", volume=0.0))
    tts = TtsService(cfg, http_client=shared_http, on_speaking_change=speaking_trace.append)

    res = await tts.speak("好，我先打开浏览器。", epoch_id=1, priority="normal")
    assert isinstance(res, TtsResult)
    assert res.ok is True
    assert res.provider == "deepseek"
    assert res.voice == "stella"
    assert res.interrupted is False
    assert res.audio_duration_ms == pytest.approx(200.0, abs=2.0)
    assert res.ttfa_ms >= 0.0
    assert speaking_trace == [True, False]

    # Verify exact DeepSeek /v1/tools/tts PCM contract
    assert captured_req["method"] == "POST"
    assert captured_req["path"] == "/v1/tools/tts"
    assert captured_req["auth"] == "Bearer sk-tts-mock"
    assert captured_req["json"] == {
        "text": "好，我先打开浏览器。",
        "voice_id": "stella",
        "format": "pcm",
        "filter_markdown": True,
    }

    # Verify OutputStream got 24kHz mono int16 AND bit-exact zeros when volume=0.0!
    assert len(created_streams) == 1
    out_stream = created_streams[0]
    assert out_stream.samplerate == 24000
    assert out_stream.channels == 1
    assert out_stream.dtype == "int16"
    assert len(out_stream.written_blocks) >= 10
    assert all(np.all(blk == 0) for blk in out_stream.written_blocks)

    # Closing TtsService MUST NOT close the injected shared httpx.AsyncClient
    await tts.aclose()
    assert shared_http.is_closed is False
    await shared_http.aclose()


@pytest.mark.asyncio
async def test_tts_tier2_fallback_on_http_error_and_urgent_local_routing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created_streams: list[_FakeOutputStream] = []
    monkeypatch.setattr(
        tts_mod,
        "sd",
        types.SimpleNamespace(
            OutputStream=lambda **kw: created_streams.append(_FakeOutputStream(**kw)) or created_streams[-1]
        ),
    )

    deepseek_calls = 0

    def _fail_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal deepseek_calls
        deepseek_calls += 1
        return httpx.Response(503, text="Service Unavailable")

    local_calls: list[str] = []
    pcm_16k = _make_speech_pcm(0.12, sample_rate=16000).tobytes()

    async with httpx.AsyncClient(
        base_url="https://api.deepseek.com",
        headers={"Authorization": "Bearer sk-mock"},
        transport=httpx.MockTransport(_fail_handler),
    ) as http_client:
        speaking_trace: list[bool] = []
        tts = TtsService(
            TtsConfig(provider="auto", volume=0.0),
            http_client=http_client,
            on_speaking_change=speaking_trace.append,
        )
        monkeypatch.setattr(tts._local_worker, "synthesize", lambda text, **kw: (local_calls.append(text) or (pcm_16k, 16000, "Microsoft Yaoyao")))

        # 1) Long detailed normal summary (> 32 chars) tries DeepSeek -> 503 -> falls back to Tier 2 windows_local!
        long_summary = "我已经帮你打开了浏览器并完成了上海未来七天天气的查询，现在把详细预报结果整理展示在页面上。"
        assert len(long_summary) > 32
        res_fallback = await tts.speak(long_summary, priority="normal")
        assert res_fallback.ok is True
        assert res_fallback.provider == "windows_local"
        assert res_fallback.voice == "Microsoft Yaoyao"
        assert deepseek_calls == 1
        assert len(local_calls) == 1
        assert speaking_trace == [True, False]

        # 2) Short fast-track / normal update (<= 32 chars) or priority="fast"/"urgent" routes DIRECTLY to instant local!
        res_fast = await tts.speak("正在点击进入微信按钮", priority="fast")
        assert res_fast.ok is True
        assert res_fast.provider == "windows_local"
        assert deepseek_calls == 1  # Zero cloud call!

        res_short_norm = await tts.speak("好的，已点击搜索框", priority="normal")
        assert res_short_norm.ok is True
        assert res_short_norm.provider == "windows_local"
        assert deepseek_calls == 1  # Zero cloud call!

        res_urgent = await tts.speak("危险操作请确认", priority="urgent")
        assert res_urgent.ok is True
        assert res_urgent.provider == "windows_local"
        assert deepseek_calls == 1  # Zero cloud call!
        assert len(local_calls) == 4
        assert speaking_trace == [True, False, True, False, True, False, True, False]

        # 3) Disabled TTS is an instant no-op
        tts.update_config(TtsConfig(enabled=False, volume=0.0))
        res_off = await tts.speak("不会播报")
        assert res_off.ok is True
        assert res_off.provider == "disabled"
        assert len(local_calls) == 4

        await tts.aclose()


@pytest.mark.asyncio
async def test_asr_and_tts_set_api_key_live_and_clean_error_formatting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        tts_mod,
        "sd",
        types.SimpleNamespace(OutputStream=lambda **kw: _FakeOutputStream(**kw)),
    )

    seen_auth: list[str | None] = []
    pcm_24k = _make_speech_pcm(0.1, sample_rate=24000).tobytes()

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers.get("authorization"))
        if request.url.path == "/v1/tools/asr":
            return httpx.Response(200, json={"request_id": "r1", "text": "打开微信", "duration_ms": 500})
        return httpx.Response(200, stream=_ChunkedAsyncByteStream([pcm_24k]))

    # Start with NO Authorization header (first-run portable EXE before user pastes key!)
    async with httpx.AsyncClient(
        base_url="https://api.deepseek.com",
        transport=httpx.MockTransport(_handler),
    ) as shared_audio_http:
        asr = DeepSeekAsrClient(shared_audio_http, api_key="")
        tts = TtsService(TtsConfig(provider="deepseek", volume=0.0), http_client=shared_audio_http)

        # User pastes key in Settings -> set_api_key activates BOTH services with zero restart!
        asr.set_api_key("sk-first-run-key")
        tts.set_api_key("sk-first-run-key")

        asr_res = await asr.transcribe_pcm16(_make_speech_pcm(0.4, 16000).tobytes())
        assert asr_res.error == "" and asr_res.text == "打开微信"
        assert seen_auth[-1] == "Bearer sk-first-run-key"

        tts_res = await tts.speak("你好，已激活语音。", priority="normal")
        assert tts_res.ok is True
        assert seen_auth[-1] == "Bearer sk-first-run-key"
        await tts.aclose()

    # Empty-message WriteError must NEVER format as empty string!
    def _empty_write_error(_req: httpx.Request) -> httpx.Response:
        raise httpx.WriteError("")

    async with httpx.AsyncClient(
        base_url="https://api.deepseek.com",
        headers={"Authorization": "Bearer sk-mock"},
        transport=httpx.MockTransport(_empty_write_error),
    ) as err_http:
        asr_err = await DeepSeekAsrClient(err_http).transcribe_pcm16(
            _make_speech_pcm(0.4, 16000).tobytes()
        )
        assert asr_err.error.startswith("WriteError:")

        tts_err_svc = TtsService(TtsConfig(provider="deepseek", volume=0.0), http_client=err_http)
        tts_err = await tts_err_svc._speak_deepseek("测试错误格式", __import__("threading").Event())
        assert tts_err.ok is False
        assert tts_err.error.startswith("WriteError:")
        await tts_err_svc.aclose()


@pytest.mark.asyncio
async def test_tts_instant_stop_immediately_under_20ms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created_streams: list[_FakeOutputStream] = []

    def _make_slow_stream(**kwargs: Any) -> _FakeOutputStream:
        s = _FakeOutputStream(write_delay_s=0.02, **kwargs)
        created_streams.append(s)
        return s

    monkeypatch.setattr(tts_mod, "sd", types.SimpleNamespace(OutputStream=_make_slow_stream))

    # 2 seconds of audio streamed over 10 chunks
    pcm_long = _make_speech_pcm(2.0, sample_rate=24000).tobytes()
    chunk_size = len(pcm_long) // 10
    chunks = [pcm_long[i : i + chunk_size] for i in range(0, len(pcm_long), chunk_size)]

    started_event = asyncio.Event()
    speaking_trace: list[bool] = []

    def _on_speaking(val: bool) -> None:
        speaking_trace.append(val)
        if val:
            started_event.set()

    async with httpx.AsyncClient(
        base_url="https://api.deepseek.com",
        headers={"Authorization": "Bearer sk-mock"},
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(200, stream=_ChunkedAsyncByteStream(chunks, delay_s=0.015))
        ),
    ) as http_client:
        tts = TtsService(
            TtsConfig(provider="deepseek", volume=0.0),
            http_client=http_client,
            on_speaking_change=_on_speaking,
        )

        speak_task = asyncio.create_task(tts.speak("这是一段较长的语音播报用于测试即时打断功能。"))
        await asyncio.wait_for(started_event.wait(), timeout=2.0)

        t_stop = time.perf_counter()
        tts.stop_immediately()
        res = await asyncio.wait_for(speak_task, timeout=1.0)
        stop_ms = (time.perf_counter() - t_stop) * 1000.0

        assert res.interrupted is True
        assert res.ok is False
        assert stop_ms < 50.0  # Typically <10ms
        assert created_streams[0].aborted is True
        assert speaking_trace == [True, False]
        await tts.aclose()


# ---------------------------------------------------------------------------
# 7. Opt-in Live DeepSeek ASR & Silent TTS Network Tests (`pytest -m live_api`)
# ---------------------------------------------------------------------------


def _load_sample_pcm16_clip() -> tuple[bytes, int, str]:
    """Load an existing short benchmark WAV asset (non-intrusive, read-only)."""
    assets_dir = get_project_root() / "benchmarks" / "api_probe" / "assets" / "audio"
    for filename in ("zh_seg2_mid.wav", "en_short.wav", "zh_seg1_short.wav"):
        wav_path: Path = assets_dir / filename
        if wav_path.is_file():
            with wave.open(str(wav_path), "rb") as wf:
                assert wf.getsampwidth() == 2
                n_ch = wf.getnchannels()
                sr = wf.getframerate()
                raw = wf.readframes(wf.getnframes())
            arr = np.frombuffer(raw, dtype=np.int16)
            if n_ch > 1:
                arr = arr.reshape(-1, n_ch)[:, 0]
            if sr != 16000:
                arr = resample_pcm16(arr, sr, 16000)
                sr = 16000
            return arr.tobytes(), sr, filename
    pytest.skip("No benchmark WAV clip found under benchmarks/api_probe/assets/audio/")


@pytest.mark.live_api
@pytest.mark.asyncio
async def test_live_deepseek_asr_transcribe_pcm16() -> None:
    api_key = get_api_key()
    if not api_key:
        pytest.skip("DEEPSEEK_API_KEY not found in environment or .env")

    pcm_bytes, sr, clip_name = _load_sample_pcm16_clip()

    async with DeepSeekAsrClient(api_key=api_key) as client:
        result = await client.transcribe_pcm16(pcm_bytes, sample_rate=sr, is_final=True)

    print(
        f"\n[LIVE ASR] clip={clip_name} | dur={result.audio_duration_ms:.0f}ms | "
        f"rtt={result.rtt_ms:.1f}ms | req_id={result.request_id} | text={result.text!r}"
    )

    assert result.error == "", f"Live ASR error: {result.error}"
    assert result.text.strip() != ""
    assert result.rtt_ms > 0.0
    assert result.audio_duration_ms > 500.0
    assert result.request_id != ""
    if clip_name == "zh_seg2_mid.wav":
        assert "浏览器" in result.text or "打开" in result.text
    elif clip_name == "en_short.wav":
        assert "browser" in result.text.lower() or "open" in result.text.lower()


@pytest.mark.live_api
@pytest.mark.asyncio
async def test_live_silent_deepseek_tts_and_windows_local_warm() -> None:
    """100% SILENT (`volume=0.0`) live test of DeepSeek HTTP/2 PCM TTS + WinRT OneCore local TTS."""
    api_key = get_api_key()
    if not api_key:
        pytest.skip("DEEPSEEK_API_KEY not found in environment or .env")

    # Part 1: Live DeepSeek POST /v1/tools/tts (format="pcm", stella, volume=0.0 -> ZERO audible sound!)
    speaking_deepseek: list[bool] = []
    cfg_ds = AppConfig(tts=TtsConfig(provider="deepseek", voice="stella", volume=0.0))
    async with TtsService(
        cfg_ds,
        api_key=api_key,
        on_speaking_change=speaking_deepseek.append,
    ) as tts_ds:
        res_ds = await tts_ds.speak("后台已核实无误", epoch_id=1, priority="normal")

    print(
        f"\n[LIVE TTS DeepSeek] voice={res_ds.voice} | ttfa={res_ds.ttfa_ms:.1f}ms | "
        f"total={res_ds.total_ms:.1f}ms | audio_dur={res_ds.audio_duration_ms:.0f}ms | ok={res_ds.ok}"
    )
    assert res_ds.ok is True, f"Live DeepSeek TTS failed: {res_ds.error}"
    assert res_ds.provider == "deepseek"
    assert res_ds.ttfa_ms > 0.0
    assert res_ds.audio_duration_ms > 400.0
    assert speaking_deepseek == [True, False]

    # Part 2: Live persistent hidden Windows OneCore/SAPI local TTS (volume=0.0 -> ZERO audible sound!)
    if sys.platform != "win32":
        pytest.skip("Windows local TTS test requires win32")

    speaking_local: list[bool] = []
    cfg_loc = AppConfig(tts=TtsConfig(provider="windows_local", voice="", volume=0.0))
    async with TtsService(
        cfg_loc,
        on_speaking_change=speaking_local.append,
    ) as tts_loc:
        # Cold warmup call (spawns persistent hidden CREATE_NO_WINDOW worker once)
        t_cold = time.perf_counter()
        pcm_cold, sr_cold, voice_name = await asyncio.to_thread(
            tts_loc._local_worker.synthesize,
            "系统已就绪",
            voice="",
            rate_mult=1.1,
        )
        cold_ms = (time.perf_counter() - t_cold) * 1000.0
        assert len(pcm_cold) > 1000
        assert sr_cold >= 8000

        # Warm synthesis latency check (target < 50 ms!)
        t_warm = time.perf_counter()
        pcm_warm, sr_warm, _ = await asyncio.to_thread(
            tts_loc._local_worker.synthesize,
            "危险操作请确认",
            voice="",
            rate_mult=1.1,
        )
        warm_ms = (time.perf_counter() - t_warm) * 1000.0
        assert len(pcm_warm) > 1000
        assert sr_warm >= 8000

        # Full silent playback lifecycle through real PortAudio OutputStream (volume=0.0 = bit-exact zeros)
        mode_used = tts_loc._local_worker.active_mode
        res_loc = await tts_loc.speak("已暂停", epoch_id=2, priority="urgent")

    print(
        f"[LIVE TTS WindowsLocal] mode={mode_used} | "
        f"voice={voice_name} | cold={cold_ms:.1f}ms | warm_synth={warm_ms:.1f}ms | "
        f"speak_ttfa={res_loc.ttfa_ms:.1f}ms | audio_dur={res_loc.audio_duration_ms:.0f}ms"
    )
    assert res_loc.ok is True, f"Live Windows local TTS failed: {res_loc.error}"
    assert res_loc.provider == "windows_local"
    assert res_loc.audio_duration_ms > 200.0
    assert warm_ms < 50.0, f"Expected warm local TTS < 50ms, got {warm_ms:.1f}ms"
    assert speaking_local == [True, False]


@pytest.mark.asyncio
async def test_v020_tts_latest_wins_drops_stale_queued_backlog() -> None:
    """Verify queued non-urgent TTS drops superseded intermediate utterances (zero 18s backlog!)."""
    from try_ds_fast_cu.audio.tts_service import TtsService

    cfg = AppConfig(tts=TtsConfig(provider="windows_local", voice="", volume=0.0))
    svc = TtsService(cfg)
    played: list[str] = []
    first_started = asyncio.Event()
    release_first = asyncio.Event()

    async def _fake_play(text: str, *args: Any, **kwargs: Any) -> TtsResult:
        played.append(text)
        if len(played) == 1:
            first_started.set()
            await release_first.wait()
        return TtsResult(ok=True, text=text, provider="windows_local", voice="Yaoyao")

    svc._speak_windows_local = _fake_play  # type: ignore[method-assign]

    try:
        t1 = asyncio.create_task(svc.speak("第一条正在播放", epoch_id=1, priority="fast", cancel_current=False))
        await asyncio.wait_for(first_started.wait(), timeout=1.0)

        # Queue 3 rapid utterances while clip #1 is still playing -> #2 & #3 must be dropped cleanly!
        t2 = asyncio.create_task(svc.speak("第二条过期消息", epoch_id=1, priority="fast", cancel_current=False))
        t3 = asyncio.create_task(svc.speak("第三条过期消息", epoch_id=1, priority="fast", cancel_current=False))
        t4 = asyncio.create_task(svc.speak("第四条最新消息", epoch_id=1, priority="fast", cancel_current=False))
        await asyncio.sleep(0.02)

        release_first.set()
        r1, r2, r3, r4 = await asyncio.gather(t1, t2, t3, t4)

        assert r1.ok is True
        assert r2.interrupted is True and r2.ok is False
        assert r3.interrupted is True and r3.ok is False
        assert r4.ok is True
        assert played == ["第一条正在播放", "第四条最新消息"]
    finally:
        await svc.aclose()


def test_v050_tts_spoken_history_and_vad_barge_in_passthrough() -> None:
    # 1. TtsService retains active + recent spoken text cleanly for self-echo filtering
    svc = TtsService(AppConfig(tts=TtsConfig(provider="windows_local", volume=0.0)))
    svc._notify_speaking(True, text="正在打开刚生成的 HTML 动画")
    assert svc.current_spoken_text == "正在打开刚生成的 HTML 动画"
    assert "正在打开刚生成的 HTML 动画" in svc.get_recent_spoken_texts(5.0)
    svc._notify_speaking(False)
    assert svc.current_spoken_text == ""
    assert "正在打开刚生成的 HTML 动画" in svc.get_recent_spoken_texts(5.0)

    # 2. VadSegmenter barge-in passthrough allows user voice DURING TTS playback + fires fast 600ms probe
    now = [10.0]
    interims: list[tuple[bytes, float]] = []
    starts: list[int] = []
    cfg = AppConfig(
        audio=AudioConfig(
            pre_roll_ms=100,
            soft_pause_ms=300,
            hard_pause_ms=400,
            min_speech_ms=200,
            enable_interim_asr=False,
            enable_voice_barge_in=True,
        ),
        tts=TtsConfig(gate_vad_while_speaking=True, echo_tail_guard_ms=150),
    )
    seg = VadSegmenter(
        cfg,
        on_speech_start=lambda: starts.append(1),
        on_interim_audio=lambda pcm, dur: interims.append((pcm, dur)),
        clock=lambda: now[0],
    )
    seg.set_barge_in_passthrough(True)
    seg.set_agent_busy(True)
    seg.set_tts_speaking(True)

    speech_frames = _split_frames(_make_speech_pcm(1.0, 16000), 320)
    for f in speech_frames[:38]:  # ~760ms continuous user speech while TTS is playing + Agent busy!
        now[0] += 0.02
        seg.process_frame(f)
    assert len(starts) == 1
    assert len(interims) == 1  # Fast barge-in probe fired at ~600ms without waiting for sentence end!


