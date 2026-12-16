"""Explicit typing.Protocol interfaces for all Phase 2 subsystems.

All 6 parallel implementation workers (`vision`, `audio`, `llm`, `actuator`,
`orchestrator`, `ui`) integrate exclusively against these contracts and `core/models.py`.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from .config import TtsConfig
from .models import (
    ActionResult,
    ActionSpec,
    AsrResult,
    CapturedFrame,
    ClickMarker,
    DiagnosticsReport,
    EncodedImage,
    EngineState,
    FastTrackResponse,
    InputMode,
    MonitorSpec,
    RiskLevel,
    SessionKPIs,
    ThinkingSnapshot,
    TraceEvent,
    TtsPriority,
    TtsResult,
    VerifierVerdict,
    VisualTurnBundle,
)


@runtime_checkable
class ScreenCapturerProtocol(Protocol):
    """Low-level primary monitor capturer (Win32 DIBSection BitBlt or mss.MSS fallback)."""

    def get_monitor_spec(self) -> MonitorSpec: ...

    def capture_bgra(self) -> Any:
        """Return contiguous uint8 BGRA ndarray of shape (H, W, 4)."""
        ...

    def close(self) -> None: ...


@runtime_checkable
class VisionPipelineProtocol(Protocol):
    """High-level capture, diff-settle burst sampler, marker renderer & 1..9 collage builder."""

    def get_monitor_spec(self) -> MonitorSpec: ...

    def capture_single(
        self,
        *,
        click_markers: Sequence[ClickMarker] = (),
        save_dir: Path | None = None,
        step_tag: str = "",
    ) -> tuple[EncodedImage, CapturedFrame]: ...

    async def capture_adaptive_burst(
        self,
        prev_frame: CapturedFrame | None,
        *,
        click_markers: Sequence[ClickMarker] = (),
        max_frames: int | None = None,
        interval_ms: int | None = None,
        max_window_ms: int | None = None,
        abort_event: asyncio.Event | None = None,
        save_dir: Path | None = None,
        step_tag: str = "",
    ) -> tuple[VisualTurnBundle, CapturedFrame]: ...

    def build_filmstrip(
        self,
        frames: Sequence[CapturedFrame],
        *,
        out_path: Path | None = None,
    ) -> EncodedImage | None: ...

    def close(self) -> None: ...


@runtime_checkable
class AudioCaptureProtocol(Protocol):
    """Microphone capture + dual-gate VAD segmenter."""

    @property
    def is_available(self) -> bool: ...

    def list_input_devices(self) -> list[dict[str, Any]]: ...

    def start(
        self,
        *,
        on_speech_start: Callable[[], None] | None = None,
        on_interim_audio: Callable[[bytes, float], None] | None = None,
        on_final_audio: Callable[[bytes, float], None] | None = None,
        on_level: Callable[[float, float, bool], None] | None = None,
    ) -> bool: ...

    def stop(self) -> None: ...

    def set_ptt_active(self, active: bool) -> None: ...


@runtime_checkable
class EchoGateCapableProtocol(Protocol):
    """Optional VAD echo-gating hook implemented by `AudioCaptureService` during TTS playback."""

    def set_tts_speaking(self, speaking: bool) -> None: ...


@runtime_checkable
class TtsServiceProtocol(Protocol):
    """Multi-tier concurrent real-time TTS service (DeepSeek HTTP/2 PCM + WinRT OneCore)."""

    @property
    def is_available(self) -> bool: ...

    async def speak(
        self,
        text: str,
        *,
        epoch_id: int = 0,
        priority: TtsPriority = "normal",
        cancel_current: bool = False,
    ) -> TtsResult: ...

    def stop_immediately(self) -> None: ...

    def update_config(self, config: TtsConfig) -> None: ...

    async def aclose(self) -> None: ...


@runtime_checkable
class ThinkingDistillerProtocol(Protocol):
    """Distills Fast-Track and Background Verifier reasoning into concise ThinkingSnapshots."""

    def on_fast_start(
        self,
        *,
        epoch_id: int,
        step_id: int,
        intent: str,
    ) -> ThinkingSnapshot: ...

    def on_fast_response(self, response: FastTrackResponse) -> ThinkingSnapshot: ...

    def on_verifier_reasoning_chunk(
        self,
        *,
        epoch_id: int,
        step_id: int,
        chunk: str,
    ) -> ThinkingSnapshot | None: ...

    def on_verifier_verdict(self, verdict: VerifierVerdict) -> ThinkingSnapshot: ...

    def clear(self) -> None: ...


@runtime_checkable
class AsrClientProtocol(Protocol):
    """DeepSeek ASR client (`POST /v1/tools/asr` with 16kHz mono PCM WAV)."""

    async def transcribe_pcm16(
        self,
        pcm16_bytes: bytes,
        *,
        sample_rate: int = 16000,
        is_final: bool = True,
    ) -> AsrResult: ...


@runtime_checkable
class ContextManagerProtocol(Protocol):
    """Strictly append-only KV-cache-preserving message history (separate per track)."""

    @property
    def track(self) -> str: ...

    @property
    def turn_count(self) -> int: ...

    def append_user_turn(
        self,
        text: str,
        *,
        bundle: VisualTurnBundle | None = None,
        primary_image: EncodedImage | None = None,
        supervisor_note: str | None = None,
    ) -> None: ...

    def append_assistant_turn(self, raw_text: str) -> None: ...

    def build_messages(self) -> list[dict[str, Any]]: ...

    def reset(self) -> None: ...


@runtime_checkable
class LlmClientProtocol(Protocol):
    """Shared persistent HTTP/2 DeepSeek client for Fast-Track & Background Verifier."""

    async def warmup(self) -> float:
        """Warm TLS/HTTP2 pool via GET /v1/models and return RTT in ms."""
        ...

    async def stream_fast_track(
        self,
        messages: list[dict[str, Any]],
        *,
        epoch_id: int,
        step_id: int,
        on_action_ready: Callable[[ActionSpec], Awaitable[None]] | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> FastTrackResponse: ...

    async def call_verifier(
        self,
        messages: list[dict[str, Any]],
        *,
        epoch_id: int,
        step_id: int,
        on_reasoning_chunk: Callable[[str], Awaitable[None]] | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> VerifierVerdict: ...

    async def aclose(self) -> None: ...


@runtime_checkable
class ActionExecutorProtocol(Protocol):
    """Win32 human-like actuator + annotation dispatcher with first-class `dry_run` mode."""

    @property
    def dry_run(self) -> bool: ...

    def classify_risk(self, action: ActionSpec) -> RiskLevel: ...

    def execute(
        self,
        action: ActionSpec,
        *,
        abort_flag: threading.Event | None = None,
    ) -> ActionResult: ...


@runtime_checkable
class SafetyMonitorProtocol(Protocol):
    """Global RegisterHotKey (Ctrl+Shift+F12) + double-Esc + Physical Mouse Yield monitor."""

    def start(
        self,
        *,
        on_emergency_stop: Callable[[str], None],
        on_toggle_stream: Callable[[], None] | None = None,
        on_physical_mouse_yield: Callable[[int], None] | None = None,
    ) -> dict[str, bool]: ...

    def stop(self) -> None: ...

    def set_ai_active(self, active: bool) -> None: ...


@runtime_checkable
class TraceStoreProtocol(Protocol):
    """Disk-backed JSONL trace recorder, frame storage, and live KPI aggregator."""

    @property
    def session_id(self) -> str: ...

    @property
    def session_dir(self) -> Path: ...

    @property
    def kpis(self) -> SessionKPIs: ...

    def record_event(self, event: TraceEvent) -> TraceEvent: ...

    def save_image_bytes(self, jpeg_bytes: bytes, filename: str) -> Path: ...

    def list_events(self) -> list[TraceEvent]: ...


@runtime_checkable
class OrchestratorProtocol(Protocol):
    """Top-level async controller exposed to PySide6 UI surfaces."""

    @property
    def state(self) -> EngineState: ...

    @property
    def current_epoch(self) -> int: ...

    @property
    def input_mode(self) -> InputMode: ...

    async def start_streaming_mode(self) -> None: ...

    async def stop_streaming_mode(self) -> None: ...

    async def submit_text_intent(self, text: str, *, prev_hwnd: int | None = None) -> int: ...

    def set_input_mode(self, mode: InputMode) -> None: ...

    def set_ptt_active(self, active: bool) -> None: ...

    def confirm_pending_action(self, approved: bool) -> None: ...

    def pause(self) -> None: ...

    def resume(self) -> None: ...

    def emergency_stop(self, reason: str = "user_hotkey") -> None: ...

    def reset_conversation(self) -> None: ...

    async def run_diagnostics(self) -> DiagnosticsReport: ...
