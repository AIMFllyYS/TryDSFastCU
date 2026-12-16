"""Fullscreen transparent click-through annotation overlay (`AnnotationOverlay`).

Key performance & Win32 invariants (calibrated against `benchmarks/sys_bench_report.md` §5):
- Normalized `0..1000` AI coordinates map directly to Qt logical screen geometry,
  letting Qt render crisp HiDPI antialiased vectors at 1.5x/2.0x automatically.
- Uses `WS_EX_TRANSPARENT | WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_NOACTIVATE`
  plus optional `WDA_EXCLUDEFROMCAPTURE (0x11)`.
- Runs its 25 FPS animation timer ONLY when active items exist, issuing targeted
  `self.update(dirty_rect)` repaints (~0.06 ms, <0.2% CPU; 0% CPU when empty!).
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QShowEvent,
)
from PySide6.QtWidgets import QApplication, QWidget

from ..core.config import AppConfig
from ..core.models import ActionSpec, OverlayItem, ThemeId
from .bridge import (
    WS_EX_LAYERED,
    WS_EX_NOACTIVATE,
    WS_EX_TOOLWINDOW,
    WS_EX_TOPMOST,
    WS_EX_TRANSPARENT,
    apply_win32_ex_style,
    default_set_exclude_from_capture,
    is_offscreen_platform,
)
from .theme import FONT_UI_FAMILY, ThemeTokens, color_with_alpha, get_theme_tokens


def norm_to_logical(nx: float, ny: float, width: float, height: float) -> tuple[float, float]:
    """Map normalized `0..1000` coordinates to logical Qt pixel coordinates."""
    cx = max(0.0, min(1000.0, float(nx)))
    cy = max(0.0, min(1000.0, float(ny)))
    return (cx * float(width) / 1000.0, cy * float(height) / 1000.0)


def norm_size_to_logical(nw: float, nh: float, width: float, height: float) -> tuple[float, float]:
    """Map normalized `0..1000` dimensions to logical Qt pixel extents."""
    cw = max(0.0, min(1000.0, float(nw)))
    ch = max(0.0, min(1000.0, float(nh)))
    return (cw * float(width) / 1000.0, ch * float(height) / 1000.0)


class AnnotationOverlay(QWidget):
    """Fullscreen transparent click-through canvas for AI visual annotations."""

    def __init__(
        self,
        config: AppConfig | None = None,
        *,
        exclude_from_capture_fn: Callable[[int, bool], bool] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._config = config or AppConfig()
        self._tokens: ThemeTokens = get_theme_tokens(self._config.ui.theme_id)
        self._exclude_fn = exclude_from_capture_fn or default_set_exclude_from_capture
        self._exclude_from_capture = bool(self._config.ui.exclude_overlay_from_capture)

        self._items: dict[str, OverlayItem] = {}
        self._pulse_phase: float = 0.0
        self._last_tick_mono: float = time.perf_counter()

        self.setWindowTitle("TryDeepSeekFastComputerUse Overlay")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._timer = QTimer(self)
        fps = max(10, min(60, int(self._config.ui.overlay_fps)))
        self._timer.setInterval(max(16, int(round(1000.0 / fps))))
        self._timer.timeout.connect(self._on_animation_tick)

        self.sync_to_primary_screen()

    @property
    def is_animating(self) -> bool:
        return self._timer.isActive()

    @property
    def exclude_from_capture(self) -> bool:
        return self._exclude_from_capture

    def apply_theme_tokens(
        self,
        tokens: ThemeTokens | ThemeId | str,
        *,
        enable_acrylic: bool | None = None,
    ) -> None:
        _ = enable_acrylic
        self._tokens = tokens if isinstance(tokens, ThemeTokens) else get_theme_tokens(tokens)
        if self._items:
            self.update()

    def sync_to_primary_screen(self) -> None:
        """Resize overlay to match primary screen's logical Qt geometry."""
        screen = QApplication.primaryScreen()
        if screen is not None:
            geom = screen.geometry()
            if geom.width() > 0 and geom.height() > 0:
                self.setGeometry(geom)
                return
        self.setGeometry(0, 0, 1280, 720)

    def apply_native_window_flags(self) -> bool:
        """Apply Win32 click-through extended styles and capture-exclusion affinity."""
        if is_offscreen_platform():
            return False
        try:
            hwnd = int(self.winId())
        except Exception:
            return False
        if not hwnd:
            return False
        apply_win32_ex_style(
            hwnd,
            add_bits=(
                WS_EX_TRANSPARENT
                | WS_EX_LAYERED
                | WS_EX_TOPMOST
                | WS_EX_NOACTIVATE
                | WS_EX_TOOLWINDOW
            ),
        )
        return bool(self._exclude_fn(hwnd, self._exclude_from_capture))

    def set_exclude_from_capture(self, enabled: bool) -> bool:
        self._exclude_from_capture = bool(enabled)
        if is_offscreen_platform():
            return False
        try:
            hwnd = int(self.winId())
        except Exception:
            return False
        if not hwnd:
            return False
        return bool(self._exclude_fn(hwnd, self._exclude_from_capture))

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.sync_to_primary_screen()
        self.apply_native_window_flags()

    # ------------------------------------------------------------------
    # Item Lifecycle Management
    # ------------------------------------------------------------------
    def active_items(self) -> list[OverlayItem]:
        return list(self._items.values())

    def add_item(self, item: OverlayItem) -> None:
        self._items[item.id] = item
        if not self._timer.isActive():
            self._last_tick_mono = time.perf_counter()
            self._timer.start()
        rect = self.compute_item_dirty_rect(item, self.width(), self.height())
        if rect.isValid():
            self.update(rect)
        else:
            self.update()

    def remove_item(self, item_id: str) -> bool:
        removed = self._items.pop(item_id, None)
        if removed is None:
            return False
        if not self._items and self._timer.isActive():
            self._timer.stop()
        rect = self.compute_item_dirty_rect(removed, self.width(), self.height())
        if rect.isValid():
            self.update(rect)
        else:
            self.update()
        return True

    def clear_all(self) -> None:
        had_items = bool(self._items)
        self._items.clear()
        if self._timer.isActive():
            self._timer.stop()
        if had_items:
            self.update()

    def handle_action(self, action: ActionSpec, *, now_mono: float | None = None) -> OverlayItem | None:
        """Apply an `annotate_*` `ActionSpec` to the overlay canvas."""
        if action.op == "annotate_clear":
            target_id = action.params.get("id")
            if target_id:
                self.remove_item(str(target_id))
            else:
                self.clear_all()
            return None

        item = OverlayItem.from_action(action, now_mono=now_mono)
        if item is not None:
            self.add_item(item)
        return item

    def prune_expired(self, now_mono: float | None = None) -> list[str]:
        """Remove items whose `ttl_ms` has elapsed; stops timer if canvas becomes empty."""
        now = time.perf_counter() if now_mono is None else float(now_mono)
        expired_ids: list[str] = []
        dirty_union = QRect()
        w, h = max(1, self.width()), max(1, self.height())

        for item_id, item in list(self._items.items()):
            if item.ttl_ms > 0 and (now - item.created_mono) * 1000.0 >= item.ttl_ms:
                expired_ids.append(item_id)
                dirty_union = dirty_union.united(self.compute_item_dirty_rect(item, w, h))
                del self._items[item_id]

        if not self._items and self._timer.isActive():
            self._timer.stop()

        if expired_ids:
            if dirty_union.isValid():
                self.update(dirty_union)
            else:
                self.update()
        return expired_ids

    def _on_animation_tick(self) -> None:
        now = time.perf_counter()
        dt = max(0.0, min(0.2, now - self._last_tick_mono))
        self._last_tick_mono = now
        self._pulse_phase = (self._pulse_phase + dt * 5.2) % (math.tau)

        self.prune_expired(now_mono=now)
        if not self._items:
            return

        w, h = max(1, self.width()), max(1, self.height())
        dirty = QRect()
        for item in self._items.values():
            if item.kind in ("circle", "box"):
                dirty = dirty.united(self.compute_item_dirty_rect(item, w, h))
        if dirty.isValid():
            self.update(dirty.intersected(self.rect()))

    # ------------------------------------------------------------------
    # Dirty-Rect Calculation (keeps repaint cost ~0.06ms on HiDPI)
    # ------------------------------------------------------------------
    def compute_item_dirty_rect(self, item: OverlayItem, width: int, height: int) -> QRect:
        """Compute padded logical bounding rect around one overlay item."""
        w = max(1, int(width))
        h = max(1, int(height))
        pad = 36

        if item.kind == "box":
            x, y = norm_to_logical(item.x, item.y, w, h)
            bw, bh = norm_size_to_logical(max(12, item.w), max(12, item.h), w, h)
            # Include label pill above box
            return QRectF(x - pad, y - 48, bw + pad * 2, bh + 48 + pad).toAlignedRect()

        if item.kind == "circle":
            cx, cy = norm_to_logical(item.x, item.y, w, h)
            rx = max(16.0, item.rx * w / 1000.0)
            ry = max(16.0, (item.ry or item.rx) * h / 1000.0)
            max_r = max(rx, ry) + 28.0 + pad
            return QRectF(cx - max_r, cy - max_r - 32, max_r * 2, max_r * 2 + 64).toAlignedRect()

        if item.kind == "arrow":
            sx, sy = norm_to_logical(item.x, item.y, w, h)
            ex, ey = norm_to_logical(item.to_x, item.to_y, w, h)
            left = min(sx, ex) - 120
            top = min(sy, ey) - 60
            right = max(sx, ex) + 120
            bottom = max(sy, ey) + 60
            return QRectF(left, top, right - left, bottom - top).toAlignedRect()

        # callout
        cx, cy = norm_to_logical(item.x, item.y, w, h)
        return QRectF(cx - 260, cy - 120, 520, 220).toAlignedRect()

    # ------------------------------------------------------------------
    # Painting (Widget + Offscreen QImage Reusable Renderer)
    # ------------------------------------------------------------------
    def paintEvent(self, _event: object) -> None:
        if not self._items:
            return
        painter = QPainter(self)
        try:
            self.render_to_painter(painter, self.width(), self.height())
        finally:
            painter.end()

    def render_to_image(
        self,
        width: int = 1280,
        height: int = 720,
        *,
        dpr: float = 1.0,
        now_mono: float | None = None,
        phase: float | None = None,
    ) -> QImage:
        """Render current overlay annotations onto a transparent offscreen `QImage`."""
        phys_w = max(1, int(round(width * dpr)))
        phys_h = max(1, int(round(height * dpr)))
        img = QImage(phys_w, phys_h, QImage.Format.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(dpr)
        img.fill(Qt.GlobalColor.transparent)

        painter = QPainter(img)
        try:
            self.render_to_painter(
                painter,
                width,
                height,
                now_mono=now_mono,
                phase=self._pulse_phase if phase is None else phase,
            )
        finally:
            painter.end()
        return img

    def render_to_painter(
        self,
        painter: QPainter,
        width: int,
        height: int,
        *,
        now_mono: float | None = None,
        phase: float | None = None,
    ) -> None:
        """Draw all active non-expired overlay items using `painter`."""
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        now = time.perf_counter() if now_mono is None else float(now_mono)
        cur_phase = self._pulse_phase if phase is None else float(phase)

        for item in list(self._items.values()):
            if item.ttl_ms > 0 and (now - item.created_mono) * 1000.0 >= item.ttl_ms:
                continue
            if item.kind == "box":
                self._paint_box(painter, item, width, height, cur_phase)
            elif item.kind == "circle":
                self._paint_circle(painter, item, width, height, cur_phase)
            elif item.kind == "arrow":
                self._paint_arrow(painter, item, width, height)
            elif item.kind == "callout":
                self._paint_callout(painter, item, width, height)

    def _paint_label_pill(
        self,
        painter: QPainter,
        text: str,
        anchor_x: float,
        anchor_y: float,
        accent: QColor,
        canvas_w: int,
        canvas_h: int,
    ) -> None:
        if not text:
            return
        font = QFont(FONT_UI_FAMILY, 10, QFont.Weight.Bold)
        painter.setFont(font)
        fm = QFontMetricsF(font)
        text_w = fm.horizontalAdvance(text)
        pill_w = min(float(canvas_w - 24), text_w + 22.0)
        pill_h = max(26.0, fm.height() + 10.0)

        px = max(8.0, min(float(canvas_w) - pill_w - 8.0, anchor_x))
        py = max(8.0, min(float(canvas_h) - pill_h - 8.0, anchor_y))
        pill_rect = QRectF(px, py, pill_w, pill_h)
        t = self._tokens

        painter.setBrush(QColor(*t.pill_grad_top))
        border_col = QColor(accent)
        border_col.setAlpha(215)
        painter.setPen(QPen(border_col, 1.5))
        painter.drawRoundedRect(pill_rect, 9.0, 9.0)

        painter.setPen(QColor(t.text_primary))
        painter.drawText(
            pill_rect.adjusted(9.0, 0.0, -9.0, 0.0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            text,
        )

    def _paint_box(
        self,
        painter: QPainter,
        item: OverlayItem,
        width: int,
        height: int,
        phase: float,
    ) -> None:
        x, y = norm_to_logical(item.x, item.y, width, height)
        bw, bh = norm_size_to_logical(max(16, item.w), max(16, item.h), width, height)
        rect = QRectF(x, y, bw, bh)
        base = QColor(item.color or "#00E5FF")
        pulse = 0.5 + 0.5 * math.sin(phase)

        # Outer soft neon halo
        glow_pen = QPen(color_with_alpha(base.name(), int(65 + 45 * pulse)), 8.0)
        glow_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(glow_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect, 10.0, 10.0)

        # Main crisp border + subtle tint fill
        main_pen = QPen(color_with_alpha(base.name(), 245), 3.0)
        painter.setPen(main_pen)
        painter.setBrush(color_with_alpha(base.name(), 38))
        painter.drawRoundedRect(rect, 10.0, 10.0)

        # Label pill above top-left corner (or inside if near top edge)
        if item.text:
            label_y = y - 34.0 if y >= 40.0 else y + 6.0
            self._paint_label_pill(painter, item.text, x, label_y, base, width, height)

    def _paint_circle(
        self,
        painter: QPainter,
        item: OverlayItem,
        width: int,
        height: int,
        phase: float,
    ) -> None:
        cx, cy = norm_to_logical(item.x, item.y, width, height)
        rx = max(14.0, (item.rx or 36) * width / 1000.0)
        ry = max(14.0, (item.ry or item.rx or 36) * height / 1000.0)
        base = QColor(item.color or "#FF4D6D")
        pulse_t = 0.5 + 0.5 * math.sin(phase)

        # Outer expanding concentric ripple
        ripple_rx = rx * (1.08 + 0.42 * pulse_t)
        ripple_ry = ry * (1.08 + 0.42 * pulse_t)
        ripple_alpha = int(190 * (1.0 - 0.65 * pulse_t))
        painter.setPen(QPen(color_with_alpha(base.name(), ripple_alpha), 2.5))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(cx, cy), ripple_rx, ripple_ry)

        # Inner glowing ring
        painter.setPen(QPen(color_with_alpha(base.name(), 245), 3.2))
        painter.setBrush(color_with_alpha(base.name(), 36))
        painter.drawEllipse(QPointF(cx, cy), rx, ry)

        # Center pinpoint reticle
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color_with_alpha(base.name(), 245))
        painter.drawEllipse(QPointF(cx, cy), 4.0, 4.0)

        if item.text:
            self._paint_label_pill(
                painter, item.text, cx - rx, cy - ry - 36.0, base, width, height
            )

    def _paint_arrow(
        self,
        painter: QPainter,
        item: OverlayItem,
        width: int,
        height: int,
    ) -> None:
        sx, sy = norm_to_logical(item.x, item.y, width, height)
        ex, ey = norm_to_logical(item.to_x, item.to_y, width, height)
        base = QColor(item.color or "#FFD166")

        start = QPointF(sx, sy)
        end = QPointF(ex, ey)
        dx = ex - sx
        dy = ey - sy
        length = math.hypot(dx, dy)
        if length < 2.0:
            end = QPointF(sx + 40.0, sy + 40.0)
            dx, dy = 40.0, 40.0
            length = math.hypot(dx, dy)

        # Slight graceful curve for long diagonal arrows
        mid_x = (sx + end.x()) * 0.5
        mid_y = (sy + end.y()) * 0.5
        curve_offset = min(36.0, length * 0.12)
        ctrl = QPointF(
            mid_x - (dy / length) * curve_offset,
            mid_y + (dx / length) * curve_offset,
        )

        path = QPainterPath(start)
        path.quadTo(ctrl, end)

        # Soft dark shadow halo for legibility over bright desktops
        shadow_pen = QPen(QColor(13, 17, 23, 170), 7.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        painter.setPen(shadow_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)

        # Bright arrow shaft
        shaft_pen = QPen(color_with_alpha(base.name(), 245), 3.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        painter.setPen(shaft_pen)
        painter.drawPath(path)

        # Tangent angle at Bezier endpoint = direction from ctrl -> end
        angle = math.atan2(end.y() - ctrl.y(), end.x() - ctrl.x())
        head_len = 18.0
        spread = 0.44
        arrow_head = QPolygonF(
            [
                end,
                QPointF(
                    end.x() - head_len * math.cos(angle - spread),
                    end.y() - head_len * math.sin(angle - spread),
                ),
                QPointF(
                    end.x() - head_len * math.cos(angle + spread),
                    end.y() - head_len * math.sin(angle + spread),
                ),
            ]
        )
        painter.setPen(QPen(QColor(13, 17, 23, 180), 1.5))
        painter.setBrush(color_with_alpha(base.name(), 245))
        painter.drawPolygon(arrow_head)

        if item.text:
            self._paint_label_pill(painter, item.text, ctrl.x() - 40.0, ctrl.y() - 34.0, base, width, height)

    def _paint_callout(
        self,
        painter: QPainter,
        item: OverlayItem,
        width: int,
        height: int,
    ) -> None:
        ax, ay = norm_to_logical(item.x, item.y, width, height)
        base = QColor(item.color or "#00E5FF")
        text = item.text or "AI 提示"

        font = QFont(FONT_UI_FAMILY, 10, QFont.Weight.DemiBold)
        painter.setFont(font)
        fm = QFontMetricsF(font)
        max_card_w = min(360.0, float(width) * 0.42)
        text_rect = fm.boundingRect(
            QRectF(0, 0, max_card_w - 28.0, 220.0),
            Qt.TextFlag.TextWordWrap,
            text,
        )
        card_w = max(130.0, min(max_card_w, text_rect.width() + 30.0))
        card_h = max(40.0, text_rect.height() + 20.0)

        # Position card above anchor if room, else below
        place_above = ay >= card_h + 24.0
        card_x = max(10.0, min(float(width) - card_w - 10.0, ax - card_w * 0.5))
        card_y = (ay - card_h - 14.0) if place_above else (ay + 14.0)
        card_y = max(10.0, min(float(height) - card_h - 10.0, card_y))
        card_rect = QRectF(card_x, card_y, card_w, card_h)

        # Elevated theme-aware frosted callout card
        t = self._tokens
        painter.setBrush(QColor(*t.drawer_fill))
        painter.setPen(QPen(color_with_alpha(base.name(), 220), 1.8))
        painter.drawRoundedRect(card_rect, 12.0, 12.0)

        # Inner specular highlight
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(*t.specular_rim), 1.0))
        painter.drawRoundedRect(card_rect.adjusted(1.0, 1.0, -1.0, -1.0), 11.0, 11.0)

        # Left accent strip
        accent_bar = QRectF(card_x + 5.0, card_y + 7.0, 4.0, card_h - 14.0)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(base)
        painter.drawRoundedRect(accent_bar, 2.0, 2.0)

        # Pointer triangle pointing toward (ax, ay)
        tip_x = max(card_x + 16.0, min(card_x + card_w - 16.0, ax))
        if place_above:
            tri = QPolygonF(
                [
                    QPointF(tip_x - 7.0, card_y + card_h),
                    QPointF(tip_x + 7.0, card_y + card_h),
                    QPointF(ax, ay - 2.0),
                ]
            )
        else:
            tri = QPolygonF(
                [
                    QPointF(tip_x - 7.0, card_y),
                    QPointF(tip_x + 7.0, card_y),
                    QPointF(ax, ay + 2.0),
                ]
            )
        painter.setBrush(QColor(*t.drawer_fill))
        painter.setPen(QPen(color_with_alpha(base.name(), 205), 1.4))
        painter.drawPolygon(tri)

        # Text inside card
        painter.setPen(QColor(t.text_primary))
        painter.drawText(
            card_rect.adjusted(16.0, 8.0, -12.0, -8.0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap,
            text,
        )
