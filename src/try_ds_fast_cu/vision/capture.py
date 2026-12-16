"""Primary-monitor screen capture backends (Win32 reusable DIBSection BitBlt + mss.MSS fallback).

Key hardware findings baked in:
- Never uses DXGI (`dxcam`/`bettercam`), which crashes (`0x887A0004`) on hybrid AMD/NVIDIA laptops.
- Declares explicit 64-bit ctypes `argtypes`/`restype` on every GDI/User32 call to avoid Win64 handle
  OverflowError.
- Sets Per-Monitor DPI Awareness V2 (`-4`) before querying monitor geometry so 150%+ scaled displays
  report exact physical pixels (e.g., 2560x1600 rather than virtualized 1707x1067).
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import sys
import threading
from typing import Any

import numpy as np

from try_ds_fast_cu.core.display import CoordinateMapper, probe_display_geometry
from try_ds_fast_cu.core.interfaces import ScreenCapturerProtocol
from try_ds_fast_cu.core.models import MonitorSpec

SRCCOPY = 0x00CC0020
CAPTUREBLT = 0x40000000
DIB_RGB_COLORS = 0
BI_RGB = 0
MONITOR_DEFAULTTOPRIMARY = 1
MDT_EFFECTIVE_DPI = 0
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)

_IS_WINDOWS = sys.platform == "win32"


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD),
        ("biWidth", wt.LONG),
        ("biHeight", wt.LONG),
        ("biPlanes", wt.WORD),
        ("biBitCount", wt.WORD),
        ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD),
        ("biXPelsPerMeter", wt.LONG),
        ("biYPelsPerMeter", wt.LONG),
        ("biClrUsed", wt.DWORD),
        ("biClrImportant", wt.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", wt.DWORD * 3),
    ]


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


class _CURSORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("flags", wt.DWORD),
        ("hCursor", ctypes.c_void_p),
        ("ptScreenPos", wt.POINT),
    ]


_STANDARD_CURSORS: tuple[tuple[int, str], ...] = (
    (32512, "ARROW"),       # IDC_ARROW
    (32513, "IBEAM"),       # IDC_IBEAM
    (32514, "WAIT"),        # IDC_WAIT
    (32515, "CROSS"),       # IDC_CROSS
    (32649, "HAND"),        # IDC_HAND
    (32650, "WAIT"),        # IDC_APPSTARTING
    (32642, "SIZE"),        # IDC_SIZENWSE
    (32643, "SIZE"),        # IDC_SIZENESW
    (32644, "SIZE"),        # IDC_SIZEWE
    (32645, "SIZE"),        # IDC_SIZENS
    (32646, "SIZE"),        # IDC_SIZEALL
)
_cursor_handle_map: dict[int, str] | None = None


_win32_configured = False
_dpi_initialized = False
_init_lock = threading.RLock()


def _configure_win32_apis() -> tuple[Any, Any, Any]:
    """Bind explicit Win64 ctypes signatures for user32, gdi32, and shcore."""
    global _win32_configured
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    shcore = getattr(ctypes.windll, "shcore", None)

    if not _win32_configured:
        with _init_lock:
            if not _win32_configured:
                user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
                user32.SetProcessDpiAwarenessContext.restype = wt.BOOL
                user32.GetSystemMetrics.argtypes = [ctypes.c_int]
                user32.GetSystemMetrics.restype = ctypes.c_int
                user32.GetDC.argtypes = [wt.HWND]
                user32.GetDC.restype = wt.HDC
                user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
                user32.ReleaseDC.restype = ctypes.c_int
                user32.MonitorFromPoint.argtypes = [wt.POINT, wt.DWORD]
                user32.MonitorFromPoint.restype = wt.HMONITOR
                user32.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.POINTER(_MONITORINFO)]
                user32.GetMonitorInfoW.restype = wt.BOOL
                user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
                user32.GetCursorPos.restype = wt.BOOL
                user32.GetCursorInfo.argtypes = [ctypes.POINTER(_CURSORINFO)]
                user32.GetCursorInfo.restype = wt.BOOL
                user32.LoadCursorW.argtypes = [wt.HINSTANCE, ctypes.c_void_p]
                user32.LoadCursorW.restype = ctypes.c_void_p

                gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
                gdi32.CreateCompatibleDC.restype = wt.HDC
                gdi32.DeleteDC.argtypes = [wt.HDC]
                gdi32.DeleteDC.restype = wt.BOOL
                gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
                gdi32.SelectObject.restype = wt.HGDIOBJ
                gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
                gdi32.DeleteObject.restype = wt.BOOL
                gdi32.BitBlt.argtypes = [
                    wt.HDC,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_int,
                    wt.HDC,
                    ctypes.c_int,
                    ctypes.c_int,
                    wt.DWORD,
                ]
                gdi32.BitBlt.restype = wt.BOOL
                gdi32.CreateDIBSection.argtypes = [
                    wt.HDC,
                    ctypes.POINTER(_BITMAPINFO),
                    wt.UINT,
                    ctypes.POINTER(ctypes.c_void_p),
                    wt.HANDLE,
                    wt.DWORD,
                ]
                gdi32.CreateDIBSection.restype = wt.HBITMAP

                if shcore is not None:
                    shcore.GetDpiForMonitor.argtypes = [
                        wt.HMONITOR,
                        ctypes.c_int,
                        ctypes.POINTER(wt.UINT),
                        ctypes.POINTER(wt.UINT),
                    ]
                    shcore.GetDpiForMonitor.restype = ctypes.c_long
                _win32_configured = True

    return user32, gdi32, shcore


def ensure_dpi_awareness() -> bool:
    """Idempotently enable Per-Monitor DPI Awareness V2 on Windows."""
    global _dpi_initialized
    if not _IS_WINDOWS:
        return False
    if _dpi_initialized:
        return True
    with _init_lock:
        if _dpi_initialized:
            return True
        user32, _, shcore = _configure_win32_apis()
        ok = False
        try:
            ok = bool(
                user32.SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
            )
        except Exception:
            ok = False
        if not ok and shcore is not None:
            try:
                # PROCESS_PER_MONITOR_DPI_AWARE = 2; returns 0 (S_OK) or E_ACCESSDENIED if already set
                hr = shcore.SetProcessDpiAwareness(2)
                ok = hr in (0, -2147024891)
            except Exception:
                pass
        _dpi_initialized = True
        return ok


def query_primary_monitor_spec() -> MonitorSpec:
    """Query DPI-aware physical resolution, scale factor, and work area via unified `probe_display_geometry()`."""
    if not _IS_WINDOWS:
        return MonitorSpec(width=1920, height=1080, dpi_scale=1.0)
    ensure_dpi_awareness()
    return probe_display_geometry().to_monitor_spec()


def _get_cursor_shape_map(user32: Any) -> dict[int, str]:
    global _cursor_handle_map
    if _cursor_handle_map is not None:
        return _cursor_handle_map
    mapping: dict[int, str] = {}
    for idc, label in _STANDARD_CURSORS:
        try:
            handle = user32.LoadCursorW(None, ctypes.c_void_p(idc))
            if handle:
                mapping[int(handle)] = label
        except Exception:
            continue
    _cursor_handle_map = mapping
    return mapping


def get_cursor_state(
    spec: MonitorSpec,
) -> tuple[tuple[int, int], tuple[int, int], str] | None:
    """Read-only query of real Win32 mouse position & cursor shape.

    Returns `((x_norm, y_norm), (phys_x, phys_y), shape)` where `shape` is one of
    `"ARROW"`, `"HAND"`, `"IBEAM"`, `"WAIT"`, `"CROSS"`, `"SIZE"`, or `"UNKNOWN"`.
    """
    if not _IS_WINDOWS:
        return None
    ensure_dpi_awareness()
    user32, _, _ = _configure_win32_apis()
    pt = wt.POINT()
    if not user32.GetCursorPos(ctypes.byref(pt)):
        return None
    norm = CoordinateMapper.from_monitor_spec(spec).phys_to_norm(pt.x, pt.y)
    shape = "UNKNOWN"
    try:
        ci = _CURSORINFO()
        ci.cbSize = ctypes.sizeof(_CURSORINFO)
        if user32.GetCursorInfo(ctypes.byref(ci)) and ci.hCursor:
            shape = _get_cursor_shape_map(user32).get(int(ci.hCursor), "UNKNOWN")
    except Exception:
        shape = "UNKNOWN"
    return norm, (int(pt.x), int(pt.y)), shape


def get_cursor_norm(spec: MonitorSpec) -> tuple[int, int] | None:
    """Read-only query of current mouse cursor normalized into `[0..1000]` on `spec`."""
    state = get_cursor_state(spec)
    return state[0] if state is not None else None


class Win32BitBltCapturer:
    """Persistent top-down 32-bit DIBSection + BitBlt(SRCCOPY) primary-monitor capturer.

    Returns a zero-copy contiguous `(H, W, 4)` uint8 BGRA NumPy view by default (~21.5 ms on
    2560x1600). Callers that need to retain the pixel buffer across subsequent `capture_bgra()`
    calls should pass `copy=True` or copy the array before the next capture.
    """

    def __init__(self, *, include_layered: bool = False) -> None:
        if not _IS_WINDOWS:
            raise RuntimeError("Win32BitBltCapturer is only supported on Windows.")
        ensure_dpi_awareness()
        self._user32, self._gdi32, _ = _configure_win32_apis()
        self._spec = query_primary_monitor_spec()
        self._rop = SRCCOPY | CAPTUREBLT if include_layered else SRCCOPY
        self._lock = threading.Lock()
        self._closed = False

        self._hdc_screen = self._user32.GetDC(None)
        if not self._hdc_screen:
            raise RuntimeError("user32.GetDC(None) failed.")
        self._hdc_mem = self._gdi32.CreateCompatibleDC(self._hdc_screen)
        if not self._hdc_mem:
            self._user32.ReleaseDC(None, self._hdc_screen)
            self._hdc_screen = None
            raise RuntimeError("gdi32.CreateCompatibleDC failed.")

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = self._spec.width
        bmi.bmiHeader.biHeight = -self._spec.height  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB

        self._bits_ptr = ctypes.c_void_p()
        self._hbmp = self._gdi32.CreateDIBSection(
            self._hdc_mem,
            ctypes.byref(bmi),
            DIB_RGB_COLORS,
            ctypes.byref(self._bits_ptr),
            None,
            0,
        )
        if not self._hbmp or not self._bits_ptr.value:
            self._gdi32.DeleteDC(self._hdc_mem)
            self._user32.ReleaseDC(None, self._hdc_screen)
            self._hdc_mem = None
            self._hdc_screen = None
            raise RuntimeError("gdi32.CreateDIBSection failed.")

        self._old_obj = self._gdi32.SelectObject(self._hdc_mem, self._hbmp)
        buf_len = self._spec.width * self._spec.height * 4
        buf_type = ctypes.c_ubyte * buf_len
        self._raw_buf = buf_type.from_address(self._bits_ptr.value)
        self._view = np.ctypeslib.as_array(self._raw_buf).reshape(
            (self._spec.height, self._spec.width, 4)
        )

    def get_monitor_spec(self) -> MonitorSpec:
        return self._spec

    def capture_bgra(self, *, copy: bool = False) -> np.ndarray:
        with self._lock:
            if self._closed:
                raise RuntimeError("Win32BitBltCapturer is already closed.")
            ok = self._gdi32.BitBlt(
                self._hdc_mem,
                0,
                0,
                self._spec.width,
                self._spec.height,
                self._hdc_screen,
                self._spec.origin_x,
                self._spec.origin_y,
                self._rop,
            )
            if not ok:
                raise RuntimeError("gdi32.BitBlt failed.")
            return self._view.copy() if copy else self._view

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._hdc_mem and self._old_obj:
                self._gdi32.SelectObject(self._hdc_mem, self._old_obj)
                self._old_obj = None
            if self._hbmp:
                self._gdi32.DeleteObject(self._hbmp)
                self._hbmp = None
            if self._hdc_mem:
                self._gdi32.DeleteDC(self._hdc_mem)
                self._hdc_mem = None
            if self._hdc_screen:
                self._user32.ReleaseDC(None, self._hdc_screen)
                self._hdc_screen = None

    def __enter__(self) -> Win32BitBltCapturer:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


class MssCapturer:
    """Cross-platform fallback capturer backed by `mss.MSS()` (non-deprecated API)."""

    def __init__(self) -> None:
        import mss

        ensure_dpi_awareness()
        self._lock = threading.Lock()
        self._closed = False
        self._sct = mss.MSS()
        monitors = self._sct.monitors
        self._monitor = dict(monitors[1] if len(monitors) > 1 else monitors[0])
        if _IS_WINDOWS:
            win_spec = query_primary_monitor_spec()
            self._spec = MonitorSpec(
                width=int(self._monitor["width"]),
                height=int(self._monitor["height"]),
                dpi_scale=win_spec.dpi_scale,
                work_area=win_spec.work_area,
                origin_x=int(self._monitor["left"]),
                origin_y=int(self._monitor["top"]),
            )
        else:
            self._spec = MonitorSpec(
                width=int(self._monitor["width"]),
                height=int(self._monitor["height"]),
                origin_x=int(self._monitor["left"]),
                origin_y=int(self._monitor["top"]),
            )

    def get_monitor_spec(self) -> MonitorSpec:
        return self._spec

    def capture_bgra(self) -> np.ndarray:
        with self._lock:
            if self._closed:
                raise RuntimeError("MssCapturer is already closed.")
            raw = self._sct.grab(self._monitor)
            arr = np.asarray(raw, dtype=np.uint8)
            return arr if arr.flags["C_CONTIGUOUS"] else np.ascontiguousarray(arr)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._sct.close()

    def __enter__(self) -> MssCapturer:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


def create_default_capturer(*, prefer_bitblt: bool = True) -> ScreenCapturerProtocol:
    """Create the fastest reliable primary-monitor capturer (Win32 BitBlt -> mss.MSS fallback)."""
    if prefer_bitblt and _IS_WINDOWS:
        try:
            return Win32BitBltCapturer()
        except Exception:
            pass
    return MssCapturer()
