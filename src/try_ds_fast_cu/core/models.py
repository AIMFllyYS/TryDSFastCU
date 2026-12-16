"""Core domain models, enums, and serialization helpers shared across all modules.

This module intentionally avoids importing heavy runtime dependencies (Qt, OpenCV,
sounddevice, httpx) so every subsystem and test imports it cleanly in <5ms.
"""

from __future__ import annotations

import base64
import time
import uuid
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

ALL_ACTION_OPS: tuple[str, ...] = (
    # Mouse
    "click",
    "double_click",
    "move",
    "drag",
    "scroll",
    # Keyboard
    "type_text",
    "hotkey",
    "key_press",
    # Window & Flow Control
    "focus_window",
    "wait",
    "ask_user",
    "done",
    # Fullscreen Visual Annotations
    "annotate_box",
    "annotate_circle",
    "annotate_arrow",
    "annotate_callout",
    "annotate_clear",
)

ANNOTATION_OPS: frozenset[str] = frozenset(
    {
        "annotate_box",
        "annotate_circle",
        "annotate_arrow",
        "annotate_callout",
        "annotate_clear",
    }
)

CONTROL_OPS: frozenset[str] = frozenset({"wait", "ask_user", "done"})

RiskLevel = Literal["safe", "caution", "destructive"]
VerdictStatus = Literal["approve", "guide", "correct", "abort", "need_confirm"]
OverlayKind = Literal["box", "circle", "arrow", "callout"]
ThinkingHudPosition = Literal["top_center", "top_right", "bottom_right"]
ThinkingTrack = Literal["fast", "verifier", "system"]
ThinkingPhase = Literal[
    "listening",
    "planning",
    "acting",
    "verifying",
    "correcting",
    "confirming",
    "done",
    "paused",
]
TtsProviderId = Literal["auto", "deepseek", "edge", "windows_local"]
TtsPriority = Literal["low", "normal", "fast", "urgent"]
TraceEventKind = Literal[
    "user_voice_interim",
    "user_voice_final",
    "user_text",
    "asr_call",
    "capture_collage",
    "fast_track_call",
    "action_exec",
    "precision_judge_call",
    "medium_verify_call",
    "safety_gate",
    "supervisor_sync",
    "thinking_distilled",
    "tts_speak",
    "user_yield",
    "error",
    "state_change",
]
PrecisionJudgeStatus = Literal["on_track", "missed_click", "wrong_target", "goal_done", "need_user"]


class EngineState(StrEnum):
    IDLE = "idle"
    LISTENING = "listening"
    TRANSCRIBING = "transcribing"
    FAST_STREAMING = "fast_streaming"
    EXECUTING = "executing"
    BURST_CAPTURING = "burst_capturing"
    AWAITING_CONFIRM = "awaiting_confirm"
    PAUSED_BY_USER = "paused_by_user"
    ERROR = "error"


class InputMode(StrEnum):
    VOICE = "voice"
    TEXT = "text"


class CollageMode(StrEnum):
    """Controls how visual turns are appended to DeepSeek conversation history."""

    HYBRID_DELTA_BURST = "hybrid_delta_burst"
    SINGLE_DELTA_ONLY = "single_delta_only"
    CUMULATIVE_1_TO_9_APPEND = "cumulative_1_to_9_append"


class ThemeId(StrEnum):
    """Switchable glassmorphism UI theme identifiers (`ios_light_glass` default)."""

    IOS_LIGHT_GLASS = "ios_light_glass"
    IOS_DARK_GLASS = "ios_dark_glass"
    SKY_MINT_GLASS = "sky_mint_glass"
    WARM_IVORY_GLASS = "warm_ivory_glass"


@dataclass(frozen=True)
class MonitorSpec:
    """Primary monitor physical + Qt logical geometry (Per-Monitor DPI v2)."""

    width: int
    height: int
    dpi_scale: float = 1.0
    logical_width: int = 0
    logical_height: int = 0
    work_area: tuple[int, int, int, int] | None = None
    origin_x: int = 0
    origin_y: int = 0

    def __post_init__(self) -> None:
        scale = self.dpi_scale if self.dpi_scale > 0 else 1.0
        if self.logical_width <= 0:
            object.__setattr__(self, "logical_width", max(1, int(round(self.width / scale))))
        if self.logical_height <= 0:
            object.__setattr__(self, "logical_height", max(1, int(round(self.height / scale))))
        if self.work_area is None:
            object.__setattr__(
                self,
                "work_area",
                (self.origin_x, self.origin_y, self.origin_x + self.width, self.origin_y + self.height),
            )


@dataclass(frozen=True)
class ClickMarker:
    """Visual feedback pin baked onto model-bound screenshots (never on real desktop)."""

    index: int
    x_norm: int
    y_norm: int
    label: str = ""


@dataclass(frozen=True)
class CapturedFrame:
    """Raw BGRA frame snapshot from the primary monitor."""

    timestamp_mono: float
    rel_time_s: float
    bgra: Any  # Contiguous uint8 ndarray of shape (H, W, 4)
    width: int
    height: int
    cursor_norm: tuple[int, int] | None = None
    click_markers: tuple[ClickMarker, ...] = ()
    cursor_phys: tuple[int, int] | None = None
    cursor_shape: str = ""


@dataclass(frozen=True)
class EncodedImage:
    """Encoded JPEG payload ready for DeepSeek inline base64 vision & Trace Store."""

    jpeg_bytes: bytes
    width: int
    height: int
    frame_count: int = 1
    grid_shape: tuple[int, int] = (1, 1)
    timestamps_s: tuple[float, ...] = (0.0,)
    capture_ms: float = 0.0
    encode_ms: float = 0.0
    is_collage: bool = False
    mime_type: str = "image/jpeg"
    saved_path: str | None = None

    @property
    def size_kb(self) -> float:
        return len(self.jpeg_bytes) / 1024.0

    def to_data_url(self) -> str:
        b64 = base64.b64encode(self.jpeg_bytes).decode("ascii")
        return f"data:{self.mime_type};base64,{b64}"

    def to_metadata_dict(self) -> dict[str, Any]:
        return {
            "width": self.width,
            "height": self.height,
            "size_kb": round(self.size_kb, 2),
            "frame_count": self.frame_count,
            "grid_shape": list(self.grid_shape),
            "timestamps_s": [round(t, 3) for t in self.timestamps_s],
            "capture_ms": round(self.capture_ms, 2),
            "encode_ms": round(self.encode_ms, 2),
            "is_collage": self.is_collage,
            "mime_type": self.mime_type,
            "saved_path": self.saved_path,
        }


@dataclass(frozen=True)
class VisualTurnBundle:
    """Visual payload produced for a single loop turn.

    - `primary_frame` is ALWAYS a crisp standalone 1280px frame used for 0..1000 clicking.
    - `burst_collage` is optionally included when 2..9 intermediate frames changed during a burst.
    - `filmstrip_path` optionally points to the local rolling 1..9 Trace Inspector filmstrip JPEG.
    """

    primary_frame: EncodedImage
    burst_collage: EncodedImage | None = None
    filmstrip_path: str | None = None
    diff_mad: float = 0.0
    frames_sampled: int = 1
    frames_kept: int = 1
    calibration_crop: EncodedImage | None = None


@dataclass(frozen=True)
class ActionSpec:
    """Single executable desktop action or visual annotation parsed from Fast-Track."""

    op: str
    params: dict[str, Any] = field(default_factory=dict)
    risk: RiskLevel = "safe"
    label: str = ""
    index: int = 0

    @property
    def is_annotation(self) -> bool:
        return self.op in ANNOTATION_OPS

    @property
    def is_control(self) -> bool:
        return self.op in CONTROL_OPS

    @classmethod
    def from_raw_dict(cls, raw: dict[str, Any], index: int = 0) -> ActionSpec:
        op = str(raw.get("op") or raw.get("type") or "").strip()
        risk_val = str(raw.get("risk") or "safe").strip().lower()
        risk: RiskLevel = (
            risk_val if risk_val in ("safe", "caution", "destructive") else "safe"  # type: ignore[assignment]
        )
        label = str(raw.get("label") or "")
        reserved = {"op", "type", "risk", "label"}
        params = {k: v for k, v in raw.items() if k not in reserved and v is not None}
        return cls(op=op, params=params, risk=risk, label=label, index=index)

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.op,
            "params": dict(self.params),
            "risk": self.risk,
            "label": self.label,
            "index": self.index,
        }


@dataclass(frozen=True)
class ActionResult:
    """Execution outcome for one ActionSpec."""

    action: ActionSpec
    ok: bool
    duration_ms: float
    error: str = ""
    physical_pos: tuple[int, int] | None = None
    dry_run: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action.to_dict(),
            "ok": self.ok,
            "duration_ms": round(self.duration_ms, 2),
            "error": self.error,
            "physical_pos": list(self.physical_pos) if self.physical_pos is not None else None,
            "dry_run": self.dry_run,
        }


@dataclass(frozen=True)
class TokenUsage:
    """DeepSeek API token accounting including multimodal KV cache hit/miss blocks."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    prompt_cache_hit_tokens: int = 0
    prompt_cache_miss_tokens: int = 0

    @property
    def cache_hit_ratio(self) -> float:
        denom = self.prompt_cache_hit_tokens + self.prompt_cache_miss_tokens
        if denom > 0:
            return self.prompt_cache_hit_tokens / denom
        if self.prompt_tokens > 0:
            return self.prompt_cache_hit_tokens / self.prompt_tokens
        return 0.0

    @classmethod
    def from_api_usage(cls, raw: dict[str, Any] | None) -> TokenUsage:
        if not raw:
            return cls()
        details = raw.get("completion_tokens_details") or {}
        prompt_details = raw.get("prompt_tokens_details") or {}
        hit = int(raw.get("prompt_cache_hit_tokens") or prompt_details.get("cached_tokens") or 0)
        prompt_toks = int(raw.get("prompt_tokens") or 0)
        miss_raw = raw.get("prompt_cache_miss_tokens")
        miss = int(miss_raw) if miss_raw is not None else max(0, prompt_toks - hit)
        return cls(
            prompt_tokens=prompt_toks,
            completion_tokens=int(raw.get("completion_tokens") or 0),
            reasoning_tokens=int(details.get("reasoning_tokens") or 0),
            prompt_cache_hit_tokens=hit,
            prompt_cache_miss_tokens=miss,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "prompt_cache_hit_tokens": self.prompt_cache_hit_tokens,
            "prompt_cache_miss_tokens": self.prompt_cache_miss_tokens,
            "cache_hit_ratio": round(self.cache_hit_ratio, 4),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> TokenUsage | None:
        if not data:
            return None
        return cls(
            prompt_tokens=int(data.get("prompt_tokens", 0)),
            completion_tokens=int(data.get("completion_tokens", 0)),
            reasoning_tokens=int(data.get("reasoning_tokens", 0)),
            prompt_cache_hit_tokens=int(data.get("prompt_cache_hit_tokens", 0)),
            prompt_cache_miss_tokens=int(data.get("prompt_cache_miss_tokens", 0)),
        )


@dataclass(frozen=True)
class FastTrackResponse:
    """Parsed completion returned by Fast-Track (`thinking=disabled`, streaming JSON)."""

    epoch_id: int
    step_id: int
    actions: list[ActionSpec] = field(default_factory=list)
    say: str = ""
    thought: str = ""
    done: bool = False
    confidence: float = 1.0
    wait_hint_ms: int = 500
    ttft_ms: float = 0.0
    first_action_ms: float = 0.0
    total_ms: float = 0.0
    usage: TokenUsage = field(default_factory=TokenUsage)
    raw_text: str = ""


@dataclass(frozen=True)
class PrecisionJudgeVerdict:
    """Fast concurrent No-Think critic & ruler-calibrated grounding decision."""

    epoch_id: int
    step_id: int
    verdict: PrecisionJudgeStatus = "on_track"
    prune_failed_turns: bool = False
    calibrated_x: int | None = None
    calibrated_y: int | None = None
    target_desc: str = ""
    reason: str = ""
    total_ms: float = 0.0
    usage: TokenUsage = field(default_factory=TokenUsage)
    raw_text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "epoch_id": self.epoch_id,
            "step_id": self.step_id,
            "verdict": self.verdict,
            "prune_failed_turns": self.prune_failed_turns,
            "calibrated_x": self.calibrated_x,
            "calibrated_y": self.calibrated_y,
            "target_desc": self.target_desc,
            "reason": self.reason,
            "total_ms": round(self.total_ms, 2),
            "usage": self.usage.to_dict(),
        }


@dataclass(frozen=True)
class ThinkingSnapshot:
    """Distilled human-readable AI thinking snapshot rendered on ThinkingGlassHud."""

    epoch_id: int
    step_id: int
    track: ThinkingTrack = "fast"
    phase: ThinkingPhase = "planning"
    headline: str = ""
    bullets: list[str] = field(default_factory=list)
    status: str = ""
    is_streaming: bool = False
    timestamp_mono: float = field(default_factory=time.perf_counter)

    def to_dict(self) -> dict[str, Any]:
        return {
            "epoch_id": self.epoch_id,
            "step_id": self.step_id,
            "track": self.track,
            "phase": self.phase,
            "headline": self.headline,
            "bullets": list(self.bullets),
            "status": self.status,
            "is_streaming": self.is_streaming,
            "timestamp_mono": round(self.timestamp_mono, 4),
        }


@dataclass(frozen=True)
class TtsResult:
    """Outcome of a single concurrent TTS synthesis & playback request."""

    ok: bool
    text: str
    provider: str = ""
    voice: str = ""
    ttfa_ms: float = 0.0
    total_ms: float = 0.0
    audio_duration_ms: float = 0.0
    interrupted: bool = False
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "text": self.text,
            "provider": self.provider,
            "voice": self.voice,
            "ttfa_ms": round(self.ttfa_ms, 2),
            "total_ms": round(self.total_ms, 2),
            "audio_duration_ms": round(self.audio_duration_ms, 2),
            "interrupted": self.interrupted,
            "error": self.error,
        }


@dataclass(frozen=True)
class VerifierVerdict:
    """Strategic safety & accuracy verdict emitted by Background Verifier (`effort=low`)."""

    epoch_id: int
    step_id: int
    status: VerdictStatus = "approve"
    intent_understood: str = ""
    safety_level: RiskLevel = "safe"
    risk_reason: str = ""
    plan_summary: str = ""
    correction_instruction: str = ""
    suggest_annotation: ActionSpec | None = None
    ttft_reason_ms: float = 0.0
    ttft_content_ms: float = 0.0
    total_ms: float = 0.0
    usage: TokenUsage = field(default_factory=TokenUsage)
    raw_reasoning: str = ""
    raw_text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "epoch_id": self.epoch_id,
            "step_id": self.step_id,
            "status": self.status,
            "intent_understood": self.intent_understood,
            "safety_level": self.safety_level,
            "risk_reason": self.risk_reason,
            "plan_summary": self.plan_summary,
            "correction_instruction": self.correction_instruction,
            "suggest_annotation": self.suggest_annotation.to_dict()
            if self.suggest_annotation
            else None,
            "ttft_reason_ms": round(self.ttft_reason_ms, 2),
            "ttft_content_ms": round(self.ttft_content_ms, 2),
            "total_ms": round(self.total_ms, 2),
            "usage": self.usage.to_dict(),
            "raw_reasoning": self.raw_reasoning,
        }


@dataclass(frozen=True)
class AsrResult:
    """Result from DeepSeek `POST /v1/tools/asr`."""

    text: str
    is_final: bool = True
    audio_duration_ms: float = 0.0
    rtt_ms: float = 0.0
    request_id: str = ""
    error: str = ""


@dataclass(frozen=True)
class OverlayItem:
    """Active visual annotation rendered on the click-through fullscreen canvas."""

    id: str
    kind: OverlayKind
    x: int = 0
    y: int = 0
    w: int = 0
    h: int = 0
    rx: int = 0
    ry: int = 0
    to_x: int = 0
    to_y: int = 0
    color: str = "#00E5FF"
    text: str = ""
    created_mono: float = 0.0
    ttl_ms: int = 5000

    @classmethod
    def from_action(
        cls,
        action: ActionSpec,
        now_mono: float | None = None,
    ) -> OverlayItem | None:
        kind_map: dict[str, OverlayKind] = {
            "annotate_box": "box",
            "annotate_circle": "circle",
            "annotate_arrow": "arrow",
            "annotate_callout": "callout",
        }
        kind = kind_map.get(action.op)
        if kind is None:
            return None
        p = action.params
        default_colors: dict[OverlayKind, str] = {
            "box": "#00E5FF",
            "circle": "#FF4D6D",
            "arrow": "#FFD166",
            "callout": "#00E5FF",
        }
        item_id = str(p.get("id") or f"ann_{uuid.uuid4().hex[:8]}")
        return cls(
            id=item_id,
            kind=kind,
            x=int(p.get("x", 0)),
            y=int(p.get("y", 0)),
            w=int(p.get("w", 0)),
            h=int(p.get("h", 0)),
            rx=int(p.get("rx", 40)),
            ry=int(p.get("ry", 40)),
            to_x=int(p.get("to_x", 0)),
            to_y=int(p.get("to_y", 0)),
            color=str(p.get("color") or default_colors[kind]),
            text=str(p.get("text") or action.label or ""),
            created_mono=time.perf_counter() if now_mono is None else now_mono,
            ttl_ms=int(p.get("ttl_ms", 5000)),
        )


@dataclass
class SessionKPIs:
    """Aggregated live session performance & KV-cache telemetry."""

    total_turns: int = 0
    total_actions: int = 0
    total_asr_calls: int = 0
    total_fast_calls: int = 0
    total_verifier_calls: int = 0
    total_prompt_tokens: int = 0
    total_cache_hit_tokens: int = 0
    total_cache_miss_tokens: int = 0
    total_completion_tokens: int = 0
    total_reasoning_tokens: int = 0
    last_asr_ms: float = 0.0
    last_capture_ms: float = 0.0
    last_fast_ttft_ms: float = 0.0
    last_first_action_ms: float = 0.0
    last_verifier_ms: float = 0.0

    @property
    def cache_hit_ratio(self) -> float:
        denom = self.total_cache_hit_tokens + self.total_cache_miss_tokens
        if denom > 0:
            return self.total_cache_hit_tokens / denom
        if self.total_prompt_tokens > 0:
            return self.total_cache_hit_tokens / self.total_prompt_tokens
        return 0.0

    def record_usage(self, usage: TokenUsage | None) -> None:
        if usage is None:
            return
        self.total_prompt_tokens += usage.prompt_tokens
        self.total_cache_hit_tokens += usage.prompt_cache_hit_tokens
        self.total_cache_miss_tokens += usage.prompt_cache_miss_tokens
        self.total_completion_tokens += usage.completion_tokens
        self.total_reasoning_tokens += usage.reasoning_tokens

    def snapshot(self) -> SessionKPIs:
        return SessionKPIs(
            total_turns=self.total_turns,
            total_actions=self.total_actions,
            total_asr_calls=self.total_asr_calls,
            total_fast_calls=self.total_fast_calls,
            total_verifier_calls=self.total_verifier_calls,
            total_prompt_tokens=self.total_prompt_tokens,
            total_cache_hit_tokens=self.total_cache_hit_tokens,
            total_cache_miss_tokens=self.total_cache_miss_tokens,
            total_completion_tokens=self.total_completion_tokens,
            total_reasoning_tokens=self.total_reasoning_tokens,
            last_asr_ms=self.last_asr_ms,
            last_capture_ms=self.last_capture_ms,
            last_fast_ttft_ms=self.last_fast_ttft_ms,
            last_first_action_ms=self.last_first_action_ms,
            last_verifier_ms=self.last_verifier_ms,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_turns": self.total_turns,
            "total_actions": self.total_actions,
            "total_asr_calls": self.total_asr_calls,
            "total_fast_calls": self.total_fast_calls,
            "total_verifier_calls": self.total_verifier_calls,
            "total_prompt_tokens": self.total_prompt_tokens,
            "total_cache_hit_tokens": self.total_cache_hit_tokens,
            "total_cache_miss_tokens": self.total_cache_miss_tokens,
            "total_completion_tokens": self.total_completion_tokens,
            "total_reasoning_tokens": self.total_reasoning_tokens,
            "cache_hit_ratio": round(self.cache_hit_ratio, 4),
            "last_asr_ms": round(self.last_asr_ms, 2),
            "last_capture_ms": round(self.last_capture_ms, 2),
            "last_fast_ttft_ms": round(self.last_fast_ttft_ms, 2),
            "last_first_action_ms": round(self.last_first_action_ms, 2),
            "last_verifier_ms": round(self.last_verifier_ms, 2),
        }


@dataclass(frozen=True)
class TraceEvent:
    """Structured event persisted to `trace.jsonl` and rendered in Trace Inspector."""

    event_id: str
    timestamp_wall: float
    epoch_id: int
    step_id: int
    kind: TraceEventKind
    summary: str
    latency_ms: float = 0.0
    ttft_ms: float = 0.0
    usage: TokenUsage | None = None
    image_path: str | None = None
    burst_collage_path: str | None = None
    filmstrip_path: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def create(
        cls,
        *,
        epoch_id: int,
        step_id: int,
        kind: TraceEventKind,
        summary: str,
        latency_ms: float = 0.0,
        ttft_ms: float = 0.0,
        usage: TokenUsage | None = None,
        image_path: str | None = None,
        burst_collage_path: str | None = None,
        filmstrip_path: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> TraceEvent:
        return cls(
            event_id=uuid.uuid4().hex[:12],
            timestamp_wall=time.time(),
            epoch_id=epoch_id,
            step_id=step_id,
            kind=kind,
            summary=summary,
            latency_ms=latency_ms,
            ttft_ms=ttft_ms,
            usage=usage,
            image_path=image_path,
            burst_collage_path=burst_collage_path,
            filmstrip_path=filmstrip_path,
            payload=dict(payload) if payload else {},
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "timestamp_wall": self.timestamp_wall,
            "epoch_id": self.epoch_id,
            "step_id": self.step_id,
            "kind": self.kind,
            "summary": self.summary,
            "latency_ms": round(self.latency_ms, 2),
            "ttft_ms": round(self.ttft_ms, 2),
            "usage": self.usage.to_dict() if self.usage else None,
            "image_path": self.image_path,
            "burst_collage_path": self.burst_collage_path,
            "filmstrip_path": self.filmstrip_path,
            "payload": self.payload,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TraceEvent:
        return cls(
            event_id=str(data["event_id"]),
            timestamp_wall=float(data["timestamp_wall"]),
            epoch_id=int(data["epoch_id"]),
            step_id=int(data["step_id"]),
            kind=data["kind"],
            summary=str(data.get("summary", "")),
            latency_ms=float(data.get("latency_ms", 0.0)),
            ttft_ms=float(data.get("ttft_ms", 0.0)),
            usage=TokenUsage.from_dict(data.get("usage")),
            image_path=data.get("image_path"),
            burst_collage_path=data.get("burst_collage_path"),
            filmstrip_path=data.get("filmstrip_path"),
            payload=dict(data.get("payload") or {}),
        )


@dataclass(frozen=True)
class DiagnosticCheckResult:
    """Single subsystem self-test result for the GUI Diagnostics tab."""

    name: str
    ok: bool
    latency_ms: float = 0.0
    detail: str = ""


@dataclass(frozen=True)
class DiagnosticsReport:
    """Aggregated non-intrusive self-test report."""

    checks: list[DiagnosticCheckResult] = field(default_factory=list)
    timestamp_wall: float = field(default_factory=time.time)

    @property
    def all_ok(self) -> bool:
        return bool(self.checks) and all(c.ok for c in self.checks)
