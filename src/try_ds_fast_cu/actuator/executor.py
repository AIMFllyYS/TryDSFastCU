"""ActionExecutor dispatching all 17 `ALL_ACTION_OPS` with first-class `dry_run` safety."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence

from ..core.models import (
    ALL_ACTION_OPS,
    ActionResult,
    ActionSpec,
    MonitorSpec,
    OverlayItem,
    RiskLevel,
)
from . import typing as typing_mod
from . import win32_input, windows
from .safety import LocalSafetyGuard
from .win32_input import ActionAbortedError, _check_abort, _sleep_interruptible, norm_to_phys

_SUPPORTED_OPS: frozenset[str] = frozenset(ALL_ACTION_OPS)
_ANNOTATION_SHAPE_OPS: frozenset[str] = frozenset(
    {"annotate_box", "annotate_circle", "annotate_arrow", "annotate_callout"}
)


class ActionExecutor:
    """Dispatches `ActionSpec` items across mouse, keyboard, window, flow, and overlay ops.

    Implements `ActionExecutorProtocol`. When `dry_run=True`, performs full coordinate
    mapping, struct building, validation, and overlay callback dispatch with ZERO
    `SendInput`, ZERO clipboard access, and ZERO foreground-window changes.
    """

    def __init__(
        self,
        monitor_spec: MonitorSpec | None = None,
        on_overlay_command: Callable[[OverlayItem | None], None] | None = None,
        *,
        safety_guard: LocalSafetyGuard | None = None,
        dry_run: bool = False,
    ) -> None:
        self._monitor_spec = (
            monitor_spec if monitor_spec is not None else windows.get_primary_monitor_spec()
        )
        self._on_overlay_command = on_overlay_command
        self._safety_guard = safety_guard if safety_guard is not None else LocalSafetyGuard()
        self._dry_run = bool(dry_run)

    @property
    def dry_run(self) -> bool:
        return self._dry_run

    @dry_run.setter
    def dry_run(self, value: bool) -> None:
        self._dry_run = bool(value)

    @property
    def monitor_spec(self) -> MonitorSpec:
        return self._monitor_spec

    @monitor_spec.setter
    def monitor_spec(self, spec: MonitorSpec) -> None:
        self._monitor_spec = spec

    def classify_risk(self, action: ActionSpec) -> RiskLevel:
        """Delegate deterministic risk classification to `LocalSafetyGuard`."""
        return self._safety_guard.classify_risk(action)

    def release_active_inputs(self) -> int:
        """Release any mouse buttons or modifier keys tracked as pressed by our actuator."""
        return win32_input.release_active_inputs(dry_run=self._dry_run)

    def execute(
        self,
        action: ActionSpec,
        *,
        abort_flag: threading.Event | None = None,
    ) -> ActionResult:
        """Execute a single `ActionSpec` synchronously, honoring `dry_run` and `abort_flag`."""
        t0 = time.perf_counter()
        dry = self._dry_run

        if abort_flag is not None and abort_flag.is_set():
            return ActionResult(
                action=action,
                ok=False,
                duration_ms=(time.perf_counter() - t0) * 1000.0,
                error="aborted",
                dry_run=dry,
            )

        op = action.op
        if op not in _SUPPORTED_OPS:
            return ActionResult(
                action=action,
                ok=False,
                duration_ms=(time.perf_counter() - t0) * 1000.0,
                error=f"Unsupported action op: {op!r}",
                dry_run=dry,
            )

        try:
            phys_pos = self._dispatch(action, dry_run=dry, abort_flag=abort_flag)
            return ActionResult(
                action=action,
                ok=True,
                duration_ms=(time.perf_counter() - t0) * 1000.0,
                physical_pos=phys_pos,
                dry_run=dry,
            )
        except ActionAbortedError:
            return ActionResult(
                action=action,
                ok=False,
                duration_ms=(time.perf_counter() - t0) * 1000.0,
                error="aborted",
                dry_run=dry,
            )
        except Exception as exc:
            return ActionResult(
                action=action,
                ok=False,
                duration_ms=(time.perf_counter() - t0) * 1000.0,
                error=str(exc),
                dry_run=dry,
            )

    def _require_xy(self, action: ActionSpec) -> tuple[float, float]:
        p = action.params
        if "x" not in p or "y" not in p:
            raise ValueError(f"Action {action.op!r} requires 'x' and 'y' parameters.")
        return float(p["x"]), float(p["y"])

    def _dispatch(
        self,
        action: ActionSpec,
        *,
        dry_run: bool,
        abort_flag: threading.Event | None,
    ) -> tuple[int, int] | None:
        op = action.op
        p = action.params
        spec = self._monitor_spec

        if op == "click":
            x, y = self._require_xy(action)
            return win32_input.click(
                x,
                y,
                spec,
                button=str(p.get("button") or "left"),
                duration_ms=int(p.get("duration_ms") or 20),
                dry_run=dry_run,
                abort_flag=abort_flag,
            )

        if op == "double_click":
            x, y = self._require_xy(action)
            return win32_input.double_click(
                x,
                y,
                spec,
                button=str(p.get("button") or "left"),
                duration_ms=int(p.get("duration_ms") or 20),
                dry_run=dry_run,
                abort_flag=abort_flag,
            )

        if op == "move":
            x, y = self._require_xy(action)
            return win32_input.move_smooth(
                x,
                y,
                spec,
                duration_ms=int(p.get("duration_ms") or 20),
                steps=5,
                dry_run=dry_run,
                abort_flag=abort_flag,
            )

        if op == "drag":
            x, y = self._require_xy(action)
            if "to_x" not in p or "to_y" not in p:
                raise ValueError("Action 'drag' requires 'to_x' and 'to_y' parameters.")
            return win32_input.drag(
                x,
                y,
                float(p["to_x"]),
                float(p["to_y"]),
                spec,
                button=str(p.get("button") or "left"),
                duration_ms=int(p.get("duration_ms") or 140),
                steps=10,
                dwell_ms=30,
                dry_run=dry_run,
                abort_flag=abort_flag,
            )

        if op == "scroll":
            dx = int(p.get("dx") or 0)
            dy = int(p.get("dy") or 0)
            nx = float(p["x"]) if "x" in p and p["x"] is not None else None
            ny = float(p["y"]) if "y" in p and p["y"] is not None else None
            return win32_input.scroll(
                dx=dx,
                dy=dy,
                nx=nx,
                ny=ny,
                spec=spec,
                dry_run=dry_run,
                abort_flag=abort_flag,
            )

        if op == "type_text":
            text = str(p.get("text") or "")
            typing_mod.type_text(
                text,
                method=str(p.get("method") or "auto"),
                clear_first=bool(p.get("clear_first", False)),
                press_enter=bool(p.get("press_enter", False)),
                dry_run=dry_run,
                abort_flag=abort_flag,
            )
            return None

        if op == "hotkey":
            raw_keys = p.get("keys")
            keys: list[str]
            if isinstance(raw_keys, str):
                keys = [tok.strip() for tok in raw_keys.split("+") if tok.strip()]
            elif isinstance(raw_keys, Sequence):
                keys = [str(tok).strip() for tok in raw_keys if str(tok).strip()]
            elif isinstance(p.get("key"), str):
                keys = [tok.strip() for tok in str(p["key"]).split("+") if tok.strip()]
            else:
                keys = []
            if not keys:
                raise ValueError("Action 'hotkey' requires a non-empty 'keys' sequence.")
            win32_input.hotkey(keys, dry_run=dry_run, abort_flag=abort_flag)
            return None

        if op == "key_press":
            key = str(p.get("key") or "").strip()
            if not key:
                raise ValueError("Action 'key_press' requires a non-empty 'key' parameter.")
            win32_input.key_press(
                key,
                repeat=int(p.get("repeat") or 1),
                dry_run=dry_run,
                abort_flag=abort_flag,
            )
            return None

        if op == "focus_window":
            title = str(p.get("title") or "").strip()
            if not title:
                raise ValueError("Action 'focus_window' requires a non-empty 'title' parameter.")
            _check_abort(abort_flag)
            if not dry_run:
                focused = windows.focus_window_by_title(title)
                if not focused:
                    raise RuntimeError(f"Window matching title {title!r} not found or could not focus.")
            return None

        if op == "wait":
            raw_ms = p.get("ms") if p.get("ms") is not None else p.get("duration_ms")
            ms = max(0, min(30_000, int(raw_ms if raw_ms is not None else 250)))
            _sleep_interruptible(ms / 1000.0, abort_flag, dry_run=dry_run)
            return None

        if op in ("ask_user", "done"):
            _check_abort(abort_flag)
            return None

        if op in _ANNOTATION_SHAPE_OPS:
            _check_abort(abort_flag)
            item = OverlayItem.from_action(action)
            if item is None:
                raise ValueError(f"Failed to construct OverlayItem for op {op!r}.")
            if self._on_overlay_command is not None:
                self._on_overlay_command(item)
            return norm_to_phys(item.x, item.y, spec)

        if op == "annotate_clear":
            _check_abort(abort_flag)
            if self._on_overlay_command is not None:
                self._on_overlay_command(None)
            return None

        raise ValueError(f"Unsupported action op: {op!r}")
