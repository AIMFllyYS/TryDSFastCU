"""Dual-gate voice activity detector and utterance segmenter.

Combines a fast NumPy RMS energy gate (noise-floor rejection + live UI level meter)
with `webrtcvad-wheels` (C-extension WebRTC VAD, ~2us per 20ms frame @ 16kHz).
Supports 250ms pre-roll ring buffering, 60ms onset confirmation, rate-limited soft
micro-pause interim emission, hard silence endpointing, max utterance capping, and
zero-wait Push-to-Talk (PTT) flushing.
"""

from __future__ import annotations

import inspect
import logging
import math
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

import numpy as np
import webrtcvad

from try_ds_fast_cu.core.config import AppConfig, AudioConfig

logger = logging.getLogger(__name__)

# Perceptual normalization constants for int16 RMS -> [0.0, 1.0] UI meter.
_RMS_NORM_FLOOR = 50.0
_RMS_NORM_CEIL_RATIO = 8000.0 / _RMS_NORM_FLOOR  # 160.0
_RMS_NORM_LOG_DENOM = math.log1p(_RMS_NORM_CEIL_RATIO)


def compute_rms(pcm: np.ndarray) -> float:
    """Compute root-mean-square amplitude of an int16 PCM array."""
    if pcm.size == 0:
        return 0.0
    samples = pcm.astype(np.float32, copy=False)
    return float(np.sqrt(np.mean(samples * samples)))


def normalize_rms(rms: float) -> float:
    """Map raw int16 RMS amplitude smoothly into `[0.0, 1.0]` for UI meters."""
    if rms <= 0.0:
        return 0.0
    val = math.log1p(rms / _RMS_NORM_FLOOR) / _RMS_NORM_LOG_DENOM
    if val >= 1.0:
        return 1.0
    if val <= 0.0:
        return 0.0
    return float(val)


def _max_positional_arity(fn: Callable[..., Any]) -> int | None:
    """Return max positional arg count accepted by `fn`, or `None` if variadic/unknown."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return None
    count = 0
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_POSITIONAL:
            return None
        if param.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            count += 1
    return count


def _wrap_audio_callback(
    cb: Callable[..., Any] | None,
) -> Callable[[bytes, float], None] | None:
    """Adapt `(pcm16_bytes, duration_ms)` or `(pcm16_bytes,)` callbacks transparently."""
    if cb is None:
        return None
    arity = _max_positional_arity(cb)
    if arity == 1:
        return lambda pcm, _dur_ms: cb(pcm)
    return lambda pcm, dur_ms: cb(pcm, dur_ms)


def _wrap_level_callback(
    cb: Callable[..., Any] | None,
) -> Callable[[float, float, bool], None] | None:
    """Adapt `(rms, rms_norm, is_speech)` or `(rms_norm, is_speech)` callbacks."""
    if cb is None:
        return None
    arity = _max_positional_arity(cb)
    if arity == 2:
        return lambda _rms, rms_norm, is_speech: cb(rms_norm, is_speech)
    return lambda rms, rms_norm, is_speech: cb(rms, rms_norm, is_speech)


class VadSegmenter:
    """Dual-gate RMS + WebRTC VAD utterance segmenter for 16kHz 16-bit mono PCM.

    Designed for real-time 20ms (`320` int16 samples) chunks. Thread-safe across
    audio callback threads (`process_frame` / `process_pcm`) and UI/orchestrator
    control calls (`set_ptt_active`, `reset`).
    """

    ONSET_CONSECUTIVE_FRAMES = 3  # 60ms at 20ms/frame
    INTERIM_MIN_SPEECH_MS = 1200  # >= 1.2s continuous speech before interim ASR
    INTERIM_MIN_INTERVAL_MS = 1500  # at most once per 1.5s
    BARGE_IN_PROBE_SPEECH_MS = 600  # Fast 600ms speech probe while Agent is actively working
    BARGE_IN_TTS_RMS_MULT = 1.25  # Slightly elevated RMS bar while TTS is speaking to filter soft echo
    MIN_VOICED_SPEECH_MS = 300
    MIN_VOICED_SPEECH_FRAMES = 10
    MIN_VOICED_SPEECH_RATIO = 0.28
    NOISE_FLOOR_INIT_RMS = 60.0
    NOISE_FLOOR_MULTIPLIER = 2.2
    NOISE_FLOOR_ALPHA = 0.05
    NOISE_FLOOR_MAX_RMS = 2000.0

    def __init__(
        self,
        config: AudioConfig | AppConfig | None = None,
        *,
        on_speech_start: Callable[[], None] | None = None,
        on_interim_audio: Callable[..., None] | None = None,
        on_final_audio: Callable[..., None] | None = None,
        on_level: Callable[..., None] | None = None,
        gate_vad_while_speaking: bool | None = None,
        echo_tail_guard_ms: int | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        tts_cfg = config.tts if isinstance(config, AppConfig) else None
        if isinstance(config, AppConfig):
            audio_cfg = config.audio
        elif config is None:
            audio_cfg = AudioConfig()
        else:
            audio_cfg = config

        self._config: AudioConfig = audio_cfg
        self._clock: Callable[[], float] = clock if clock is not None else time.perf_counter
        self._echo_gate_enabled: bool = (
            bool(gate_vad_while_speaking)
            if gate_vad_while_speaking is not None
            else (bool(tts_cfg.gate_vad_while_speaking) if tts_cfg is not None else True)
        )
        self._echo_tail_guard_ms: int = max(
            0,
            int(
                echo_tail_guard_ms
                if echo_tail_guard_ms is not None
                else (tts_cfg.echo_tail_guard_ms if tts_cfg is not None else 150)
            ),
        )
        self._sample_rate: int = int(audio_cfg.sample_rate)
        if self._sample_rate not in (8000, 16000, 32000, 48000):
            raise ValueError(
                f"WebRTC VAD requires sample_rate in (8000, 16000, 32000, 48000), got {self._sample_rate}"
            )
        self._frame_ms: int = int(audio_cfg.frame_ms)
        self._frame_samples: int = (self._sample_rate * self._frame_ms) // 1000
        self._frame_bytes: int = self._frame_samples * 2

        self._vad = webrtcvad.Vad(int(audio_cfg.vad_aggressiveness))

        pre_roll_frames = (
            math.ceil(audio_cfg.pre_roll_ms / self._frame_ms) if audio_cfg.pre_roll_ms > 0 else 0
        )
        self._pre_roll_maxlen: int = pre_roll_frames
        self._soft_pause_frames: int = max(1, math.ceil(audio_cfg.soft_pause_ms / self._frame_ms))
        self._hard_pause_frames: int = max(1, math.ceil(audio_cfg.hard_pause_ms / self._frame_ms))
        self._min_speech_frames: int = max(1, math.ceil(audio_cfg.min_speech_ms / self._frame_ms))
        self._max_utterance_frames: int = max(
            1, math.ceil((audio_cfg.max_utterance_s * 1000.0) / self._frame_ms)
        )
        self._interim_min_speech_frames: int = max(
            1, math.ceil(self.INTERIM_MIN_SPEECH_MS / self._frame_ms)
        )
        self._interim_min_interval_frames: int = max(
            1, math.ceil(self.INTERIM_MIN_INTERVAL_MS / self._frame_ms)
        )

        self._on_speech_start = on_speech_start
        self._on_interim_audio = _wrap_audio_callback(on_interim_audio)
        self._on_final_audio = _wrap_audio_callback(on_final_audio)
        self._on_level = _wrap_level_callback(on_level)

        self._lock = threading.Lock()
        self._pre_roll: deque[bytes] = deque(maxlen=self._pre_roll_maxlen)
        self._onset_frames: list[bytes] = []
        self._utterance_frames: list[bytes] = []
        self._in_speech: bool = False
        self._speech_frames_count: int = 0
        self._continuous_speech_frames: int = 0
        self._max_continuous_speech_frames: int = 0
        self._trailing_silence_frames: int = 0
        self._interim_emitted_for_pause: bool = False
        self._last_interim_total_frames: int = -self._interim_min_interval_frames
        self._noise_floor_rms: float = self.NOISE_FLOOR_INIT_RMS
        self._ptt_active: bool = False
        self._pcm_remainder: bytes = b""
        self._tts_speaking: bool = False
        self._tts_guard_until_mono: float = 0.0
        self._tts_tail_frames_remaining: int = 0
        self._barge_in_passthrough: bool = False
        self._agent_busy: bool = False
        self._barge_in_probe_sent: bool = False
        self._barge_in_probe_frames: int = max(
            1, math.ceil(self.BARGE_IN_PROBE_SPEECH_MS / self._frame_ms)
        )

    @property
    def config(self) -> AudioConfig:
        return self._config

    @property
    def sample_rate(self) -> int:
        return self._sample_rate

    @property
    def frame_ms(self) -> int:
        return self._frame_ms

    @property
    def frame_samples(self) -> int:
        return self._frame_samples

    @property
    def frame_bytes(self) -> int:
        return self._frame_bytes

    @property
    def pre_roll_frames(self) -> int:
        return self._pre_roll_maxlen

    @property
    def in_speech(self) -> bool:
        with self._lock:
            return self._in_speech or self._ptt_active

    @property
    def ptt_active(self) -> bool:
        with self._lock:
            return self._ptt_active

    @property
    def is_echo_gated(self) -> bool:
        with self._lock:
            return self._is_echo_gated_locked(self._clock())

    @property
    def noise_floor_rms(self) -> float:
        with self._lock:
            return self._noise_floor_rms

    @property
    def effective_rms_threshold(self) -> float:
        with self._lock:
            return max(
                float(self._config.rms_threshold),
                self._noise_floor_rms * self.NOISE_FLOOR_MULTIPLIER,
            )

    def set_echo_gate_config(self, *, enabled: bool, tail_guard_ms: int = 150) -> None:
        """Configure TTS speaker echo gating and post-speech tail guard."""
        with self._lock:
            self._echo_gate_enabled = bool(enabled)
            self._echo_tail_guard_ms = max(0, int(tail_guard_ms))
            if not self._echo_gate_enabled:
                self._tts_guard_until_mono = 0.0
                self._tts_tail_frames_remaining = 0

    def set_barge_in_passthrough(self, enabled: bool) -> None:
        """Allow voice barge-in during TTS playback (paired with orchestrator self-echo text filter)."""
        with self._lock:
            self._barge_in_passthrough = bool(enabled)

    def set_agent_busy(self, busy: bool) -> None:
        """Inform VAD whether Agent is currently working so fast barge-in probes can fire."""
        with self._lock:
            self._agent_busy = bool(busy)
            if not self._agent_busy:
                self._barge_in_probe_sent = False

    def set_tts_speaking(self, speaking: bool) -> None:
        """Gate auto-VAD during TTS playback + trailing `echo_tail_guard_ms` hold-off.

        Explicit Push-to-Talk (`set_ptt_active(True)`) always bypasses this gate.
        """
        with self._lock:
            if speaking:
                self._tts_speaking = True
                self._tts_guard_until_mono = float("inf")
                self._tts_tail_frames_remaining = 0
                if self._echo_gate_enabled and not self._ptt_active and not self._barge_in_passthrough:
                    self._reset_utterance_locked()
                    self._onset_frames.clear()
                    self._pre_roll.clear()
            else:
                if self._tts_speaking:
                    self._tts_speaking = False
                    if self._echo_gate_enabled and self._echo_tail_guard_ms > 0:
                        self._tts_guard_until_mono = self._clock() + (
                            self._echo_tail_guard_ms / 1000.0
                        )
                        self._tts_tail_frames_remaining = max(
                            1, math.ceil(self._echo_tail_guard_ms / self._frame_ms)
                        )
                    else:
                        self._tts_guard_until_mono = 0.0
                        self._tts_tail_frames_remaining = 0

    def set_callbacks(
        self,
        *,
        on_speech_start: Callable[[], None] | None = None,
        on_interim_audio: Callable[..., None] | None = None,
        on_final_audio: Callable[..., None] | None = None,
        on_level: Callable[..., None] | None = None,
    ) -> None:
        """Update segmenter callbacks cleanly."""
        with self._lock:
            self._on_speech_start = on_speech_start
            self._on_interim_audio = _wrap_audio_callback(on_interim_audio)
            self._on_final_audio = _wrap_audio_callback(on_final_audio)
            self._on_level = _wrap_level_callback(on_level)

    def update_config(self, config: AudioConfig | AppConfig) -> None:
        """Apply updated `AudioConfig` settings live (PTT, interim, VAD thresholds)."""
        tts_cfg = config.tts if isinstance(config, AppConfig) else None
        audio_cfg = config.audio if isinstance(config, AppConfig) else config
        new_sr = int(audio_cfg.sample_rate)
        if new_sr not in (8000, 16000, 32000, 48000):
            raise ValueError(
                f"WebRTC VAD requires sample_rate in (8000, 16000, 32000, 48000), got {new_sr}"
            )
        new_frame_ms = int(audio_cfg.frame_ms)
        new_vad = (
            webrtcvad.Vad(int(audio_cfg.vad_aggressiveness))
            if int(audio_cfg.vad_aggressiveness) != int(self._config.vad_aggressiveness)
            else None
        )

        with self._lock:
            old_cfg = self._config
            framing_changed = (new_sr != self._sample_rate) or (new_frame_ms != self._frame_ms)
            self._config = audio_cfg
            if tts_cfg is not None:
                self._echo_gate_enabled = bool(tts_cfg.gate_vad_while_speaking)
                self._echo_tail_guard_ms = max(0, int(tts_cfg.echo_tail_guard_ms))
                if not self._echo_gate_enabled:
                    self._tts_guard_until_mono = 0.0
                    self._tts_tail_frames_remaining = 0
            if new_vad is not None:
                self._vad = new_vad

            self._sample_rate = new_sr
            self._frame_ms = new_frame_ms
            self._frame_samples = (new_sr * new_frame_ms) // 1000
            self._frame_bytes = self._frame_samples * 2

            new_pre_roll = (
                math.ceil(audio_cfg.pre_roll_ms / new_frame_ms) if audio_cfg.pre_roll_ms > 0 else 0
            )
            self._pre_roll_maxlen = new_pre_roll
            self._soft_pause_frames = max(1, math.ceil(audio_cfg.soft_pause_ms / new_frame_ms))
            self._hard_pause_frames = max(1, math.ceil(audio_cfg.hard_pause_ms / new_frame_ms))
            self._min_speech_frames = max(1, math.ceil(audio_cfg.min_speech_ms / new_frame_ms))
            self._max_utterance_frames = max(
                1, math.ceil((audio_cfg.max_utterance_s * 1000.0) / new_frame_ms)
            )
            self._interim_min_speech_frames = max(
                1, math.ceil(self.INTERIM_MIN_SPEECH_MS / new_frame_ms)
            )
            self._interim_min_interval_frames = max(
                1, math.ceil(self.INTERIM_MIN_INTERVAL_MS / new_frame_ms)
            )

            if framing_changed:
                self._reset_utterance_locked()
                self._pre_roll = deque(maxlen=new_pre_roll)
                self._onset_frames.clear()
                self._pcm_remainder = b""
            else:
                if self._pre_roll.maxlen != new_pre_roll:
                    self._pre_roll = deque(self._pre_roll, maxlen=new_pre_roll)
                if audio_cfg.push_to_talk and not old_cfg.push_to_talk and not self._ptt_active:
                    self._reset_utterance_locked()
                    self._onset_frames.clear()

    def reset(self) -> None:
        """Clear all utterance, onset, pre-roll, noise-floor, and remainder buffers."""
        with self._lock:
            self._reset_utterance_locked()
            self._pre_roll.clear()
            self._onset_frames.clear()
            self._noise_floor_rms = self.NOISE_FLOOR_INIT_RMS
            self._ptt_active = False
            self._pcm_remainder = b""

    def set_ptt_active(self, active: bool) -> None:
        """Toggle Push-to-Talk recording state.

        When activated, begins accumulating PCM immediately and invokes `on_speech_start`.
        When released, flushes accumulated PCM via `on_final_audio` immediately without
        waiting for trailing silence.
        """
        emit_start = False
        final_payload: tuple[bytes, float] | None = None

        with self._lock:
            on_start_cb = self._on_speech_start
            on_final_cb = self._on_final_audio

            if active:
                if not self._ptt_active:
                    self._reset_utterance_locked()
                    self._onset_frames.clear()
                    self._pre_roll.clear()
                    self._ptt_active = True
                    emit_start = True
            else:
                if self._ptt_active:
                    self._ptt_active = False
                    if self._utterance_frames:
                        pcm_bytes = b"".join(self._utterance_frames)
                        dur_ms = len(self._utterance_frames) * float(self._frame_ms)
                        final_payload = (pcm_bytes, dur_ms)
                    self._reset_utterance_locked()

        if emit_start and on_start_cb is not None:
            self._safe_call(on_start_cb)
        if final_payload is not None and on_final_cb is not None:
            self._safe_call(on_final_cb, final_payload[0], final_payload[1])

    def process_pcm(self, pcm: np.ndarray | bytes | bytearray | memoryview) -> None:
        """Feed an arbitrary-length 16kHz int16 PCM buffer, slicing exact frames."""
        if isinstance(pcm, np.ndarray):
            raw = np.ascontiguousarray(pcm, dtype=np.int16).tobytes()
        else:
            raw = bytes(pcm)
        if not raw:
            return

        with self._lock:
            buf = self._pcm_remainder + raw
            n_full = len(buf) // self._frame_bytes
            used = n_full * self._frame_bytes
            self._pcm_remainder = buf[used:]

        for offset in range(0, used, self._frame_bytes):
            self.process_frame(buf[offset : offset + self._frame_bytes])

    def process_frame(self, chunk: np.ndarray | bytes | bytearray | memoryview) -> bool:
        """Process a single exact frame (default 20ms = 320 int16 samples @ 16kHz).

        Returns `True` if the dual-gate classified this frame as speech.
        """
        if isinstance(chunk, np.ndarray):
            samples = np.ascontiguousarray(chunk, dtype=np.int16).reshape(-1)
            if samples.size != self._frame_samples:
                raise ValueError(
                    f"Expected {self._frame_samples} int16 samples ({self._frame_ms}ms @ {self._sample_rate}Hz), "
                    f"got {samples.size}"
                )
            chunk_bytes = samples.tobytes()
        else:
            chunk_bytes = bytes(chunk)
            if len(chunk_bytes) != self._frame_bytes:
                raise ValueError(
                    f"Expected {self._frame_bytes} PCM16 bytes ({self._frame_ms}ms @ {self._sample_rate}Hz), "
                    f"got {len(chunk_bytes)}"
                )
            samples = np.frombuffer(chunk_bytes, dtype=np.int16)

        rms = compute_rms(samples)
        rms_norm = normalize_rms(rms)

        emit_start = False
        interim_payload: tuple[bytes, float] | None = None
        final_payload: tuple[bytes, float] | None = None
        now = self._clock()

        with self._lock:
            on_start_cb = self._on_speech_start
            on_interim_cb = self._on_interim_audio
            on_final_cb = self._on_final_audio
            on_level_cb = self._on_level

            echo_gated = self._consume_echo_gate_locked(now)
            rms_gate = max(
                float(self._config.rms_threshold),
                self._noise_floor_rms * self.NOISE_FLOOR_MULTIPLIER,
            )
            effective_gate = (
                rms_gate * self.BARGE_IN_TTS_RMS_MULT
                if (echo_gated and self._barge_in_passthrough)
                else rms_gate
            )

            if rms >= effective_gate:
                is_speech = bool(self._vad.is_speech(chunk_bytes, self._sample_rate))
            else:
                is_speech = False

            # Track ambient silence noise floor via EMA on non-speech, non-echo-gated frames
            if not is_speech and not echo_gated and not self._ptt_active:
                sample_cap = max(
                    float(self._config.rms_threshold) * 3.0,
                    self._noise_floor_rms * 3.0,
                    1500.0,
                )
                clamped_rms = min(rms, sample_cap)
                self._noise_floor_rms = min(
                    self.NOISE_FLOOR_MAX_RMS,
                    (1.0 - self.NOISE_FLOOR_ALPHA) * self._noise_floor_rms
                    + self.NOISE_FLOOR_ALPHA * clamped_rms,
                )

            reported_is_speech = is_speech

            if self._ptt_active:
                self._utterance_frames.append(chunk_bytes)
                if is_speech:
                    self._speech_frames_count += 1
                    self._continuous_speech_frames += 1
                    if self._continuous_speech_frames > self._max_continuous_speech_frames:
                        self._max_continuous_speech_frames = self._continuous_speech_frames
                else:
                    self._continuous_speech_frames = 0
                if len(self._utterance_frames) >= self._max_utterance_frames:
                    pcm_bytes = b"".join(self._utterance_frames)
                    dur_ms = len(self._utterance_frames) * float(self._frame_ms)
                    final_payload = (pcm_bytes, dur_ms)
                    self._reset_utterance_locked()
                    self._ptt_active = False
            elif self._config.push_to_talk:
                # In PTT mode when button is not pressed, do not auto-trigger VAD.
                pass
            elif echo_gated and not self._barge_in_passthrough:
                # Suppress auto-VAD onset/interim/final while TTS is speaking or in tail guard.
                reported_is_speech = False
                if self._onset_frames:
                    self._onset_frames.clear()
                if self._in_speech:
                    self._reset_utterance_locked()
            elif not self._in_speech:
                if is_speech:
                    self._onset_frames.append(chunk_bytes)
                    if len(self._onset_frames) >= self.ONSET_CONSECUTIVE_FRAMES:
                        self._in_speech = True
                        self._utterance_frames = list(self._pre_roll) + list(self._onset_frames)
                        self._pre_roll.clear()
                        self._onset_frames.clear()
                        self._speech_frames_count = self.ONSET_CONSECUTIVE_FRAMES
                        self._continuous_speech_frames = self.ONSET_CONSECUTIVE_FRAMES
                        self._max_continuous_speech_frames = self.ONSET_CONSECUTIVE_FRAMES
                        self._trailing_silence_frames = 0
                        self._interim_emitted_for_pause = False
                        self._last_interim_total_frames = -self._interim_min_interval_frames
                        emit_start = True
                else:
                    if self._onset_frames:
                        for f in self._onset_frames:
                            if self._pre_roll_maxlen > 0:
                                self._pre_roll.append(f)
                        self._onset_frames.clear()
                    if self._pre_roll_maxlen > 0:
                        self._pre_roll.append(chunk_bytes)
            else:
                self._utterance_frames.append(chunk_bytes)
                if is_speech:
                    self._speech_frames_count += 1
                    self._continuous_speech_frames += 1
                    if self._continuous_speech_frames > self._max_continuous_speech_frames:
                        self._max_continuous_speech_frames = self._continuous_speech_frames
                    self._trailing_silence_frames = 0
                    self._interim_emitted_for_pause = False
                else:
                    self._continuous_speech_frames = 0
                    self._trailing_silence_frames += 1

                total_frames = len(self._utterance_frames)

                if total_frames >= self._max_utterance_frames:
                    if self._passes_speech_quality_gate_locked(total_frames):
                        pcm_bytes = b"".join(self._utterance_frames)
                        dur_ms = total_frames * float(self._frame_ms)
                        final_payload = (pcm_bytes, dur_ms)
                    self._reset_utterance_locked()
                elif self._trailing_silence_frames >= self._hard_pause_frames:
                    if self._passes_speech_quality_gate_locked(total_frames):
                        pcm_bytes = b"".join(self._utterance_frames)
                        dur_ms = total_frames * float(self._frame_ms)
                        final_payload = (pcm_bytes, dur_ms)
                    self._reset_utterance_locked()
                elif (
                    self._barge_in_passthrough
                    and self._agent_busy
                    and not self._barge_in_probe_sent
                    and self._speech_frames_count >= self._barge_in_probe_frames
                ):
                    # Fast barge-in probe while Agent is working: lets orchestrator verify non-empty
                    # non-echo speech and soft-brake desktop clicks in <1s without waiting for sentence end!
                    pcm_bytes = b"".join(self._utterance_frames)
                    dur_ms = total_frames * float(self._frame_ms)
                    interim_payload = (pcm_bytes, dur_ms)
                    self._barge_in_probe_sent = True
                    self._last_interim_total_frames = total_frames
                elif (
                    self._config.enable_interim_asr
                    and not is_speech
                    and self._trailing_silence_frames >= self._soft_pause_frames
                    and self._max_continuous_speech_frames >= self._interim_min_speech_frames
                    and not self._interim_emitted_for_pause
                    and (total_frames - self._last_interim_total_frames)
                    >= self._interim_min_interval_frames
                ):
                    pcm_bytes = b"".join(self._utterance_frames)
                    dur_ms = total_frames * float(self._frame_ms)
                    interim_payload = (pcm_bytes, dur_ms)
                    self._interim_emitted_for_pause = True
                    self._last_interim_total_frames = total_frames

        if on_level_cb is not None:
            self._safe_call(on_level_cb, rms, rms_norm, reported_is_speech)
        if emit_start and on_start_cb is not None:
            self._safe_call(on_start_cb)
        if interim_payload is not None and on_interim_cb is not None:
            self._safe_call(on_interim_cb, interim_payload[0], interim_payload[1])
        if final_payload is not None and on_final_cb is not None:
            self._safe_call(on_final_cb, final_payload[0], final_payload[1])

        return reported_is_speech

    def _is_echo_gated_locked(self, now: float) -> bool:
        if not self._echo_gate_enabled:
            return False
        if self._tts_speaking:
            return True
        return self._tts_tail_frames_remaining > 0 and now < self._tts_guard_until_mono

    def _consume_echo_gate_locked(self, now: float) -> bool:
        if not self._echo_gate_enabled:
            return False
        if self._tts_speaking:
            return True
        if self._tts_tail_frames_remaining > 0:
            if now < self._tts_guard_until_mono:
                self._tts_tail_frames_remaining -= 1
                return True
            self._tts_tail_frames_remaining = 0
            self._tts_guard_until_mono = 0.0
        return False

    def _passes_speech_quality_gate_locked(self, total_frames: int) -> bool:
        """Drop brief clicks/breaths/desk bumps locally before any ASR HTTP call."""
        min_ratio_frames = max(
            self.MIN_VOICED_SPEECH_FRAMES,
            int(self.MIN_VOICED_SPEECH_RATIO * total_frames),
        )
        voiced_ms = self._speech_frames_count * self._frame_ms
        return (
            self._speech_frames_count >= self._min_speech_frames
            and self._speech_frames_count >= min_ratio_frames
            and voiced_ms >= self.MIN_VOICED_SPEECH_MS
        )

    def _reset_utterance_locked(self) -> None:
        self._utterance_frames.clear()
        self._in_speech = False
        self._speech_frames_count = 0
        self._continuous_speech_frames = 0
        self._max_continuous_speech_frames = 0
        self._trailing_silence_frames = 0
        self._interim_emitted_for_pause = False
        self._barge_in_probe_sent = False
        self._last_interim_total_frames = -self._interim_min_interval_frames

    @staticmethod
    def _safe_call(fn: Callable[..., Any], *args: Any) -> None:
        try:
            fn(*args)
        except Exception:
            logger.exception("Unhandled error in VadSegmenter callback %r", fn)
