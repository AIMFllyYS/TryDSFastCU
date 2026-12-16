"""Win32 window, DPI awareness, capture exclusion, focus, and UIPI elevation utilities.

All Win64 `ctypes` bindings declare explicit `argtypes` and `restype` on private
`WinDLL(..., use_last_error=True)` instances to prevent 64-bit handle truncation
(`OverflowError`) and avoid mutating global `ctypes.windll` prototypes.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import re
import sys

from ..core.models import MonitorSpec

# Invisible Unicode formatting characters injected by Windows/Chromium apps (e.g. "Microsoft\u200b Edge")
_INVISIBLE_TITLE_CHARS_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]+")
_MULTI_SPACE_RE = re.compile(r"\s+")

_WINDOW_TITLE_ALIASES: dict[str, tuple[str, ...]] = {
    "edge": ("microsoft edge", "edge"),
    "microsoft edge": ("microsoft edge", "edge"),
    "浏览器": ("microsoft edge", "google chrome", "firefox", "chrome", "edge"),
    "chrome": ("google chrome", "chrome"),
    "微信": ("微信", "wechat", "weixin"),
    "wechat": ("微信", "wechat", "weixin"),
    "qq": ("qq",),
    "记事本": ("记事本", "notepad"),
    "notepad": ("记事本", "notepad"),
    "资源管理器": ("文件资源管理器", "file explorer", "explorer"),
    "终端": ("windows powershell", "powershell", "命令提示符", "terminal", "cmd"),
}


def clean_window_title(title: str) -> str:
    """Strip invisible zero-width Unicode characters (like Edge's U+200B) & normalize whitespace."""
    if not title:
        return ""
    cleaned = _INVISIBLE_TITLE_CHARS_RE.sub("", title)
    return _MULTI_SPACE_RE.sub(" ", cleaned).strip()

# --- Win32 Constants ---
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)
DPI_AWARENESS_PER_MONITOR_AWARE = 2

WDA_NONE = 0x00000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011

SW_SHOW = 5
SW_RESTORE = 9

MONITOR_DEFAULTTOPRIMARY = 1
MDT_EFFECTIVE_DPI = 0

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_ELEVATION_CLASS = 20

ERROR_ACCESS_DENIED = 5

SM_CXSCREEN = 0
SM_CYSCREEN = 1

WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wt.LONG),
        ("top", wt.LONG),
        ("right", wt.LONG),
        ("bottom", wt.LONG),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", wt.DWORD),
    ]


class _TOKEN_ELEVATION(ctypes.Structure):
    _fields_ = [("TokenIsElevated", wt.DWORD)]


if sys.platform == "win32":
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    try:
        _shcore: ctypes.WinDLL | None = ctypes.WinDLL("shcore", use_last_error=True)
    except OSError:
        _shcore = None

    # --- user32 explicit Win64 argtypes/restype ---
    if hasattr(_user32, "SetProcessDpiAwarenessContext"):
        _user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        _user32.SetProcessDpiAwarenessContext.restype = wt.BOOL
    if hasattr(_user32, "GetThreadDpiAwarenessContext"):
        _user32.GetThreadDpiAwarenessContext.argtypes = []
        _user32.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    if hasattr(_user32, "GetAwarenessFromDpiAwarenessContext"):
        _user32.GetAwarenessFromDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        _user32.GetAwarenessFromDpiAwarenessContext.restype = ctypes.c_int
    _user32.SetProcessDPIAware.argtypes = []
    _user32.SetProcessDPIAware.restype = wt.BOOL

    _user32.SetWindowDisplayAffinity.argtypes = [wt.HWND, wt.DWORD]
    _user32.SetWindowDisplayAffinity.restype = wt.BOOL
    _user32.GetWindowDisplayAffinity.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    _user32.GetWindowDisplayAffinity.restype = wt.BOOL

    _user32.GetForegroundWindow.argtypes = []
    _user32.GetForegroundWindow.restype = wt.HWND
    _user32.SetForegroundWindow.argtypes = [wt.HWND]
    _user32.SetForegroundWindow.restype = wt.BOOL
    _user32.BringWindowToTop.argtypes = [wt.HWND]
    _user32.BringWindowToTop.restype = wt.BOOL
    _user32.IsWindow.argtypes = [wt.HWND]
    _user32.IsWindow.restype = wt.BOOL
    _user32.IsWindowVisible.argtypes = [wt.HWND]
    _user32.IsWindowVisible.restype = wt.BOOL
    _user32.IsIconic.argtypes = [wt.HWND]
    _user32.IsIconic.restype = wt.BOOL
    _user32.IsZoomed.argtypes = [wt.HWND]
    _user32.IsZoomed.restype = wt.BOOL
    _user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
    _user32.ShowWindow.restype = wt.BOOL

    _user32.GetWindowTextLengthW.argtypes = [wt.HWND]
    _user32.GetWindowTextLengthW.restype = ctypes.c_int
    _user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    _user32.GetWindowTextW.restype = ctypes.c_int
    _user32.EnumWindows.argtypes = [WNDENUMPROC, wt.LPARAM]
    _user32.EnumWindows.restype = wt.BOOL

    _user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wt.DWORD
    _user32.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
    _user32.AttachThreadInput.restype = wt.BOOL

    _user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    _user32.GetSystemMetrics.restype = ctypes.c_int
    _user32.MonitorFromPoint.argtypes = [wt.POINT, wt.DWORD]
    _user32.MonitorFromPoint.restype = wt.HMONITOR
    _user32.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.POINTER(_MONITORINFO)]
    _user32.GetMonitorInfoW.restype = wt.BOOL

    # --- kernel32 explicit Win64 argtypes/restype ---
    _kernel32.GetCurrentProcess.argtypes = []
    _kernel32.GetCurrentProcess.restype = wt.HANDLE
    _kernel32.GetCurrentThreadId.argtypes = []
    _kernel32.GetCurrentThreadId.restype = wt.DWORD
    _kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    _kernel32.OpenProcess.restype = wt.HANDLE
    _kernel32.CloseHandle.argtypes = [wt.HANDLE]
    _kernel32.CloseHandle.restype = wt.BOOL

    # --- advapi32 explicit Win64 argtypes/restype ---
    _advapi32.OpenProcessToken.argtypes = [
        wt.HANDLE,
        wt.DWORD,
        ctypes.POINTER(wt.HANDLE),
    ]
    _advapi32.OpenProcessToken.restype = wt.BOOL
    _advapi32.GetTokenInformation.argtypes = [
        wt.HANDLE,
        ctypes.c_int,
        wt.LPVOID,
        wt.DWORD,
        ctypes.POINTER(wt.DWORD),
    ]
    _advapi32.GetTokenInformation.restype = wt.BOOL

    # --- shcore explicit Win64 argtypes/restype ---
    if _shcore is not None and hasattr(_shcore, "GetDpiForMonitor"):
        _shcore.GetDpiForMonitor.argtypes = [
            wt.HMONITOR,
            ctypes.c_int,
            ctypes.POINTER(wt.UINT),
            ctypes.POINTER(wt.UINT),
        ]
        _shcore.GetDpiForMonitor.restype = ctypes.c_long
else:
    _user32 = None  # type: ignore[assignment]
    _kernel32 = None  # type: ignore[assignment]
    _advapi32 = None  # type: ignore[assignment]
    _shcore = None


def init_dpi_awareness() -> bool:
    """Enable Per-Monitor DPI Awareness v2 (`DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2`).

    Idempotent: returns `True` if newly enabled OR already active in the current process.
    Falls back to legacy `SetProcessDPIAware()` if `SetProcessDpiAwarenessContext` is absent.
    """
    if sys.platform != "win32":
        return False

    if hasattr(_user32, "SetProcessDpiAwarenessContext"):
        ctypes.set_last_error(0)
        if bool(_user32.SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)):
            return True
        err = ctypes.get_last_error()
        if err == ERROR_ACCESS_DENIED and hasattr(_user32, "GetThreadDpiAwarenessContext"):
            ctx = _user32.GetThreadDpiAwarenessContext()
            if ctx and hasattr(_user32, "GetAwarenessFromDpiAwarenessContext"):
                awareness = int(_user32.GetAwarenessFromDpiAwarenessContext(ctx))
                if awareness >= DPI_AWARENESS_PER_MONITOR_AWARE:
                    return True
            # Already configured at process startup (e.g. Qt or earlier call)
            return True

    return bool(_user32.SetProcessDPIAware())


def set_window_exclude_from_capture(hwnd: int, exclude: bool = True) -> bool:
    """Toggle Windows 10/11 `WDA_EXCLUDEFROMCAPTURE` (`0x11`) on `hwnd`."""
    if sys.platform != "win32" or not hwnd or int(hwnd) <= 0:
        return False
    affinity = WDA_EXCLUDEFROMCAPTURE if exclude else WDA_NONE
    ctypes.set_last_error(0)
    return bool(_user32.SetWindowDisplayAffinity(wt.HWND(int(hwnd)), wt.DWORD(affinity)))


def get_window_display_affinity(hwnd: int) -> int | None:
    """Read back the current display affinity flag for `hwnd`, or `None` on failure."""
    if sys.platform != "win32" or not hwnd or int(hwnd) <= 0:
        return None
    affinity = wt.DWORD(0)
    if not _user32.GetWindowDisplayAffinity(wt.HWND(int(hwnd)), ctypes.byref(affinity)):
        return None
    return int(affinity.value)


def get_foreground_hwnd() -> int:
    """Return the native HWND of the current foreground window (or `0` if none)."""
    if sys.platform != "win32":
        return 0
    hwnd = _user32.GetForegroundWindow()
    return int(hwnd) if hwnd else 0


def get_window_title(hwnd: int) -> str:
    """Return the window caption for `hwnd` (empty string if invalid or untitled)."""
    if sys.platform != "win32" or not hwnd or int(hwnd) <= 0:
        return ""
    handle = wt.HWND(int(hwnd))
    length = int(_user32.GetWindowTextLengthW(handle))
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    copied = int(_user32.GetWindowTextW(handle, buf, length + 1))
    if copied <= 0:
        return ""
    return buf.value


def restore_foreground_hwnd(hwnd: int) -> bool:
    """Restore and focus a previously saved window handle cleanly."""
    if sys.platform != "win32" or not hwnd or int(hwnd) <= 0:
        return False
    handle = wt.HWND(int(hwnd))
    if not _user32.IsWindow(handle):
        return False

    if _user32.IsIconic(handle):
        _user32.ShowWindow(handle, SW_RESTORE)

    if _user32.SetForegroundWindow(handle):
        return True

    # Fallback when Windows foreground lock rejects direct SetForegroundWindow:
    # momentarily attach input threads to foreground window, bring to front, then detach.
    fg = _user32.GetForegroundWindow()
    if not fg:
        return False
    fg_pid = wt.DWORD(0)
    fg_tid = int(_user32.GetWindowThreadProcessId(fg, ctypes.byref(fg_pid)))
    cur_tid = int(_kernel32.GetCurrentThreadId())
    if fg_tid == 0 or fg_tid == cur_tid:
        return bool(_user32.SetForegroundWindow(handle))

    attached = bool(_user32.AttachThreadInput(cur_tid, fg_tid, True))
    try:
        _user32.BringWindowToTop(handle)
        ok = bool(_user32.SetForegroundWindow(handle))
        return ok or get_foreground_hwnd() == int(hwnd)
    finally:
        if attached:
            _user32.AttachThreadInput(cur_tid, fg_tid, False)


def match_window_title(needle: str, candidate_title: str) -> int:
    """Score how well `candidate_title` matches `needle` (`0` = no match, higher = better).

    Strips invisible zero-width characters (`Microsoft\\u200b Edge` -> `Microsoft Edge`),
    supports exact substring, all-token matching, and common bilingual app aliases.
    """
    n_clean = clean_window_title(needle).lower()
    t_clean = clean_window_title(candidate_title).lower()
    if not n_clean or not t_clean:
        return 0
    if n_clean == t_clean:
        return 100
    if n_clean in t_clean:
        return 80
    # Token-based fallback (e.g. "Edge DeepSeek" matches "DeepSeek ... Microsoft Edge")
    tokens = [tok for tok in re.split(r"[\s\-_/]+", n_clean) if len(tok) >= 2]
    if len(tokens) >= 2 and all(tok in t_clean for tok in tokens):
        return 60
    # Common bilingual alias fallback (e.g. "浏览器" -> "Microsoft Edge", "微信" -> "WeChat")
    for alias in _WINDOW_TITLE_ALIASES.get(n_clean, ()):
        if alias in t_clean:
            return 40
    return 0


def find_window_by_title(title_substr: str, *, exclude_self_pid: bool = True) -> int:
    """Find the best-matching visible top-level HWND for `title_substr` (Unicode/alias aware)."""
    if sys.platform != "win32":
        return 0
    if not clean_window_title(title_substr):
        return 0

    self_pid = os.getpid() if exclude_self_pid else -1
    best_hwnd = 0
    best_score = 0

    @WNDENUMPROC
    def _enum_cb(hwnd: int, _lparam: int) -> bool:
        nonlocal best_hwnd, best_score
        if not hwnd or not _user32.IsWindowVisible(wt.HWND(hwnd)):
            return True
        if exclude_self_pid:
            pid = wt.DWORD(0)
            _user32.GetWindowThreadProcessId(wt.HWND(hwnd), ctypes.byref(pid))
            if int(pid.value) == self_pid:
                return True
        title = get_window_title(int(hwnd))
        score = match_window_title(title_substr, title)
        if score > best_score:
            best_score = score
            best_hwnd = int(hwnd)
            if best_score >= 100:
                return False
        return True

    _user32.EnumWindows(_enum_cb, 0)
    return best_hwnd


def list_visible_windows(limit: int = 8) -> tuple[str, list[str]]:
    """Return `(foreground_title, open_window_titles)` in `<2 ms` (read-only, excludes own PID)."""
    if sys.platform != "win32":
        return "", []
    self_pid = os.getpid()
    fg_hwnd = get_foreground_hwnd()
    fg_title = clean_window_title(get_window_title(fg_hwnd)) if fg_hwnd else ""
    skip_titles = {"Program Manager", "Windows Input Experience", "Default IME", "MSCTFIME UI"}
    titles: list[str] = []
    seen: set[str] = set()

    @WNDENUMPROC
    def _enum_cb(hwnd: int, _lparam: int) -> bool:
        if len(titles) >= limit:
            return False
        if not hwnd or not _user32.IsWindowVisible(wt.HWND(hwnd)):
            return True
        pid = wt.DWORD(0)
        _user32.GetWindowThreadProcessId(wt.HWND(hwnd), ctypes.byref(pid))
        if int(pid.value) == self_pid:
            return True
        title = clean_window_title(get_window_title(int(hwnd)))
        if not title or title in skip_titles or title in seen:
            return True
        seen.add(title)
        titles.append(title[:42])
        return True

    _user32.EnumWindows(_enum_cb, 0)
    return fg_title[:48], titles


def focus_window_by_title(title_substr: str) -> bool:
    """Focus the first visible top-level window matching `title_substr` (case-insensitive)."""
    if sys.platform != "win32":
        return False
    hwnd = find_window_by_title(title_substr)
    if not hwnd:
        return False
    handle = wt.HWND(hwnd)
    if _user32.IsIconic(handle) or not _user32.IsZoomed(handle):
        _user32.ShowWindow(handle, SW_RESTORE)
    else:
        _user32.ShowWindow(handle, SW_SHOW)
    return restore_foreground_hwnd(hwnd)


def _query_handle_elevation(process_handle: wt.HANDLE) -> bool | None:
    """Inspect `TokenElevation` for an open process handle; returns `None` on access/API error."""
    token_handle = wt.HANDLE()
    ctypes.set_last_error(0)
    if not _advapi32.OpenProcessToken(process_handle, TOKEN_QUERY, ctypes.byref(token_handle)):
        return None
    try:
        elevation = _TOKEN_ELEVATION()
        ret_len = wt.DWORD(0)
        ok = _advapi32.GetTokenInformation(
            token_handle,
            TOKEN_ELEVATION_CLASS,
            ctypes.byref(elevation),
            ctypes.sizeof(elevation),
            ctypes.byref(ret_len),
        )
        if not ok:
            return None
        return bool(elevation.TokenIsElevated)
    finally:
        _kernel32.CloseHandle(token_handle)


def is_current_process_elevated() -> bool:
    """Return `True` if the current Python process holds an elevated (UAC admin) token."""
    if sys.platform != "win32":
        return False
    proc = _kernel32.GetCurrentProcess()
    elevated = _query_handle_elevation(proc)
    return bool(elevated)


def is_foreground_window_elevated() -> bool:
    """Return `True` if the current foreground window belongs to an elevated process (UIPI check)."""
    if sys.platform != "win32":
        return False
    hwnd = get_foreground_hwnd()
    if not hwnd:
        return False

    pid = wt.DWORD(0)
    _user32.GetWindowThreadProcessId(wt.HWND(hwnd), ctypes.byref(pid))
    target_pid = int(pid.value)
    if target_pid <= 0:
        return False
    if target_pid == os.getpid():
        return is_current_process_elevated()

    ctypes.set_last_error(0)
    proc_handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, target_pid)
    if not proc_handle:
        err = ctypes.get_last_error()
        # Non-elevated process denied access to an elevated/protected foreground window
        if err == ERROR_ACCESS_DENIED and not is_current_process_elevated():
            return True
        return False

    try:
        elevated = _query_handle_elevation(proc_handle)
        if elevated is None:
            err = ctypes.get_last_error()
            if err == ERROR_ACCESS_DENIED and not is_current_process_elevated():
                return True
            return False
        return elevated
    finally:
        _kernel32.CloseHandle(proc_handle)


def get_primary_monitor_spec() -> MonitorSpec:
    """Query the DPI-aware physical geometry and scale factor of the primary monitor (read-only)."""
    from ..core.display import probe_display_geometry

    return probe_display_geometry().to_monitor_spec()
