"""Win32 `SendInput` 64-bit ABI structs, DPI-exact coordinate math, and human-like input helpers.

All pure `INPUT` builders are strictly decoupled from `_send_inputs(...)` so
`dry_run=True` mode and unit tests validate every exact struct without ever calling
`user32.SendInput`.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import sys
import threading
import time
from collections.abc import Sequence

from ..core.display import CoordinateMapper, DisplayGeometry, probe_display_geometry
from ..core.models import MonitorSpec

# --- Win32 Input Constants ---
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
INPUT_HARDWARE = 2

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_SCANCODE = 0x0008

WHEEL_DELTA = 120
MAPVK_VK_TO_VSC = 0
HOTKEY_STAGE_DELAY_S = 0.015  # 15ms hold so Win11 WinUI3/XAML GetAsyncKeyState sees modifiers down
PRE_CLICK_SETTLE_S = 0.012  # 12ms hover settle after cursor snap before mouse down
CLICK_HOLD_DELAY_S = 0.022  # 22ms (>1 frame @ 60Hz) button hold so Chromium/Electron/QQ never drops clicks
RIGHT_CLICK_MENU_SETTLE_S = 0.100  # 100ms post-right-click settle so context menus finish opening

_ACTIVE_INPUT_LOCK = threading.Lock()
_ACTIVE_MOUSE_BUTTONS: set[str] = set()
_ACTIVE_VKS: set[int] = set()


def _track_mouse_button(button: str, pressed: bool) -> None:
    key = button.strip().lower()
    with _ACTIVE_INPUT_LOCK:
        if pressed:
            _ACTIVE_MOUSE_BUTTONS.add(key)
        else:
            _ACTIVE_MOUSE_BUTTONS.discard(key)


def _track_vk(vk: int, pressed: bool) -> None:
    code = int(vk)
    with _ACTIVE_INPUT_LOCK:
        if pressed:
            _ACTIVE_VKS.add(code)
        else:
            _ACTIVE_VKS.discard(code)


def release_active_inputs(*, dry_run: bool = False) -> int:
    """Release any mouse buttons or keyboard keys currently held by our actuator.

    Safe and idempotent: never touches physical keys/buttons pressed by the human user;
    prevents stuck `MOUSEEVENTF_LEFTDOWN` or modifier keys from turning subsequent mouse
    moves into unintended full-screen drag selections.
    """
    with _ACTIVE_INPUT_LOCK:
        buttons = list(_ACTIVE_MOUSE_BUTTONS)
        vks = list(_ACTIVE_VKS)
        _ACTIVE_MOUSE_BUTTONS.clear()
        _ACTIVE_VKS.clear()

    cleanup: list[INPUT] = []
    for btn in buttons:
        if btn in _BUTTON_FLAGS:
            cleanup.extend(build_mouse_button_inputs(btn, down=False, up=True))
    for vk in reversed(vks):
        cleanup.append(build_key_input(vk, key_up=True))
    if not cleanup:
        return 0
    return _send_inputs(cleanup, dry_run=dry_run)

ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class ActionAbortedError(RuntimeError):
    """Raised immediately when an in-progress input action sees `abort_flag.is_set()`."""


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wt.LONG),
        ("dy", wt.LONG),
        ("mouseData", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wt.WORD),
        ("wScan", wt.WORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wt.DWORD),
        ("wParamL", wt.WORD),
        ("wParamH", wt.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("_u",)
    _fields_ = [
        ("type", wt.DWORD),
        ("_u", _INPUT_UNION),
    ]


# Verify exact Win64 ABI struct layout at import time (40 bytes on x64, 28 on x86)
_EXPECTED_INPUT_SIZE = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
assert ctypes.sizeof(INPUT) == _EXPECTED_INPUT_SIZE, (
    f"Unexpected Win32 INPUT struct size: {ctypes.sizeof(INPUT)} != {_EXPECTED_INPUT_SIZE}"
)


if sys.platform == "win32":
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _user32.SendInput.argtypes = [wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    _user32.SendInput.restype = wt.UINT
    _user32.MapVirtualKeyW.argtypes = [wt.UINT, wt.UINT]
    _user32.MapVirtualKeyW.restype = wt.UINT
    _user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
    _user32.GetCursorPos.restype = wt.BOOL
    _user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    _user32.SetCursorPos.restype = wt.BOOL
else:
    _user32 = None  # type: ignore[assignment]


# --- Virtual Key & Extended Key Tables ---
VK_MAP: dict[str, int] = {
    # Letters A-Z
    **{chr(c).lower(): c for c in range(ord("A"), ord("Z") + 1)},
    # Digits 0-9
    **{str(d): ord(str(d)) for d in range(10)},
    # Function keys F1-F24
    **{f"f{n}": 0x6F + n for n in range(1, 25)},
    # Numpad digits
    **{f"numpad{d}": 0x60 + d for d in range(10)},
    **{f"num{d}": 0x60 + d for d in range(10)},
    # Modifiers
    "ctrl": 0x11,
    "control": 0x11,
    "lctrl": 0xA2,
    "lcontrol": 0xA2,
    "rctrl": 0xA3,
    "rcontrol": 0xA3,
    "alt": 0x12,
    "menu": 0x12,
    "lalt": 0xA4,
    "ralt": 0xA5,
    "altgr": 0xA5,
    "shift": 0x10,
    "lshift": 0xA0,
    "rshift": 0xA1,
    "win": 0x5B,
    "lwin": 0x5B,
    "windows": 0x5B,
    "meta": 0x5B,
    "super": 0x5B,
    "cmd": 0x5B,
    "rwin": 0x5C,
    "apps": 0x5D,
    "contextmenu": 0x5D,
    # Navigation & editing
    "backspace": 0x08,
    "back": 0x08,
    "bs": 0x08,
    "tab": 0x09,
    "clear": 0x0C,
    "enter": 0x0D,
    "return": 0x0D,
    "pause": 0x13,
    "break": 0x13,
    "capslock": 0x14,
    "caps_lock": 0x14,
    "caps": 0x14,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "spacebar": 0x20,
    " ": 0x20,
    "pageup": 0x21,
    "page_up": 0x21,
    "pgup": 0x21,
    "prior": 0x21,
    "pagedown": 0x22,
    "page_down": 0x22,
    "pgdn": 0x22,
    "next": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "arrowleft": 0x25,
    "arrow_left": 0x25,
    "up": 0x26,
    "arrowup": 0x26,
    "arrow_up": 0x26,
    "right": 0x27,
    "arrowright": 0x27,
    "arrow_right": 0x27,
    "down": 0x28,
    "arrowdown": 0x28,
    "arrow_down": 0x28,
    "printscreen": 0x2C,
    "print_screen": 0x2C,
    "prtsc": 0x2C,
    "snapshot": 0x2C,
    "insert": 0x2D,
    "ins": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
    # Locks & Numpad ops
    "numlock": 0x90,
    "num_lock": 0x90,
    "scrolllock": 0x91,
    "scroll_lock": 0x91,
    "multiply": 0x6A,
    "add": 0x6B,
    "subtract": 0x6D,
    "decimal": 0x6E,
    "divide": 0x6F,
    # Media keys
    "volume_mute": 0xAD,
    "mute": 0xAD,
    "volume_down": 0xAE,
    "volume_up": 0xAF,
    "media_next": 0xB0,
    "media_prev": 0xB1,
    "media_stop": 0xB2,
    "media_play_pause": 0xB3,
    # US keyboard OEM punctuation
    "semicolon": 0xBA,
    ";": 0xBA,
    "equal": 0xBB,
    "equals": 0xBB,
    "plus": 0xBB,
    "=": 0xBB,
    "+": 0xBB,
    "comma": 0xBC,
    ",": 0xBC,
    "minus": 0xBD,
    "-": 0xBD,
    "period": 0xBE,
    "dot": 0xBE,
    ".": 0xBE,
    "slash": 0xBF,
    "/": 0xBF,
    "grave": 0xC0,
    "backtick": 0xC0,
    "`": 0xC0,
    "~": 0xC0,
    "lbracket": 0xDB,
    "[": 0xDB,
    "backslash": 0xDC,
    "\\": 0xDC,
    "rbracket": 0xDD,
    "]": 0xDD,
    "quote": 0xDE,
    "apostrophe": 0xDE,
    "'": 0xDE,
}

# Win32 keys requiring KEYEVENTF_EXTENDEDKEY (0x0001)
EXTENDED_VKS: frozenset[int] = frozenset(
    {
        0x5B,  # VK_LWIN
        0x5C,  # VK_RWIN
        0x5D,  # VK_APPS
        0x21,  # VK_PRIOR (PageUp)
        0x22,  # VK_NEXT (PageDown)
        0x23,  # VK_END
        0x24,  # VK_HOME
        0x25,  # VK_LEFT
        0x26,  # VK_UP
        0x27,  # VK_RIGHT
        0x28,  # VK_DOWN
        0x2C,  # VK_SNAPSHOT (PrintScreen)
        0x2D,  # VK_INSERT
        0x2E,  # VK_DELETE
        0x6F,  # VK_DIVIDE
        0x90,  # VK_NUMLOCK
        0xA3,  # VK_RCONTROL
        0xA5,  # VK_RMENU
    }
)

_BUTTON_FLAGS: dict[str, tuple[int, int]] = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}


def resolve_vk(key: str | int) -> int:
    """Resolve a key name (case-insensitive, aliases supported) or int VK code to a Win32 VK."""
    if isinstance(key, int):
        if 0 <= key <= 0xFF:
            return key
        raise ValueError(f"Virtual-key code out of range: {key}")
    if key == " ":
        return VK_MAP[" "]
    cleaned = key.strip().lower()
    if not cleaned:
        raise ValueError("Key name cannot be empty.")
    if cleaned in VK_MAP:
        return VK_MAP[cleaned]
    compact = cleaned.replace("-", "_").replace(" ", "_")
    if compact in VK_MAP:
        return VK_MAP[compact]
    squashed = compact.replace("_", "")
    if squashed in VK_MAP:
        return VK_MAP[squashed]
    raise ValueError(f"Unknown key name: {key!r}")


def vk_to_scancode(vk: int) -> int:
    """Map a Win32 virtual-key code to its hardware scan code via `MapVirtualKeyW(vk, 0)`."""
    if sys.platform != "win32" or _user32 is None:
        return 0
    return int(_user32.MapVirtualKeyW(int(vk), MAPVK_VK_TO_VSC))


def _mapper_for_spec(spec: MonitorSpec | DisplayGeometry) -> CoordinateMapper:
    if isinstance(spec, DisplayGeometry):
        return CoordinateMapper(spec)
    return CoordinateMapper.from_monitor_spec(spec)


def norm_to_phys(nx: int | float, ny: int | float, spec: MonitorSpec | DisplayGeometry) -> tuple[int, int]:
    """Convert normalized `[0, 1000]` coordinates to exact physical monitor pixels `(width - 1, height - 1)`."""
    return _mapper_for_spec(spec).norm_to_phys(nx, ny)


def phys_to_abs(px: int, py: int, spec: MonitorSpec | DisplayGeometry) -> tuple[int, int]:
    """Convert physical pixels to Win32 `MOUSEEVENTF_ABSOLUTE` `[0, 65535]` units with 0px round-trip error."""
    ax, ay, _flags = _mapper_for_spec(spec).phys_to_sendinput_abs(px, py)
    return ax, ay


def phys_to_abs_with_flags(px: int, py: int, spec: MonitorSpec | DisplayGeometry) -> tuple[int, int, int]:
    """Convert physical pixels to `(ax, ay, extra_flags)` using unified `DisplayGeometry` (virtual desk aware)."""
    return _mapper_for_spec(spec).phys_to_sendinput_abs(px, py)


def verify_and_snap_cursor(target_px: int, target_py: int, *, dry_run: bool = False, tolerance_px: int = 2) -> None:
    """Verify cursor landed within `tolerance_px` of `(target_px, target_py)`; snap via `SetCursorPos` if off."""
    if dry_run or sys.platform != "win32" or _user32 is None:
        return
    cur = get_cursor_phys()
    if cur is None:
        return
    if abs(cur[0] - target_px) > tolerance_px or abs(cur[1] - target_py) > tolerance_px:
        _user32.SetCursorPos(int(target_px), int(target_py))


def get_cursor_phys() -> tuple[int, int] | None:
    """Read the current physical cursor position without modifying cursor state."""
    if sys.platform != "win32" or _user32 is None:
        return None
    pt = wt.POINT()
    if not _user32.GetCursorPos(ctypes.byref(pt)):
        return None
    return int(pt.x), int(pt.y)


# --- Pure Win32 INPUT Builders (Never call SendInput) ---


def build_mouse_abs_input(ax: int, ay: int, *, extra_flags: int = 0) -> INPUT:
    """Build a single absolute-coordinate mouse move `INPUT` struct."""
    inp = INPUT(type=INPUT_MOUSE)
    inp.mi = MOUSEINPUT(
        dx=max(0, min(65535, int(ax))),
        dy=max(0, min(65535, int(ay))),
        mouseData=0,
        dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | int(extra_flags),
        time=0,
        dwExtraInfo=0,
    )
    return inp


def build_mouse_button_inputs(
    button: str = "left",
    *,
    down: bool = True,
    up: bool = True,
) -> list[INPUT]:
    """Build mouse button press and/or release `INPUT` structs."""
    key = button.strip().lower()
    if key not in _BUTTON_FLAGS:
        raise ValueError(f"Unsupported mouse button: {button!r}")
    down_flag, up_flag = _BUTTON_FLAGS[key]
    items: list[INPUT] = []
    if down:
        d = INPUT(type=INPUT_MOUSE)
        d.mi = MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=down_flag, time=0, dwExtraInfo=0)
        items.append(d)
    if up:
        u = INPUT(type=INPUT_MOUSE)
        u.mi = MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=up_flag, time=0, dwExtraInfo=0)
        items.append(u)
    return items


def build_wheel_input(delta: int, *, horizontal: bool = False) -> INPUT:
    """Build a vertical (`MOUSEEVENTF_WHEEL`) or horizontal (`MOUSEEVENTF_HWHEEL`) wheel `INPUT`."""
    flag = MOUSEEVENTF_HWHEEL if horizontal else MOUSEEVENTF_WHEEL
    inp = INPUT(type=INPUT_MOUSE)
    inp.mi = MOUSEINPUT(
        dx=0,
        dy=0,
        mouseData=int(delta) & 0xFFFFFFFF,
        dwFlags=flag,
        time=0,
        dwExtraInfo=0,
    )
    return inp


def build_key_input(vk: int | str, *, key_up: bool = False) -> INPUT:
    """Build a keyboard `INPUT` with hardware scancode and `KEYEVENTF_EXTENDEDKEY` when required."""
    vk_code = resolve_vk(vk)
    sc = vk_to_scancode(vk_code)
    flags = KEYEVENTF_EXTENDEDKEY if vk_code in EXTENDED_VKS else 0
    if key_up:
        flags |= KEYEVENTF_KEYUP
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.ki = KEYBDINPUT(
        wVk=vk_code,
        wScan=sc,
        dwFlags=flags,
        time=0,
        dwExtraInfo=0,
    )
    return inp


def build_hotkey_inputs(keys: Sequence[str | int]) -> list[INPUT]:
    """Build key-down (forward order) followed by key-up (reverse order) `INPUT` structs."""
    if not keys:
        raise ValueError("Hotkey requires at least one key.")
    vks = [resolve_vk(k) for k in keys]
    items = [build_key_input(vk, key_up=False) for vk in vks]
    items.extend(build_key_input(vk, key_up=True) for vk in reversed(vks))
    return items


def _send_inputs(inputs: Sequence[INPUT], *, dry_run: bool = False) -> int:
    """Dispatch Win32 `INPUT` array via `user32.SendInput`, or return count directly if `dry_run`."""
    count = len(inputs)
    if count == 0:
        return 0
    if dry_run:
        return count
    if sys.platform != "win32" or _user32 is None:
        raise OSError("Win32 SendInput is only available on Windows.")
    arr = (INPUT * count)(*inputs)
    return int(_user32.SendInput(count, arr, ctypes.sizeof(INPUT)))


# --- Cubic Easing & Interruptible Human-Like Helpers ---


def _check_abort(abort_flag: threading.Event | None) -> None:
    if abort_flag is not None and abort_flag.is_set():
        raise ActionAbortedError("Input action aborted via abort_flag.")


def _sleep_interruptible(
    seconds: float,
    abort_flag: threading.Event | None,
    *,
    dry_run: bool = False,
) -> None:
    _check_abort(abort_flag)
    if dry_run or seconds <= 0.0:
        return
    if abort_flag is not None:
        if abort_flag.wait(seconds):
            raise ActionAbortedError("Input action aborted during dwell.")
    else:
        time.sleep(seconds)


def _cubic_ease_in_out(t: float) -> float:
    t = max(0.0, min(1.0, t))
    if t < 0.5:
        return 4.0 * t * t * t
    return 1.0 - ((-2.0 * t + 2.0) ** 3) / 2.0


def compute_glide_points(
    start_px: int,
    start_py: int,
    end_px: int,
    end_py: int,
    *,
    steps: int = 5,
) -> list[tuple[int, int]]:
    """Compute `steps` cubic-eased pixel points ending exactly at `(end_px, end_py)`."""
    n = max(1, int(steps))
    points: list[tuple[int, int]] = []
    dx = end_px - start_px
    dy = end_py - start_py
    for i in range(1, n + 1):
        if i == n:
            points.append((end_px, end_py))
        else:
            eased = _cubic_ease_in_out(i / n)
            points.append((int(round(start_px + dx * eased)), int(round(start_py + dy * eased))))
    return points


def _to_wheel_delta(amount: int) -> int:
    """Convert notch counts (|amount| <= 20) to Win32 WHEEL_DELTA units, passing raw deltas through."""
    val = int(amount)
    if val == 0:
        return 0
    if abs(val) <= 20:
        return val * WHEEL_DELTA
    return val


def _resolve_mapper(spec: MonitorSpec | DisplayGeometry, *, dry_run: bool) -> CoordinateMapper:
    """Resolve `CoordinateMapper`, preferring live hardware geometry when dimensions match."""
    geom = spec if isinstance(spec, DisplayGeometry) else None
    if geom is None and sys.platform == "win32" and not dry_run:
        live_geom = probe_display_geometry()
        if live_geom.width == spec.width and live_geom.height == spec.height:
            geom = live_geom
    return CoordinateMapper(geom) if geom is not None else CoordinateMapper.from_monitor_spec(spec)


def move_smooth(
    nx: int | float,
    ny: int | float,
    spec: MonitorSpec,
    *,
    duration_ms: int = 20,
    steps: int = 5,
    dry_run: bool = False,
    abort_flag: threading.Event | None = None,
) -> tuple[int, int]:
    """Glide cursor over `steps` (default 5) cubic-eased steps, checking `abort_flag` on every step."""
    _check_abort(abort_flag)
    # Guard against any stray button left pressed by an aborted/interrupted actuator call
    if _ACTIVE_MOUSE_BUTTONS:
        release_active_inputs(dry_run=dry_run)
    target_px, target_py = norm_to_phys(nx, ny, spec)
    cur = get_cursor_phys()
    start_px, start_py = cur if cur is not None else (target_px, target_py)

    pts = compute_glide_points(start_px, start_py, target_px, target_py, steps=max(1, steps))
    step_delay_s = max(0.0, float(duration_ms)) / 1000.0 / len(pts)
    mapper = _resolve_mapper(spec, dry_run=dry_run)

    for idx, (px, py) in enumerate(pts):
        _check_abort(abort_flag)
        ax, ay, extra_flags = mapper.phys_to_sendinput_abs(px, py)
        _send_inputs([build_mouse_abs_input(ax, ay, extra_flags=extra_flags)], dry_run=dry_run)
        if idx < len(pts) - 1:
            _sleep_interruptible(step_delay_s, abort_flag, dry_run=dry_run)

    verify_and_snap_cursor(target_px, target_py, dry_run=dry_run)
    return target_px, target_py


def click(
    nx: int | float,
    ny: int | float,
    spec: MonitorSpec,
    *,
    button: str = "left",
    duration_ms: int = 20,
    dry_run: bool = False,
    abort_flag: threading.Event | None = None,
) -> tuple[int, int]:
    """Smoothly glide (~20ms) and perform a mouse click with guaranteed button release."""
    btn = (button or "left").strip().lower()
    px, py = move_smooth(
        nx,
        ny,
        spec,
        duration_ms=duration_ms,
        steps=5,
        dry_run=dry_run,
        abort_flag=abort_flag,
    )
    _sleep_interruptible(PRE_CLICK_SETTLE_S, abort_flag, dry_run=dry_run)
    _check_abort(abort_flag)
    down_inp = build_mouse_button_inputs(btn, down=True, up=False)
    up_inp = build_mouse_button_inputs(btn, down=False, up=True)
    if not dry_run:
        _track_mouse_button(btn, True)
    _send_inputs(down_inp, dry_run=dry_run)
    try:
        _sleep_interruptible(CLICK_HOLD_DELAY_S, abort_flag, dry_run=dry_run)
    finally:
        # Always release pressed button so an abort never leaves a button stuck down
        _send_inputs(up_inp, dry_run=dry_run)
        if not dry_run:
            _track_mouse_button(btn, False)
    if btn == "right":
        _sleep_interruptible(RIGHT_CLICK_MENU_SETTLE_S, abort_flag, dry_run=dry_run)
    return px, py


def double_click(
    nx: int | float,
    ny: int | float,
    spec: MonitorSpec,
    *,
    button: str = "left",
    duration_ms: int = 20,
    dry_run: bool = False,
    abort_flag: threading.Event | None = None,
) -> tuple[int, int]:
    """Smoothly glide and perform a human-paced double click."""
    btn = (button or "left").strip().lower()
    px, py = move_smooth(
        nx,
        ny,
        spec,
        duration_ms=duration_ms,
        steps=5,
        dry_run=dry_run,
        abort_flag=abort_flag,
    )
    _sleep_interruptible(PRE_CLICK_SETTLE_S, abort_flag, dry_run=dry_run)
    down_inp = build_mouse_button_inputs(btn, down=True, up=False)
    up_inp = build_mouse_button_inputs(btn, down=False, up=True)
    for click_idx in range(2):
        _check_abort(abort_flag)
        if not dry_run:
            _track_mouse_button(btn, True)
        _send_inputs(down_inp, dry_run=dry_run)
        try:
            _sleep_interruptible(CLICK_HOLD_DELAY_S, abort_flag, dry_run=dry_run)
        finally:
            _send_inputs(up_inp, dry_run=dry_run)
            if not dry_run:
                _track_mouse_button(btn, False)
        if click_idx == 0:
            _sleep_interruptible(0.045, abort_flag, dry_run=dry_run)
    return px, py


def drag(
    nx: int | float,
    ny: int | float,
    to_nx: int | float,
    to_ny: int | float,
    spec: MonitorSpec,
    *,
    button: str = "left",
    duration_ms: int = 140,
    steps: int = 10,
    dwell_ms: int = 30,
    dry_run: bool = False,
    abort_flag: threading.Event | None = None,
) -> tuple[int, int]:
    """Glide to start, hold button with 30ms dwell, cubic-eased drag (virtual-desk aware), then release."""
    btn = (button or "left").strip().lower()
    start_px, start_py = move_smooth(
        nx,
        ny,
        spec,
        duration_ms=20,
        steps=5,
        dry_run=dry_run,
        abort_flag=abort_flag,
    )
    end_px, end_py = norm_to_phys(to_nx, to_ny, spec)
    _sleep_interruptible(PRE_CLICK_SETTLE_S, abort_flag, dry_run=dry_run)
    _check_abort(abort_flag)

    down_inp = build_mouse_button_inputs(btn, down=True, up=False)
    up_inp = build_mouse_button_inputs(btn, down=False, up=True)
    drag_pts = compute_glide_points(start_px, start_py, end_px, end_py, steps=max(5, steps))
    step_delay_s = max(0.0, float(duration_ms)) / 1000.0 / len(drag_pts)
    dwell_s = max(0.0, float(dwell_ms)) / 1000.0
    mapper = _resolve_mapper(spec, dry_run=dry_run)

    if not dry_run:
        _track_mouse_button(btn, True)
    _send_inputs(down_inp, dry_run=dry_run)
    try:
        _sleep_interruptible(dwell_s, abort_flag, dry_run=dry_run)
        for idx, (px, py) in enumerate(drag_pts):
            _check_abort(abort_flag)
            ax, ay, extra_flags = mapper.phys_to_sendinput_abs(px, py)
            _send_inputs([build_mouse_abs_input(ax, ay, extra_flags=extra_flags)], dry_run=dry_run)
            if idx < len(drag_pts) - 1:
                _sleep_interruptible(step_delay_s, abort_flag, dry_run=dry_run)
        verify_and_snap_cursor(end_px, end_py, dry_run=dry_run)
        _sleep_interruptible(dwell_s, abort_flag, dry_run=dry_run)
    finally:
        # Always release mouse button even if aborted mid-drag
        _send_inputs(up_inp, dry_run=dry_run)
        if not dry_run:
            _track_mouse_button(btn, False)

    return end_px, end_py


def scroll(
    dx: int = 0,
    dy: int = 0,
    *,
    nx: int | float | None = None,
    ny: int | float | None = None,
    spec: MonitorSpec | None = None,
    dry_run: bool = False,
    abort_flag: threading.Event | None = None,
) -> tuple[int, int] | None:
    """Optionally glide to `(nx, ny)` and emit vertical (`dy`) and/or horizontal (`dx`) wheel events."""
    _check_abort(abort_flag)
    pos: tuple[int, int] | None = None
    if nx is not None and ny is not None and spec is not None:
        pos = move_smooth(nx, ny, spec, duration_ms=15, steps=5, dry_run=dry_run, abort_flag=abort_flag)

    _check_abort(abort_flag)
    events: list[INPUT] = []
    if dy:
        events.append(build_wheel_input(_to_wheel_delta(dy), horizontal=False))
    if dx:
        events.append(build_wheel_input(_to_wheel_delta(dx), horizontal=True))
    if events:
        _send_inputs(events, dry_run=dry_run)
    return pos


def hotkey(
    keys: Sequence[str | int],
    *,
    dry_run: bool = False,
    abort_flag: threading.Event | None = None,
) -> list[INPUT]:
    """Press and release a key chord with staged modifier holds for Win11 WinUI3/XAML reliability.

    Packing `[Ctrl_DOWN, V_DOWN, V_UP, Ctrl_UP]` into a single `SendInput` batch races against
    async `GetAsyncKeyState(VK_CONTROL)` in Win11 WinUI3 apps (inserting literal `'v'`).
    In live mode, modifiers are held ~15ms before/during/after the main key and are always
    released in reverse order inside `finally:` so modifiers can never stick on abort.
    """
    _check_abort(abort_flag)
    inputs = build_hotkey_inputs(keys)
    if dry_run:
        _send_inputs(inputs, dry_run=True)
        return inputs

    n = len(keys)
    if n == 1:
        vk0 = int(inputs[0].ki.wVk)
        _track_vk(vk0, True)
        _send_inputs([inputs[0]], dry_run=False)
        try:
            _sleep_interruptible(HOTKEY_STAGE_DELAY_S, abort_flag, dry_run=False)
        finally:
            _send_inputs([inputs[1]], dry_run=False)
            _track_vk(vk0, False)
        return inputs

    mod_downs = inputs[: n - 1]
    main_down = inputs[n - 1]
    main_up = inputs[n]
    mod_ups = inputs[n + 1 :]  # already in reverse order of mod_downs

    pressed_mod_ups: list[tuple[int, INPUT]] = []
    main_vk = int(main_down.ki.wVk)
    main_pressed = False
    try:
        for mod_down, mod_up in zip(mod_downs, reversed(mod_ups), strict=True):
            _check_abort(abort_flag)
            mod_vk = int(mod_down.ki.wVk)
            _track_vk(mod_vk, True)
            _send_inputs([mod_down], dry_run=False)
            pressed_mod_ups.append((mod_vk, mod_up))

        _sleep_interruptible(HOTKEY_STAGE_DELAY_S, abort_flag, dry_run=False)

        _track_vk(main_vk, True)
        _send_inputs([main_down], dry_run=False)
        main_pressed = True
        _sleep_interruptible(HOTKEY_STAGE_DELAY_S, abort_flag, dry_run=False)

        _send_inputs([main_up], dry_run=False)
        _track_vk(main_vk, False)
        main_pressed = False
        _sleep_interruptible(HOTKEY_STAGE_DELAY_S, abort_flag, dry_run=False)
    finally:
        cleanup: list[INPUT] = []
        if main_pressed:
            cleanup.append(main_up)
            _track_vk(main_vk, False)
        if pressed_mod_ups:
            for mod_vk, mod_up in reversed(pressed_mod_ups):
                cleanup.append(mod_up)
                _track_vk(mod_vk, False)
        if cleanup:
            _send_inputs(cleanup, dry_run=False)

    return inputs


def key_press(
    key: str | int,
    *,
    repeat: int = 1,
    dry_run: bool = False,
    abort_flag: threading.Event | None = None,
) -> list[INPUT]:
    """Press a single key `repeat` times (clamped 1..100), checking `abort_flag` on each press."""
    count = max(1, min(100, int(repeat)))
    all_inputs: list[INPUT] = []
    for idx in range(count):
        _check_abort(abort_flag)
        pair = [build_key_input(key, key_up=False), build_key_input(key, key_up=True)]
        _send_inputs(pair, dry_run=dry_run)
        all_inputs.extend(pair)
        if idx < count - 1:
            _sleep_interruptible(0.015, abort_flag, dry_run=dry_run)
    return all_inputs
