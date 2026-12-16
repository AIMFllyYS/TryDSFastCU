"""Deterministic local risk classifier (`LocalSafetyGuard`) and global kill-switch (`SafetyMonitor`).

`SafetyMonitor` runs a lightweight dedicated Win32 message-pump thread supporting:
- Global `RegisterHotKey` with `MOD_NOREPEAT` (defaults: `ctrl+shift+f12`, `alt+shift+esc`, `ctrl+alt+s`;
  explicitly rejects Windows 11 reserved `ctrl+shift+esc` and bare `f12`).
- Optional `WH_KEYBOARD_LL` (non-injected double-tap `Esc` <= 350ms -> emergency stop).
- Optional `WH_MOUSE_LL` (physical cursor movement with `(flags & LLMHF_INJECTED) == 0`
  exceeding `mouse_yield_threshold_px` while AI is active -> instant human takeover yield).
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import math
import re
import sys
import threading
import time
from collections.abc import Callable, Sequence

from ..core.config import RESERVED_WIN11_HOTKEYS, SafetyConfig
from ..core.models import ActionSpec, RiskLevel
from .win32_input import ULONG_PTR, get_cursor_phys, resolve_vk

logger = logging.getLogger(__name__)

# --- Win32 Hotkey & Hook Constants ---
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

WM_QUIT = 0x0012
WM_KEYDOWN = 0x0100
WM_SYSKEYDOWN = 0x0104
WM_MOUSEMOVE = 0x0200
WM_HOTKEY = 0x0312
WM_APP_DOUBLE_ESC = 0x8001
WM_APP_MOUSE_YIELD = 0x8002

PM_NOREMOVE = 0x0000

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
HC_ACTION = 0

VK_ESCAPE = 0x1B
LLKHF_INJECTED = 0x00000010
LLMHF_INJECTED = 0x00000001

HOTKEY_ID_EMERGENCY = 1
HOTKEY_ID_SECONDARY = 2
HOTKEY_ID_TOGGLE_STREAM = 3

HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wt.WPARAM, wt.LPARAM)


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wt.DWORD),
        ("scanCode", wt.DWORD),
        ("flags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wt.POINT),
        ("mouseData", wt.DWORD),
        ("flags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


if sys.platform == "win32":
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
    _user32.RegisterHotKey.restype = wt.BOOL
    _user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
    _user32.UnregisterHotKey.restype = wt.BOOL

    _user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wt.HINSTANCE, wt.DWORD]
    _user32.SetWindowsHookExW.restype = wt.HHOOK
    _user32.UnhookWindowsHookEx.argtypes = [wt.HHOOK]
    _user32.UnhookWindowsHookEx.restype = wt.BOOL
    _user32.CallNextHookEx.argtypes = [wt.HHOOK, ctypes.c_int, wt.WPARAM, wt.LPARAM]
    _user32.CallNextHookEx.restype = ctypes.c_ssize_t

    _user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
    _user32.GetMessageW.restype = ctypes.c_int
    _user32.PeekMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT]
    _user32.PeekMessageW.restype = wt.BOOL
    _user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]
    _user32.PostThreadMessageW.restype = wt.BOOL

    _kernel32.GetCurrentThreadId.argtypes = []
    _kernel32.GetCurrentThreadId.restype = wt.DWORD
else:
    _user32 = None  # type: ignore[assignment]
    _kernel32 = None  # type: ignore[assignment]


# --- Deterministic Local Safety Guard ---

_KEY_CANONICAL_ALIASES: dict[str, str] = {
    "control": "ctrl",
    "lctrl": "ctrl",
    "rctrl": "ctrl",
    "lcontrol": "ctrl",
    "rcontrol": "ctrl",
    "menu": "alt",
    "lalt": "alt",
    "ralt": "alt",
    "lshift": "shift",
    "rshift": "shift",
    "lwin": "win",
    "rwin": "win",
    "windows": "win",
    "meta": "win",
    "super": "win",
    "cmd": "win",
    "del": "delete",
    "escape": "esc",
    "return": "enter",
}

_DESTRUCTIVE_HOTKEY_COMBOS: tuple[tuple[frozenset[str], str], ...] = (
    (frozenset({"shift", "delete"}), "Shift+Delete permanently deletes items bypassing Recycle Bin"),
    (frozenset({"alt", "f4"}), "Alt+F4 force-closes the active window"),
    (frozenset({"ctrl", "alt", "delete"}), "Ctrl+Alt+Del triggers Windows security screen"),
    (frozenset({"win", "l"}), "Win+L locks the workstation"),
)

_CAUTION_HOTKEY_COMBOS: tuple[tuple[frozenset[str], str], ...] = (
    (frozenset({"ctrl", "w"}), "Ctrl+W closes the active tab or document"),
    (frozenset({"ctrl", "f4"}), "Ctrl+F4 closes the active sub-window or tab"),
    (frozenset({"ctrl", "q"}), "Ctrl+Q quits the active application"),
)

_DESTRUCTIVE_TEXT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"\brm\s+(?:-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r|-r\s+-f|-f\s+-r|--recursive\s+--force|--force\s+--recursive)\b",
            re.IGNORECASE,
        ),
        "Destructive recursive file deletion command (rm -rf)",
    ),
    (
        re.compile(r"\bdel\s+(?:/[a-z]+\s+)*/f\b", re.IGNORECASE),
        "Destructive forced file deletion command (del /f)",
    ),
    (
        re.compile(r"\b(?:rd|rmdir)\s+(?:/[a-z]+\s+)*/s\b", re.IGNORECASE),
        "Destructive recursive directory removal command (rd /s)",
    ),
    (
        re.compile(r"\bformat\s+", re.IGNORECASE),
        "Destructive disk formatting command (format)",
    ),
    (
        re.compile(r"\bshutdown\b", re.IGNORECASE),
        "Destructive system shutdown/restart command (shutdown)",
    ),
    (
        re.compile(r"\bremove-item\b[^\n]*(?:-recurse[^\n]*-force|-force[^\n]*-recurse)", re.IGNORECASE),
        "Destructive PowerShell Remove-Item -Recurse -Force command",
    ),
    (
        re.compile(r"\b(?:diskpart|bcdedit|mkfs)\b|\breg\s+delete\b", re.IGNORECASE),
        "Destructive system/disk/registry command",
    ),
)

_MODIFIER_MAP: dict[str, int] = {
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "lwin": MOD_WIN,
    "rwin": MOD_WIN,
    "windows": MOD_WIN,
    "meta": MOD_WIN,
    "super": MOD_WIN,
    "cmd": MOD_WIN,
}


def _normalize_key_set(keys: Sequence[str] | str | None) -> frozenset[str]:
    if keys is None:
        return frozenset()
    if isinstance(keys, str):
        raw_tokens = [tok.strip().lower() for tok in keys.split("+") if tok.strip()]
    else:
        raw_tokens = [str(tok).strip().lower() for tok in keys if str(tok).strip()]
    return frozenset(_KEY_CANONICAL_ALIASES.get(tok, tok) for tok in raw_tokens)


class LocalSafetyGuard:
    """Deterministic local rule engine classifying `ActionSpec` risk levels."""

    def explain_risk(self, action: ActionSpec) -> tuple[RiskLevel, str]:
        """Return `(RiskLevel, reason)` using strict precedence `destructive > caution > safe`."""
        model_risk: RiskLevel = action.risk
        if model_risk == "destructive":
            return "destructive", "Model flagged action as destructive"

        if action.op == "hotkey":
            raw_keys = action.params.get("keys")
            if raw_keys is None and "key" in action.params:
                raw_keys = action.params.get("key")
            key_set = _normalize_key_set(raw_keys)
            for combo, reason in _DESTRUCTIVE_HOTKEY_COMBOS:
                if combo.issubset(key_set):
                    return "destructive", reason
            for combo, reason in _CAUTION_HOTKEY_COMBOS:
                if combo == key_set:
                    return "caution", reason
            if key_set == frozenset({"alt", "tab"}) and model_risk == "caution":
                return "caution", "Alt+Tab window switch flagged as caution"

        if action.op == "type_text":
            text = str(action.params.get("text") or "")
            if text:
                for pattern, reason in _DESTRUCTIVE_TEXT_PATTERNS:
                    if pattern.search(text):
                        return "destructive", reason

        if model_risk == "caution":
            return "caution", "Model flagged action as caution"

        return "safe", ""

    def classify_risk(self, action: ActionSpec) -> RiskLevel:
        """Deterministically classify `action` into `'safe'`, `'caution'`, or `'destructive'`."""
        level, _ = self.explain_risk(action)
        return level


def parse_hotkey_spec(hotkey_str: str) -> tuple[int, int]:
    """Parse a hotkey chord string (e.g. `'ctrl+shift+f12'`) into `(win32_mods, vk_code)`.

    Always sets `MOD_NOREPEAT` and explicitly rejects Windows 11 reserved hotkeys
    (`ctrl+shift+esc`, bare `f12`).
    """
    tokens = [part.strip().lower() for part in hotkey_str.split("+") if part.strip()]
    if not tokens:
        raise ValueError("Hotkey string cannot be empty.")

    normalized = "+".join(_KEY_CANONICAL_ALIASES.get(tok, tok) for tok in tokens)
    if normalized in RESERVED_WIN11_HOTKEYS or "+".join(tokens) in RESERVED_WIN11_HOTKEYS:
        raise ValueError(
            f"Hotkey {hotkey_str!r} is reserved by Windows 11 (RegisterHotKey Error 1409); "
            "use 'ctrl+shift+f12', 'alt+shift+esc', or 'ctrl+alt+s'."
        )

    mods = MOD_NOREPEAT
    main_keys: list[str] = []
    for tok in tokens:
        if tok in _MODIFIER_MAP:
            mods |= _MODIFIER_MAP[tok]
        else:
            main_keys.append(tok)

    if len(main_keys) != 1:
        raise ValueError(
            f"Hotkey {hotkey_str!r} must specify exactly one primary key (got {main_keys!r})."
        )

    vk = resolve_vk(main_keys[0])
    return mods, vk


class SafetyMonitor:
    """Global Win32 hotkey (`RegisterHotKey`) + optional low-level keyboard/mouse safety monitor.

    Implements `SafetyMonitorProtocol`. Runs a lightweight dedicated Win32 message-pump
    thread cleanly terminated via `PostThreadMessageW(..., WM_QUIT)` on `stop()`.
    """

    def __init__(
        self,
        config: SafetyConfig | None = None,
        *,
        enable_hooks: bool | None = None,
    ) -> None:
        self._config = config if config is not None else SafetyConfig()
        self._enable_hooks_override = enable_hooks

        self._lock = threading.RLock()
        self._running = False
        self._ai_active = False
        self._thread: threading.Thread | None = None
        self._thread_id: int = 0

        self._on_emergency_stop: Callable[[str], None] | None = None
        self._on_toggle_stream: Callable[[], None] | None = None
        self._on_physical_mouse_yield: Callable[[int], None] | None = None

        # Low-level hook state
        self._last_esc_mono: float = 0.0
        self._mouse_anchor: tuple[int, int] | None = None

        # Keep ctypes callback trampolines alive while hooks are installed
        self._kb_hook_proc: object | None = None
        self._mouse_hook_proc: object | None = None

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    @property
    def ai_active(self) -> bool:
        with self._lock:
            return self._ai_active

    def update_config(self, config: SafetyConfig) -> None:
        """Update runtime `SafetyConfig` safely under lock so UI toggles apply immediately."""
        with self._lock:
            self._config = config
            if not config.enable_double_esc_abort:
                self._last_esc_mono = 0.0
            if not config.enable_mouse_yield:
                self._mouse_anchor = None

    def set_ai_active(self, active: bool) -> None:
        """Enable or disable physical mouse yield tracking while AI is executing."""
        with self._lock:
            self._ai_active = bool(active)
            if active:
                self._mouse_anchor = get_cursor_phys()
            else:
                self._mouse_anchor = None

    def process_key_event(
        self,
        vk_code: int,
        flags: int,
        *,
        now_mono: float | None = None,
    ) -> bool:
        """Pure state-machine check for non-injected double-tap `Esc` within window.

        Returns `True` when the second physical `Esc` triggers emergency stop.
        """
        if flags & LLKHF_INJECTED:
            return False
        if vk_code != VK_ESCAPE:
            return False

        now = time.perf_counter() if now_mono is None else float(now_mono)
        with self._lock:
            if not self._config.enable_double_esc_abort:
                return False
            prev = self._last_esc_mono
            if prev > 0.0 and (now - prev) * 1000.0 <= self._config.double_esc_window_ms:
                self._last_esc_mono = 0.0
                return True
            self._last_esc_mono = now
            return False

    def process_mouse_event(self, x: int, y: int, flags: int) -> int | None:
        """Pure state-machine check for physical user mouse movement during active AI execution.

        Updates anchor on AI-injected moves (`LLMHF_INJECTED`) so small physical nudges after
        an AI glide do not false-trigger. Returns movement distance in px when yield triggers,
        else `None`.
        """
        with self._lock:
            if not self._ai_active or not self._config.enable_mouse_yield:
                return None

            if flags & LLMHF_INJECTED:
                self._mouse_anchor = (int(x), int(y))
                return None

            if self._mouse_anchor is None:
                self._mouse_anchor = (int(x), int(y))
                return None

            ax, ay = self._mouse_anchor
            dist = int(round(math.hypot(int(x) - ax, int(y) - ay)))
            if dist > self._config.mouse_yield_threshold_px:
                # Disarm until orchestrator resumes so a single swipe triggers one yield event
                self._ai_active = False
                self._mouse_anchor = (int(x), int(y))
                return dist
            return None

    def start(
        self,
        *,
        on_emergency_stop: Callable[[str], None],
        on_toggle_stream: Callable[[], None] | None = None,
        on_physical_mouse_yield: Callable[[int], None] | None = None,
    ) -> dict[str, bool]:
        """Start the Win32 hotkey/hook pump thread and return registration status per feature."""
        with self._lock:
            if self._running:
                self.stop()

            self._on_emergency_stop = on_emergency_stop
            self._on_toggle_stream = on_toggle_stream
            self._on_physical_mouse_yield = on_physical_mouse_yield
            self._last_esc_mono = 0.0
            self._mouse_anchor = None

            if sys.platform != "win32" or _user32 is None or _kernel32 is None:
                return {
                    "emergency_hotkey": False,
                    "secondary_hotkey": False,
                    "toggle_stream_hotkey": False,
                    "keyboard_hook": False,
                    "mouse_hook": False,
                }

            # Validate configured hotkeys upfront before spawning the pump thread
            hotkeys = [
                ("emergency_hotkey", HOTKEY_ID_EMERGENCY, parse_hotkey_spec(self._config.emergency_hotkey)),
                ("secondary_hotkey", HOTKEY_ID_SECONDARY, parse_hotkey_spec(self._config.secondary_hotkey)),
                ("toggle_stream_hotkey", HOTKEY_ID_TOGGLE_STREAM, parse_hotkey_spec(self._config.toggle_stream_hotkey)),
            ]

            ready_evt = threading.Event()
            status: dict[str, bool] = {
                "emergency_hotkey": False,
                "secondary_hotkey": False,
                "toggle_stream_hotkey": False,
                "keyboard_hook": False,
                "mouse_hook": False,
            }

            thread = threading.Thread(
                target=self._pump_loop,
                args=(hotkeys, ready_evt, status),
                name="SafetyMonitorPump",
                daemon=True,
            )
            self._thread = thread
            self._running = True
            thread.start()

        ready_evt.wait(timeout=2.0)
        return dict(status)

    def stop(self) -> None:
        """Post `WM_QUIT` to the Win32 message-pump thread, unhook all hooks, and join cleanly."""
        with self._lock:
            thread = self._thread
            tid = self._thread_id
            self._running = False
            self._ai_active = False
            self._mouse_anchor = None

        if sys.platform == "win32" and _user32 is not None and tid:
            _user32.PostThreadMessageW(wt.DWORD(tid), wt.UINT(WM_QUIT), wt.WPARAM(0), wt.LPARAM(0))

        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)

        with self._lock:
            self._thread = None
            self._thread_id = 0
            self._kb_hook_proc = None
            self._mouse_hook_proc = None

    def _safe_invoke(self, fn: Callable[..., None] | None, *args: object) -> None:
        if fn is None:
            return
        try:
            fn(*args)
        except Exception:
            logger.exception("Unhandled exception in SafetyMonitor callback %r", fn)

    def _pump_loop(
        self,
        hotkeys: list[tuple[str, int, tuple[int, int]]],
        ready_evt: threading.Event,
        status: dict[str, bool],
    ) -> None:
        tid = int(_kernel32.GetCurrentThreadId())
        with self._lock:
            self._thread_id = tid

        # Materialize this thread's Win32 message queue before signalling ready
        msg = wt.MSG()
        _user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_NOREMOVE)

        registered_ids: list[int] = []
        kb_hook: wt.HHOOK | None = None
        mouse_hook: wt.HHOOK | None = None

        try:
            for name, hid, (mods, vk) in hotkeys:
                ctypes.set_last_error(0)
                ok = bool(_user32.RegisterHotKey(None, hid, wt.UINT(mods), wt.UINT(vk)))
                status[name] = ok
                if ok:
                    registered_ids.append(hid)
                else:
                    logger.warning(
                        "RegisterHotKey failed for %s (id=%d, win32_err=%d)",
                        name,
                        hid,
                        ctypes.get_last_error(),
                    )

            allow_kb = (
                self._config.enable_double_esc_abort
                if self._enable_hooks_override is None
                else self._enable_hooks_override
            )
            allow_mouse = (
                self._config.enable_mouse_yield
                if self._enable_hooks_override is None
                else self._enable_hooks_override
            )

            if allow_kb:
                @HOOKPROC
                def _kb_proc(n_code: int, w_param: int, l_param: int) -> int:
                    if n_code == HC_ACTION and w_param in (WM_KEYDOWN, WM_SYSKEYDOWN):
                        kb = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                        if self.process_key_event(int(kb.vkCode), int(kb.flags)):
                            _user32.PostThreadMessageW(
                                wt.DWORD(tid),
                                wt.UINT(WM_APP_DOUBLE_ESC),
                                wt.WPARAM(0),
                                wt.LPARAM(0),
                            )
                    return int(_user32.CallNextHookEx(None, n_code, w_param, l_param))

                self._kb_hook_proc = _kb_proc
                ctypes.set_last_error(0)
                kb_hook = _user32.SetWindowsHookExW(WH_KEYBOARD_LL, _kb_proc, None, 0)
                status["keyboard_hook"] = bool(kb_hook)

            if allow_mouse:
                @HOOKPROC
                def _mouse_proc(n_code: int, w_param: int, l_param: int) -> int:
                    if n_code == HC_ACTION and w_param == WM_MOUSEMOVE and self._ai_active:
                        ms = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                        dist = self.process_mouse_event(int(ms.pt.x), int(ms.pt.y), int(ms.flags))
                        if dist is not None:
                            _user32.PostThreadMessageW(
                                wt.DWORD(tid),
                                wt.UINT(WM_APP_MOUSE_YIELD),
                                wt.WPARAM(dist),
                                wt.LPARAM(0),
                            )
                    return int(_user32.CallNextHookEx(None, n_code, w_param, l_param))

                self._mouse_hook_proc = _mouse_proc
                ctypes.set_last_error(0)
                mouse_hook = _user32.SetWindowsHookExW(WH_MOUSE_LL, _mouse_proc, None, 0)
                status["mouse_hook"] = bool(mouse_hook)

            ready_evt.set()

            while True:
                ret = int(_user32.GetMessageW(ctypes.byref(msg), None, 0, 0))
                if ret <= 0:
                    break
                if msg.message == WM_HOTKEY:
                    hid = int(msg.wParam)
                    if hid == HOTKEY_ID_EMERGENCY:
                        self._safe_invoke(self._on_emergency_stop, "emergency_hotkey")
                    elif hid == HOTKEY_ID_SECONDARY:
                        self._safe_invoke(self._on_emergency_stop, "secondary_hotkey")
                    elif hid == HOTKEY_ID_TOGGLE_STREAM:
                        self._safe_invoke(self._on_toggle_stream)
                elif msg.message == WM_APP_DOUBLE_ESC:
                    self._safe_invoke(self._on_emergency_stop, "double_esc")
                elif msg.message == WM_APP_MOUSE_YIELD:
                    self._safe_invoke(self._on_physical_mouse_yield, int(msg.wParam))
        finally:
            if kb_hook:
                _user32.UnhookWindowsHookEx(kb_hook)
            if mouse_hook:
                _user32.UnhookWindowsHookEx(mouse_hook)
            for hid in registered_ids:
                _user32.UnregisterHotKey(None, hid)
            with self._lock:
                self._running = False
                self._thread_id = 0
                self._kb_hook_proc = None
                self._mouse_hook_proc = None
            ready_evt.set()
