"""Pure-Python thread-safe typed EventBus bridging Asyncio Engine <-> UI / Tests."""

from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal, TypeVar

from .models import (
    ActionResult,
    ActionSpec,
    EngineState,
    SessionKPIs,
    ThinkingSnapshot,
    TraceEvent,
    VerifierVerdict,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AppEvent:
    """Base type for all typed events published on `EventBus`."""

    timestamp_mono: float = field(default_factory=time.perf_counter, kw_only=True)


@dataclass(frozen=True)
class StateChangedEvent(AppEvent):
    state: EngineState
    detail: str = ""
    epoch_id: int = 0


@dataclass(frozen=True)
class AudioLevelEvent(AppEvent):
    rms: float
    rms_norm: float  # Clamped 0.0..1.0 for UI mic meter
    is_speech: bool


@dataclass(frozen=True)
class TranscriptEvent(AppEvent):
    text: str
    is_final: bool
    epoch_id: int
    rtt_ms: float = 0.0


@dataclass(frozen=True)
class ActionDispatchedEvent(AppEvent):
    epoch_id: int
    step_id: int
    action: ActionSpec
    result: ActionResult


@dataclass(frozen=True)
class OverlayCommandEvent(AppEvent):
    action: ActionSpec


@dataclass(frozen=True)
class VerifierUpdateEvent(AppEvent):
    epoch_id: int
    step_id: int
    verdict: VerifierVerdict | None = None
    reasoning_chunk: str = ""


@dataclass(frozen=True)
class ConfirmRequestEvent(AppEvent):
    epoch_id: int
    step_id: int
    action: ActionSpec
    reason: str


@dataclass(frozen=True)
class TraceRecordedEvent(AppEvent):
    event: TraceEvent
    kpis: SessionKPIs


@dataclass(frozen=True)
class WarningBannerEvent(AppEvent):
    message: str
    severity: Literal["info", "warning", "error"] = "warning"


@dataclass(frozen=True)
class UserYieldEvent(AppEvent):
    reason: str
    delta_px: int = 0


@dataclass(frozen=True)
class ToggleStreamingEvent(AppEvent):
    source: str = "hotkey"


@dataclass(frozen=True)
class ThinkingUpdateEvent(AppEvent):
    snapshot: ThinkingSnapshot


@dataclass(frozen=True)
class TtsStateEvent(AppEvent):
    speaking: bool
    text: str = ""
    epoch_id: int = 0
    provider: str = ""
    rtt_ms: float = 0.0


@dataclass(frozen=True)
class DebugToolEvent(AppEvent):
    """Structured live telemetry event streamed into the floating Debug Mini-Panel."""

    epoch_id: int
    step_id: int
    kind: Literal["tool", "judge", "context_prune", "barge_in", "calibration"] = "tool"
    tool_name: str = ""
    params_summary: str = ""
    trigger_reason: str = ""
    real_cursor_norm: tuple[int, int] | None = None
    real_cursor_shape: str = ""
    physical_pos: tuple[int, int] | None = None
    diff_mad: float | None = None
    duration_ms: float = 0.0
    ok: bool = True
    error: str = ""
    context_mode: str = "KV保缓存"
    pruned_count: int = 0
    preview_image_path: str | None = None


E = TypeVar("E", bound=AppEvent)
EventHandler = Callable[[Any], None]


class EventBus:
    """Thread-safe synchronous pub/sub event bus with wildcard support.

    UI components subscribe a thin bridge that forwards callbacks onto Qt signals
    (thread-safe queued connections). Backend components and tests subscribe directly.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._subscribers: dict[type[AppEvent] | None, list[EventHandler]] = defaultdict(list)

    def subscribe(
        self,
        event_type: type[E] | None,
        handler: Callable[[E], None],
    ) -> Callable[[], None]:
        """Subscribe `handler` to `event_type` (or `None` for all events).

        Returns an idempotent `unsubscribe()` callable.
        """
        with self._lock:
            bucket = self._subscribers[event_type]
            if handler not in bucket:
                bucket.append(handler)

        def _unsubscribe() -> None:
            self.unsubscribe(event_type, handler)

        return _unsubscribe

    def unsubscribe(
        self,
        event_type: type[AppEvent] | None,
        handler: EventHandler,
    ) -> None:
        with self._lock:
            bucket = self._subscribers.get(event_type)
            if bucket and handler in bucket:
                bucket.remove(handler)

    def publish(self, event: AppEvent) -> None:
        """Dispatch `event` to exact-type subscribers and wildcard (`None`) subscribers."""
        with self._lock:
            handlers = list(self._subscribers.get(type(event), ()))
            handlers.extend(self._subscribers.get(None, ()))
        for handler in handlers:
            try:
                handler(event)
            except Exception:
                logger.exception("Unhandled error in EventBus subscriber %r for %r", handler, type(event).__name__)

    def clear(self) -> None:
        with self._lock:
            self._subscribers.clear()
