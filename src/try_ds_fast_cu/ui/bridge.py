"""Thread-safe EventBus -> Qt Signal bridge, Asyncio engine thread, and guarded Win32 helpers.

Strictly depends ONLY on `core/*`, stdlib, and `PySide6` so `ui/*` stays cleanly
decoupled from sibling subsystems. All Win32 ctypes calls are safely gated so
`QT_QPA_PLATFORM=offscreen` never fails or touches real desktop focus.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import ctypes
import logging
import os
import sys
import threading
from collections.abc import Callable, Coroutine
from typing import Any, TypeVar

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QGuiApplication

from ..core.events import (
    ActionDispatchedEvent,
    AppEvent,
    AudioLevelEvent,
    ConfirmRequestEvent,
    DebugToolEvent,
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

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Win32 window style / affinity / mouse-activate constants
GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_LAYERED = 0x00080000
WS_EX_TOPMOST = 0x00000008
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080
WDA_NONE = 0x00000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011
WM_MOUSEACTIVATE = 0x0021
MA_NOACTIVATE = 3


def is_offscreen_platform() -> bool:
    """Return True when Qt runs headless/offscreen or on a non-Windows platform."""
    if sys.platform != "win32":
        return True
    env_plat = os.environ.get("QT_QPA_PLATFORM", "").strip().lower()
    if env_plat in ("offscreen", "minimal", "minimalegl"):
        return True
    app = QGuiApplication.instance()
    if app is not None:
        plat = app.platformName().strip().lower()
        if plat in ("offscreen", "minimal", "minimalegl"):
            return True
    return False


def _win32_user32() -> Any | None:
    if is_offscreen_platform():
        return None
    try:
        import ctypes.wintypes as wt

        u32 = ctypes.windll.user32
        u32.GetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int]
        u32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        u32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]
        u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        u32.SetWindowDisplayAffinity.argtypes = [wt.HWND, wt.DWORD]
        u32.SetWindowDisplayAffinity.restype = wt.BOOL
        u32.GetForegroundWindow.argtypes = []
        u32.GetForegroundWindow.restype = wt.HWND
        u32.SetForegroundWindow.argtypes = [wt.HWND]
        u32.SetForegroundWindow.restype = wt.BOOL
        u32.IsWindow.argtypes = [wt.HWND]
        u32.IsWindow.restype = wt.BOOL
        return u32
    except Exception:
        logger.debug("Win32 user32 binding unavailable", exc_info=True)
        return None


def default_set_exclude_from_capture(hwnd: int, exclude: bool = True) -> bool:
    """Apply or clear `WDA_EXCLUDEFROMCAPTURE (0x11)` safely (no-op offscreen)."""
    if not hwnd or is_offscreen_platform():
        return False
    u32 = _win32_user32()
    if u32 is None:
        return False
    try:
        affinity = WDA_EXCLUDEFROMCAPTURE if exclude else WDA_NONE
        return bool(u32.SetWindowDisplayAffinity(int(hwnd), int(affinity)))
    except Exception:
        logger.debug("SetWindowDisplayAffinity failed for hwnd=%s", hwnd, exc_info=True)
        return False


def default_get_foreground_hwnd() -> int:
    """Return active foreground HWND (0 when offscreen/non-Windows)."""
    if is_offscreen_platform():
        return 0
    u32 = _win32_user32()
    if u32 is None:
        return 0
    try:
        return int(u32.GetForegroundWindow() or 0)
    except Exception:
        return 0


def default_restore_foreground_hwnd(hwnd: int) -> bool:
    """Restore foreground focus to `hwnd` safely (no-op offscreen)."""
    if not hwnd or is_offscreen_platform():
        return False
    u32 = _win32_user32()
    if u32 is None:
        return False
    try:
        if not u32.IsWindow(int(hwnd)):
            return False
        return bool(u32.SetForegroundWindow(int(hwnd)))
    except Exception:
        return False


def apply_win32_ex_style(hwnd: int, *, add_bits: int = 0, remove_bits: int = 0) -> bool:
    """Modify Win32 `GWL_EXSTYLE` bits safely on a native HWND (no-op offscreen)."""
    if not hwnd or is_offscreen_platform():
        return False
    u32 = _win32_user32()
    if u32 is None:
        return False
    try:
        current = int(u32.GetWindowLongPtrW(int(hwnd), GWL_EXSTYLE))
        updated = (current | int(add_bits)) & ~int(remove_bits)
        if updated != current:
            u32.SetWindowLongPtrW(int(hwnd), GWL_EXSTYLE, updated)
        return True
    except Exception:
        logger.debug("SetWindowLongPtrW failed for hwnd=%s", hwnd, exc_info=True)
        return False


class QtEventBridge(QObject):
    """Subscribes to `core.events.EventBus` and forwards events as Qt `Signal`s.

    Because Qt signals emitted from background threads automatically queue across
    thread boundaries to receivers living on the Qt Main Thread, UI widgets stay
    100% thread-safe with zero explicit locking.
    """

    state_changed = Signal(object)
    audio_level = Signal(object)
    transcript_received = Signal(object)
    action_dispatched = Signal(object)
    overlay_command = Signal(object)
    verifier_updated = Signal(object)
    confirm_requested = Signal(object)
    trace_recorded = Signal(object)
    warning_banner = Signal(object)
    user_yielded = Signal(object)
    toggle_streaming_requested = Signal(object)
    thinking_updated = Signal(object)
    tts_state_changed = Signal(object)
    debug_tool_received = Signal(object)
    any_event = Signal(object)

    def __init__(self, event_bus: EventBus, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._bus = event_bus
        self._active = True
        self._lock = threading.RLock()
        self._unsubscribe = self._bus.subscribe(None, self._handle_bus_event)

    @property
    def is_connected(self) -> bool:
        with self._lock:
            return self._active

    def disconnect_bus(self) -> None:
        """Idempotently detach from the underlying `EventBus`."""
        with self._lock:
            if not self._active:
                return
            self._active = False
            unsub = self._unsubscribe
            self._unsubscribe = None
        if unsub is not None:
            unsub()

    def close(self) -> None:
        self.disconnect_bus()

    def _handle_bus_event(self, event: AppEvent) -> None:
        with self._lock:
            if not self._active:
                return
        try:
            self.any_event.emit(event)
            if isinstance(event, StateChangedEvent):
                self.state_changed.emit(event)
            elif isinstance(event, AudioLevelEvent):
                self.audio_level.emit(event)
            elif isinstance(event, TranscriptEvent):
                self.transcript_received.emit(event)
            elif isinstance(event, ActionDispatchedEvent):
                self.action_dispatched.emit(event)
            elif isinstance(event, OverlayCommandEvent):
                self.overlay_command.emit(event)
            elif isinstance(event, VerifierUpdateEvent):
                self.verifier_updated.emit(event)
            elif isinstance(event, ConfirmRequestEvent):
                self.confirm_requested.emit(event)
            elif isinstance(event, TraceRecordedEvent):
                self.trace_recorded.emit(event)
            elif isinstance(event, WarningBannerEvent):
                self.warning_banner.emit(event)
            elif isinstance(event, UserYieldEvent):
                self.user_yielded.emit(event)
            elif isinstance(event, ToggleStreamingEvent):
                self.toggle_streaming_requested.emit(event)
            elif isinstance(event, ThinkingUpdateEvent):
                self.thinking_updated.emit(event)
            elif isinstance(event, TtsStateEvent):
                self.tts_state_changed.emit(event)
            elif isinstance(event, DebugToolEvent):
                self.debug_tool_received.emit(event)
        except RuntimeError:
            # Qt C++ wrapper was already destroyed during app teardown.
            self.disconnect_bus()


class _UiCallbackRelay(QObject):
    """Internal Qt-thread relay invoked when background asyncio futures complete."""

    _deliver = Signal(object, object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._deliver.connect(self._invoke)

    def dispatch(self, callback: Callable[[Any], None], payload: Any) -> None:
        try:
            self._deliver.emit(callback, payload)
        except RuntimeError:
            pass

    @staticmethod
    def _invoke(callback: Callable[[Any], None], payload: Any) -> None:
        try:
            callback(payload)
        except Exception:
            logger.exception("Unhandled error in AsyncEngineThread UI callback")


class AsyncEngineThread:
    """Dedicated background thread hosting a persistent `asyncio` event loop.

    Allows PySide6 UI handlers to schedule async orchestrator coroutines without
    ever blocking the Qt GUI thread, and delivers completion/error callbacks back
    onto the Qt main thread cleanly.
    """

    def __init__(self, *, name: str = "ds-async-engine") -> None:
        self._name = name
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._lock = threading.RLock()
        self._relay: _UiCallbackRelay | None = None

    @property
    def is_running(self) -> bool:
        with self._lock:
            return (
                self._thread is not None
                and self._thread.is_alive()
                and self._loop is not None
                and not self._loop.is_closed()
            )

    @property
    def loop(self) -> asyncio.AbstractEventLoop:
        if not self.is_running:
            self.start()
        assert self._loop is not None
        return self._loop

    def start(self) -> None:
        with self._lock:
            if self.is_running:
                return
            if self._relay is None and QGuiApplication.instance() is not None:
                self._relay = _UiCallbackRelay()
            self._ready.clear()
            self._thread = threading.Thread(
                target=self._run_loop,
                name=self._name,
                daemon=True,
            )
            self._thread.start()
        self._ready.wait(timeout=5.0)

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._ready.set()
        try:
            loop.run_forever()
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(
                        asyncio.gather(*pending, return_exceptions=True)
                    )
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                logger.debug("Error during asyncio loop cleanup", exc_info=True)
            finally:
                loop.close()

    def submit(
        self,
        coro: Coroutine[Any, Any, T],
        *,
        on_done: Callable[[T], None] | None = None,
        on_error: Callable[[BaseException], None] | None = None,
    ) -> concurrent.futures.Future[T]:
        """Submit `coro` to the background asyncio loop and optionally notify UI."""
        loop = self.loop
        if self._relay is None and QGuiApplication.instance() is not None:
            self._relay = _UiCallbackRelay()
        fut: concurrent.futures.Future[T] = asyncio.run_coroutine_threadsafe(coro, loop)

        if on_done is not None or on_error is not None:
            relay = self._relay

            def _after(f: concurrent.futures.Future[T]) -> None:
                try:
                    result = f.result()
                except BaseException as exc:
                    if on_error is not None:
                        if relay is not None:
                            relay.dispatch(on_error, exc)
                        else:
                            on_error(exc)
                    else:
                        logger.exception("AsyncEngineThread task failed", exc_info=exc)
                    return
                if on_done is not None:
                    if relay is not None:
                        relay.dispatch(on_done, result)
                    else:
                        on_done(result)

            fut.add_done_callback(_after)
        return fut

    def run_sync(self, coro: Coroutine[Any, Any, T], timeout: float = 10.0) -> T:
        """Submit `coro` and block caller until result arrives (for teardown/CLI)."""
        return self.submit(coro).result(timeout=timeout)

    def stop(self, timeout: float = 3.0) -> None:
        with self._lock:
            loop = self._loop
            thread = self._thread
            self._loop = None
            self._thread = None
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(loop.stop)
            except RuntimeError:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
