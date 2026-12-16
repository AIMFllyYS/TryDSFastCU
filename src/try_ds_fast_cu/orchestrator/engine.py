"""Dual-Track Async Orchestrator Engine for TryDeepSeekFastComputerUse.

Coordinates:
- Monotonic `epoch_id` barge-in preemption and cancellation
- Parallel DeepSeek ASR + primary monitor pre-capture (`0ms` local capture penalty)
- Concurrent Fast-Track (`thinking=disabled`, streaming JSON action #1 mid-SSE)
  and Background Verifier (`reasoning_effort=low`, independent append-only context)
- Risk-gated confirmation barrier for destructive operations
- Adaptive post-action burst capture + rolling 1..9 Trace Inspector filmstrip
- Emergency Stop (`Ctrl+Shift+F12`), Pause/Resume, and Physical Mouse Yield
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from try_ds_fast_cu.core.config import AppConfig
from try_ds_fast_cu.core.display import probe_display_geometry
from try_ds_fast_cu.core.events import (
    ActionDispatchedEvent,
    AudioLevelEvent,
    ConfirmRequestEvent,
    EventBus,
    OverlayCommandEvent,
    StateChangedEvent,
    ThinkingUpdateEvent,
    ToggleStreamingEvent,
    TraceRecordedEvent,
    TranscriptEvent,
    TtsStateEvent,
    UserYieldEvent,
    VerifierUpdateEvent,
    WarningBannerEvent,
)
from try_ds_fast_cu.core.interfaces import (
    ActionExecutorProtocol,
    AsrClientProtocol,
    AudioCaptureProtocol,
    ContextManagerProtocol,
    LlmClientProtocol,
    SafetyMonitorProtocol,
    ThinkingDistillerProtocol,
    TraceStoreProtocol,
    TtsServiceProtocol,
    VisionPipelineProtocol,
)
from try_ds_fast_cu.core.models import (
    ActionResult,
    ActionSpec,
    CapturedFrame,
    ClickMarker,
    DiagnosticCheckResult,
    DiagnosticsReport,
    EncodedImage,
    EngineState,
    FastTrackResponse,
    InputMode,
    RiskLevel,
    ThinkingPhase,
    ThinkingSnapshot,
    TraceEvent,
    TtsPriority,
    VerifierVerdict,
    VisualTurnBundle,
)
from try_ds_fast_cu.orchestrator.thinking_distiller import ThinkingDistiller

logger = logging.getLogger(__name__)

_RISK_RANK: dict[RiskLevel, int] = {"safe": 0, "caution": 1, "destructive": 2}
_PUNCT_ONLY_RE = re.compile(r"^[\s.,!?;:。，！？、；：…\-~_\W]+$", re.UNICODE)
_CONFIRM_WORDS = frozenset({"确认", "确认执行", "执行", "好的", "同意", "可以", "是的", "允许", "yes", "ok", "confirm"})
_CANCEL_WORDS = frozenset({"取消", "停止", "不要", "算了", "拦截", "不", "no", "cancel", "stop", "abort"})
_CONFIRM_PHRASES = (
    "确认执行",
    "允许执行",
    "继续执行",
    "同意执行",
    "可以执行",
    "直接执行",
    "放行执行",
    "点确认",
    "确认吧",
    "确认啊",
    "执行吧",
    "执行啊",
    "同意了",
    "批准",
)
_CANCEL_PHRASES = (
    "不要执行",
    "别执行",
    "取消执行",
    "不要确认",
    "别确认",
    "取消吧",
    "不要了",
    "算了吧",
    "停下来",
    "赶紧停",
    "停止执行",
    "先取消",
)
_RECENT_CLICK_TTL_S = 15.0
_MAX_CLAMPED_WAIT_MS = 200
_INTER_ACTION_SETTLE_S = 0.050
_STUCK_LOOP_REPEAT_THRESHOLD = 3
_CONSECUTIVE_EMPTY_TURN_LIMIT = 2


def _compact_str(text: str, max_len: int = 48) -> str:
    cleaned = " ".join(str(text or "").strip().splitlines()).strip()
    if len(cleaned) > max_len:
        return cleaned[: max_len - 1] + "…"
    return cleaned


def _is_ctrl_a_hotkey(action: ActionSpec) -> bool:
    if action.op != "hotkey":
        return False
    raw_keys = action.params.get("keys")
    if not isinstance(raw_keys, list) or len(raw_keys) != 2:
        return False
    norm = {str(k).strip().lower() for k in raw_keys}
    return norm in ({"ctrl", "a"}, {"control", "a"})


def _action_step_signature(actions: list[ActionSpec]) -> str:
    """Build a coarse signature of real actions in a step to catch tight stuck loops."""
    parts: list[str] = []
    for act in actions:
        if act.is_annotation or act.is_control or act.op == "wait":
            continue
        p = act.params
        if act.op in ("click", "double_click"):
            bx = int(p.get("x", 0)) // 15
            by = int(p.get("y", 0)) // 15
            btn = str(p.get("button") or "left").strip().lower()
            parts.append(f"{act.op}:{bx},{by},{btn}")
        elif act.op == "drag":
            bx = int(p.get("x", 0)) // 20
            by = int(p.get("y", 0)) // 20
            tx = int(p.get("to_x", 0)) // 20
            ty = int(p.get("to_y", 0)) // 20
            parts.append(f"drag:{bx},{by}->{tx},{ty}")
        elif act.op == "type_text":
            txt = _compact_str(str(p.get("text", "")), 24)
            parts.append(f"type:{txt}:cf={int(bool(p.get('clear_first', False)))}")
        elif act.op == "hotkey":
            keys = "+".join(sorted(str(k).strip().lower() for k in (p.get("keys") or [])))
            parts.append(f"hotkey:{keys}")
        elif act.op == "key_press":
            parts.append(f"key:{str(p.get('key', '')).strip().lower()}")
        elif act.op == "focus_window":
            parts.append(f"focus:{_compact_str(str(p.get('title', '')).lower(), 24)}")
        elif act.op == "scroll":
            dy = int(p.get("dy", 0))
            direction = 1 if dy > 0 else (-1 if dy < 0 else 0)
            parts.append(f"scroll:{int(p.get('x', 0)) // 40},{int(p.get('y', 0)) // 40},{direction}")
        else:
            parts.append(act.op)
    return "|".join(parts)


def _format_exc(exc: Exception) -> str:
    msg = str(exc).strip()
    return f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__


def _normalize_short_utterance(text: str) -> str:
    return re.sub(r"[\s。，,.!！?？、；;：:…~]+", "", text).strip().lower()


def _match_confirm_or_cancel(text: str) -> bool | None:
    """Match exact or natural spoken Chinese/English confirmation or cancellation phrases."""
    norm = _normalize_short_utterance(text)
    if not norm:
        return None
    if norm in _CANCEL_WORDS:
        return False
    if norm in _CONFIRM_WORDS:
        return True
    if len(norm) <= 40:
        if any(phrase in norm for phrase in _CANCEL_PHRASES):
            return False
        if any(phrase in norm for phrase in _CONFIRM_PHRASES):
            return True
    return None


def _max_risk(a: RiskLevel, b: RiskLevel) -> RiskLevel:
    return a if _RISK_RANK.get(a, 0) >= _RISK_RANK.get(b, 0) else b


def _supports_kwarg(fn: Any, kwarg: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    if kwarg in sig.parameters:
        return True
    return any(p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())


class OrchestratorEngine:
    """Central async state machine coordinating Voice/Text, Vision, Dual-Track LLM, TTS, and Actuator."""

    def __init__(
        self,
        *,
        config: AppConfig,
        event_bus: EventBus,
        vision: VisionPipelineProtocol,
        llm: LlmClientProtocol,
        fast_ctx: ContextManagerProtocol,
        verifier_ctx: ContextManagerProtocol,
        executor: ActionExecutorProtocol,
        trace_store: TraceStoreProtocol,
        audio: AudioCaptureProtocol | None = None,
        asr: AsrClientProtocol | None = None,
        safety_monitor: SafetyMonitorProtocol | None = None,
        tts: TtsServiceProtocol | None = None,
        thinking_distiller: ThinkingDistillerProtocol | None = None,
        window_list_provider: Callable[[], tuple[str, list[str]]] | None = None,
        max_steps_per_epoch: int | None = None,
    ) -> None:
        self._config = config
        self._bus = event_bus
        self._vision = vision
        self._audio = audio
        self._asr = asr
        self._llm = llm
        self._fast_ctx = fast_ctx
        self._verifier_ctx = verifier_ctx
        self._executor = executor
        self._safety = safety_monitor
        self._trace = trace_store
        self._tts = tts
        self._distiller: ThinkingDistillerProtocol = (
            thinking_distiller if thinking_distiller is not None else ThinkingDistiller()
        )
        self._window_list_provider = window_list_provider
        resolved_max_steps = (
            config.model.max_steps_per_epoch
            if max_steps_per_epoch is None
            else max_steps_per_epoch
        )
        self._max_steps_per_epoch = max(0, int(resolved_max_steps))

        self._state: EngineState = EngineState.IDLE
        self._input_mode: InputMode = config.ui.default_input_mode
        self._current_epoch: int = 0
        self._streaming_active: bool = False
        self._paused: bool = False
        self._loop: asyncio.AbstractEventLoop | None = None

        # Cross-thread and async cancellation primitives
        self._abort_flag = threading.Event()
        self._epoch_cancel_event: asyncio.Event | None = None
        self._step_correction_interrupt: asyncio.Event | None = None
        self._active_epoch_task: asyncio.Task[None] | None = None
        self._active_asr_tasks: set[asyncio.Task[None]] = set()
        self._verifier_tasks: set[asyncio.Task[None]] = set()
        self._tts_tasks: set[asyncio.Task[None]] = set()
        self._pending_confirm_future: asyncio.Future[bool] | None = None

        # Dual-track coordination & concurrent TTS context state (mutated on asyncio loop)
        self._pending_supervisor_notes: list[str] = []
        self._pending_spoken_context: list[str] = []
        self._spoken_history: deque[tuple[int, str]] = deque(maxlen=5)
        self._verifier_demanded_confirm: bool = False
        self._epoch_intents: dict[int, str] = {}
        self._epoch_step_counter: dict[int, int] = {}
        self._paused_resume_info: tuple[int, str, int] | None = None

        # Visual rolling state (recent click markers persist up to 15s across epochs!)
        self._filmstrip_frames: list[CapturedFrame] = []
        self._recent_clicks: deque[tuple[float, ClickMarker]] = deque(maxlen=2)
        self._last_captured_frame: CapturedFrame | None = None
        self._last_diff_mad: float = 999.0
        self._last_confidence: float = 1.0
        self._last_batch_had_risk: bool = False
        self._last_step_no_screen_change: bool = False
        self._last_step_had_failure: bool = False

        # Goal ledger & anti-hallucination / loop-guard state (mutated on asyncio loop)
        self._goal_history: deque[dict[str, str]] = deque(maxlen=3)
        self._active_goal_milestones: list[str] = []
        self._recent_step_trace: deque[str] = deque(maxlen=5)
        self._recent_action_sigs: deque[str] = deque(maxlen=6)
        self._last_applied_verifier_step: dict[int, int] = {}
        self._consecutive_empty_turns: int = 0
        self._stuck_loop_triggered: bool = False

    # ------------------------------------------------------------------
    # Properties (OrchestratorProtocol)
    # ------------------------------------------------------------------

    @property
    def state(self) -> EngineState:
        return self._state

    @property
    def current_epoch(self) -> int:
        return self._current_epoch

    @property
    def input_mode(self) -> InputMode:
        return self._input_mode

    @property
    def is_streaming(self) -> bool:
        return self._streaming_active

    @property
    def trace_store(self) -> TraceStoreProtocol:
        return self._trace

    @property
    def max_steps_per_epoch(self) -> int:
        """Maximum steps allowed per epoch (`0` means unlimited)."""
        return self._max_steps_per_epoch

    def _within_step_limit(self, step_id: int) -> bool:
        return self._max_steps_per_epoch <= 0 or step_id <= self._max_steps_per_epoch

    def update_config(self, config: AppConfig) -> None:
        """Apply live runtime configuration updates cleanly."""
        self._config = config
        self._max_steps_per_epoch = max(0, int(config.model.max_steps_per_epoch))
        for ctx in (self._fast_ctx, self._verifier_ctx):
            setter = getattr(ctx, "set_max_turns", None)
            if callable(setter):
                try:
                    setter(config.model.max_context_turns)
                except Exception:
                    logger.debug("ContextManager.set_max_turns failed", exc_info=True)
        if self._tts is not None:
            try:
                self._tts.update_config(config.tts)
            except Exception:
                logger.exception("TtsService.update_config failed")
            if not config.tts.enabled:
                self.stop_tts()

    def set_tts_enabled(self, enabled: bool) -> None:
        """Toggle concurrent TTS speech output live (used by FloatingTopBar mute pill)."""
        self._config.tts.enabled = bool(enabled)
        if self._tts is not None:
            try:
                self._tts.update_config(self._config.tts)
            except Exception:
                logger.exception("TtsService.update_config failed")
        if not enabled:
            self.stop_tts()

    def stop_tts(self) -> None:
        """Interrupt active TTS playback immediately (<10ms barge-in, thread-safe)."""
        if self._tts is not None:
            try:
                self._tts.stop_immediately()
            except Exception:
                logger.exception("TtsService.stop_immediately failed")
        self._run_on_loop(self._cancel_tts_tasks_on_loop)

    def _cancel_tts_tasks_on_loop(self) -> None:
        for task in list(self._tts_tasks):
            if not task.done():
                task.cancel()

    def _emit_thinking(self, snapshot: ThinkingSnapshot, *, record_trace: bool = False) -> None:
        self._bus.publish(ThinkingUpdateEvent(snapshot=snapshot))
        if record_trace:
            self._record_and_emit(
                TraceEvent.create(
                    epoch_id=snapshot.epoch_id,
                    step_id=snapshot.step_id,
                    kind="thinking_distilled",
                    summary=snapshot.headline or snapshot.phase,
                    payload=snapshot.to_dict(),
                )
            )

    def _emit_system_thinking(
        self,
        *,
        epoch_id: int,
        step_id: int,
        phase: ThinkingPhase,
        headline: str,
        bullets: list[str] | None = None,
        status: str = "",
        is_streaming: bool = False,
        record_trace: bool = False,
    ) -> None:
        snap = ThinkingSnapshot(
            epoch_id=epoch_id,
            step_id=step_id,
            track="system",
            phase=phase,
            headline=headline,
            bullets=list(bullets or []),
            status=status or phase,
            is_streaming=is_streaming,
        )
        self._emit_thinking(snap, record_trace=record_trace)

    def _is_spoken_duplicate(self, epoch_id: int, normalized: str) -> bool:
        for prev_epoch, prev_norm in self._spoken_history:
            if prev_epoch != epoch_id:
                continue
            if normalized == prev_norm:
                return True
            if len(normalized) >= 6 and len(prev_norm) >= 6 and (
                normalized in prev_norm or prev_norm in normalized
            ):
                return True
        return False

    def _schedule_tts(
        self,
        text: str,
        *,
        epoch_id: int,
        step_id: int,
        priority: TtsPriority = "normal",
        cancel_current: bool = False,
        record_for_context: bool = True,
        force: bool = False,
    ) -> None:
        """Fire a non-blocking concurrent TTS task without delaying desktop actions."""
        if self._tts is None or not self._config.tts.enabled:
            return
        cleaned = re.sub(r"\s+", " ", text).strip()
        if not cleaned or _PUNCT_ONLY_RE.match(cleaned):
            return

        max_chars = self._config.tts.max_chars_per_utterance
        if len(cleaned) > max_chars:
            cleaned = cleaned[:max_chars].rstrip("，,、 ") + "。"

        norm = _normalize_short_utterance(cleaned)
        if not norm:
            return
        if not force and self._is_spoken_duplicate(epoch_id, norm):
            return

        self._spoken_history.append((epoch_id, norm))
        if record_for_context and cleaned not in self._pending_spoken_context:
            self._pending_spoken_context.append(cleaned)
            if len(self._pending_spoken_context) > 3:
                self._pending_spoken_context = self._pending_spoken_context[-3:]

        should_cancel = cancel_current or priority == "urgent"
        if should_cancel:
            self._cancel_tts_tasks_on_loop()

        task = asyncio.create_task(
            self._run_tts_task(
                text=cleaned,
                epoch_id=epoch_id,
                step_id=step_id,
                priority=priority,
                cancel_current=should_cancel,
            )
        )
        self._tts_tasks.add(task)
        task.add_done_callback(self._tts_tasks.discard)

    async def _run_tts_task(
        self,
        *,
        text: str,
        epoch_id: int,
        step_id: int,
        priority: TtsPriority,
        cancel_current: bool,
    ) -> None:
        if self._tts is None or not self._config.tts.enabled:
            return
        self._bus.publish(
            TtsStateEvent(
                speaking=True,
                text=text,
                epoch_id=epoch_id,
                provider=self._config.tts.provider,
                rtt_ms=0.0,
            )
        )
        provider_used = self._config.tts.provider
        rtt_ms = 0.0
        try:
            res = await self._tts.speak(
                text,
                epoch_id=epoch_id,
                priority=priority,
                cancel_current=cancel_current,
            )
            provider_used = res.provider or provider_used
            rtt_ms = res.ttfa_ms or res.total_ms
            self._record_and_emit(
                TraceEvent.create(
                    epoch_id=epoch_id,
                    step_id=step_id,
                    kind="tts_speak",
                    summary=text,
                    latency_ms=res.total_ms,
                    ttft_ms=res.ttfa_ms,
                    payload=res.to_dict(),
                )
            )
        except asyncio.CancelledError:
            if self._tts is not None:
                try:
                    self._tts.stop_immediately()
                except Exception:
                    pass
            return
        except Exception as exc:
            logger.debug("Concurrent TTS task failed cleanly: %s", exc)
        finally:
            self._bus.publish(
                TtsStateEvent(
                    speaking=False,
                    text=text,
                    epoch_id=epoch_id,
                    provider=provider_used,
                    rtt_ms=rtt_ms,
                )
            )

    def _drain_spoken_context(self) -> str | None:
        if not self._pending_spoken_context:
            return None
        combined = "；".join(self._pending_spoken_context)
        self._pending_spoken_context.clear()
        return combined

    def _append_user_turn_compat(
        self,
        ctx: ContextManagerProtocol,
        text: str,
        *,
        bundle: VisualTurnBundle | None = None,
        primary_image: EncodedImage | None = None,
        supervisor_note: str | None = None,
        spoken_to_user: str | None = None,
    ) -> None:
        """Pass `spoken_to_user` cleanly to ContextManager while staying mock-compatible."""
        if _supports_kwarg(ctx.append_user_turn, "spoken_to_user"):
            ctx.append_user_turn(  # type: ignore[call-arg]
                text,
                bundle=bundle,
                primary_image=primary_image,
                supervisor_note=supervisor_note,
                spoken_to_user=spoken_to_user,
            )
            return
        merged_note = supervisor_note
        if spoken_to_user:
            spoken_line = f'[SPOKEN_TO_USER: "{spoken_to_user}"]'
            merged_note = f"{merged_note}\n{spoken_line}" if merged_note else spoken_line
        ctx.append_user_turn(
            text,
            bundle=bundle,
            primary_image=primary_image,
            supervisor_note=merged_note,
        )

    # ------------------------------------------------------------------
    # Internal state & trace helpers
    # ------------------------------------------------------------------

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        if self._loop is None:
            self._loop = asyncio.get_running_loop()
        return self._loop

    def _run_on_loop(self, fn: Any, *args: Any) -> None:
        """Schedule a callable onto the orchestrator's asyncio loop safely from any thread."""
        loop = self._loop
        if loop is None or loop.is_closed():
            fn(*args)
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            fn(*args)
        else:
            loop.call_soon_threadsafe(fn, *args)

    def _set_state(self, new_state: EngineState, detail: str = "") -> None:
        if self._state == new_state and not detail:
            return
        self._state = new_state
        if self._safety is not None:
            # Arm Physical Mouse Yield ONLY while actively dispatching desktop inputs!
            ai_active = new_state is EngineState.EXECUTING
            try:
                self._safety.set_ai_active(ai_active)
            except Exception:
                logger.exception("SafetyMonitor.set_ai_active failed")
        self._bus.publish(StateChangedEvent(state=new_state, detail=detail, epoch_id=self._current_epoch))

    def _record_recent_click(self, x_norm: int, y_norm: int, label: str = "") -> None:
        now = time.perf_counter()
        self._recent_clicks.append(
            (now, ClickMarker(index=1, x_norm=x_norm, y_norm=y_norm, label=label))
        )

    def _get_recent_click_markers(self, *, max_age_s: float = _RECENT_CLICK_TTL_S) -> list[ClickMarker]:
        now = time.perf_counter()
        while self._recent_clicks and (now - self._recent_clicks[0][0]) > max_age_s:
            self._recent_clicks.popleft()
        return [
            ClickMarker(index=i, x_norm=m.x_norm, y_norm=m.y_norm, label=m.label)
            for i, (_ts, m) in enumerate(self._recent_clicks, start=1)
        ]

    def _record_and_emit(self, event: TraceEvent) -> TraceEvent:
        stored = self._trace.record_event(event)
        self._bus.publish(TraceRecordedEvent(event=stored, kpis=self._trace.kpis))
        return stored

    def _resolve_confirm_future(self, approved: bool) -> None:
        fut = self._pending_confirm_future
        if fut is not None and not fut.done():
            fut.set_result(approved)

    def _cancel_current_work_on_loop(self, *, clear_notes: bool = True) -> None:
        """Cancel active epoch task, streams, and pending confirmations on loop thread."""
        self._abort_flag.set()
        if self._epoch_cancel_event is not None:
            self._epoch_cancel_event.set()
        if self._step_correction_interrupt is not None:
            self._step_correction_interrupt.set()
        self._resolve_confirm_future(False)
        if self._active_epoch_task is not None and not self._active_epoch_task.done():
            self._active_epoch_task.cancel()
        if clear_notes:
            self._pending_supervisor_notes.clear()
            self._verifier_demanded_confirm = False
            self._distiller.clear()

    def _release_stuck_inputs(self) -> None:
        """Release any Win32 mouse button or modifier key held by the actuator (idempotent)."""
        releaser = getattr(self._executor, "release_active_inputs", None)
        if callable(releaser):
            try:
                releaser()
            except Exception:
                logger.debug("ActionExecutor.release_active_inputs failed", exc_info=True)

    def _sync_context_goal_summary(
        self,
        *,
        active_epoch_id: int | None = None,
        active_goal: str = "",
    ) -> None:
        """Keep both ContextManagers' rollover goal summary up to date."""
        parts: list[str] = []
        if active_epoch_id is not None and active_goal:
            g = _compact_str(active_goal, 56)
            if self._active_goal_milestones:
                ms = "；".join(self._active_goal_milestones[-2:])
                parts.append(f'E{active_epoch_id}活跃目标="{g}" (已确认: {ms})')
            else:
                parts.append(f'E{active_epoch_id}活跃目标="{g}"')
        if self._goal_history:
            last = self._goal_history[-1]
            if str(active_epoch_id or "") != last.get("epoch"):
                parts.append(
                    f'前序E{last["epoch"]}="{last["goal"]}" [{last["status"]}]'
                )
        summary = " | ".join(parts)
        for ctx in (self._fast_ctx, self._verifier_ctx):
            setter = getattr(ctx, "set_goal_summary", None)
            if callable(setter):
                try:
                    setter(summary)
                except Exception:
                    logger.debug("ContextManager.set_goal_summary failed", exc_info=True)

    def _record_goal_outcome(self, epoch_id: int, status: str, outcome: str = "") -> None:
        """Record/update an epoch's final goal outcome in the rolling goal ledger."""
        goal = self._epoch_intents.get(epoch_id)
        if not goal:
            return
        entry = {
            "epoch": str(epoch_id),
            "goal": _compact_str(goal, 48),
            "status": _compact_str(status, 18),
            "outcome": _compact_str(outcome, 44),
        }
        updated = False
        for idx, existing in enumerate(self._goal_history):
            if existing.get("epoch") == entry["epoch"]:
                self._goal_history[idx] = entry
                updated = True
                break
        if not updated:
            self._goal_history.append(entry)
        self._sync_context_goal_summary()

    def _format_goal_context(
        self,
        *,
        epoch_id: int,
        step_id: int,
        intent_text: str,
    ) -> str:
        """Build explicit goal-check & prior-goal verification annotations for Fast-Track & Verifier."""
        lines: list[str] = []
        if step_id == 1:
            prev_entry = next(
                (item for item in reversed(self._goal_history) if item.get("epoch") != str(epoch_id)),
                None,
            )
            if prev_entry is not None:
                outcome_suffix = f" ({prev_entry['outcome']})" if prev_entry.get("outcome") else ""
                lines.append(
                    f'[PREV_GOAL: E{prev_entry["epoch"]} "{prev_entry["goal"]}" -> '
                    f'{prev_entry["status"]}{outcome_suffix}; 勿重复执行已完成旧目标]'
                )
            lines.append(
                f'[GOAL_CHECK: E{epoch_id} 新指令="{_compact_str(intent_text, 64)}" | '
                "先核对是否仅为问候/状态询问/确认（是则仅用say回复、actions=[]、done=true，严禁点击前台软件）；"
                "若缺少明确操作对象则调用ask_user，严禁编造网址或搜索词]"
            )
        else:
            limit_txt = "∞" if self._max_steps_per_epoch <= 0 else str(self._max_steps_per_epoch)
            parts = [f'E{epoch_id} Step {step_id}/{limit_txt}', f'目标="{_compact_str(intent_text, 56)}"']
            if self._active_goal_milestones:
                parts.append("已验证进度: " + " → ".join(self._active_goal_milestones[-3:]))
            if self._recent_step_trace:
                parts.append("近期步骤: " + " | ".join(self._recent_step_trace))
            lines.append("[GOAL_CHECK: " + " | ".join(parts) + "]")
        return "\n" + "\n".join(lines) if lines else ""

    def _begin_new_epoch(self, *, reason: str) -> tuple[int, asyncio.Event]:
        self._ensure_loop()
        self.stop_tts()
        prev_epoch = self._current_epoch
        if prev_epoch > 0 and prev_epoch in self._epoch_intents:
            already_recorded = any(item.get("epoch") == str(prev_epoch) for item in self._goal_history)
            if not already_recorded:
                self._record_goal_outcome(prev_epoch, "已切换新指令", reason)
        self._cancel_current_work_on_loop(clear_notes=True)
        self._release_stuck_inputs()
        self._paused = False
        self._paused_resume_info = None
        self._abort_flag.clear()
        self._current_epoch += 1
        epoch_id = self._current_epoch
        cancel_event = asyncio.Event()
        self._epoch_cancel_event = cancel_event
        self._step_correction_interrupt = asyncio.Event()
        self._filmstrip_frames = []
        self._epoch_step_counter[epoch_id] = 0
        self._active_goal_milestones.clear()
        self._recent_step_trace.clear()
        self._recent_action_sigs.clear()
        self._consecutive_empty_turns = 0
        self._stuck_loop_triggered = False
        self._last_batch_had_risk = False
        self._last_step_no_screen_change = False
        self._last_step_had_failure = False
        self._record_and_emit(
            TraceEvent.create(
                epoch_id=epoch_id,
                step_id=0,
                kind="state_change",
                summary=f"开始新指令轮次 #{epoch_id} ({reason})",
                payload={"reason": reason},
            )
        )
        return epoch_id, cancel_event

    # ------------------------------------------------------------------
    # Lifecycle (start / stop streaming mode)
    # ------------------------------------------------------------------

    async def start_streaming_mode(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._paused = False
        self._abort_flag.clear()
        self._streaming_active = True

        # 1. Warm up shared HTTP/2 pool (non-fatal if offline or no key yet)
        try:
            warmup_ms = await self._llm.warmup()
            self._record_and_emit(
                TraceEvent.create(
                    epoch_id=self._current_epoch,
                    step_id=0,
                    kind="state_change",
                    summary=f"HTTP/2 连接预热完成 ({warmup_ms:.0f}ms)",
                    latency_ms=warmup_ms,
                )
            )
        except Exception as exc:
            logger.warning("LLM HTTP/2 warmup skipped/failed: %s", exc)
            self._bus.publish(
                WarningBannerEvent(message=f"DeepSeek 连接预热失败: {exc}", severity="warning")
            )

        # 2. Start global safety hooks (Ctrl+Shift+F12, double-Esc, Mouse Yield)
        if self._safety is not None:
            try:
                status = self._safety.start(
                    on_emergency_stop=lambda r="user_hotkey": self.emergency_stop(r),
                    on_toggle_stream=lambda: self._bus.publish(ToggleStreamingEvent()),
                    on_physical_mouse_yield=self._on_physical_mouse_yield,
                )
                self._record_and_emit(
                    TraceEvent.create(
                        epoch_id=self._current_epoch,
                        step_id=0,
                        kind="state_change",
                        summary="全局安全守护已启动",
                        payload={"safety_hooks": status},
                    )
                )
            except Exception as exc:
                logger.warning("SafetyMonitor start failed: %s", exc)
                self._bus.publish(WarningBannerEvent(message=f"安全热键启动失败: {exc}", severity="warning"))

        # 3. Start mic capture if Voice mode and microphone available
        self._sync_audio_capture_state()
        self._set_state(EngineState.IDLE, "流式模式已就绪")

    async def stop_streaming_mode(self) -> None:
        self._streaming_active = False
        self.stop_tts()
        self._cancel_current_work_on_loop(clear_notes=True)
        self._release_stuck_inputs()
        if self._audio is not None:
            try:
                self._audio.stop()
            except Exception:
                logger.exception("Audio stop failed")
        if self._safety is not None:
            try:
                self._safety.stop()
            except Exception:
                logger.exception("SafetyMonitor stop failed")
        for task in list(self._active_asr_tasks) + list(self._verifier_tasks):
            if not task.done():
                task.cancel()
        self._set_state(EngineState.IDLE, "已退出流式模式")

    def _sync_audio_capture_state(self) -> None:
        if self._audio is None:
            return
        if self._streaming_active and self._input_mode is InputMode.VOICE:
            try:
                started = self._audio.start(
                    on_speech_start=self._on_audio_speech_start,
                    on_interim_audio=self._on_audio_interim,
                    on_final_audio=self._on_audio_final,
                    on_level=self._on_audio_level,
                )
                if not started:
                    self._bus.publish(
                        WarningBannerEvent(
                            message="未检测到可用麦克风，已保留直接文字输入模式",
                            severity="info",
                        )
                    )
            except Exception as exc:
                logger.warning("Audio start failed: %s", exc)
                self._bus.publish(
                    WarningBannerEvent(message=f"麦克风启动失败: {exc}", severity="warning")
                )
        else:
            try:
                self._audio.stop()
            except Exception:
                logger.exception("Audio stop failed")

    # ------------------------------------------------------------------
    # Audio Thread Callbacks (thread-safe bridge into asyncio loop)
    # ------------------------------------------------------------------

    def _on_audio_speech_start(self) -> None:
        # Do NOT kill TTS on a tiny ambient noise blip; barge-in happens on PTT press
        # or once speculative ASR confirms real non-empty speech!
        self._run_on_loop(self._handle_speech_start_on_loop)

    def _handle_speech_start_on_loop(self) -> None:
        if not self._streaming_active or self._paused:
            return
        if self._state is EngineState.IDLE:
            self._set_state(EngineState.LISTENING, "正在聆听...")
            self._emit_system_thinking(
                epoch_id=self._current_epoch,
                step_id=0,
                phase="listening",
                headline="正在聆听您的语音指令…",
                is_streaming=True,
            )

    def _on_audio_level(self, *args: Any) -> None:
        # Defensive support for both (rms, rms_norm, is_speech) and (rms_norm, is_speech)
        if len(args) == 3:
            rms, rms_norm, is_speech = float(args[0]), float(args[1]), bool(args[2])
        elif len(args) == 2:
            rms_norm, is_speech = float(args[0]), bool(args[1])
            rms = rms_norm * 1000.0
        else:
            return
        self._bus.publish(AudioLevelEvent(rms=rms, rms_norm=max(0.0, min(1.0, rms_norm)), is_speech=is_speech))

    def _on_audio_interim(self, pcm16_bytes: bytes, duration_ms: float | None = None) -> None:
        duration_s = (duration_ms / 1000.0) if duration_ms is not None else None
        self._run_on_loop(self._spawn_interim_asr, pcm16_bytes, duration_s)

    def _on_audio_final(self, pcm16_bytes: bytes, duration_ms: float | None = None) -> None:
        duration_s = (duration_ms / 1000.0) if duration_ms is not None else None
        self._run_on_loop(self._spawn_final_voice_turn, pcm16_bytes, duration_s)

    def _spawn_interim_asr(self, pcm16_bytes: bytes, duration_s: float | None) -> None:
        if (
            not self._streaming_active
            or self._paused
            or not self._config.audio.enable_interim_asr
            or self._asr is None
            or not pcm16_bytes
        ):
            return
        if self._state in (EngineState.AWAITING_CONFIRM, EngineState.EXECUTING):
            return
        task = asyncio.create_task(self._handle_interim_audio(pcm16_bytes, duration_s))
        self._active_asr_tasks.add(task)
        task.add_done_callback(self._active_asr_tasks.discard)

    def _spawn_final_voice_turn(self, pcm16_bytes: bytes, duration_s: float | None) -> None:
        if not self._streaming_active or self._asr is None or not pcm16_bytes:
            return
        task = asyncio.create_task(self.handle_final_audio(pcm16_bytes, duration_s=duration_s))
        self._active_asr_tasks.add(task)
        task.add_done_callback(self._active_asr_tasks.discard)

    async def _handle_interim_audio(self, pcm16_bytes: bytes, duration_s: float | None) -> None:
        if self._asr is None:
            return
        try:
            res = await self._asr.transcribe_pcm16(
                pcm16_bytes,
                sample_rate=self._config.audio.sample_rate,
                is_final=False,
            )
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.debug("Interim ASR error ignored: %s", exc)
            return

        cleaned = res.text.strip()
        if not cleaned or _PUNCT_ONLY_RE.match(cleaned):
            return
        # Interim transcript ONLY updates live subtitle — NEVER executes desktop mutations!
        self._bus.publish(
            TranscriptEvent(
                text=cleaned,
                is_final=False,
                epoch_id=self._current_epoch,
                rtt_ms=res.rtt_ms,
            )
        )
        self._record_and_emit(
            TraceEvent.create(
                epoch_id=self._current_epoch,
                step_id=0,
                kind="user_voice_interim",
                summary=cleaned,
                latency_ms=res.rtt_ms,
                payload={"duration_s": duration_s or (res.audio_duration_ms / 1000.0)},
            )
        )

    async def handle_final_audio(
        self,
        pcm16_bytes: bytes,
        *,
        duration_s: float | None = None,
    ) -> int:
        """Process a finalized voice utterance with NON-PREEMPTIVE speculative ASR + pre-capture.

        NEVER cancels active Fast/Verifier tasks, increments `_current_epoch`, or stops TTS
        before ASR returns genuine non-empty text (preventing ambient noise from killing work!).
        """
        self._loop = asyncio.get_running_loop()
        if self._asr is None or not pcm16_bytes:
            return self._current_epoch

        # Voice confirmation shortcut while in AWAITING_CONFIRM (never preempts epoch!)
        if self._pending_confirm_future is not None and not self._pending_confirm_future.done():
            try:
                res = await self._asr.transcribe_pcm16(
                    pcm16_bytes,
                    sample_rate=self._config.audio.sample_rate,
                    is_final=True,
                )
            except asyncio.CancelledError:
                return self._current_epoch
            except Exception as exc:
                err_txt = _format_exc(exc)
                self._record_and_emit(
                    TraceEvent.create(
                        epoch_id=self._current_epoch,
                        step_id=0,
                        kind="error",
                        summary=f"语音确认识别失败: {err_txt}",
                        payload={"error": err_txt},
                    )
                )
                return self._current_epoch
            cleaned_confirm = res.text.strip()
            if res.error or not cleaned_confirm or _PUNCT_ONLY_RE.match(cleaned_confirm):
                self._record_and_emit(
                    TraceEvent.create(
                        epoch_id=self._current_epoch,
                        step_id=0,
                        kind="asr_call",
                        summary="(空识别结果 - 已忽略噪音)",
                        latency_ms=res.rtt_ms,
                        payload={"ignored_noise": True, "error": res.error},
                    )
                )
                return self._current_epoch
            decision = _match_confirm_or_cancel(cleaned_confirm)
            if decision is True:
                self._bus.publish(
                    TranscriptEvent(text=cleaned_confirm, is_final=True, epoch_id=self._current_epoch, rtt_ms=res.rtt_ms)
                )
                self.confirm_pending_action(True)
                return self._current_epoch
            if decision is False:
                self._bus.publish(
                    TranscriptEvent(text=cleaned_confirm, is_final=True, epoch_id=self._current_epoch, rtt_ms=res.rtt_ms)
                )
                self.confirm_pending_action(False)
                return self._current_epoch
            # Genuine new voice command while waiting confirm -> capture & promote below!
            frames_dir = self._trace.session_dir / "frames"
            recent_markers = self._get_recent_click_markers()
            cap_tuple = await asyncio.to_thread(
                self._vision.capture_single,
                click_markers=recent_markers,
                save_dir=frames_dir,
                step_tag=f"e{self._current_epoch + 1}_s1_pre",
            )
            return self._promote_voice_transcript(
                cleaned=cleaned_confirm,
                asr_res=res,
                cap_tuple=cap_tuple,
                duration_s=duration_s,
            )

        # Speculative parallel ASR + pre-capture WITHOUT interrupting any running epoch or TTS!
        was_idle_or_listening = self._state in (EngineState.IDLE, EngineState.LISTENING)
        if was_idle_or_listening:
            self._set_state(EngineState.TRANSCRIBING, "语音识别 + 同步截屏...")

        frames_dir = self._trace.session_dir / "frames"
        recent_markers = self._get_recent_click_markers()
        spec_tag = f"spec_{int(time.time() * 1000) % 1000000}"
        asr_coro = self._asr.transcribe_pcm16(
            pcm16_bytes,
            sample_rate=self._config.audio.sample_rate,
            is_final=True,
        )
        capture_coro = asyncio.to_thread(
            self._vision.capture_single,
            click_markers=recent_markers,
            save_dir=frames_dir,
            step_tag=spec_tag,
        )

        try:
            asr_res, cap_tuple = await asyncio.gather(asr_coro, capture_coro)
        except asyncio.CancelledError:
            if was_idle_or_listening and self._state is EngineState.TRANSCRIBING:
                self._set_state(EngineState.IDLE)
            return self._current_epoch
        except Exception as exc:
            err_txt = _format_exc(exc)
            self._record_and_emit(
                TraceEvent.create(
                    epoch_id=self._current_epoch,
                    step_id=0,
                    kind="error",
                    summary=f"语音识别或预截屏失败: {err_txt}",
                    payload={"error": err_txt},
                )
            )
            self._bus.publish(WarningBannerEvent(message=f"语音识别失败: {err_txt}", severity="error"))
            if was_idle_or_listening and self._state is EngineState.TRANSCRIBING:
                self._set_state(EngineState.IDLE)
            return self._current_epoch

        cleaned = asr_res.text.strip()
        if asr_res.error or not cleaned or _PUNCT_ONLY_RE.match(cleaned):
            self._record_and_emit(
                TraceEvent.create(
                    epoch_id=self._current_epoch,
                    step_id=0,
                    kind="asr_call",
                    summary=f"(ASR 错误: {asr_res.error})" if asr_res.error else "(空识别结果 - 已忽略噪音)",
                    latency_ms=asr_res.rtt_ms,
                    payload={
                        "audio_duration_ms": asr_res.audio_duration_ms
                        or (duration_s * 1000.0 if duration_s else 0.0),
                        "request_id": asr_res.request_id,
                        "error": asr_res.error,
                        "ignored_noise": not bool(asr_res.error),
                    },
                )
            )
            if asr_res.error:
                self._bus.publish(WarningBannerEvent(message=f"ASR 错误: {asr_res.error}", severity="error"))
            if was_idle_or_listening and self._state is EngineState.TRANSCRIBING:
                self._set_state(EngineState.IDLE)
            return self._current_epoch

        return self._promote_voice_transcript(
            cleaned=cleaned,
            asr_res=asr_res,
            cap_tuple=cap_tuple,
            duration_s=duration_s,
        )

    def _promote_voice_transcript(
        self,
        *,
        cleaned: str,
        asr_res: Any,
        cap_tuple: tuple[EncodedImage, CapturedFrame],
        duration_s: float | None,
    ) -> int:
        """Promote verified non-empty ASR text into a new epoch (preempting prior work & TTS)."""
        epoch_id, cancel_event = self._begin_new_epoch(reason="voice_final")
        self._record_and_emit(
            TraceEvent.create(
                epoch_id=epoch_id,
                step_id=0,
                kind="asr_call",
                summary=cleaned,
                latency_ms=asr_res.rtt_ms,
                payload={
                    "audio_duration_ms": asr_res.audio_duration_ms
                    or (duration_s * 1000.0 if duration_s else 0.0),
                    "request_id": asr_res.request_id,
                    "error": asr_res.error,
                    "parallel_precapture_ms": round(cap_tuple[0].capture_ms + cap_tuple[0].encode_ms, 2),
                },
            )
        )
        self._bus.publish(
            TranscriptEvent(text=cleaned, is_final=True, epoch_id=epoch_id, rtt_ms=asr_res.rtt_ms)
        )
        self._record_and_emit(
            TraceEvent.create(
                epoch_id=epoch_id,
                step_id=0,
                kind="user_voice_final",
                summary=cleaned,
                latency_ms=asr_res.rtt_ms,
            )
        )
        self._epoch_intents[epoch_id] = cleaned
        self._active_epoch_task = asyncio.create_task(
            self._run_epoch_loop(
                epoch_id=epoch_id,
                intent_text=cleaned,
                cancel_event=cancel_event,
                initial_visual=cap_tuple,
            )
        )
        return epoch_id

    # ------------------------------------------------------------------
    # Direct Text Input (OrchestratorProtocol)
    # ------------------------------------------------------------------

    async def submit_text_intent(self, text: str, *, prev_hwnd: int | None = None) -> int:
        self._loop = asyncio.get_running_loop()
        cleaned = text.strip()
        if not cleaned:
            return self._current_epoch

        # Allow typing "确认" / "取消" while in AWAITING_CONFIRM
        if self._pending_confirm_future is not None and not self._pending_confirm_future.done():
            decision = _match_confirm_or_cancel(cleaned)
            if decision is True:
                self.confirm_pending_action(True)
                return self._current_epoch
            if decision is False:
                self.confirm_pending_action(False)
                return self._current_epoch

        epoch_id, cancel_event = self._begin_new_epoch(reason="user_text")
        self._epoch_intents[epoch_id] = cleaned
        self._bus.publish(TranscriptEvent(text=cleaned, is_final=True, epoch_id=epoch_id, rtt_ms=0.0))
        self._record_and_emit(
            TraceEvent.create(
                epoch_id=epoch_id,
                step_id=0,
                kind="user_text",
                summary=cleaned,
                payload={"prev_hwnd": prev_hwnd},
            )
        )

        self._active_epoch_task = asyncio.create_task(
            self._run_epoch_loop(
                epoch_id=epoch_id,
                intent_text=cleaned,
                cancel_event=cancel_event,
                initial_visual=None,
            )
        )
        return epoch_id

    # ------------------------------------------------------------------
    # Core Dual-Track Execution & Adaptive Burst Loop
    # ------------------------------------------------------------------

    async def _run_epoch_loop(
        self,
        *,
        epoch_id: int,
        intent_text: str,
        cancel_event: asyncio.Event,
        initial_visual: tuple[EncodedImage, CapturedFrame] | None = None,
        start_step: int = 1,
        is_correction_recovery: bool = False,
    ) -> None:
        frames_dir = self._trace.session_dir / "frames"
        next_bundle: VisualTurnBundle | None = None
        next_primary_img: EncodedImage | None = None
        last_exec_summary = "correction_recovery" if is_correction_recovery else ""

        self._sync_context_goal_summary(active_epoch_id=epoch_id, active_goal=intent_text)

        try:
            step_id = start_step - 1
            while True:
                step_id += 1
                if not self._within_step_limit(step_id):
                    break
                if epoch_id != self._current_epoch or cancel_event.is_set() or self._paused:
                    return
                self._epoch_step_counter[epoch_id] = step_id

                # 1. Obtain visual payload for this step
                if step_id == start_step and initial_visual is not None:
                    primary_img, raw_frame = initial_visual
                    bundle = VisualTurnBundle(primary_frame=primary_img)
                    self._last_captured_frame = raw_frame
                elif next_bundle is not None:
                    bundle = next_bundle
                    primary_img = bundle.primary_frame
                    next_bundle = None
                elif next_primary_img is not None:
                    primary_img = next_primary_img
                    bundle = VisualTurnBundle(primary_frame=primary_img)
                    next_primary_img = None
                else:
                    primary_img, raw_frame = await asyncio.to_thread(
                        self._vision.capture_single,
                        click_markers=self._get_recent_click_markers(),
                        save_dir=frames_dir,
                        step_tag=f"e{epoch_id}_s{step_id}",
                    )
                    bundle = VisualTurnBundle(primary_frame=primary_img)
                    self._last_captured_frame = raw_frame

                if epoch_id != self._current_epoch or cancel_event.is_set() or self._paused:
                    return

                # Ensure primary frame & burst collage are saved in session frames/
                primary_path = primary_img.saved_path
                if primary_path is None:
                    primary_path = str(
                        self._trace.save_image_bytes(
                            primary_img.jpeg_bytes, f"e{epoch_id}_s{step_id}_primary.jpg"
                        )
                    )
                burst_path: str | None = None
                if bundle.burst_collage is not None:
                    burst_path = bundle.burst_collage.saved_path
                    if burst_path is None:
                        burst_path = str(
                            self._trace.save_image_bytes(
                                bundle.burst_collage.jpeg_bytes, f"e{epoch_id}_s{step_id}_burst.jpg"
                            )
                        )

                # Update local rolling 1..9 filmstrip for Trace Inspector (never mutates API prefix!)
                filmstrip_path = bundle.filmstrip_path
                if self._last_captured_frame is not None:
                    self._filmstrip_frames.append(self._last_captured_frame)
                    if len(self._filmstrip_frames) > 9:
                        self._filmstrip_frames = self._filmstrip_frames[-9:]
                    if filmstrip_path is None:
                        fs_target = frames_dir / f"e{epoch_id}_s{step_id}_filmstrip.jpg"
                        fs_img = await asyncio.to_thread(
                            self._vision.build_filmstrip,
                            list(self._filmstrip_frames),
                            out_path=fs_target,
                        )
                        if fs_img is not None:
                            filmstrip_path = fs_img.saved_path or str(fs_target)

                self._record_and_emit(
                    TraceEvent.create(
                        epoch_id=epoch_id,
                        step_id=step_id,
                        kind="capture_collage",
                        summary=(
                            f"截图 {primary_img.width}x{primary_img.height}"
                            + (
                                f" + 拼图 {bundle.burst_collage.frame_count}帧"
                                if bundle.burst_collage is not None
                                else ""
                            )
                        ),
                        latency_ms=primary_img.capture_ms + primary_img.encode_ms,
                        image_path=primary_path,
                        burst_collage_path=burst_path,
                        filmstrip_path=filmstrip_path,
                        payload={
                            "primary": primary_img.to_metadata_dict(),
                            "burst": bundle.burst_collage.to_metadata_dict()
                            if bundle.burst_collage
                            else None,
                            "diff_mad": round(bundle.diff_mad, 3),
                            "frames_sampled": bundle.frames_sampled,
                            "frames_kept": bundle.frames_kept,
                        },
                    )
                )

                # 2. Build append-only Fast-Track user turn (+ Goal Ledger, Windows context, Supervisor notes & [SPOKEN_TO_USER])
                supervisor_note = self._drain_supervisor_notes()
                spoken_context = self._drain_spoken_context()
                win_ctx = await asyncio.to_thread(self._format_windows_context)
                goal_ctx = self._format_goal_context(
                    epoch_id=epoch_id,
                    step_id=step_id,
                    intent_text=intent_text,
                )
                if step_id == 1:
                    user_text = f"用户指令: {intent_text}{goal_ctx}{win_ctx}"
                else:
                    user_text = (
                        f"[Step {step_id} | 原指令: {intent_text} | 上步执行: {last_exec_summary}]"
                        f"{goal_ctx}{win_ctx}"
                    )

                self._append_user_turn_compat(
                    self._fast_ctx,
                    user_text,
                    bundle=bundle,
                    primary_image=primary_img,
                    supervisor_note=supervisor_note,
                    spoken_to_user=spoken_context,
                )

                # Emit immediate distilled thinking start snapshot for Glass HUD
                self._emit_thinking(
                    self._distiller.on_fast_start(
                        epoch_id=epoch_id,
                        step_id=step_id,
                        intent=intent_text,
                    ),
                    record_trace=False,
                )

                # 3. Selective Parallel Background Verifier on separate `verifier_ctx`:
                # Runs on step 1, every `verifier_every_k_steps`, plus on no-screen-change / failure / risk / stuck loop!
                verify_every_k = max(1, int(getattr(self._config.model, "verifier_every_k_steps", 3)))
                periodic_verify = step_id > 1 and (step_id % verify_every_k == 0)
                should_verify = (
                    step_id == 1
                    or periodic_verify
                    or self._last_step_no_screen_change
                    or self._last_step_had_failure
                    or self._last_batch_had_risk
                    or self._stuck_loop_triggered
                )
                self._stuck_loop_triggered = False
                if should_verify:
                    verifier_prompt_text = (
                        f"用户原始指令: {intent_text}\n"
                        f"当前轮次: epoch={epoch_id}, step={step_id}\n"
                        f"上步执行摘要: {last_exec_summary or '首次执行'}{goal_ctx}{win_ctx}"
                    )
                    self._append_user_turn_compat(
                        self._verifier_ctx,
                        verifier_prompt_text,
                        bundle=bundle,
                        primary_image=primary_img,
                        spoken_to_user=spoken_context,
                    )
                    v_messages = self._verifier_ctx.build_messages()
                    v_task = asyncio.create_task(
                        self._run_background_verifier(
                            epoch_id=epoch_id,
                            step_id=step_id,
                            messages=v_messages,
                            cancel_event=cancel_event,
                        )
                    )
                    self._verifier_tasks.add(v_task)
                    v_task.add_done_callback(self._verifier_tasks.discard)

                # 4. Stream Fast-Track & execute actions mid-stream via Producer-Consumer Queue!
                self._set_state(EngineState.FAST_STREAMING, f"思考执行中 (Step {step_id})...")
                step_interrupt = asyncio.Event()
                self._step_correction_interrupt = step_interrupt

                (
                    fast_resp,
                    executed_results,
                    step_click_markers,
                    explicit_done,
                    asked_user,
                    rejected_by_safety,
                ) = await self._execute_fast_step(
                    epoch_id=epoch_id,
                    step_id=step_id,
                    cancel_event=cancel_event,
                    step_interrupt=step_interrupt,
                    image_size=(primary_img.width, primary_img.height),
                )

                if epoch_id != self._current_epoch or cancel_event.is_set():
                    return

                self._last_confidence = fast_resp.confidence
                self._last_batch_had_risk = any(a.risk != "safe" for a in fast_resp.actions)
                self._last_step_had_failure = any(not r.ok for r in executed_results)
                self._fast_ctx.append_assistant_turn(fast_resp.raw_text)

                # Distill Fast-Track thought/actions for Glass HUD + fallback TTS if mid-stream didn't trigger
                self._emit_thinking(
                    self._distiller.on_fast_response(fast_resp),
                    record_trace=True,
                )
                if fast_resp.say and self._config.tts.speak_fast_say and not rejected_by_safety:
                    self._schedule_tts(
                        fast_resp.say,
                        epoch_id=epoch_id,
                        step_id=step_id,
                        priority="fast",
                        cancel_current=False,
                        record_for_context=True,
                    )

                self._record_and_emit(
                    TraceEvent.create(
                        epoch_id=epoch_id,
                        step_id=step_id,
                        kind="fast_track_call",
                        summary=fast_resp.say or f"执行 {len(fast_resp.actions)} 个动作",
                        latency_ms=fast_resp.total_ms,
                        ttft_ms=fast_resp.ttft_ms,
                        usage=fast_resp.usage,
                        image_path=primary_path,
                        burst_collage_path=burst_path,
                        filmstrip_path=filmstrip_path,
                        payload={
                            "say": fast_resp.say,
                            "thought": fast_resp.thought,
                            "done": fast_resp.done,
                            "confidence": fast_resp.confidence,
                            "wait_hint_ms": fast_resp.wait_hint_ms,
                            "first_action_ms": round(fast_resp.first_action_ms, 2),
                            "action_count": len(fast_resp.actions),
                            "actions": [a.to_dict() for a in fast_resp.actions],
                            "raw_text": fast_resp.raw_text,
                        },
                    )
                )

                if rejected_by_safety:
                    self._record_goal_outcome(epoch_id, "高危已取消", "用户取消高危操作")
                    self._set_state(EngineState.IDLE, "高危操作已取消")
                    return

                if self._paused:
                    self._paused_resume_info = (epoch_id, intent_text, step_id + 1)
                    return

                # Summarize executed actions for next step's append-only prompt & goal trace
                if executed_results:
                    last_exec_summary = ", ".join(
                        f"{r.action.op}({'OK' if r.ok else r.error or 'ERR'})"
                        for r in executed_results
                    )
                else:
                    last_exec_summary = "no_actions"
                self._recent_step_trace.append(f"S{step_id}:{_compact_str(last_exec_summary, 36)}")

                # Stuck-loop detector: catch repeated identical clicks/Ctrl+A cycles across 3 steps
                step_sig = _action_step_signature(fast_resp.actions)
                if step_sig:
                    self._recent_action_sigs.append(step_sig)
                    if (
                        len(self._recent_action_sigs) >= _STUCK_LOOP_REPEAT_THRESHOLD
                        and len(set(list(self._recent_action_sigs)[-_STUCK_LOOP_REPEAT_THRESHOLD:])) == 1
                    ):
                        self._stuck_loop_triggered = True
                        stuck_note = (
                            f"[STUCK_LOOP_DETECTED: 连续 {_STUCK_LOOP_REPEAT_THRESHOLD} 步重复相同动作"
                            f"({step_sig}) 仍未推进目标！严禁继续重复点击同一位置或再发 Ctrl+A；"
                            "请重新核对目标与当前屏幕，改用 focus_window / 其他控件，或调用 ask_user 向用户确认。]"
                        )
                        self._pending_supervisor_notes = [
                            n for n in self._pending_supervisor_notes if not n.startswith("[STUCK_LOOP_DETECTED:")
                        ]
                        self._pending_supervisor_notes.append(stuck_note)
                        self._record_and_emit(
                            TraceEvent.create(
                                epoch_id=epoch_id,
                                step_id=step_id,
                                kind="supervisor_sync",
                                summary=f"检测到连续重复操作循环: {step_sig[:48]}",
                                payload={"stuck_loop": True, "signature": step_sig},
                            )
                        )
                else:
                    self._recent_action_sigs.clear()

                # Track consecutive empty non-done turns (prevents AI spinning on verbal questions)
                if not fast_resp.actions and not explicit_done and not asked_user and not fast_resp.done:
                    self._consecutive_empty_turns += 1
                else:
                    self._consecutive_empty_turns = 0

                # If Verifier issued `correct` mid-step, force fresh live screenshot & continue even if done=True!
                if step_interrupt.is_set() or self._has_pending_correction():
                    next_primary_img = None
                    next_bundle = None
                    continue

                if fast_resp.done or explicit_done or asked_user:
                    goal_status = "待用户澄清" if asked_user else "已完成"
                    self._record_goal_outcome(epoch_id, goal_status, fast_resp.say or "任务完成")
                    self._set_state(EngineState.IDLE, fast_resp.say or "任务完成")
                    return

                if self._consecutive_empty_turns >= _CONSECUTIVE_EMPTY_TURN_LIMIT:
                    self._record_goal_outcome(epoch_id, "已完成", fast_resp.say or "连续空动作自动结束")
                    self._set_state(EngineState.IDLE, fast_resp.say or "暂无可执行动作，已待命")
                    return

                # 5. Adaptive post-action burst capture before next Fast-Track turn
                self._set_state(EngineState.BURST_CAPTURING, "观察界面变化...")
                max_window = max(
                    self._config.vision.burst_max_window_ms,
                    min(3000, fast_resp.wait_hint_ms),
                )
                burst_markers = step_click_markers or self._get_recent_click_markers()
                burst_kwargs: dict[str, Any] = {
                    "click_markers": burst_markers,
                    "max_frames": self._config.vision.burst_max_frames,
                    "interval_ms": self._config.vision.burst_probe_interval_ms,
                    "max_window_ms": max_window,
                    "abort_event": cancel_event,
                    "save_dir": frames_dir,
                    "step_tag": f"e{epoch_id}_s{step_id + 1}",
                }
                if _supports_kwarg(self._vision.capture_adaptive_burst, "wait_hint_ms"):
                    burst_kwargs["wait_hint_ms"] = fast_resp.wait_hint_ms
                burst_bundle, latest_frame = await self._vision.capture_adaptive_burst(
                    self._last_captured_frame,
                    **burst_kwargs,
                )
                if epoch_id != self._current_epoch or cancel_event.is_set():
                    return
                if self._paused:
                    self._paused_resume_info = (epoch_id, intent_text, step_id + 1)
                    return

                self._last_captured_frame = latest_frame
                self._last_diff_mad = burst_bundle.diff_mad
                step_had_trigger = any(
                    r.action.op in ("click", "double_click", "hotkey") and r.ok
                    for r in executed_results
                )
                if step_had_trigger and burst_bundle.diff_mad < 1.0:
                    self._last_step_no_screen_change = True
                    self._pending_supervisor_notes.append(
                        f"[NO_SCREEN_CHANGE_AFTER_CLICK: 刚刚操作后画面几乎无变化"
                        f"(diff_mad={burst_bundle.diff_mad:.2f})，可能未点中目标或窗口未激活；"
                        "请检查上次红点标记，立即微调坐标重试，不要插入长wait！]"
                    )
                else:
                    self._last_step_no_screen_change = False
                next_bundle = burst_bundle

            # Max steps per epoch reached cleanly
            self._record_goal_outcome(epoch_id, "达步数上限", f"已执行 {self._max_steps_per_epoch} 步")
            self._bus.publish(
                WarningBannerEvent(
                    message=f"已达到单次任务最大步数 ({self._max_steps_per_epoch})，可在设置中调整上限后继续",
                    severity="warning",
                )
            )
            self._set_state(EngineState.IDLE, "达到最大步数上限")
        except asyncio.CancelledError:
            return
        except Exception as exc:
            err_txt = _format_exc(exc)
            logger.exception("Epoch %d loop failed: %s", epoch_id, err_txt)
            self._record_and_emit(
                TraceEvent.create(
                    epoch_id=epoch_id,
                    step_id=self._epoch_step_counter.get(epoch_id, 0),
                    kind="error",
                    summary=f"执行循环异常: {err_txt}",
                    payload={"error": err_txt},
                )
            )
            self._bus.publish(WarningBannerEvent(message=f"执行异常: {err_txt}", severity="error"))
            if epoch_id == self._current_epoch:
                self._set_state(EngineState.ERROR, err_txt)

    async def _execute_fast_step(
        self,
        *,
        epoch_id: int,
        step_id: int,
        cancel_event: asyncio.Event,
        step_interrupt: asyncio.Event,
        image_size: tuple[int, int] | None = None,
    ) -> tuple[FastTrackResponse, list[ActionResult], list[ClickMarker], bool, bool, bool]:
        """Run Fast-Track streaming concurrently with a non-blocking action consumer queue."""
        action_queue: asyncio.Queue[ActionSpec | None] = asyncio.Queue()
        stream_finished = asyncio.Event()
        streamed_count = 0
        enqueued_count = 0
        dequeued_count = 0
        executed_results: list[ActionResult] = []
        step_click_markers: list[ClickMarker] = []
        explicit_done = False
        asked_user = False
        rejected_by_safety = False
        had_real_action = False

        async def _on_action_ready(action: ActionSpec) -> None:
            nonlocal streamed_count, enqueued_count
            streamed_count += 1
            enqueued_count += 1
            action_queue.put_nowait(action)

        async def _action_consumer() -> None:
            nonlocal explicit_done, asked_user, rejected_by_safety, had_real_action, dequeued_count
            prev_hotkey_was_ctrl_a = False
            while True:
                act = await action_queue.get()
                if act is None:
                    return
                dequeued_count += 1
                if (
                    epoch_id != self._current_epoch
                    or cancel_event.is_set()
                    or self._abort_flag.is_set()
                    or (step_interrupt.is_set() and had_real_action)
                    or self._paused
                ):
                    continue

                # Guard against redundant Ctrl+A + type_text(clear_first=True) in the same batch
                if (
                    act.op == "type_text"
                    and bool(act.params.get("clear_first", False))
                    and prev_hotkey_was_ctrl_a
                ):
                    act = ActionSpec(
                        op=act.op,
                        params={**act.params, "clear_first": False},
                        risk=act.risk,
                        label=act.label,
                        index=act.index,
                    )

                # Clamp or strip redundant long `wait` actions — BURST_CAPTURING starts immediately!
                if act.op == "wait":
                    if had_real_action and not stream_finished.is_set() and dequeued_count == enqueued_count:
                        try:
                            await asyncio.wait_for(stream_finished.wait(), timeout=0.05)
                        except TimeoutError:
                            pass
                    if had_real_action and stream_finished.is_set() and dequeued_count == enqueued_count:
                        self._record_and_emit(
                            TraceEvent.create(
                                epoch_id=epoch_id,
                                step_id=step_id,
                                kind="action_exec",
                                summary="wait SKIPPED (已由自动连拍接管)",
                                latency_ms=0.0,
                                payload={"action": act.to_dict(), "ok": True, "skipped_trailing_wait": True},
                            )
                        )
                        continue
                    raw_ms = int(act.params.get("ms", _MAX_CLAMPED_WAIT_MS))
                    if had_real_action or raw_ms > 250:
                        clamped_ms = max(0, min(raw_ms, _MAX_CLAMPED_WAIT_MS))
                        act = ActionSpec(
                            op=act.op,
                            params={**act.params, "ms": clamped_ms},
                            risk=act.risk,
                            label=act.label,
                            index=act.index,
                        )

                effective_risk = _max_risk(act.risk, self._executor.classify_risk(act))
                allow_all_risky = bool(self._config.safety.allow_all_risky_actions)
                if (
                    self._verifier_demanded_confirm
                    and not allow_all_risky
                    and not act.is_annotation
                    and act.op not in ("wait", "ask_user", "done", "move")
                ):
                    effective_risk = "destructive"

                if effective_risk == "destructive" and allow_all_risky:
                    self._verifier_demanded_confirm = False
                    self._record_and_emit(
                        TraceEvent.create(
                            epoch_id=epoch_id,
                            step_id=step_id,
                            kind="safety_gate",
                            summary=f"全权限模式已放行高危操作: {act.op}",
                            payload={
                                "action": act.to_dict(),
                                "approved": True,
                                "allow_all_risky_actions": True,
                            },
                        )
                    )
                elif effective_risk == "destructive" and self._config.safety.confirm_destructive:
                    reason = act.label or f"高危操作: {act.op} {act.params}"
                    approved = await self._await_user_confirmation(
                        epoch_id=epoch_id,
                        step_id=step_id,
                        action=act,
                        reason=reason,
                    )
                    if not approved:
                        rejected_by_safety = True
                        self._record_and_emit(
                            TraceEvent.create(
                                epoch_id=epoch_id,
                                step_id=step_id,
                                kind="safety_gate",
                                summary=f"已拦截高危操作: {act.op}",
                                payload={"action": act.to_dict(), "approved": False},
                            )
                        )
                        return
                    self._verifier_demanded_confirm = False
                    self._record_and_emit(
                        TraceEvent.create(
                            epoch_id=epoch_id,
                            step_id=step_id,
                            kind="safety_gate",
                            summary=f"用户已确认高危操作: {act.op}",
                            payload={"action": act.to_dict(), "approved": True},
                        )
                    )

                if (
                    epoch_id != self._current_epoch
                    or cancel_event.is_set()
                    or self._abort_flag.is_set()
                    or self._paused
                ):
                    continue

                # Brief inter-action settle between consecutive real actions so focus/menus settle cleanly
                if (
                    had_real_action
                    and not act.is_annotation
                    and not act.is_control
                    and act.op != "wait"
                    and not bool(getattr(self._executor, "dry_run", False))
                ):
                    await asyncio.sleep(_INTER_ACTION_SETTLE_S)
                    if (
                        epoch_id != self._current_epoch
                        or cancel_event.is_set()
                        or self._abort_flag.is_set()
                        or self._paused
                    ):
                        continue

                self._set_state(EngineState.EXECUTING, act.label or f"执行 {act.op}")
                if act.is_annotation:
                    self._bus.publish(OverlayCommandEvent(action=act))

                res = await asyncio.to_thread(
                    self._executor.execute,
                    act,
                    abort_flag=self._abort_flag,
                )
                executed_results.append(res)
                if not act.is_annotation and not act.is_control:
                    had_real_action = True
                    if act.op != "wait":
                        prev_hotkey_was_ctrl_a = bool(_is_ctrl_a_hotkey(act) and res.ok)

                if act.op in ("click", "double_click", "drag") and "x" in act.params and "y" in act.params:
                    x_n = int(act.params["x"])
                    y_n = int(act.params["y"])
                    step_click_markers.append(
                        ClickMarker(
                            index=len(step_click_markers) + 1,
                            x_norm=x_n,
                            y_norm=y_n,
                            label=act.label,
                        )
                    )
                    self._record_recent_click(x_n, y_n, act.label)

                self._bus.publish(
                    ActionDispatchedEvent(
                        epoch_id=epoch_id,
                        step_id=step_id,
                        action=act,
                        result=res,
                    )
                )
                self._record_and_emit(
                    TraceEvent.create(
                        epoch_id=epoch_id,
                        step_id=step_id,
                        kind="action_exec",
                        summary=f"{act.op} {'OK' if res.ok else 'FAIL'}"
                        + (f" ({act.label})" if act.label else ""),
                        latency_ms=res.duration_ms,
                        payload=res.to_dict(),
                    )
                )

                if act.op == "done":
                    explicit_done = True
                    done_summary = str(act.params.get("summary") or "").strip()
                    if done_summary and self._config.tts.speak_fast_say:
                        self._schedule_tts(
                            done_summary,
                            epoch_id=epoch_id,
                            step_id=step_id,
                            priority="fast",
                            cancel_current=False,
                            record_for_context=True,
                        )
                elif act.op == "ask_user":
                    asked_user = True
                    question = str(act.params.get("question") or act.label or "需要您的进一步指令")
                    self._bus.publish(WarningBannerEvent(message=question, severity="info"))
                    self._schedule_tts(
                        question,
                        epoch_id=epoch_id,
                        step_id=step_id,
                        priority="normal",
                        cancel_current=False,
                        record_for_context=True,
                    )

        def _on_say_ready(say_text: str) -> None:
            if (
                epoch_id != self._current_epoch
                or cancel_event.is_set()
                or self._abort_flag.is_set()
                or not self._config.tts.speak_fast_say
            ):
                return
            self._schedule_tts(
                say_text,
                epoch_id=epoch_id,
                step_id=step_id,
                priority="fast",
                cancel_current=False,
                record_for_context=True,
            )

        consumer_task = asyncio.create_task(_action_consumer())
        try:
            fast_messages = self._fast_ctx.build_messages()
            stream_kwargs: dict[str, Any] = {
                "epoch_id": epoch_id,
                "step_id": step_id,
                "on_action_ready": _on_action_ready,
                "cancel_event": cancel_event,
            }
            if _supports_kwarg(self._llm.stream_fast_track, "on_say_ready"):
                stream_kwargs["on_say_ready"] = _on_say_ready
            if image_size is not None and _supports_kwarg(self._llm.stream_fast_track, "image_size"):
                stream_kwargs["image_size"] = image_size
            fast_resp = await self._llm.stream_fast_track(
                fast_messages,
                **stream_kwargs,
            )
            if streamed_count < len(fast_resp.actions):
                for leftover in fast_resp.actions[streamed_count:]:
                    enqueued_count += 1
                    action_queue.put_nowait(leftover)
            stream_finished.set()
            action_queue.put_nowait(None)
            await consumer_task
        except asyncio.CancelledError:
            consumer_task.cancel()
            await asyncio.gather(consumer_task, return_exceptions=True)
            raise
        except Exception:
            action_queue.put_nowait(None)
            await asyncio.gather(consumer_task, return_exceptions=True)
            raise

        return (
            fast_resp,
            executed_results,
            step_click_markers,
            explicit_done,
            asked_user,
            rejected_by_safety,
        )

    # ------------------------------------------------------------------
    # Background Verifier Execution & Synchronization
    # ------------------------------------------------------------------

    async def _run_background_verifier(
        self,
        *,
        epoch_id: int,
        step_id: int,
        messages: list[dict[str, Any]],
        cancel_event: asyncio.Event,
    ) -> None:
        async def _on_reasoning_chunk(chunk: str) -> None:
            if epoch_id != self._current_epoch or cancel_event.is_set():
                return
            self._bus.publish(
                VerifierUpdateEvent(
                    epoch_id=epoch_id,
                    step_id=step_id,
                    verdict=None,
                    reasoning_chunk=chunk,
                )
            )
            distilled = self._distiller.on_verifier_reasoning_chunk(
                epoch_id=epoch_id,
                step_id=step_id,
                chunk=chunk,
            )
            if distilled is not None:
                self._emit_thinking(distilled, record_trace=False)

        try:
            verdict = await self._llm.call_verifier(
                messages,
                epoch_id=epoch_id,
                step_id=step_id,
                on_reasoning_chunk=_on_reasoning_chunk,
                cancel_event=cancel_event,
            )
        except asyncio.CancelledError:
            return
        except Exception as exc:
            err_txt = _format_exc(exc)
            logger.warning("Background Verifier error (epoch=%d step=%d): %s", epoch_id, step_id, err_txt)
            self._record_and_emit(
                TraceEvent.create(
                    epoch_id=epoch_id,
                    step_id=step_id,
                    kind="error",
                    summary=f"后台校验器异常: {err_txt}",
                    payload={"track": "verifier", "error": err_txt},
                )
            )
            return

        # Drop stale verdicts cleanly (distinguishing superseded epoch vs aborted/yielded same epoch!)
        if epoch_id != self._current_epoch or cancel_event.is_set():
            if epoch_id != self._current_epoch:
                stale_summary = f"忽略过期校验结果 ({verdict.status}, epoch={epoch_id} != {self._current_epoch})"
                stale_reason = "epoch_superseded"
            else:
                stale_summary = f"任务已中止/接管，忽略校验结果 ({verdict.status}, epoch={epoch_id})"
                stale_reason = "epoch_aborted"
            self._record_and_emit(
                TraceEvent.create(
                    epoch_id=epoch_id,
                    step_id=step_id,
                    kind="supervisor_sync",
                    summary=stale_summary,
                    latency_ms=verdict.total_ms,
                    payload={"stale_ignored": True, "reason": stale_reason, "status": verdict.status},
                )
            )
            return

        # Drop out-of-order or stale same-epoch verdicts so earlier steps never contradict newer progress
        last_applied_step = self._last_applied_verifier_step.get(epoch_id, 0)
        current_step = self._epoch_step_counter.get(epoch_id, step_id)
        if step_id < last_applied_step or (
            verdict.status in ("correct", "guide") and step_id < current_step - 2
        ):
            stale_reason = "step_superseded" if step_id < last_applied_step else "step_too_old"
            self._record_and_emit(
                TraceEvent.create(
                    epoch_id=epoch_id,
                    step_id=step_id,
                    kind="supervisor_sync",
                    summary=(
                        f"忽略同轮过期校验结果 ({verdict.status}, "
                        f"step={step_id}, current={current_step})"
                    ),
                    latency_ms=verdict.total_ms,
                    payload={
                        "stale_ignored": True,
                        "reason": stale_reason,
                        "status": verdict.status,
                        "current_step": current_step,
                        "last_applied_step": last_applied_step,
                    },
                )
            )
            return
        self._last_applied_verifier_step[epoch_id] = max(last_applied_step, step_id)

        if verdict.raw_text:
            self._verifier_ctx.append_assistant_turn(verdict.raw_text)

        self._record_and_emit(
            TraceEvent.create(
                epoch_id=epoch_id,
                step_id=step_id,
                kind="medium_verify_call",
                summary=f"Verifier: {verdict.status} ({verdict.safety_level})",
                latency_ms=verdict.total_ms,
                ttft_ms=verdict.ttft_reason_ms,
                usage=verdict.usage,
                payload=verdict.to_dict(),
            )
        )
        self._bus.publish(VerifierUpdateEvent(epoch_id=epoch_id, step_id=step_id, verdict=verdict))
        self._emit_thinking(
            self._distiller.on_verifier_verdict(verdict),
            record_trace=True,
        )

        if verdict.suggest_annotation is not None and verdict.suggest_annotation.is_annotation:
            self._bus.publish(OverlayCommandEvent(action=verdict.suggest_annotation))
            await asyncio.to_thread(
                self._executor.execute,
                verdict.suggest_annotation,
                abort_flag=self._abort_flag,
            )

        self._reconcile_verdict(epoch_id=epoch_id, step_id=step_id, verdict=verdict, cancel_event=cancel_event)

    def _record_verified_milestone(self, epoch_id: int, milestone: str) -> None:
        cleaned = _compact_str(milestone, 42)
        if not cleaned:
            return
        if cleaned not in self._active_goal_milestones:
            self._active_goal_milestones.append(cleaned)
            if len(self._active_goal_milestones) > 3:
                self._active_goal_milestones = self._active_goal_milestones[-3:]
            self._sync_context_goal_summary(
                active_epoch_id=epoch_id,
                active_goal=self._epoch_intents.get(epoch_id, ""),
            )

    def _reconcile_verdict(
        self,
        *,
        epoch_id: int,
        step_id: int,
        verdict: VerifierVerdict,
        cancel_event: asyncio.Event,
    ) -> None:
        if verdict.status == "approve":
            if verdict.plan_summary:
                self._pending_supervisor_notes.append(f"[SUPERVISOR_HINT: {verdict.plan_summary}]")
                self._record_verified_milestone(epoch_id, verdict.plan_summary)
            elif verdict.intent_understood:
                self._record_verified_milestone(epoch_id, verdict.intent_understood)
        elif verdict.status == "guide":
            hint = verdict.plan_summary or verdict.correction_instruction or verdict.intent_understood
            if hint:
                self._pending_supervisor_notes.append(f"[SUPERVISOR_HINT: {hint}]")
                self._record_verified_milestone(epoch_id, hint)
            self._record_and_emit(
                TraceEvent.create(
                    epoch_id=epoch_id,
                    step_id=step_id,
                    kind="supervisor_sync",
                    summary=f"注入策略提示: {hint[:60]}",
                    payload={"status": "guide", "hint": hint},
                )
            )
        elif verdict.status == "correct":
            fix = verdict.correction_instruction or verdict.risk_reason or verdict.plan_summary or "请核对当前界面重新操作"
            # Replace any stale pending correction so Fast-Track never receives conflicting instructions
            self._pending_supervisor_notes = [
                n for n in self._pending_supervisor_notes if not n.startswith("[SUPERVISOR_CORRECTION:")
            ]
            self._pending_supervisor_notes.append(f"[SUPERVISOR_CORRECTION: {fix}]")
            if self._step_correction_interrupt is not None:
                self._step_correction_interrupt.set()
            self._record_and_emit(
                TraceEvent.create(
                    epoch_id=epoch_id,
                    step_id=step_id,
                    kind="supervisor_sync",
                    summary=f"触发实时纠偏: {fix[:60]}",
                    payload={"status": "correct", "correction_instruction": fix},
                )
            )
            if self._config.tts.speak_verifier_updates:
                # Never read raw coordinates from correction_instruction aloud; speak crisp human Chinese!
                self._schedule_tts(
                    "刚才位置有偏差，我马上微调重点",
                    epoch_id=epoch_id,
                    step_id=step_id,
                    priority="fast",
                    cancel_current=False,
                    record_for_context=True,
                )
            # If Fast-Track prematurely stopped with done=True, immediately spawn a recovery turn on fresh screen!
            loop_finished = self._active_epoch_task is None or self._active_epoch_task.done()
            next_step = self._epoch_step_counter.get(epoch_id, step_id) + 1
            if (
                loop_finished
                and not self._paused
                and not self._abort_flag.is_set()
                and self._within_step_limit(next_step)
                and epoch_id in self._epoch_intents
            ):
                self._active_epoch_task = asyncio.create_task(
                    self._run_epoch_loop(
                        epoch_id=epoch_id,
                        intent_text=self._epoch_intents[epoch_id],
                        cancel_event=cancel_event,
                        initial_visual=None,
                        start_step=next_step,
                        is_correction_recovery=True,
                    )
                )
        elif verdict.status == "abort":
            reason = verdict.risk_reason or verdict.correction_instruction or "后台安全校验触发中止"
            self._cancel_current_work_on_loop(clear_notes=True)
            self._release_stuck_inputs()
            self._record_goal_outcome(epoch_id, "已中止", reason)
            self._paused = False
            self._record_and_emit(
                TraceEvent.create(
                    epoch_id=epoch_id,
                    step_id=step_id,
                    kind="supervisor_sync",
                    summary=f"后台中止: {reason}",
                    payload={"status": "abort", "reason": reason},
                )
            )
            self._bus.publish(WarningBannerEvent(message=f"已中止操作: {reason}", severity="error"))
            self._set_state(EngineState.PAUSED_BY_USER, f"已中止: {reason}")
            if self._config.tts.speak_verifier_updates:
                self._schedule_tts(
                    f"已中止操作：{reason}",
                    epoch_id=epoch_id,
                    step_id=step_id,
                    priority="urgent",
                    cancel_current=True,
                    record_for_context=True,
                    force=True,
                )
        elif verdict.status == "need_confirm":
            reason = verdict.risk_reason or "后台校验要求用户确认后续操作"
            if self._config.safety.allow_all_risky_actions:
                self._record_and_emit(
                    TraceEvent.create(
                        epoch_id=epoch_id,
                        step_id=step_id,
                        kind="supervisor_sync",
                        summary=f"已开启允许全部风险操作，跳过确认升级: {reason}",
                        payload={
                            "status": "need_confirm",
                            "reason": reason,
                            "bypassed_by_allow_all_risky": True,
                        },
                    )
                )
            else:
                self._verifier_demanded_confirm = True
                self._record_and_emit(
                    TraceEvent.create(
                        epoch_id=epoch_id,
                        step_id=step_id,
                        kind="supervisor_sync",
                        summary=f"升级为需确认模式: {reason}",
                        payload={"status": "need_confirm", "reason": reason},
                    )
                )
                self._bus.publish(WarningBannerEvent(message=reason, severity="warning"))
                if self._config.tts.speak_verifier_updates:
                    self._schedule_tts(
                        f"请注意确认：{reason}",
                        epoch_id=epoch_id,
                        step_id=step_id,
                        priority="urgent",
                        cancel_current=True,
                        record_for_context=True,
                        force=True,
                    )

    def _format_windows_context(self) -> str:
        """Query visible top-level desktop windows (read-only, <2ms) for Fast-Track focus_window."""
        if self._window_list_provider is None:
            return ""
        try:
            fg_title, open_titles = self._window_list_provider()
        except Exception:
            return ""
        fg = str(fg_title or "").strip()[:60]
        cleaned_open = [str(t).strip()[:50] for t in open_titles if str(t).strip()][:8]
        if not fg and not cleaned_open:
            return ""
        parts: list[str] = []
        if fg:
            parts.append(f'fg="{fg}"')
        if cleaned_open:
            parts.append("open: " + ", ".join(cleaned_open))
        return "\n[Windows: " + " | ".join(parts) + "]"

    def _drain_supervisor_notes(self) -> str | None:
        if not self._pending_supervisor_notes:
            return None
        combined = "\n".join(self._pending_supervisor_notes)
        self._pending_supervisor_notes.clear()
        return combined

    def _has_pending_correction(self) -> bool:
        return any(n.startswith("[SUPERVISOR_CORRECTION:") for n in self._pending_supervisor_notes)

    async def _await_user_confirmation(
        self,
        *,
        epoch_id: int,
        step_id: int,
        action: ActionSpec,
        reason: str,
    ) -> bool:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[bool] = loop.create_future()
        self._pending_confirm_future = fut
        self._set_state(EngineState.AWAITING_CONFIRM, f"等待确认: {reason}")
        self._emit_system_thinking(
            epoch_id=epoch_id,
            step_id=step_id,
            phase="confirming",
            headline="高危操作等待您确认",
            bullets=[reason, "说「确认」或点击悬浮条确认按钮继续"],
            status="need_confirm",
            is_streaming=False,
        )
        self._schedule_tts(
            f"即将执行高危操作，{reason}，请确认是否继续。",
            epoch_id=epoch_id,
            step_id=step_id,
            priority="urgent",
            cancel_current=True,
            record_for_context=True,
            force=True,
        )
        self._bus.publish(
            ConfirmRequestEvent(epoch_id=epoch_id, step_id=step_id, action=action, reason=reason)
        )
        try:
            return bool(await fut)
        except asyncio.CancelledError:
            return False
        finally:
            if self._pending_confirm_future is fut:
                self._pending_confirm_future = None

    # ------------------------------------------------------------------
    # Thread-Safe User Controls (OrchestratorProtocol)
    # ------------------------------------------------------------------

    def set_input_mode(self, mode: InputMode) -> None:
        self._input_mode = mode
        self._run_on_loop(self._sync_audio_capture_state)

    def set_ptt_active(self, active: bool) -> None:
        if active:
            self.stop_tts()
        if self._audio is not None:
            self._audio.set_ptt_active(active)

    def confirm_pending_action(self, approved: bool) -> None:
        self._run_on_loop(self._resolve_confirm_future, approved)

    def pause(self) -> None:
        self._abort_flag.set()
        self.stop_tts()
        self._run_on_loop(self._pause_on_loop, "用户已暂停")

    def _pause_on_loop(self, detail: str) -> None:
        self._paused = True
        epoch_id = self._current_epoch
        if epoch_id in self._epoch_intents and self._active_epoch_task is not None and not self._active_epoch_task.done():
            next_step = self._epoch_step_counter.get(epoch_id, 0) + 1
            self._paused_resume_info = (epoch_id, self._epoch_intents[epoch_id], next_step)
        self._cancel_current_work_on_loop(clear_notes=False)
        self._release_stuck_inputs()
        self._set_state(EngineState.PAUSED_BY_USER, detail)

    def resume(self) -> None:
        self._run_on_loop(self._resume_on_loop)

    def _resume_on_loop(self) -> None:
        self._paused = False
        self._abort_flag.clear()
        resume_info = self._paused_resume_info
        self._paused_resume_info = None
        if resume_info is not None and resume_info[0] == self._current_epoch:
            epoch_id, intent_text, next_step = resume_info
            if self._within_step_limit(next_step):
                cancel_event = asyncio.Event()
                self._epoch_cancel_event = cancel_event
                self._step_correction_interrupt = asyncio.Event()
                self._active_epoch_task = asyncio.create_task(
                    self._run_epoch_loop(
                        epoch_id=epoch_id,
                        intent_text=intent_text,
                        cancel_event=cancel_event,
                        initial_visual=None,
                        start_step=next_step,
                    )
                )
                return
        self._set_state(EngineState.IDLE, "已恢复待命")

    def emergency_stop(self, reason: str = "user_hotkey") -> None:
        # Synchronous <1ms flag stops Win32 SendInput glide & TTS immediately!
        self._abort_flag.set()
        self._release_stuck_inputs()
        self.stop_tts()
        self._run_on_loop(self._emergency_stop_on_loop, reason)

    def _emergency_stop_on_loop(self, reason: str) -> None:
        self._paused = True
        self._paused_resume_info = None
        self._cancel_current_work_on_loop(clear_notes=True)
        self._release_stuck_inputs()
        self._record_and_emit(
            TraceEvent.create(
                epoch_id=self._current_epoch,
                step_id=self._epoch_step_counter.get(self._current_epoch, 0),
                kind="user_yield",
                summary=f"紧急停止 ({reason})",
                payload={"reason": reason},
            )
        )
        self._bus.publish(UserYieldEvent(reason=reason, delta_px=0))
        self._bus.publish(WarningBannerEvent(message=f"已触发紧急停止 ({reason})", severity="warning"))
        self._set_state(EngineState.PAUSED_BY_USER, f"已紧急停止 ({reason})")
        self._emit_system_thinking(
            epoch_id=self._current_epoch,
            step_id=self._epoch_step_counter.get(self._current_epoch, 0),
            phase="paused",
            headline="已触发紧急停止",
            bullets=[f"触发来源：{reason}"],
            status="paused",
            is_streaming=False,
        )

    def _on_physical_mouse_yield(self, delta_px: int) -> None:
        # Only yield while actively executing Win32 inputs (never on bumps during LLM wait/capture!)
        if self._state is not EngineState.EXECUTING:
            return
        self._abort_flag.set()
        self._release_stuck_inputs()
        self.stop_tts()
        self._run_on_loop(self._handle_physical_mouse_yield_on_loop, delta_px)

    def _handle_physical_mouse_yield_on_loop(self, delta_px: int) -> None:
        if self._state is not EngineState.EXECUTING:
            return
        self._pause_on_loop("已交还鼠标控制权")
        self._record_and_emit(
            TraceEvent.create(
                epoch_id=self._current_epoch,
                step_id=self._epoch_step_counter.get(self._current_epoch, 0),
                kind="user_yield",
                summary=f"物理鼠标接管 (移动 {delta_px}px)",
                payload={"reason": "physical_mouse_move", "delta_px": delta_px},
            )
        )
        self._bus.publish(UserYieldEvent(reason="physical_mouse_move", delta_px=delta_px))
        self._bus.publish(
            WarningBannerEvent(
                message="检测到您移动鼠标，已立即交还控制权 · 点击继续或直接说话",
                severity="info",
            )
        )

    def reset_conversation(self) -> None:
        self._abort_flag.set()
        self.stop_tts()
        self._run_on_loop(self._reset_conversation_on_loop)

    def _reset_conversation_on_loop(self) -> None:
        self._cancel_current_work_on_loop(clear_notes=True)
        self._paused = False
        self._paused_resume_info = None
        self._abort_flag.clear()
        self._fast_ctx.reset()
        self._verifier_ctx.reset()
        self._filmstrip_frames.clear()
        self._recent_clicks.clear()
        self._spoken_history.clear()
        self._pending_spoken_context.clear()
        self._distiller.clear()
        self._last_captured_frame = None
        self._last_diff_mad = 999.0
        self._last_confidence = 1.0
        self._last_batch_had_risk = False
        self._last_step_no_screen_change = False
        self._last_step_had_failure = False
        self._goal_history.clear()
        self._active_goal_milestones.clear()
        self._recent_step_trace.clear()
        self._recent_action_sigs.clear()
        self._last_applied_verifier_step.clear()
        self._consecutive_empty_turns = 0
        self._stuck_loop_triggered = False
        self._set_state(EngineState.IDLE, "已重置上下文")

    # ------------------------------------------------------------------
    # Non-Intrusive Diagnostics & Async Test Helpers
    # ------------------------------------------------------------------

    async def run_diagnostics(self) -> DiagnosticsReport:
        """100% non-intrusive health check across HTTP/2 DeepSeek, BitBlt capture, Audio, & Safety."""
        checks: list[DiagnosticCheckResult] = []

        # 1. DeepSeek HTTP/2 warmup
        t0 = time.perf_counter()
        try:
            rtt = await self._llm.warmup()
            checks.append(
                DiagnosticCheckResult(
                    name="deepseek_http2",
                    ok=True,
                    latency_ms=round(rtt, 2),
                    detail=f"model={self._config.model.fast_model}, verifier={self._config.model.verifier_effort}",
                )
            )
        except Exception as exc:
            checks.append(
                DiagnosticCheckResult(
                    name="deepseek_http2",
                    ok=False,
                    latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                    detail=str(exc),
                )
            )

        # 2. Read-only primary screen capture + encode + hardware display geometry
        t0 = time.perf_counter()
        try:
            spec = self._vision.get_monitor_spec()
            geom = await asyncio.to_thread(probe_display_geometry)
            encoded, _ = await asyncio.to_thread(self._vision.capture_single)
            tot_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            checks.append(
                DiagnosticCheckResult(
                    name="vision_capture",
                    ok=len(encoded.jpeg_bytes) > 0,
                    latency_ms=tot_ms,
                    detail=(
                        f"{geom.summary_text()} | "
                        f"screen={spec.width}x{spec.height}@{spec.dpi_scale:.2f}x, "
                        f"encoded={encoded.width}x{encoded.height} ({encoded.size_kb:.1f}KB, "
                        f"cap={encoded.capture_ms:.1f}ms, enc={encoded.encode_ms:.1f}ms)"
                    ),
                )
            )
        except Exception as exc:
            checks.append(
                DiagnosticCheckResult(
                    name="vision_capture",
                    ok=False,
                    latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                    detail=str(exc),
                )
            )

        # 3. Audio device inspection (read-only)
        if self._audio is None:
            checks.append(DiagnosticCheckResult(name="audio_input", ok=False, detail="audio module not wired"))
        else:
            t0 = time.perf_counter()
            try:
                devices = self._audio.list_input_devices()
                checks.append(
                    DiagnosticCheckResult(
                        name="audio_input",
                        ok=self._audio.is_available or len(devices) > 0,
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                        detail=f"devices={len(devices)}, available={self._audio.is_available}",
                    )
                )
            except Exception as exc:
                checks.append(DiagnosticCheckResult(name="audio_input", ok=False, detail=str(exc)))

        # 4. Concurrent TTS readiness check (100% silent, zero playback)
        if self._tts is None:
            checks.append(
                DiagnosticCheckResult(
                    name="tts_status",
                    ok=True,
                    latency_ms=0.0,
                    detail=f"enabled={self._config.tts.enabled}, provider={self._config.tts.provider}, wired=False",
                )
            )
        else:
            checks.append(
                DiagnosticCheckResult(
                    name="tts_status",
                    ok=(not self._config.tts.enabled) or self._tts.is_available,
                    latency_ms=0.0,
                    detail=(
                        f"enabled={self._config.tts.enabled}, provider={self._config.tts.provider}, "
                        f"available={self._tts.is_available}"
                    ),
                )
            )

        # 5. Config, Safety & Trace Store check
        checks.append(
            DiagnosticCheckResult(
                name="safety_and_trace",
                ok=self._trace.session_dir.is_dir(),
                latency_ms=0.0,
                detail=(
                    f"hotkey={self._config.safety.emergency_hotkey}, "
                    f"dry_run={self._executor.dry_run}, "
                    f"session={self._trace.session_id}"
                ),
            )
        )

        return DiagnosticsReport(checks=checks)

    async def wait_for_idle(self, timeout: float = 5.0) -> None:
        """Await active epoch, background verifier, ASR, and TTS tasks (for deterministic tests)."""
        deadline = time.perf_counter() + timeout
        while True:
            pending: list[asyncio.Task[Any]] = []
            if self._active_epoch_task is not None and not self._active_epoch_task.done():
                pending.append(self._active_epoch_task)
            pending.extend(t for t in self._verifier_tasks if not t.done())
            pending.extend(t for t in self._active_asr_tasks if not t.done())
            pending.extend(t for t in self._tts_tasks if not t.done())
            if not pending:
                return
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                raise TimeoutError("Timed out waiting for OrchestratorEngine tasks to settle.")
            await asyncio.wait(pending, timeout=remaining, return_when=asyncio.ALL_COMPLETED)
