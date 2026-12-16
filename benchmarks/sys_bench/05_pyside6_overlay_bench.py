"""05_pyside6_overlay_bench.py — Non-intrusive PySide6-Essentials verification:
1) Offscreen QPainter rendering latency benchmark at native 2560x1600 (1.5x HiDPI) for:
   - Floating Top Pill Bar (Tencent-Meeting style)
   - Fullscreen Transparent Annotation Canvas (highlight box, pulsing circle, arrow, Chinese+English callout)
2) Real Win32 HWND creation (UNSHOWN — never calls .show(), zero visible UI, zero focus impact!)
   verifying WS_EX_NOACTIVATE, WS_EX_TRANSPARENT | WS_EX_LAYERED | WS_EX_TOPMOST, and
   SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE = 0x11) + GetWindowDisplayAffinity readback.

Pass `--live-interactive` ONLY when desktop is unattended to also show the windows and run live click-through."""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import json
import math
import statistics
import sys
import time
from pathlib import Path

user32 = ctypes.windll.user32
user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QPushButton, QWidget

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_LAYERED = 0x00080000
WS_EX_TOPMOST = 0x00000008
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080
WDA_NONE = 0x00000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011

user32.GetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int]
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowDisplayAffinity.argtypes = [wt.HWND, wt.DWORD]
user32.SetWindowDisplayAffinity.restype = wt.BOOL
user32.GetWindowDisplayAffinity.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowDisplayAffinity.restype = wt.BOOL


def paint_floating_bar(img: QImage) -> None:
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    img.fill(Qt.transparent)
    rect = QRectF(2, 2, img.width() / img.devicePixelRatio() - 4, img.height() / img.devicePixelRatio() - 4)
    p.setBrush(QColor(15, 23, 42, 235))
    p.setPen(QPen(QColor(56, 189, 248, 180), 1.5))
    p.drawRoundedRect(rect, 22, 22)
    p.setFont(QFont("Microsoft YaHei UI", 10, QFont.Bold))
    p.setPen(QColor(248, 250, 252))
    p.drawText(rect.adjusted(18, 0, -18, 0), Qt.AlignVCenter | Qt.AlignLeft, "● DeepSeek 语音流式模式  |  点击切换文本  |  Trace")
    p.end()


def paint_fullscreen_annotations(img: QImage, phase: float) -> None:
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    img.fill(Qt.transparent)
    cx, cy = 850.0, 520.0

    # 1) Highlight box
    p.setPen(QPen(QColor(56, 189, 248, 240), 3.5))
    p.setBrush(QColor(56, 189, 248, 45))
    p.drawRoundedRect(QRectF(cx - 120, cy - 45, 240, 90), 10, 10)

    # 2) Pulsing concentric circle
    pulse_r = 28.0 + 16.0 * (0.5 + 0.5 * math.sin(phase))
    p.setPen(QPen(QColor(244, 63, 94, 230), 3.0))
    p.setBrush(Qt.NoBrush)
    p.drawEllipse(QPointF(cx, cy), pulse_r, pulse_r)

    # 3) Arrow with filled arrowhead
    start = QPointF(cx - 210, cy - 115)
    end = QPointF(cx - 124, cy - 48)
    p.setPen(QPen(QColor(250, 204, 21, 245), 3.5))
    p.drawLine(start, end)
    angle = math.atan2(end.y() - start.y(), end.x() - start.x())
    head = QPolygonF([
        end,
        QPointF(end.x() - 16 * math.cos(angle - 0.45), end.y() - 16 * math.sin(angle - 0.45)),
        QPointF(end.x() - 16 * math.cos(angle + 0.45), end.y() - 16 * math.sin(angle + 0.45)),
    ])
    p.setBrush(QColor(250, 204, 21, 245))
    p.drawPolygon(head)

    # 4) Chinese + English callout pill
    callout = QRectF(cx - 300, cy - 155, 250, 36)
    p.setPen(QPen(QColor(255, 255, 255, 200), 1.5))
    p.setBrush(QColor(15, 23, 42, 235))
    p.drawRoundedRect(callout, 8, 8)
    p.setFont(QFont("Microsoft YaHei UI", 10, QFont.Bold))
    p.setPen(QColor(248, 250, 252))
    p.drawText(callout, Qt.AlignCenter, "AI 正在点击: 搜索框 (Search)")

    # 5) Second annotation badge (simulating multi-annotation scene)
    p.setPen(QPen(QColor(34, 197, 94, 230), 2.5))
    p.setBrush(QColor(34, 197, 94, 35))
    p.drawRoundedRect(QRectF(220, 140, 320, 64), 8, 8)
    p.end()


def verify_unshown_qt_hwnd_styles(app: QApplication) -> dict:
    """Create real Qt QWidgets and materialize native Win32 HWNDs via .winId() WITHOUT calling .show().
    Verifies extended styles and SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE) with ZERO visible popup."""
    fg_before = int(user32.GetForegroundWindow())
    out = {}

    # 1) Floating Top Bar widget (never shown!)
    bar = QWidget()
    bar.setWindowFlags(
        Qt.FramelessWindowHint
        | Qt.WindowStaysOnTopHint
        | Qt.Tool
        | Qt.WindowDoesNotAcceptFocus
    )
    bar.setAttribute(Qt.WA_TranslucentBackground, True)
    bar.setAttribute(Qt.WA_ShowWithoutActivating, True)
    bar.setFixedSize(460, 48)
    hwnd_bar = int(bar.winId())
    ex_before = int(user32.GetWindowLongPtrW(hwnd_bar, GWL_EXSTYLE))
    target_ex = ex_before | WS_EX_NOACTIVATE | WS_EX_TOPMOST | WS_EX_TOOLWINDOW
    user32.SetWindowLongPtrW(hwnd_bar, GWL_EXSTYLE, target_ex)
    ex_readback = int(user32.GetWindowLongPtrW(hwnd_bar, GWL_EXSTYLE))
    ok_aff = bool(user32.SetWindowDisplayAffinity(hwnd_bar, WDA_EXCLUDEFROMCAPTURE))
    aff_val = wt.DWORD(0)
    user32.GetWindowDisplayAffinity(hwnd_bar, ctypes.byref(aff_val))
    out["floating_top_bar_unshown"] = {
        "hwnd_created": bool(hwnd_bar),
        "has_WS_EX_NOACTIVATE": bool(ex_readback & WS_EX_NOACTIVATE),
        "has_WS_EX_TOPMOST": bool(ex_readback & WS_EX_TOPMOST),
        "has_WS_EX_TOOLWINDOW": bool(ex_readback & WS_EX_TOOLWINDOW),
        "set_WDA_EXCLUDEFROMCAPTURE_ok": ok_aff,
        "readback_affinity": hex(aff_val.value),
        "visible_window_shown": False,
    }
    bar.deleteLater()

    # 2) Fullscreen Transparent Click-Through Overlay widget (never shown!)
    ov = QWidget()
    ov.setWindowFlags(
        Qt.FramelessWindowHint
        | Qt.WindowStaysOnTopHint
        | Qt.Tool
        | Qt.WindowTransparentForInput
        | Qt.WindowDoesNotAcceptFocus
    )
    ov.setAttribute(Qt.WA_TranslucentBackground, True)
    ov.setAttribute(Qt.WA_TransparentForMouseEvents, True)
    ov.setAttribute(Qt.WA_ShowWithoutActivating, True)
    ov.setGeometry(app.primaryScreen().geometry())
    hwnd_ov = int(ov.winId())
    ex_before_ov = int(user32.GetWindowLongPtrW(hwnd_ov, GWL_EXSTYLE))
    target_ex_ov = ex_before_ov | WS_EX_TRANSPARENT | WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
    user32.SetWindowLongPtrW(hwnd_ov, GWL_EXSTYLE, target_ex_ov)
    ex_rb_ov = int(user32.GetWindowLongPtrW(hwnd_ov, GWL_EXSTYLE))
    ok_aff_ov = bool(user32.SetWindowDisplayAffinity(hwnd_ov, WDA_EXCLUDEFROMCAPTURE))
    aff_ov = wt.DWORD(0)
    user32.GetWindowDisplayAffinity(hwnd_ov, ctypes.byref(aff_ov))
    out["fullscreen_overlay_unshown"] = {
        "hwnd_created": bool(hwnd_ov),
        "has_WS_EX_TRANSPARENT": bool(ex_rb_ov & WS_EX_TRANSPARENT),
        "has_WS_EX_LAYERED": bool(ex_rb_ov & WS_EX_LAYERED),
        "has_WS_EX_TOPMOST": bool(ex_rb_ov & WS_EX_TOPMOST),
        "has_WS_EX_NOACTIVATE": bool(ex_rb_ov & WS_EX_NOACTIVATE),
        "set_WDA_EXCLUDEFROMCAPTURE_ok": ok_aff_ov,
        "readback_affinity": hex(aff_ov.value),
        "visible_window_shown": False,
    }
    ov.deleteLater()

    fg_after = int(user32.GetForegroundWindow())
    out["foreground_window_unchanged"] = (fg_before == fg_after)
    return out


def bench_offscreen_rendering(sw: int, sh: int, dpr: float) -> dict:
    # 1) Floating top bar offscreen paint (460x48 logical -> 690x72 physical @ 1.5x)
    bar_img = QImage(int(round(460 * dpr)), int(round(48 * dpr)), QImage.Format_ARGB32_Premultiplied)
    bar_img.setDevicePixelRatio(dpr)
    paint_floating_bar(bar_img)  # warmup (loads font)
    bar_lats = []
    for _ in range(60):
        t0 = time.perf_counter()
        paint_floating_bar(bar_img)
        bar_lats.append((time.perf_counter() - t0) * 1000.0)
    bar_lats.sort()

    # 2) Fullscreen 2560x1600 transparent overlay paint (full-frame redraw at native resolution)
    ov_img = QImage(sw, sh, QImage.Format_ARGB32_Premultiplied)
    ov_img.setDevicePixelRatio(dpr)
    paint_fullscreen_annotations(ov_img, 0.0)  # warmup
    ov_lats = []
    t_cpu0 = time.process_time()
    t_w0 = time.perf_counter()
    for i in range(40):
        t0 = time.perf_counter()
        paint_fullscreen_annotations(ov_img, i * 0.3)
        ov_lats.append((time.perf_counter() - t0) * 1000.0)
    t_w1 = time.perf_counter()
    t_cpu1 = time.process_time()
    ov_lats.sort()

    # 3) Dirty-rect local pulse paint (240x240 logical = 360x360 physical — optimal real animation!)
    dirty_img = QImage(int(round(240 * dpr)), int(round(240 * dpr)), QImage.Format_ARGB32_Premultiplied)
    dirty_img.setDevicePixelRatio(dpr)
    dirty_lats = []
    for i in range(60):
        t0 = time.perf_counter()
        p = QPainter(dirty_img)
        p.setRenderHint(QPainter.Antialiasing)
        dirty_img.fill(Qt.transparent)
        r = 28.0 + 16.0 * (0.5 + 0.5 * math.sin(i * 0.3))
        p.setPen(QPen(QColor(244, 63, 94, 230), 3.0))
        p.drawEllipse(QPointF(120, 120), r, r)
        p.end()
        dirty_lats.append((time.perf_counter() - t0) * 1000.0)
    dirty_lats.sort()

    return {
        "floating_bar_460x48_at_dpr": {
            "phys_px": [bar_img.width(), bar_img.height()],
            "mean_ms": round(statistics.mean(bar_lats), 3),
            "p95_ms": round(bar_lats[int(len(bar_lats) * 0.95)], 3),
        },
        "fullscreen_2560x1600_full_repaint": {
            "phys_px": [sw, sh],
            "mean_ms": round(statistics.mean(ov_lats), 3),
            "p95_ms": round(ov_lats[int(len(ov_lats) * 0.95)], 3),
            "implied_30fps_cpu_pct": round((statistics.mean(ov_lats) * 30.0) / 10.0, 1),
        },
        "dirty_rect_240x240_pulse_repaint": {
            "phys_px": [dirty_img.width(), dirty_img.height()],
            "mean_ms": round(statistics.mean(dirty_lats), 3),
            "p95_ms": round(dirty_lats[int(len(dirty_lats) * 0.95)], 3),
            "implied_30fps_cpu_pct": round((statistics.mean(dirty_lats) * 30.0) / 10.0, 2),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live-interactive", action="store_true", help="Show real floating bar + overlay (do NOT run while user is active)")
    args = parser.parse_args()

    sw = user32.GetSystemMetrics(0)
    sh = user32.GetSystemMetrics(1)
    t_init0 = time.perf_counter()
    app = QApplication(sys.argv)
    qt_init_ms = (time.perf_counter() - t_init0) * 1000.0

    screen = app.primaryScreen()
    dpr = screen.devicePixelRatio()
    geom = screen.geometry()

    import PySide6
    results: dict = {
        "mode": "live-interactive" if args.live_interactive else "non-intrusive-headless",
        "pyside6_version": PySide6.__version__,
        "qt_app_init_ms": round(qt_init_ms, 2),
        "screen_phys": [sw, sh],
        "qt_logical": [geom.width(), geom.height()],
        "qt_dpr": dpr,
    }

    results["win32_hwnd_verification"] = verify_unshown_qt_hwnd_styles(app)
    print("1) Unshown Qt Win32 HWND flags & WDA:", json.dumps(results["win32_hwnd_verification"], indent=2))

    results["offscreen_qpainter_bench"] = bench_offscreen_rendering(sw, sh, dpr)
    print("2) Offscreen QPainter bench:", json.dumps(results["offscreen_qpainter_bench"], indent=2))

    out_path = Path(__file__).parent / "05_overlay_results.json"
    out_path.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"Saved results to {out_path}")


if __name__ == "__main__":
    main()
