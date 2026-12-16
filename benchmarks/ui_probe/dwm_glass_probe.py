"""Windows 11 (Build 26300) DWM Acrylic/Mica + WDA_EXCLUDEFROMCAPTURE + iOS Glass QPainter Probe.

100% Non-Intrusive:
1) Creates native Qt HWNDs via `.winId()` WITHOUT calling `.show()` (zero visible windows,
   zero focus disturbance!) to empirically verify:
   - `DwmSetWindowAttribute`:
     * `DWMWA_USE_IMMERSIVE_DARK_MODE (20)` (light=0, dark=1)
     * `DWMWA_WINDOW_CORNER_PREFERENCE (33)` (`DWMWCP_ROUND = 2`)
     * `DWMWA_BORDER_COLOR (34)` (subtle glass border tint)
     * `DWMWA_SYSTEMBACKDROP_TYPE (38)` (`Mica=2`, `Acrylic=3`, `MicaAlt=4`)
   - `DwmExtendFrameIntoClientArea` (`MARGINS(-1, -1, -1, -1)`)
   - `user32.SetWindowCompositionAttribute` (`WCA_ACCENT_POLICY = 19`, `ACCENT_ENABLE_ACRYLICBLURBEHIND = 4`)
   - Co-existence of BOTH DWM Acrylic/Mica / SWCA Acrylic AND `SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE = 0x11)` on the exact same HWND!
2) Benchmarks offscreen `QPainter` rendering latency at native 1.5x HiDPI for:
   - iOS Light Glass Floating Pill (`800x52` logical)
   - On-Screen AI Thinking Glass HUD (`440x116` logical)
   - iOS Light Glass Settings Card (`540x180` logical)
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import statistics
import sys
import time
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QImage,
    QLinearGradient,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import QApplication, QMainWindow, QWidget

_u32 = ctypes.WinDLL("user32", use_last_error=True)
_dwm = ctypes.WinDLL("dwmapi", use_last_error=True)

# --- DWM Constants ---
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_BORDER_COLOR = 34
DWMWA_SYSTEMBACKDROP_TYPE = 38

DWMWCP_DEFAULT = 0
DWMWCP_DONOTROUND = 1
DWMWCP_ROUND = 2
DWMWCP_ROUNDSMALL = 3

DWMSBT_AUTO = 0
DWMSBT_NONE = 1
DWMSBT_MAINWINDOW = 2       # Mica
DWMSBT_TRANSIENTWINDOW = 3  # Acrylic
DWMSBT_TABBEDWINDOW = 4     # Mica Alt

WDA_EXCLUDEFROMCAPTURE = 0x11
WCA_ACCENT_POLICY = 19
ACCENT_DISABLED = 0
ACCENT_ENABLE_BLURBEHIND = 3
ACCENT_ENABLE_ACRYLICBLURBEHIND = 4
ACCENT_ENABLE_HOSTBACKDROP = 5


class MARGINS(ctypes.Structure):
    _fields_ = [
        ("cxLeftWidth", ctypes.c_int),
        ("cxRightWidth", ctypes.c_int),
        ("cyTopHeight", ctypes.c_int),
        ("cyBottomHeight", ctypes.c_int),
    ]


class ACCENT_POLICY(ctypes.Structure):
    _fields_ = [
        ("AccentState", wt.DWORD),
        ("AccentFlags", wt.DWORD),
        ("GradientColor", wt.DWORD),  # 0xAABBGGRR
        ("AnimationId", wt.DWORD),
    ]


class WINDOWCOMPOSITIONATTRIBDATA(ctypes.Structure):
    _fields_ = [
        ("Attribute", wt.DWORD),
        ("Data", ctypes.c_void_p),
        ("SizeOfData", ctypes.c_size_t),
    ]


_dwm.DwmSetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]
_dwm.DwmSetWindowAttribute.restype = ctypes.c_long  # HRESULT
_dwm.DwmExtendFrameIntoClientArea.argtypes = [wt.HWND, ctypes.POINTER(MARGINS)]
_dwm.DwmExtendFrameIntoClientArea.restype = ctypes.c_long

_u32.SetWindowDisplayAffinity.argtypes = [wt.HWND, wt.DWORD]
_u32.SetWindowDisplayAffinity.restype = wt.BOOL
_u32.GetWindowDisplayAffinity.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
_u32.GetWindowDisplayAffinity.restype = wt.BOOL
_u32.GetForegroundWindow.argtypes = []
_u32.GetForegroundWindow.restype = wt.HWND

_has_swca = hasattr(_u32, "SetWindowCompositionAttribute")
if _has_swca:
    _u32.SetWindowCompositionAttribute.argtypes = [
        wt.HWND,
        ctypes.POINTER(WINDOWCOMPOSITIONATTRIBDATA),
    ]
    _u32.SetWindowCompositionAttribute.restype = wt.BOOL


def _dwm_set_int(hwnd: int, attr: int, val: int) -> dict:
    v = ctypes.c_int(val)
    hr = int(_dwm.DwmSetWindowAttribute(wt.HWND(hwnd), wt.DWORD(attr), ctypes.byref(v), ctypes.sizeof(v)))
    return {"ok": hr == 0, "hresult": hex(hr & 0xFFFFFFFF)}


def _swca_acrylic(hwnd: int, abgr: int = 0xCCFAF5F2) -> dict:
    if not _has_swca:
        return {"ok": False, "reason": "SetWindowCompositionAttribute not exported"}
    policy = ACCENT_POLICY(
        AccentState=ACCENT_ENABLE_ACRYLICBLURBEHIND,
        AccentFlags=2,  # draw all borders smoothly
        GradientColor=wt.DWORD(abgr),
        AnimationId=0,
    )
    data = WINDOWCOMPOSITIONATTRIBDATA(
        Attribute=WCA_ACCENT_POLICY,
        Data=ctypes.cast(ctypes.byref(policy), ctypes.c_void_p),
        SizeOfData=ctypes.sizeof(policy),
    )
    ctypes.set_last_error(0)
    ok = bool(_u32.SetWindowCompositionAttribute(wt.HWND(hwnd), ctypes.byref(data)))
    return {"ok": ok, "last_error": ctypes.get_last_error()}


def probe_dwm_and_wda(app: QApplication) -> dict:
    fg_before = int(_u32.GetForegroundWindow() or 0)
    results: dict = {}

    # 1) MainWindow top-level (native frame + DWM Mica / Acrylic / Rounded Corners / Dark/Light toggle)
    win = QMainWindow()
    win.resize(900, 600)
    hwnd_main = int(win.winId())
    margins = MARGINS(-1, -1, -1, -1)
    hr_ext = int(_dwm.DwmExtendFrameIntoClientArea(wt.HWND(hwnd_main), ctypes.byref(margins)))
    results["main_window_dwm"] = {
        "hwnd": bool(hwnd_main),
        "extend_frame_hr": hex(hr_ext & 0xFFFFFFFF),
        "dark_mode_light_0": _dwm_set_int(hwnd_main, DWMWA_USE_IMMERSIVE_DARK_MODE, 0),
        "dark_mode_dark_1": _dwm_set_int(hwnd_main, DWMWA_USE_IMMERSIVE_DARK_MODE, 1),
        "dark_mode_back_light_0": _dwm_set_int(hwnd_main, DWMWA_USE_IMMERSIVE_DARK_MODE, 0),
        "corner_round_2": _dwm_set_int(hwnd_main, DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUND),
        "border_color_ice": _dwm_set_int(hwnd_main, DWMWA_BORDER_COLOR, 0x00EAE2DC),
        "backdrop_mica_2": _dwm_set_int(hwnd_main, DWMWA_SYSTEMBACKDROP_TYPE, DWMSBT_MAINWINDOW),
        "backdrop_acrylic_3": _dwm_set_int(hwnd_main, DWMWA_SYSTEMBACKDROP_TYPE, DWMSBT_TRANSIENTWINDOW),
        "backdrop_tabbed_4": _dwm_set_int(hwnd_main, DWMWA_SYSTEMBACKDROP_TYPE, DWMSBT_TABBEDWINDOW),
    }
    win.deleteLater()

    # 2) Frameless FloatingTopBar (Translucent + SWCA Acrylic + DWM Acrylic + WDA_EXCLUDEFROMCAPTURE)
    bar = QWidget()
    bar.setWindowFlags(
        Qt.WindowType.FramelessWindowHint
        | Qt.WindowType.WindowStaysOnTopHint
        | Qt.WindowType.Tool
        | Qt.WindowType.WindowDoesNotAcceptFocus
    )
    bar.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    bar.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
    bar.setFixedSize(800, 52)
    hwnd_bar = int(bar.winId())

    res_dwm_acr = _dwm_set_int(hwnd_bar, DWMWA_SYSTEMBACKDROP_TYPE, DWMSBT_TRANSIENTWINDOW)
    res_dwm_round = _dwm_set_int(hwnd_bar, DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUND)
    res_swca = _swca_acrylic(hwnd_bar, abgr=0xC4FAF5F2)
    wda_ok = bool(_u32.SetWindowDisplayAffinity(wt.HWND(hwnd_bar), wt.DWORD(WDA_EXCLUDEFROMCAPTURE)))
    wda_rb = wt.DWORD(0)
    _u32.GetWindowDisplayAffinity(wt.HWND(hwnd_bar), ctypes.byref(wda_rb))

    results["frameless_pill_acrylic_plus_wda"] = {
        "hwnd": bool(hwnd_bar),
        "dwm_acrylic_3": res_dwm_acr,
        "dwm_corner_round_2": res_dwm_round,
        "swca_acrylic_4": res_swca,
        "wda_exclude_ok": wda_ok,
        "wda_readback": hex(wda_rb.value),
    }
    bar.deleteLater()

    # 3) Click-Through AI Thinking Glass HUD (WS_EX_TRANSPARENT + Translucent + WDA_EXCLUDEFROMCAPTURE)
    hud = QWidget()
    hud.setWindowFlags(
        Qt.WindowType.FramelessWindowHint
        | Qt.WindowType.WindowStaysOnTopHint
        | Qt.WindowType.Tool
        | Qt.WindowType.WindowTransparentForInput
        | Qt.WindowType.WindowDoesNotAcceptFocus
    )
    hud.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    hud.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
    hud.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
    hud.setFixedSize(440, 116)
    hwnd_hud = int(hud.winId())
    hud_wda_ok = bool(_u32.SetWindowDisplayAffinity(wt.HWND(hwnd_hud), wt.DWORD(WDA_EXCLUDEFROMCAPTURE)))
    hud_wda_rb = wt.DWORD(0)
    _u32.GetWindowDisplayAffinity(wt.HWND(hwnd_hud), ctypes.byref(hud_wda_rb))
    results["clickthrough_thinking_hud"] = {
        "hwnd": bool(hwnd_hud),
        "dwm_acrylic_3": _dwm_set_int(hwnd_hud, DWMWA_SYSTEMBACKDROP_TYPE, DWMSBT_TRANSIENTWINDOW),
        "wda_exclude_ok": hud_wda_ok,
        "wda_readback": hex(hud_wda_rb.value),
    }
    hud.deleteLater()

    fg_after = int(_u32.GetForegroundWindow() or 0)
    results["foreground_unchanged"] = fg_before == fg_after
    return results


def _paint_ios_glass_pill(img: QImage) -> None:
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    img.fill(Qt.GlobalColor.transparent)
    w = img.width() / img.devicePixelRatio()
    h = img.height() / img.devicePixelRatio()
    outer = QRectF(4, 3, w - 8, h - 6)
    rad = outer.height() / 2.0

    # Soft cool shadow halo (painted, zero QGraphicsDropShadowEffect blur cost!)
    for i, alpha in ((3, 12), (2, 20), (1, 28)):
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(15, 23, 42, alpha))
        p.drawRoundedRect(outer.adjusted(-i, i, i, i + 1), rad + i, rad + i)

    # Frosted pearl-white glass fill with top specular sheen
    grad = QLinearGradient(0, outer.top(), 0, outer.bottom())
    grad.setColorAt(0.0, QColor(255, 255, 255, 232))
    grad.setColorAt(0.45, QColor(248, 251, 255, 212))
    grad.setColorAt(1.0, QColor(240, 245, 252, 204))
    p.setBrush(grad)
    p.setPen(QPen(QColor(15, 23, 42, 26), 1.0))
    p.drawRoundedRect(outer, rad, rad)

    # Crisp 1px inner specular white rim (signature iOS Liquid Glass highlight!)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor(255, 255, 255, 230), 1.2))
    p.drawRoundedRect(outer.adjusted(1.0, 1.0, -1.0, -1.0), rad - 1.0, rad - 1.0)

    # Live status dot + text
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#34C759"))
    p.drawEllipse(QPointF(24, h / 2), 4.5, 4.5)
    p.setFont(QFont("Microsoft YaHei UI", 10, QFont.Weight.DemiBold))
    p.setPen(QColor("#0F172A"))
    p.drawText(outer.adjusted(40, 0, -20, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
               "语音流式 · 正在点击搜索框 · 482ms · KV 84%  |  ✓ Approve  |  🔊")
    p.end()


def _paint_ios_thinking_hud(img: QImage) -> None:
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    img.fill(Qt.GlobalColor.transparent)
    w = img.width() / img.devicePixelRatio()
    h = img.height() / img.devicePixelRatio()
    card = QRectF(6, 4, w - 12, h - 10)

    for i, alpha in ((3, 10), (2, 18), (1, 24)):
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(15, 23, 42, alpha))
        p.drawRoundedRect(card.adjusted(-i, i, i, i + 1), 18 + i, 18 + i)

    grad = QLinearGradient(0, card.top(), 0, card.bottom())
    grad.setColorAt(0.0, QColor(255, 255, 255, 224))
    grad.setColorAt(1.0, QColor(242, 246, 252, 206))
    p.setBrush(grad)
    p.setPen(QPen(QColor(15, 23, 42, 24), 1.0))
    p.drawRoundedRect(card, 18, 18)

    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor(255, 255, 255, 225), 1.2))
    p.drawRoundedRect(card.adjusted(1.0, 1.0, -1.0, -1.0), 17, 17)

    p.setFont(QFont("Microsoft YaHei UI", 9, QFont.Weight.Bold))
    p.setPen(QColor("#007AFF"))
    p.drawText(QRectF(20, 14, w - 40, 22), Qt.AlignmentFlag.AlignVCenter, "✦ AI 实时思路 · Fast + Verifier")
    p.setFont(QFont("Microsoft YaHei UI", 10, QFont.Weight.DemiBold))
    p.setPen(QColor("#0F172A"))
    p.drawText(QRectF(20, 38, w - 40, 24), Qt.AlignmentFlag.AlignVCenter, "定位到浏览器地址栏并准备输入天气查询")
    p.setFont(QFont("Microsoft YaHei UI", 9))
    p.setPen(QColor("#475569"))
    p.drawText(QRectF(20, 64, w - 40, 40), Qt.TextFlag.TextWordWrap, "• 后台校验: 坐标安全无风险 (Approve)\n• 语音播报: 「好，正在打开浏览器帮你查天气」")
    p.end()


def bench_ios_glass_painting(dpr: float = 1.5) -> dict:
    pill = QImage(int(round(800 * dpr)), int(round(56 * dpr)), QImage.Format.Format_ARGB32_Premultiplied)
    pill.setDevicePixelRatio(dpr)
    _paint_ios_glass_pill(pill)
    pill_ms = []
    for _ in range(60):
        t0 = time.perf_counter()
        _paint_ios_glass_pill(pill)
        pill_ms.append((time.perf_counter() - t0) * 1000.0)
    pill_ms.sort()

    hud = QImage(int(round(440 * dpr)), int(round(120 * dpr)), QImage.Format.Format_ARGB32_Premultiplied)
    hud.setDevicePixelRatio(dpr)
    _paint_ios_thinking_hud(hud)
    hud_ms = []
    for _ in range(60):
        t0 = time.perf_counter()
        _paint_ios_thinking_hud(hud)
        hud_ms.append((time.perf_counter() - t0) * 1000.0)
    hud_ms.sort()

    return {
        "ios_glass_pill_800x56_at_1.5x": {
            "mean_ms": round(statistics.mean(pill_ms), 3),
            "p95_ms": round(pill_ms[int(len(pill_ms) * 0.95)], 3),
        },
        "ios_thinking_hud_440x120_at_1.5x": {
            "mean_ms": round(statistics.mean(hud_ms), 3),
            "p95_ms": round(hud_ms[int(len(hud_ms) * 0.95)], 3),
        },
    }


def main() -> None:
    _u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    app = QApplication([sys.argv[0]])
    screen = app.primaryScreen()
    dpr = screen.devicePixelRatio() if screen is not None else 1.5

    report = {
        "qt_platform": app.platformName(),
        "dpr": dpr,
        "has_SetWindowCompositionAttribute": _has_swca,
        "dwm_and_wda_probe": probe_dwm_and_wda(app),
        "ios_glass_paint_bench": bench_ios_glass_painting(dpr),
    }
    out = Path(__file__).parent / "dwm_glass_probe_results.json"
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
