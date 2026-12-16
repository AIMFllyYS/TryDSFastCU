"""Unified hardware display detection (`DisplayGeometry`) and coordinate mapping (`CoordinateMapper`).

Single source of truth for translating between:
- Model normalized coordinates `[0..1000]` (resolution- and aspect-ratio-independent)
- Physical monitor pixels `(origin_x..origin_x+width-1, origin_y..origin_y+height-1)`
- Win32 `SendInput` absolute coordinates `[0..65535]` (auto-enabling `MOUSEEVENTF_VIRTUALDESK`
  on multi-monitor or non-zero-origin virtual desktops)
- Qt logical HiDPI coordinates `(logical_width, logical_height)` for click-through overlays
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import math
import sys
from dataclasses import dataclass

from .models import MonitorSpec

_IS_WINDOWS = sys.platform == "win32"

MOUSEEVENTF_VIRTUALDESK = 0x4000
MONITOR_DEFAULTTOPRIMARY = 1
MDT_EFFECTIVE_DPI = 0
ENUM_CURRENT_SETTINGS = -1
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)

SM_CXSCREEN = 0
SM_CYSCREEN = 1
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
SM_CMONITORS = 80


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wt.LONG),
        ("top", wt.LONG),
        ("right", wt.LONG),
        ("bottom", wt.LONG),
    ]


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", wt.DWORD),
        ("szDevice", wt.WCHAR * 32),
    ]


class _DEVMODEW(ctypes.Structure):
    _fields_ = [
        ("dmDeviceName", wt.WCHAR * 32),
        ("dmSpecVersion", wt.WORD),
        ("dmDriverVersion", wt.WORD),
        ("dmSize", wt.WORD),
        ("dmDriverExtra", wt.WORD),
        ("dmFields", wt.DWORD),
        ("dmPositionX", wt.LONG),
        ("dmPositionY", wt.LONG),
        ("dmDisplayOrientation", wt.DWORD),
        ("dmDisplayFixedOutput", wt.DWORD),
        ("dmColor", ctypes.c_short),
        ("dmDuplex", ctypes.c_short),
        ("dmYResolution", ctypes.c_short),
        ("dmTTOption", ctypes.c_short),
        ("dmCollate", ctypes.c_short),
        ("dmFormName", wt.WCHAR * 32),
        ("dmLogPixels", wt.WORD),
        ("dmBitsPerPel", wt.DWORD),
        ("dmPelsWidth", wt.DWORD),
        ("dmPelsHeight", wt.DWORD),
        ("dmDisplayFlags", wt.DWORD),
        ("dmDisplayFrequency", wt.DWORD),
    ]


def _detect_taskbar(
    origin_x: int,
    origin_y: int,
    width: int,
    height: int,
    work_area: tuple[int, int, int, int],
) -> tuple[str, int]:
    wl, wt_y, wr, wb = work_area
    right = origin_x + width
    bottom = origin_y + height
    if wb < bottom:
        return "bottom", max(0, bottom - wb)
    if wt_y > origin_y:
        return "top", max(0, wt_y - origin_y)
    if wl > origin_x:
        return "left", max(0, wl - origin_x)
    if wr < right:
        return "right", max(0, right - wr)
    return "none", 0


@dataclass(frozen=True)
class DisplayGeometry:
    """Detected Windows primary display + virtual desktop hardware geometry."""

    width: int
    height: int
    dpi_scale: float = 1.0
    dpi_x: int = 96
    dpi_y: int = 96
    logical_width: int = 0
    logical_height: int = 0
    origin_x: int = 0
    origin_y: int = 0
    work_area: tuple[int, int, int, int] | None = None
    virtual_x: int = 0
    virtual_y: int = 0
    virtual_width: int = 0
    virtual_height: int = 0
    monitor_count: int = 1
    refresh_hz: int = 60
    device_name: str = ""
    taskbar_edge: str = "none"
    taskbar_px: int = 0

    def __post_init__(self) -> None:
        scale = self.dpi_scale if self.dpi_scale > 0 else 1.0
        if self.logical_width <= 0:
            object.__setattr__(self, "logical_width", max(1, int(round(self.width / scale))))
        if self.logical_height <= 0:
            object.__setattr__(self, "logical_height", max(1, int(round(self.height / scale))))
        if self.work_area is None:
            wa = (self.origin_x, self.origin_y, self.origin_x + self.width, self.origin_y + self.height)
            object.__setattr__(self, "work_area", wa)
        else:
            wa = self.work_area
        if self.virtual_width <= 0:
            object.__setattr__(self, "virtual_width", self.width)
        if self.virtual_height <= 0:
            object.__setattr__(self, "virtual_height", self.height)
        if self.taskbar_edge == "none" and self.taskbar_px == 0:
            edge, px = _detect_taskbar(self.origin_x, self.origin_y, self.width, self.height, wa)
            object.__setattr__(self, "taskbar_edge", edge)
            object.__setattr__(self, "taskbar_px", px)

    @property
    def aspect_ratio_label(self) -> str:
        if self.width <= 0 or self.height <= 0:
            return "unknown"
        ratio = self.width / float(self.height)
        for name, target in (
            ("16:9", 16 / 9),
            ("16:10", 16 / 10),
            ("3:2", 3 / 2),
            ("4:3", 4 / 3),
            ("21:9", 21 / 9),
            ("32:9", 32 / 9),
        ):
            if abs(ratio - target) < 0.025:
                return name
        g = math.gcd(self.width, self.height)
        return f"{self.width // g}:{self.height // g}"

    @property
    def needs_virtual_desk_flag(self) -> bool:
        return (
            self.monitor_count > 1
            or self.virtual_width != self.width
            or self.virtual_height != self.height
            or self.virtual_x != 0
            or self.virtual_y != 0
            or self.origin_x != 0
            or self.origin_y != 0
        )

    def to_monitor_spec(self) -> MonitorSpec:
        return MonitorSpec(
            width=self.width,
            height=self.height,
            dpi_scale=self.dpi_scale,
            logical_width=self.logical_width,
            logical_height=self.logical_height,
            work_area=self.work_area,
            origin_x=self.origin_x,
            origin_y=self.origin_y,
        )

    @classmethod
    def from_monitor_spec(cls, spec: MonitorSpec) -> DisplayGeometry:
        dpi_val = max(96, int(round(spec.dpi_scale * 96)))
        return cls(
            width=spec.width,
            height=spec.height,
            dpi_scale=spec.dpi_scale,
            dpi_x=dpi_val,
            dpi_y=dpi_val,
            logical_width=spec.logical_width,
            logical_height=spec.logical_height,
            origin_x=spec.origin_x,
            origin_y=spec.origin_y,
            work_area=spec.work_area,
            virtual_x=spec.origin_x,
            virtual_y=spec.origin_y,
            virtual_width=spec.width,
            virtual_height=spec.height,
            monitor_count=1,
        )

    def summary_text(self) -> str:
        """Human-readable Chinese hardware readout for GUI Settings & diagnostics."""
        dpi_pct = int(round(self.dpi_scale * 100))
        edge_cn = {"bottom": "底部", "top": "顶部", "left": "左侧", "right": "右侧"}.get(
            self.taskbar_edge, ""
        )
        tb = f" · 任务栏{edge_cn} {self.taskbar_px}px" if edge_cn and self.taskbar_px > 0 else ""
        hz = f" · {self.refresh_hz}Hz" if self.refresh_hz > 0 else ""
        mon = f" · {self.monitor_count}屏" if self.monitor_count > 1 else ""
        return (
            f"{self.width}×{self.height} ({self.aspect_ratio_label}) · "
            f"{dpi_pct}% DPI ({self.dpi_x}) · 逻辑 {self.logical_width}×{self.logical_height}"
            f"{hz}{tb}{mon}"
        )


class CoordinateMapper:
    """Unified, 0px-roundtrip coordinate converter driven by `DisplayGeometry`."""

    def __init__(self, geometry: DisplayGeometry) -> None:
        self._geometry = geometry

    @classmethod
    def from_monitor_spec(cls, spec: MonitorSpec) -> CoordinateMapper:
        return cls(DisplayGeometry.from_monitor_spec(spec))

    @property
    def geometry(self) -> DisplayGeometry:
        return self._geometry

    def update_geometry(self, geometry: DisplayGeometry) -> None:
        self._geometry = geometry

    def norm_to_phys(self, nx: int | float, ny: int | float) -> tuple[int, int]:
        """Map `[0, 1000]` normalized coords -> exact primary physical pixel `(px, py)`."""
        g = self._geometry
        cx = max(0.0, min(1000.0, float(nx)))
        cy = max(0.0, min(1000.0, float(ny)))
        px = int(g.origin_x) + int(round(cx * max(0, int(g.width) - 1) / 1000.0))
        py = int(g.origin_y) + int(round(cy * max(0, int(g.height) - 1) / 1000.0))
        return px, py

    def phys_to_norm(self, px: int | float, py: int | float) -> tuple[int, int]:
        """Map physical pixel `(px, py)` -> `[0, 1000]` normalized integer coords."""
        g = self._geometry
        rel_x = float(px) - float(g.origin_x)
        rel_y = float(py) - float(g.origin_y)
        nx = int(round(rel_x * 1000.0 / max(1, int(g.width) - 1)))
        ny = int(round(rel_y * 1000.0 / max(1, int(g.height) - 1)))
        return max(0, min(1000, nx)), max(0, min(1000, ny))

    def phys_to_sendinput_abs(self, px: int, py: int) -> tuple[int, int, int]:
        """Map physical pixel `(px, py)` -> `(ax, ay, extra_flags)` for Win32 `SendInput`.

        Automatically enables `MOUSEEVENTF_VIRTUALDESK` and maps across virtual screen bounds
        when multi-monitor or non-zero-origin layouts are detected.
        """
        g = self._geometry
        if g.needs_virtual_desk_flag:
            max_x = max(1, int(g.virtual_width) - 1)
            max_y = max(1, int(g.virtual_height) - 1)
            rel_x = max(0, min(max_x, int(px) - int(g.virtual_x)))
            rel_y = max(0, min(max_y, int(py) - int(g.virtual_y)))
            ax = int(round(rel_x * 65535.0 / max_x))
            ay = int(round(rel_y * 65535.0 / max_y))
            return max(0, min(65535, ax)), max(0, min(65535, ay)), MOUSEEVENTF_VIRTUALDESK

        max_x = max(1, int(g.width) - 1)
        max_y = max(1, int(g.height) - 1)
        rel_x = max(0, min(max_x, int(px) - int(g.origin_x)))
        rel_y = max(0, min(max_y, int(py) - int(g.origin_y)))
        ax = int(round(rel_x * 65535.0 / max_x))
        ay = int(round(rel_y * 65535.0 / max_y))
        return max(0, min(65535, ax)), max(0, min(65535, ay)), 0

    def norm_to_logical(self, nx: int | float, ny: int | float) -> tuple[float, float]:
        """Map `[0, 1000]` normalized coords -> Qt logical HiDPI pixel coordinates."""
        g = self._geometry
        cx = max(0.0, min(1000.0, float(nx)))
        cy = max(0.0, min(1000.0, float(ny)))
        return cx * float(g.logical_width) / 1000.0, cy * float(g.logical_height) / 1000.0


def probe_display_geometry() -> DisplayGeometry:
    """Dynamically probe live Windows display hardware, DPI scaling, taskbar, and virtual desk."""
    if not _IS_WINDOWS:
        return DisplayGeometry(width=1920, height=1080, dpi_scale=1.0, refresh_hz=60)

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shcore = None
    try:
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
    except OSError:
        shcore = None

    user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user32.SetProcessDpiAwarenessContext.restype = wt.BOOL
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.MonitorFromPoint.argtypes = [wt.POINT, wt.DWORD]
    user32.MonitorFromPoint.restype = wt.HMONITOR
    user32.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.POINTER(_MONITORINFOEXW)]
    user32.GetMonitorInfoW.restype = wt.BOOL
    user32.EnumDisplaySettingsW.argtypes = [wt.LPCWSTR, wt.DWORD, ctypes.POINTER(_DEVMODEW)]
    user32.EnumDisplaySettingsW.restype = wt.BOOL
    if shcore is not None:
        shcore.GetDpiForMonitor.argtypes = [
            wt.HMONITOR,
            ctypes.c_int,
            ctypes.POINTER(wt.UINT),
            ctypes.POINTER(wt.UINT),
        ]
        shcore.GetDpiForMonitor.restype = ctypes.c_long

    try:
        user32.SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
    except Exception:
        pass

    hmon = user32.MonitorFromPoint(wt.POINT(0, 0), MONITOR_DEFAULTTOPRIMARY)
    mi = _MONITORINFOEXW()
    mi.cbSize = ctypes.sizeof(_MONITORINFOEXW)
    device_name = ""
    if hmon and user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
        left = int(mi.rcMonitor.left)
        top = int(mi.rcMonitor.top)
        width = max(1, int(mi.rcMonitor.right - mi.rcMonitor.left))
        height = max(1, int(mi.rcMonitor.bottom - mi.rcMonitor.top))
        work_area = (
            int(mi.rcWork.left),
            int(mi.rcWork.top),
            int(mi.rcWork.right),
            int(mi.rcWork.bottom),
        )
        device_name = str(mi.szDevice or "")
    else:
        left, top = 0, 0
        width = max(1, int(user32.GetSystemMetrics(SM_CXSCREEN)))
        height = max(1, int(user32.GetSystemMetrics(SM_CYSCREEN)))
        work_area = (0, 0, width, height)

    dpi_x = 96
    dpi_y = 96
    dpi_scale = 1.0
    if hmon and shcore is not None:
        dx = wt.UINT(96)
        dy = wt.UINT(96)
        if shcore.GetDpiForMonitor(hmon, MDT_EFFECTIVE_DPI, ctypes.byref(dx), ctypes.byref(dy)) == 0:
            if dx.value > 0:
                dpi_x = int(dx.value)
                dpi_y = int(dy.value) if dy.value > 0 else dpi_x
                dpi_scale = round(dpi_x / 96.0, 4)

    vx = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
    vy = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
    vw = max(width, int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)))
    vh = max(height, int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)))
    mon_count = max(1, int(user32.GetSystemMetrics(SM_CMONITORS)))

    refresh_hz = 60
    dm = _DEVMODEW()
    dm.dmSize = ctypes.sizeof(_DEVMODEW)
    if user32.EnumDisplaySettingsW(device_name or None, wt.DWORD(ENUM_CURRENT_SETTINGS & 0xFFFFFFFF), ctypes.byref(dm)):
        if dm.dmDisplayFrequency > 0:
            refresh_hz = int(dm.dmDisplayFrequency)

    return DisplayGeometry(
        width=width,
        height=height,
        dpi_scale=dpi_scale,
        dpi_x=dpi_x,
        dpi_y=dpi_y,
        origin_x=left,
        origin_y=top,
        work_area=work_area,
        virtual_x=vx,
        virtual_y=vy,
        virtual_width=vw,
        virtual_height=vh,
        monitor_count=mon_count,
        refresh_hz=refresh_hz,
        device_name=device_name,
    )


__all__ = [
    "CoordinateMapper",
    "DisplayGeometry",
    "probe_display_geometry",
]
