"""Microphone capture service with automatic WASAPI/48kHz/44.1kHz resampling.

Opens a `sounddevice.InputStream` at 16kHz mono int16 (20ms / 320-sample chunks).
If the host API (e.g. Windows WASAPI) rejects 16kHz with `PortAudioError` (-9997),
automatically falls back to the device's native `default_samplerate` (such as 48kHz
or 44.1kHz) and resamples cleanly into 16kHz 20ms frames for `VadSegmenter`.
Gracefully degrades (`is_available == False`) on headless or microphone-less setups.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

import numpy as np

try:
    import sounddevice as sd
except Exception:  # pragma: no cover - defensive headless fallback
    sd = None  # type: ignore[assignment]

from try_ds_fast_cu.core.config import AppConfig, AudioConfig

from .vad import VadSegmenter

logger = logging.getLogger(__name__)

_VIRTUAL_DEVICE_PATTERNS: tuple[str, ...] = (
    "byom",
    "vb-audio",
    "cable output",
    "voicemeeter",
    "virtual",
    "stereo mix",
    "立体声混音",
    "loopback",
    "sound mapper",
    "声音映射器",
    "primary sound capture",
    "主声音捕获",
)


def _is_likely_silent_virtual(device_name: str) -> bool:
    lowered = device_name.lower()
    return any(pat in lowered for pat in _VIRTUAL_DEVICE_PATTERNS)


def downsample_48k_to_16k(pcm_48k: np.ndarray) -> np.ndarray:
    """Fast 3:1 boxcar decimation from 48kHz int16 mono PCM to 16kHz int16 (~6us/20ms)."""
    arr = np.asarray(pcm_48k, dtype=np.int16)
    if arr.ndim == 2:
        arr = arr[:, 0]
    else:
        arr = arr.reshape(-1)
    n_groups = arr.size // 3
    if n_groups == 0:
        return np.empty(0, dtype=np.int16)
    usable = n_groups * 3
    return arr[:usable].reshape(-1, 3).mean(axis=1).astype(np.int16)


def resample_pcm16(pcm: np.ndarray, src_rate: int, dst_rate: int = 16000) -> np.ndarray:
    """Resample 1D int16 mono PCM from `src_rate` to `dst_rate` with zero SciPy deps.

    - Exact integer downsampling (e.g. 48kHz -> 16kHz, 32kHz -> 16kHz): fast boxcar
      `reshape(-1, factor).mean(axis=1).astype(np.int16)`.
    - Arbitrary rates (e.g. 44.1kHz -> 16kHz): exact-time-axis linear `np.interp`.
    """
    if src_rate <= 0 or dst_rate <= 0:
        raise ValueError(f"Sample rates must be positive, got src={src_rate}, dst={dst_rate}")

    arr = np.asarray(pcm, dtype=np.int16)
    if arr.ndim == 2:
        arr = arr[:, 0]
    else:
        arr = arr.reshape(-1)

    if arr.size == 0 or src_rate == dst_rate:
        return np.ascontiguousarray(arr, dtype=np.int16)

    if src_rate > dst_rate and src_rate % dst_rate == 0:
        factor = src_rate // dst_rate
        n_groups = arr.size // factor
        if n_groups == 0:
            return np.empty(0, dtype=np.int16)
        usable = n_groups * factor
        return arr[:usable].reshape(-1, factor).mean(axis=1).astype(np.int16)

    n_in = arr.size
    n_out = max(1, int(round(n_in * dst_rate / src_rate)))
    if n_in == 1:
        return np.full(n_out, arr[0], dtype=np.int16)

    t_in = np.arange(n_in, dtype=np.float64) / float(src_rate)
    t_out = np.arange(n_out, dtype=np.float64) / float(dst_rate)
    resampled = np.interp(t_out, t_in, arr.astype(np.float64))
    return np.clip(np.rint(resampled), -32768, 32767).astype(np.int16)


class AudioCaptureService:
    """PortAudio microphone capture + dual-gate `VadSegmenter` (`AudioCaptureProtocol`)."""

    def __init__(
        self,
        config: AudioConfig | AppConfig | None = None,
        *,
        vad: VadSegmenter | None = None,
    ) -> None:
        if isinstance(config, AppConfig):
            audio_cfg = config.audio
        elif config is None:
            audio_cfg = AudioConfig()
        else:
            audio_cfg = config

        self._config: AudioConfig = audio_cfg
        self._vad: VadSegmenter = (
            vad if vad is not None else VadSegmenter(config if isinstance(config, AppConfig) else audio_cfg)
        )
        self._lock = threading.RLock()
        self._stream: Any = None
        self._capture_sample_rate: int = int(audio_cfg.sample_rate)
        self._active_device: dict[str, Any] | None = None
        self._open_failed: bool = False
        self._last_error: str = ""
        self._overflow_count: int = 0
        self._saved_callbacks: dict[str, Callable[..., Any] | None] = {
            "on_speech_start": None,
            "on_interim_audio": None,
            "on_final_audio": None,
            "on_level": None,
        }

    @property
    def config(self) -> AudioConfig:
        return self._config

    @property
    def vad(self) -> VadSegmenter:
        return self._vad

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._stream is not None

    @property
    def active_sample_rate(self) -> int:
        with self._lock:
            return self._capture_sample_rate

    @property
    def active_device_name(self) -> str:
        with self._lock:
            return str(self._active_device["name"]) if self._active_device else ""

    @property
    def last_error(self) -> str:
        with self._lock:
            return self._last_error

    @property
    def overflow_count(self) -> int:
        with self._lock:
            return self._overflow_count

    @property
    def is_available(self) -> bool:
        with self._lock:
            if self._stream is not None:
                return True
            if self._open_failed:
                return False
        return bool(self.list_input_devices())

    def list_input_devices(self) -> list[dict[str, Any]]:
        """Return valid microphone input devices, flagging likely-silent virtual devices.

        Never raises even on headless systems or when PortAudio fails to initialize.
        """
        if sd is None:
            return []

        try:
            raw_devices = list(sd.query_devices())
        except Exception as exc:
            logger.debug("sounddevice.query_devices() failed: %s", exc)
            return []

        try:
            raw_hostapis = list(sd.query_hostapis())
        except Exception:
            raw_hostapis = []

        default_in: int | None = None
        try:
            default_dev = sd.default.device
            if isinstance(default_dev, (tuple, list)) and len(default_dev) >= 1:
                cand = default_dev[0]
            else:
                cand = default_dev
            if cand is not None and int(cand) >= 0:
                default_in = int(cand)
        except Exception:
            default_in = None

        inputs: list[dict[str, Any]] = []
        for idx, dev in enumerate(raw_devices):
            try:
                max_in = int(dev.get("max_input_channels", 0))
                if max_in <= 0:
                    continue
                name = str(dev.get("name") or f"Input #{idx}")
                hostapi_idx = int(dev.get("hostapi", -1))
                if 0 <= hostapi_idx < len(raw_hostapis):
                    hostapi_name = str(raw_hostapis[hostapi_idx].get("name") or "Unknown")
                else:
                    hostapi_name = "Unknown"
                default_sr = float(dev.get("default_samplerate") or 48000.0)
                is_virtual = _is_likely_silent_virtual(name)
                inputs.append(
                    {
                        "index": idx,
                        "name": name,
                        "hostapi": hostapi_name,
                        "max_input_channels": max_in,
                        "default_samplerate": default_sr,
                        "is_default": idx == default_in,
                        "is_virtual": is_virtual,
                        "likely_silent": is_virtual,
                        "warning": "Likely silent virtual audio device" if is_virtual else "",
                    }
                )
            except Exception:
                continue

        return inputs

    def start(
        self,
        *,
        on_speech_start: Callable[[], None] | None = None,
        on_interim_audio: Callable[..., None] | None = None,
        on_final_audio: Callable[..., None] | None = None,
        on_level: Callable[..., None] | None = None,
    ) -> bool:
        """Start microphone capture and feed 16kHz 20ms chunks into `VadSegmenter`.

        Returns `True` on success, or `False` (setting `is_available = False`) if no
        microphone exists or all sample-rate open attempts fail. Never raises.
        """
        with self._lock:
            if self._stream is not None:
                self.stop()

            self._saved_callbacks = {
                "on_speech_start": on_speech_start,
                "on_interim_audio": on_interim_audio,
                "on_final_audio": on_final_audio,
                "on_level": on_level,
            }
            self._vad.reset()
            self._vad.set_callbacks(
                on_speech_start=on_speech_start,
                on_interim_audio=on_interim_audio,
                on_final_audio=on_final_audio,
                on_level=on_level,
            )
            self._open_failed = False
            self._last_error = ""
            self._overflow_count = 0

            if sd is None:
                self._open_failed = True
                self._last_error = "sounddevice is not available"
                logger.warning("Audio capture unavailable: %s", self._last_error)
                return False

            devices = self.list_input_devices()
            device_info = self._select_device(devices)
            if device_info is None:
                self._open_failed = True
                self._last_error = "No audio input devices found"
                logger.warning("Audio capture unavailable: %s", self._last_error)
                return False

            target_sr = int(self._config.sample_rate)
            frame_ms = int(self._config.frame_ms)
            native_sr = int(round(float(device_info.get("default_samplerate") or 0)))

            candidate_rates: list[int] = [target_sr]
            for rate in (native_sr, 48000, 44100):
                if rate > 0 and rate not in candidate_rates:
                    candidate_rates.append(rate)

            dev_idx = int(device_info["index"])
            last_exc: Exception | None = None

            for rate in candidate_rates:
                blocksize = max(1, int(round(rate * frame_ms / 1000.0)))
                stream: Any = None
                try:
                    stream = sd.InputStream(
                        device=dev_idx,
                        samplerate=rate,
                        channels=1,
                        dtype="int16",
                        blocksize=blocksize,
                        callback=self._audio_callback,
                    )
                    stream.start()
                    self._stream = stream
                    self._capture_sample_rate = rate
                    self._active_device = device_info
                    self._open_failed = False
                    self._last_error = ""
                    logger.info(
                        "AudioCaptureService started on [%d] %s (%s) @ %dHz (blocksize=%d -> %dHz)",
                        dev_idx,
                        device_info["name"],
                        device_info["hostapi"],
                        rate,
                        blocksize,
                        target_sr,
                    )
                    return True
                except Exception as exc:
                    last_exc = exc
                    logger.debug(
                        "InputStream open failed on device=%d at %dHz: %s",
                        dev_idx,
                        rate,
                        exc,
                    )
                    if stream is not None:
                        try:
                            stream.close()
                        except Exception:
                            pass

            self._stream = None
            self._active_device = None
            self._open_failed = True
            self._last_error = f"{type(last_exc).__name__}: {last_exc}" if last_exc else "Failed to open audio stream"
            logger.warning(
                "AudioCaptureService failed to open device [%d] %s across rates %s: %s",
                dev_idx,
                device_info["name"],
                candidate_rates,
                self._last_error,
            )
            return False

    def stop(self) -> None:
        """Stop and close the active microphone stream idempotently."""
        with self._lock:
            stream = self._stream
            self._stream = None
            self._active_device = None

        if stream is not None:
            try:
                stream.stop()
            except Exception:
                logger.debug("Ignoring error stopping audio stream", exc_info=True)
            try:
                stream.close()
            except Exception:
                logger.debug("Ignoring error closing audio stream", exc_info=True)

        self._vad.reset()

    def set_ptt_active(self, active: bool) -> None:
        """Forward Push-to-Talk press/release to the underlying `VadSegmenter`."""
        self._vad.set_ptt_active(active)

    def set_tts_speaking(self, speaking: bool) -> None:
        """Engage or release VAD echo gating during TTS playback (`EchoGateCapableProtocol`)."""
        self._vad.set_tts_speaking(speaking)

    def set_echo_gate_config(self, *, enabled: bool, tail_guard_ms: int = 150) -> None:
        """Configure TTS speaker echo gating and post-speech tail hold-off."""
        self._vad.set_echo_gate_config(enabled=enabled, tail_guard_ms=tail_guard_ms)

    def set_barge_in_passthrough(self, enabled: bool) -> None:
        """Enable/disable always-on voice barge-in passthrough during TTS playback."""
        self._vad.set_barge_in_passthrough(enabled)

    def set_agent_busy(self, busy: bool) -> None:
        """Notify VAD when Agent is actively working so fast barge-in probes can fire."""
        self._vad.set_agent_busy(busy)

    @property
    def is_echo_gated(self) -> bool:
        return self._vad.is_echo_gated

    def update_config(self, config: AudioConfig | AppConfig) -> None:
        """Apply updated `AudioConfig` live; restarts active stream if device/framing changed."""
        audio_cfg = config.audio if isinstance(config, AppConfig) else config
        with self._lock:
            old_cfg = self._config
            was_running = self._stream is not None
            saved_callbacks = dict(self._saved_callbacks)
            needs_restart = was_running and (
                old_cfg.device_name.strip() != audio_cfg.device_name.strip()
                or int(old_cfg.sample_rate) != int(audio_cfg.sample_rate)
                or int(old_cfg.frame_ms) != int(audio_cfg.frame_ms)
            )

            self._config = audio_cfg
            self._vad.update_config(config if isinstance(config, AppConfig) else audio_cfg)

            if needs_restart:
                self.stop()
                self.start(
                    on_speech_start=saved_callbacks["on_speech_start"],
                    on_interim_audio=saved_callbacks["on_interim_audio"],
                    on_final_audio=saved_callbacks["on_final_audio"],
                    on_level=saved_callbacks["on_level"],
                )

    def _select_device(self, devices: list[dict[str, Any]]) -> dict[str, Any] | None:
        if not devices:
            return None

        desired = self._config.device_name.strip().lower()
        if desired:
            exact = [d for d in devices if d["name"].lower() == desired]
            if exact:
                exact.sort(key=lambda d: (not d["is_default"], d["is_virtual"]))
                return exact[0]
            partial = [d for d in devices if desired in d["name"].lower()]
            if partial:
                partial.sort(key=lambda d: (not d["is_default"], d["is_virtual"]))
                return partial[0]

        defaults = [d for d in devices if d["is_default"]]
        if defaults:
            return defaults[0]

        non_virtual = [d for d in devices if not d["is_virtual"]]
        if non_virtual:
            return non_virtual[0]

        return devices[0]

    def _audio_callback(
        self,
        indata: np.ndarray,
        frames: int,
        time_info: Any,
        status: Any,
    ) -> None:
        """PortAudio stream callback converting captured PCM to 16kHz and feeding VAD."""
        del frames, time_info
        try:
            if status and getattr(status, "input_overflow", False):
                self._overflow_count += 1

            arr = np.asarray(indata, dtype=np.int16)
            if arr.ndim == 2:
                mono = arr[:, 0]
            else:
                mono = arr.reshape(-1)

            if mono.size == 0:
                return

            if self._capture_sample_rate != self._config.sample_rate:
                mono = resample_pcm16(mono, self._capture_sample_rate, self._config.sample_rate)

            if mono.size > 0:
                self._vad.process_pcm(mono)
        except Exception:
            logger.exception("Unhandled error inside AudioCaptureService callback")
