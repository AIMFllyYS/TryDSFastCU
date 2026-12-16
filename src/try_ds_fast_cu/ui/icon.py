"""Pure-Qt programmatic vector app icon (`ui/icon.py`).

Renders a crisp dark-obsidian rounded-square emblem with glowing cyan/blue border,
pointer cursor silhouette, and cyan-to-emerald lightning bolt using `QPainter`.
Zero external asset files required — works identically in dev, headless offscreen
tests, and PyInstaller `--onedir --windowed` frozen executables.
"""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QIcon,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
)

DEFAULT_ICON_SIZES: tuple[int, ...] = (16, 24, 32, 48, 64, 128, 256)


def render_app_image(size: int = 128) -> QImage:
    """Render the TryDeepSeekFastComputerUse emblem onto a transparent `QImage`."""
    dim = max(16, int(size))
    img = QImage(dim, dim, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)

    p = QPainter(img)
    try:
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        s = float(dim)
        # Scale drawing onto a clean 128x128 logical coordinate space for resolution independence
        p.scale(s / 128.0, s / 128.0)

        # 1) Dark obsidian rounded-square body
        body_rect = QRectF(6.0, 6.0, 116.0, 116.0)
        radius = 28.0
        body_grad = QLinearGradient(6.0, 6.0, 122.0, 122.0)
        body_grad.setColorAt(0.0, QColor("#111827"))
        body_grad.setColorAt(0.55, QColor("#0D1117"))
        body_grad.setColorAt(1.0, QColor("#090D14"))

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(body_grad)
        p.drawRoundedRect(body_rect, radius, radius)

        # 2) Subtle internal cyan/emerald radial glow
        glow = QRadialGradient(QPointF(68.0, 62.0), 58.0)
        glow.setColorAt(0.0, QColor(34, 211, 238, 62))
        glow.setColorAt(0.55, QColor(31, 111, 235, 28))
        glow.setColorAt(1.0, QColor(13, 17, 23, 0))
        p.setBrush(glow)
        p.drawRoundedRect(body_rect, radius, radius)

        # 3) Outer glowing border (#1F6FEB -> #22D3EE)
        border_grad = QLinearGradient(8.0, 8.0, 120.0, 120.0)
        border_grad.setColorAt(0.0, QColor("#22D3EE"))
        border_grad.setColorAt(0.5, QColor("#1F6FEB"))
        border_grad.setColorAt(1.0, QColor("#10B981"))

        outer_halo = QPen(QColor(34, 211, 238, 65), 6.5)
        outer_halo.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(outer_halo)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(body_rect, radius, radius)

        main_border = QPen(border_grad, 3.6)
        main_border.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(main_border)
        p.drawRoundedRect(body_rect, radius, radius)

        # 4) Crisp Desktop Cursor Arrow (upper-left to center)
        cursor_poly = QPolygonF(
            [
                QPointF(28.0, 26.0),
                QPointF(28.0, 84.0),
                QPointF(44.5, 69.5),
                QPointF(54.5, 92.5),
                QPointF(64.5, 88.0),
                QPointF(54.5, 65.0),
                QPointF(75.0, 63.5),
            ]
        )
        cursor_path = QPainterPath()
        cursor_path.addPolygon(cursor_poly)
        cursor_path.closeSubpath()

        cursor_grad = QLinearGradient(28.0, 26.0, 72.0, 90.0)
        cursor_grad.setColorAt(0.0, QColor("#F8FAFC"))
        cursor_grad.setColorAt(1.0, QColor("#BAE6FD"))
        p.setPen(QPen(QColor("#0D1117"), 3.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(cursor_grad)
        p.drawPath(cursor_path)

        # 5) High-contrast Cyan-to-Emerald Lightning Bolt (fast-track accent, right side)
        bolt_poly = QPolygonF(
            [
                QPointF(88.0, 24.0),
                QPointF(64.0, 61.0),
                QPointF(80.5, 61.0),
                QPointF(70.5, 102.0),
                QPointF(104.0, 56.0),
                QPointF(86.5, 56.0),
            ]
        )
        bolt_path = QPainterPath()
        bolt_path.addPolygon(bolt_poly)
        bolt_path.closeSubpath()

        # Soft lightning glow
        p.setPen(QPen(QColor(34, 211, 238, 90), 5.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(bolt_path)

        bolt_grad = QLinearGradient(88.0, 24.0, 74.0, 102.0)
        bolt_grad.setColorAt(0.0, QColor("#38BDF8"))
        bolt_grad.setColorAt(0.45, QColor("#22D3EE"))
        bolt_grad.setColorAt(1.0, QColor("#10B981"))
        p.setPen(QPen(QColor("#0B0F15"), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(bolt_grad)
        p.drawPath(bolt_path)
    finally:
        p.end()

    return img


def render_app_pixmap(size: int = 128) -> QPixmap:
    """Render the app emblem as a `QPixmap` at `size x size` pixels."""
    return QPixmap.fromImage(render_app_image(size))


def create_app_icon(sizes: Sequence[int] = DEFAULT_ICON_SIZES) -> QIcon:
    """Build a multi-resolution `QIcon` for windows, taskbar, and system tray."""
    icon = QIcon()
    for sz in sizes:
        icon.addPixmap(render_app_pixmap(int(sz)))
    return icon
