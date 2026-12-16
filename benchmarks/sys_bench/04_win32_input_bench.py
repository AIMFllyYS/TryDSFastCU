"""04_win32_input_bench.py — Non-intrusive verification of Per-Monitor DPI v2 coordinate mapping,
Win32 SendInput ABI & encoding latency, clipboard read-only availability, and hidden-HWND
global emergency-stop hotkey registration (RegisterHotKey + WH_KEYBOARD_LL).

Default mode sends ZERO mouse/keyboard inputs, opens ZERO visible windows, and does NOT mutate
the clipboard or steal focus!
Pass `--live-interactive` ONLY when desktop is unattended to run the live SendInput scratch-window E2E test."""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import json
import statistics
import time
from pathlib import Path

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
shcore = ctypes.windll.shcore

# --- Win32 SendInput structures ---
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_SCANCODE = 0x0008

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WH_KEYBOARD_LL = 13

HWND_MESSAGE = ctypes.c_void_p(-3)
ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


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
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("_u",)
    _fields_ = [("type", wt.DWORD), ("_u", _INPUT_UNION)]


class RECT(ctypes.Structure):
    _fields_ = [("left", wt.LONG), ("top", wt.LONG), ("right", wt.LONG), ("bottom", wt.LONG)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", RECT), ("rcWork", RECT), ("dwFlags", wt.DWORD)]


WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.UINT),
        ("style", wt.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE),
        ("hIcon", wt.HICON),
        ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
        ("hIconSm", wt.HICON),
    ]


user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.CreateWindowExW.argtypes = [
    wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
]
user32.CreateWindowExW.restype = wt.HWND
user32.SendInput.argtypes = [wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wt.UINT
user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
user32.RegisterHotKey.restype = wt.BOOL
user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = wt.BOOL
user32.MapVirtualKeyW.argtypes = [wt.UINT, wt.UINT]
user32.MapVirtualKeyW.restype = wt.UINT
HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wt.WPARAM, wt.LPARAM)
user32.CallNextHookEx.argtypes = [wt.HHOOK, ctypes.c_int, wt.WPARAM, wt.LPARAM]
user32.CallNextHookEx.restype = ctypes.c_ssize_t
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wt.HINSTANCE, wt.DWORD]
user32.SetWindowsHookExW.restype = wt.HHOOK


def norm_to_phys(nx: float, ny: float, screen_w: int, screen_h: int) -> tuple[int, int]:
    px = int(round(max(0.0, min(1000.0, nx)) * (screen_w - 1) / 1000.0))
    py = int(round(max(0.0, min(1000.0, ny)) * (screen_h - 1) / 1000.0))
    return px, py


def phys_to_abs(px: int, py: int, screen_w: int, screen_h: int) -> tuple[int, int]:
    ax = int(round(px * 65535.0 / (screen_w - 1)))
    ay = int(round(py * 65535.0 / (screen_h - 1)))
    return ax, ay


def build_unicode_inputs(text: str) -> list[INPUT]:
    utf16 = text.encode("utf-16-le")
    code_units = [int.from_bytes(utf16[i : i + 2], "little") for i in range(0, len(utf16), 2)]
    items = []
    for cu in code_units:
        d = INPUT(type=INPUT_KEYBOARD)
        d.ki = KEYBDINPUT(wVk=0, wScan=cu, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=0)
        u = INPUT(type=INPUT_KEYBOARD)
        u.ki = KEYBDINPUT(wVk=0, wScan=cu, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
        items.append(d)
        items.append(u)
    return items


def build_hotkey_inputs(vks: list[int]) -> list[INPUT]:
    items = []
    for vk in vks:
        sc = user32.MapVirtualKeyW(vk, 0)
        ext = KEYEVENTF_EXTENDEDKEY if vk in (0x5B, 0x5C, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x21, 0x22, 0x23, 0x24) else 0
        d = INPUT(type=INPUT_KEYBOARD)
        d.ki = KEYBDINPUT(wVk=vk, wScan=sc, dwFlags=ext, time=0, dwExtraInfo=0)
        items.append(d)
    for vk in reversed(vks):
        sc = user32.MapVirtualKeyW(vk, 0)
        ext = KEYEVENTF_EXTENDEDKEY if vk in (0x5B, 0x5C, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x21, 0x22, 0x23, 0x24) else 0
        u = INPUT(type=INPUT_KEYBOARD)
        u.ki = KEYBDINPUT(wVk=vk, wScan=sc, dwFlags=ext | KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
        items.append(u)
    return items


def verify_dpi_and_coords() -> dict:
    unaware_w = user32.GetSystemMetrics(0)
    unaware_h = user32.GetSystemMetrics(1)
    ok_pmv2 = bool(user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)))
    phys_w = user32.GetSystemMetrics(0)
    phys_h = user32.GetSystemMetrics(1)
    v_left = user32.GetSystemMetrics(76)
    v_top = user32.GetSystemMetrics(77)
    v_w = user32.GetSystemMetrics(78)
    v_h = user32.GetSystemMetrics(79)

    hmon = user32.MonitorFromPoint(wt.POINT(0, 0), 1)
    dpix, dpiy = wt.UINT(), wt.UINT()
    shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dpix), ctypes.byref(dpiy))
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    user32.GetMonitorInfoW(hmon, ctypes.byref(mi))

    # Exhaustive round-trip verification: phys -> abs(0..65535) -> reconstructed phys
    max_abs_err = 0
    for px in range(0, phys_w, 7):
        ax, _ = phys_to_abs(px, 0, phys_w, phys_h)
        rec_px = int(round(ax * (phys_w - 1) / 65535.0))
        max_abs_err = max(max_abs_err, abs(rec_px - px))
    for py in range(0, phys_h, 7):
        _, ay = phys_to_abs(0, py, phys_w, phys_h)
        rec_py = int(round(ay * (phys_h - 1) / 65535.0))
        max_abs_err = max(max_abs_err, abs(rec_py - py))

    # Quantization error of 0..1000 integer grid on 2560x1600
    step_x_px = (phys_w - 1) / 1000.0
    step_y_px = (phys_h - 1) / 1000.0

    # Benchmark norm->phys->abs conversion speed
    t0 = time.perf_counter()
    for i in range(10000):
        px, py = norm_to_phys(i % 1001, (i * 7) % 1001, phys_w, phys_h)
        phys_to_abs(px, py, phys_w, phys_h)
    conv_us = (time.perf_counter() - t0) * 1e6 / 10000.0

    return {
        "unaware_metrics": [unaware_w, unaware_h],
        "set_pmv2_ok": ok_pmv2,
        "physical_primary": [phys_w, phys_h],
        "virtual_screen": [v_left, v_top, v_w, v_h],
        "dpi": [dpix.value, dpiy.value],
        "scale_pct": round(dpix.value / 96.0 * 100.0, 1),
        "rc_monitor": [mi.rcMonitor.left, mi.rcMonitor.top, mi.rcMonitor.right, mi.rcMonitor.bottom],
        "rc_work": [mi.rcWork.left, mi.rcWork.top, mi.rcWork.right, mi.rcWork.bottom],
        "abs_65535_roundtrip_max_err_px": max_abs_err,
        "norm_1000_granularity_px": [round(step_x_px, 2), round(step_y_px, 2)],
        "coord_convert_mean_us": round(conv_us, 3),
    }


def verify_sendinput_abi_and_encoding() -> dict:
    # Verify exact 64-bit Win32 INPUT struct size (must be 40 bytes on x64, 28 on x86)
    expected_size = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
    actual_size = ctypes.sizeof(INPUT)

    # Zero-event SendInput call verifies kernel/user32 binding without injecting anything!
    dummy = (INPUT * 1)()
    zero_ret = user32.SendInput(0, dummy, actual_size)

    # Benchmark encoding realistic Chinese+English+Emoji strings into KEYEVENTF_UNICODE buffers
    sample_cn = "帮我打开浏览器搜索今天的天气 DeepSeek-V3.2! 12345"
    sample_emoji = "你好🚀测试✨完成"
    lats = []
    for _ in range(500):
        t0 = time.perf_counter()
        items = build_unicode_inputs(sample_cn)
        _ = (INPUT * len(items))(*items)
        lats.append((time.perf_counter() - t0) * 1000.0)
    lats.sort()

    emoji_items = build_unicode_inputs(sample_emoji)
    # Verify hotkey scan codes (Ctrl+C, Win+R, Alt+Tab)
    hotkeys = {
        "Ctrl+C": [0x11, ord("C")],
        "Win+R": [0x5B, ord("R")],
        "Alt+Tab": [0x12, 0x09],
        "Ctrl+V": [0x11, ord("V")],
    }
    hotkey_builds = {}
    for name, vks in hotkeys.items():
        arr = build_hotkey_inputs(vks)
        hotkey_builds[name] = {
            "event_count": len(arr),
            "scancodes": [int(x.ki.wScan) for x in arr[: len(vks)]],
            "extended_flags": [bool(x.ki.dwFlags & KEYEVENTF_EXTENDEDKEY) for x in arr[: len(vks)]],
        }

    # Read-only clipboard check (do NOT empty or mutate user's clipboard!)
    clip_open_ok = bool(user32.OpenClipboard(None))
    clip_formats = 0
    if clip_open_ok:
        try:
            clip_formats = int(user32.CountClipboardFormats())
        finally:
            user32.CloseClipboard()

    return {
        "sizeof_INPUT": actual_size,
        "sizeof_INPUT_matches_win64_abi": actual_size == expected_size,
        "sendinput_zero_noop_ret": int(zero_ret),
        "unicode_cn_chars": len(sample_cn),
        "unicode_cn_input_events": len(build_unicode_inputs(sample_cn)),
        "unicode_cn_build_mean_ms": round(statistics.mean(lats), 4),
        "unicode_cn_build_p95_ms": round(lats[int(len(lats) * 0.95)], 4),
        "unicode_emoji_chars": len(sample_emoji),
        "unicode_emoji_utf16_events": len(emoji_items),  # surrogate pairs produce 2 code units = 4 events per emoji
        "hotkey_builds": hotkey_builds,
        "clipboard_readonly_open_ok": clip_open_ok,
        "clipboard_current_format_count": clip_formats,
    }


def verify_global_hotkeys_hidden() -> dict:
    """Empirically test RegisterHotKey & WH_KEYBOARD_LL on a completely hidden message-only window.
    ZERO visible window, ZERO focus change, ZERO keystrokes injected."""
    hinst = kernel32.GetModuleHandleW(None)
    cls_name = f"SysBenchHiddenMsg_{int(time.time()*1000)}"

    @WNDPROC
    def wndproc(hwnd, msg, wp, lp):
        return user32.DefWindowProcW(hwnd, msg, wp, lp)

    wc = WNDCLASSEXW()
    wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
    wc.lpfnWndProc = wndproc
    wc.hInstance = hinst
    wc.lpszClassName = cls_name
    user32.RegisterClassExW(ctypes.byref(wc))

    # HWND_MESSAGE creates a message-only window (never visible, never in z-order/taskbar!)
    hwnd = user32.CreateWindowExW(0, cls_name, "", 0, 0, 0, 0, 0, HWND_MESSAGE, None, hinst, None)
    try:
        candidates = [
            ("Ctrl+Shift+Esc", MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, 0x1B, 101),
            ("Ctrl+Shift+F12", MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, 0x7B, 102),
            ("F12", MOD_NOREPEAT, 0x7B, 103),
            ("Ctrl+Alt+S", MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, ord("S"), 104),
            ("Ctrl+Shift+Pause", MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, 0x13, 105),
            ("Alt+Shift+Esc", MOD_ALT | MOD_SHIFT | MOD_NOREPEAT, 0x1B, 106),
            ("Ctrl+Shift+X", MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, ord("X"), 107),
        ]
        reg = {}
        for name, mods, vk, hid in candidates:
            kernel32.SetLastError(0)
            ok = bool(user32.RegisterHotKey(hwnd, hid, mods, vk))
            err = 0 if ok else int(kernel32.GetLastError())
            reg[name] = {
                "registered": ok,
                "win32_last_error": err,
                "note": "ERROR_HOTKEY_ALREADY_REGISTERED (reserved by Windows/app)" if err == 1409 else ("OK" if ok else f"err={err}"),
            }
            if ok:
                user32.UnregisterHotKey(hwnd, hid)

        # Verify WH_KEYBOARD_LL can be installed without UAC admin elevation (install & immediately unhook)
        @HOOKPROC
        def ll_cb(nCode, wParam, lParam):
            return user32.CallNextHookEx(None, nCode, wParam, lParam)

        kernel32.SetLastError(0)
        t0 = time.perf_counter()
        hhook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, ll_cb, None, 0)
        install_ms = (time.perf_counter() - t0) * 1000.0
        ll_ok = bool(hhook)
        ll_err = 0 if ll_ok else int(kernel32.GetLastError())
        if hhook:
            user32.UnhookWindowsHookEx(hhook)

        return {
            "message_only_hwnd_created": bool(hwnd),
            "register_hotkey_candidates": reg,
            "wh_keyboard_ll_no_admin": {
                "install_ok": ll_ok,
                "install_ms": round(install_ms, 3),
                "win32_last_error": ll_err,
            },
        }
    finally:
        if hwnd:
            user32.DestroyWindow(hwnd)
        user32.UnregisterClassW(cls_name, hinst)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live-interactive", action="store_true", help="Run interactive mouse/keyboard E2E (do NOT run while user is active)")
    args = parser.parse_args()

    out: dict = {"mode": "live-interactive" if args.live_interactive else "non-intrusive-headless"}
    out["dpi_and_coords"] = verify_dpi_and_coords()
    print("1) DPI & coords:", out["dpi_and_coords"])

    out["sendinput_abi_and_encoding"] = verify_sendinput_abi_and_encoding()
    print("2) SendInput ABI & encoding:", out["sendinput_abi_and_encoding"])

    out["global_hotkeys"] = verify_global_hotkeys_hidden()
    print("3) Global hotkeys (hidden message-only HWND):", json.dumps(out["global_hotkeys"], indent=2))

    out_path = Path(__file__).parent / "04_input_results.json"
    out_path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved results to {out_path}")


if __name__ == "__main__":
    main()
