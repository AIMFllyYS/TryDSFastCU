"""Windows 11 native DWM Acrylic/Mica backdrop & corner/title-bar styling (`ui/dwm_glass.py`).

Empirically verified on Windows 11 Build 26300 (`benchmarks/ui_probe/dwm_glass_probe.py`):
- `DWMWA_USE_IMMERSIVE_DARK_MODE (20)`: live `0` (light) <-> `1` (dark) switching (`HRESULT 0x0`)
- `DWMWA_WINDOW_CORNER_PREFERENCE (33)`: `DWMWCP_ROUND = 2` (`HRESULT 0x0`)
- `DWMWA_BORDER_COLOR (34)`: theme-matched hairline border tint (`HRESULT 0x0`)
- `DWMWA_SYSTEMBACKDROP_TYPE (38)`: `DWMSBT_TRANSIENTWINDOW = 3` (Acrylic) / `DWMSBT_MAINWINDOW = 2` (Mica)
- Cleanly no-ops on `QT_QPA_PLATFORM=offscreen`, non-Windows platforms, or pre-Win11 OS builds.
"""

from __future__ import annotations

import ctypes
import logging
import sys
from typing import Any

from .bridge import is_offscreen_platform

logger = logging.getLogger(__name__)

# DWM Window Attributes (Windows 11 22H2+ / Build 22621+)
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_BORDER_COLOR = 34
DWMWA_CAPTION_COLOR = 35
DWMWA_TEXT_COLOR = 36
DWMWA_SYSTEMBACKDROP_TYPE = 38

# Corner preferences
DWMWCP_DEFAULT = 0
DWMWCP_DONOTROUND = 1
DWMWCP_ROUND = 2
DWMWCP_ROUNDSMALL = 3

# System backdrop types
DWMSBT_AUTO = 0
DWMSBT_NONE = 1
DWMSBT_MAINWINDOW = 2       # Mica
DWMSBT_TRANSIENTWINDOW = 3  # Acrylic
DWMSBT_TABBEDWINDOW = 4     # Mica Alt


class _MARGINS(ctypes.Structure):
    _fields_ = [
        ("cxLeftWidth", ctypes.c_int),
        ("cxRightWidth", ctypes.c_int),
        ("cyTopHeight", ctypes.c_int),
        ("cyBottomHeight", ctypes.c_int),
    ]


def _load_dwmapi() -> Any | None:
    if sys.platform != "win32" or is_offscreen_platform():
        return None
    try:
        import ctypes.wintypes as wt

        dwm = ctypes.WinDLL("dwmapi", use_last_error=True)
        dwm.DwmSetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]
        dwm.DwmSetWindowAttribute.restype = ctypes.c_long
        dwm.DwmExtendFrameIntoClientArea.argtypes = [wt.HWND, ctypes.POINTER(_MARGINS)]
        dwm.DwmExtendFrameIntoClientArea.restype = ctypes.c_long
        return dwm
    except Exception:
        logger.debug("dwmapi binding unavailable", exc_info=True)
        return None


def rgb_to_win32_colorref(rgb: tuple[int, int, int]) -> int:
    """Convert `(r, g, b)` tuple into Win32 `COLORREF` (`0x00BBGGRR`)."""
    r, g, b = (max(0, min(255, int(c))) for c in rgb)
    return (b << 16) | (g << 8) | r


def hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    """Parse `#RRGGBB` string into an `(r, g, b)` tuple."""
    cleaned = hex_color.strip().lstrip("#")
    if len(cleaned) == 6:
        try:
            return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))
        except ValueError:
            pass
    return (246, 249, 254)


def apply_dwm_glass(
    hwnd: int,
    *,
    dark: bool = False,
    enable_acrylic: bool = True,
    rounded: bool = True,
    border_rgb: tuple[int, int, int] | None = None,
    caption_rgb: tuple[int, int, int] | None = None,
    text_rgb: tuple[int, int, int] | None = None,
    use_mica: bool = False,
    extend_frame: bool = False,
) -> bool:
    """Apply Windows 11 DWM backdrop, title-bar light/dark mode, rounded corners, and border tint.

    Safe to call repeatedly on live theme switches and safely returns `False` on offscreen
    or non-Win11 environments without raising.
    """
    if not hwnd or sys.platform != "win32" or is_offscreen_platform():
        return False

    dwm = _load_dwmapi()
    if dwm is None:
        return False

    try:
        import ctypes.wintypes as wt

        win_hwnd = wt.HWND(int(hwnd))
        any_ok = False

        if extend_frame:
            margins = _MARGINS(-1, -1, -1, -1)
            dwm.DwmExtendFrameIntoClientArea(win_hwnd, ctypes.byref(margins))

        # 1) Light (0) vs Dark (1) native title-bar chrome
        dark_val = ctypes.c_int(1 if dark else 0)
        hr_dark = int(
            dwm.DwmSetWindowAttribute(
                win_hwnd,
                wt.DWORD(DWMWA_USE_IMMERSIVE_DARK_MODE),
                ctypes.byref(dark_val),
                ctypes.sizeof(dark_val),
            )
        )
        any_ok = any_ok or (hr_dark == 0)

        # 2) Rounded Win11 window corners
        if rounded:
            corner_val = ctypes.c_int(DWMWCP_ROUND)
            hr_corner = int(
                dwm.DwmSetWindowAttribute(
                    win_hwnd,
                    wt.DWORD(DWMWA_WINDOW_CORNER_PREFERENCE),
                    ctypes.byref(corner_val),
                    ctypes.sizeof(corner_val),
                )
            )
            any_ok = any_ok or (hr_corner == 0)

        # 3) Subtle theme-tinted outer border, seamless caption bar, and title text color
        if border_rgb is not None:
            color_val = ctypes.c_int(rgb_to_win32_colorref(border_rgb))
            dwm.DwmSetWindowAttribute(
                win_hwnd,
                wt.DWORD(DWMWA_BORDER_COLOR),
                ctypes.byref(color_val),
                ctypes.sizeof(color_val),
            )
        if caption_rgb is not None:
            cap_val = ctypes.c_int(rgb_to_win32_colorref(caption_rgb))
            dwm.DwmSetWindowAttribute(
                win_hwnd,
                wt.DWORD(DWMWA_CAPTION_COLOR),
                ctypes.byref(cap_val),
                ctypes.sizeof(cap_val),
            )
        if text_rgb is not None:
            txt_val = ctypes.c_int(rgb_to_win32_colorref(text_rgb))
            dwm.DwmSetWindowAttribute(
                win_hwnd,
                wt.DWORD(DWMWA_TEXT_COLOR),
                ctypes.byref(txt_val),
                ctypes.sizeof(txt_val),
            )

        # 4) System backdrop: Acrylic (3), Mica (2), or None (1)
        if enable_acrylic:
            backdrop_type = DWMSBT_MAINWINDOW if use_mica else DWMSBT_TRANSIENTWINDOW
        else:
            backdrop_type = DWMSBT_NONE
        backdrop_val = ctypes.c_int(backdrop_type)
        hr_backdrop = int(
            dwm.DwmSetWindowAttribute(
                win_hwnd,
                wt.DWORD(DWMWA_SYSTEMBACKDROP_TYPE),
                ctypes.byref(backdrop_val),
                ctypes.sizeof(backdrop_val),
            )
        )
        any_ok = any_ok or (hr_backdrop == 0)
        return any_ok
    except Exception:
        logger.debug("apply_dwm_glass failed for hwnd=%s", hwnd, exc_info=True)
        return False
