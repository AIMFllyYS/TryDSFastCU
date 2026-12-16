"""Bespoke iOS Liquid Glass PySide6 Component Kit (`ui/widgets.py`).

Zero third-party UI dependencies — pure `PySide6-Essentials` `QPainter` widgets:
- `IosToggleSwitch`: Animated springy pill toggle replacing native checkboxes.
- `GlassCard`: Frosted translucent rounded card with 1px top specular highlight.
- `ThemeSwatchCard`: Visual mini-preview tile for instant 4-theme switching.
- `GlassVolumeBar`: Smooth 20-segment translucent audio RMS visualizer.
- `StatusPillChip`: High-contrast frosted pill badge with glowing semantic dot.
"""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, QSize, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..core.models import ThemeId
from .theme import FONT_UI_FAMILY, ThemeTokens, color_with_alpha, get_theme_tokens


class IosToggleSwitch(QAbstractButton):
    """Animated iOS-style pill toggle switch (100% drop-in compatible with `QCheckBox`)."""

    def __init__(
        self,
        text: str = "",
        parent: QWidget | None = None,
        *,
        tokens: ThemeTokens | None = None,
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens or get_theme_tokens(ThemeId.IOS_LIGHT_GLASS)
        self.setText(text)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._thumb_pos: float = 0.0

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(150)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim_value)
        self.toggled.connect(self._on_toggled)

    def apply_theme_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        text_w = fm.horizontalAdvance(self.text()) + 16 if self.text() else 0
        return QSize(max(44, 46 + text_w), 28)

    def minimumSizeHint(self) -> QSize:
        return QSize(44, 26)

    def setChecked(self, checked: bool) -> None:
        super().setChecked(bool(checked))
        self._thumb_pos = 1.0 if checked else 0.0
        self.update()

    def _on_toggled(self, checked: bool) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._thumb_pos)
        self._anim.setEndValue(1.0 if checked else 0.0)
        self._anim.start()

    def _on_anim_value(self, value: object) -> None:
        try:
            self._thumb_pos = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            self._thumb_pos = 1.0 if self.isChecked() else 0.0
        self.update()

    def paintEvent(self, _event: object) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        t = self._tokens

        track_w = 40.0
        track_h = 22.0
        ty = (self.height() - track_h) / 2.0
        tx = 0.0
        track_rect = QRectF(tx, ty, track_w, track_h)

        # Interpolate track fill between off & on colors
        off_c = QColor(*t.toggle_off_bg)
        on_c = QColor(t.toggle_on_hex)
        ratio = max(0.0, min(1.0, self._thumb_pos))
        r = int(off_c.red() + (on_c.red() - off_c.red()) * ratio)
        g = int(off_c.green() + (on_c.green() - off_c.green()) * ratio)
        b = int(off_c.blue() + (on_c.blue() - off_c.blue()) * ratio)
        a = int(off_c.alpha() + (255 - off_c.alpha()) * ratio)
        if not self.isEnabled():
            a = int(a * 0.45)

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(r, g, b, a))
        p.drawRoundedRect(track_rect, track_h / 2.0, track_h / 2.0)

        # Subtle inner border on track
        border_c = QColor(255, 255, 255, 50 if t.is_dark else 110)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(border_c, 0.9))
        p.drawRoundedRect(track_rect.adjusted(0.5, 0.5, -0.5, -0.5), track_h / 2.0, track_h / 2.0)

        # Gliding white thumb with subtle drop shadow
        knob_d = 18.0
        knob_x = tx + 2.0 + (track_w - knob_d - 4.0) * ratio
        knob_y = ty + 2.0
        knob_rect = QRectF(knob_x, knob_y, knob_d, knob_d)

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(15, 23, 42, 42))
        p.drawEllipse(knob_rect.translated(0.0, 1.0))

        p.setBrush(QColor("#FFFFFF") if self.isEnabled() else QColor(240, 240, 240, 180))
        p.drawEllipse(knob_rect)

        # Optional label text to the right
        if self.text():
            text_x = track_w + 10.0
            text_rect = QRectF(text_x, 0.0, max(10.0, self.width() - text_x), float(self.height()))
            p.setPen(QColor(t.text_primary if self.isEnabled() else t.text_muted))
            p.setFont(self.font())
            p.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())
        p.end()


class GlassCard(QFrame):
    """Frosted translucent rounded iOS card with subtle specular top edge."""

    def __init__(
        self,
        title: str = "",
        subtitle: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setProperty("card", True)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(18, 15, 18, 15)
        self._layout.setSpacing(10)

        if title:
            hdr_col = QVBoxLayout()
            hdr_col.setSpacing(2)
            self.title_lbl = QLabel(title, self)
            self.title_lbl.setProperty("role", "section")
            hdr_col.addWidget(self.title_lbl)
            if subtitle:
                self.subtitle_lbl = QLabel(subtitle, self)
                self.subtitle_lbl.setProperty("role", "muted")
                self.subtitle_lbl.setWordWrap(True)
                hdr_col.addWidget(self.subtitle_lbl)
            self._layout.addLayout(hdr_col)

    @property
    def body_layout(self) -> QVBoxLayout:
        return self._layout


class ThemeSwatchCard(QPushButton):
    """Interactive visual theme preview tile for live 4-theme switching."""

    def __init__(
        self,
        theme_tokens: ThemeTokens,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._preview_tokens = theme_tokens
        self._host_tokens = get_theme_tokens(ThemeId.IOS_LIGHT_GLASS)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumSize(148, 88)
        self.setMaximumHeight(92)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setToolTip(f"{theme_tokens.display_name} — {theme_tokens.subtitle}")

    @property
    def theme_id(self) -> ThemeId:
        return self._preview_tokens.theme_id

    def apply_theme_tokens(self, host_tokens: ThemeTokens) -> None:
        self._host_tokens = host_tokens
        self.update()

    def paintEvent(self, _event: object) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pt = self._preview_tokens
        ht = self._host_tokens
        selected = self.isChecked()

        outer = QRectF(2.0, 2.0, self.width() - 4.0, self.height() - 4.0)

        # Mini canvas gradient preview
        bg_grad = QLinearGradient(outer.topLeft(), outer.bottomRight())
        bg_grad.setColorAt(0.0, QColor(pt.bg_canvas_start))
        bg_grad.setColorAt(0.5, QColor(pt.bg_canvas_mid))
        bg_grad.setColorAt(1.0, QColor(pt.bg_canvas_end))
        p.setBrush(bg_grad)

        border_col = QColor(ht.accent_primary) if selected else QColor(15, 23, 42, 34 if not ht.is_dark else 75)
        p.setPen(QPen(border_col, 2.2 if selected else 1.0))
        p.drawRoundedRect(outer, 14.0, 14.0)

        # Miniature frosted glass card inside top half
        mini = QRectF(outer.left() + 10.0, outer.top() + 9.0, outer.width() - 20.0, 34.0)
        card_c = QColor(*pt.pill_grad_top)
        p.setBrush(card_c)
        p.setPen(QPen(QColor(*pt.specular_rim), 1.0))
        p.drawRoundedRect(mini, 9.0, 9.0)

        # Miniature accent CTA pill + semantic dots inside frosted card
        accent_pill = QRectF(mini.left() + 8.0, mini.top() + 9.0, 38.0, 15.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(pt.accent_primary))
        p.drawRoundedRect(accent_pill, 7.5, 7.5)

        dot_y = mini.top() + 16.5
        for i, hex_c in enumerate((pt.accent_emerald_dot, pt.accent_amber_dot, pt.accent_violet_dot)):
            p.setBrush(QColor(hex_c))
            p.drawEllipse(QPointF(mini.right() - 12.0 - i * 11.0, dot_y), 3.6, 3.6)

        # Active checkmark pill in top-right corner
        if selected:
            chk_rect = QRectF(outer.right() - 22.0, outer.top() + 6.0, 16.0, 16.0)
            p.setBrush(QColor(ht.accent_primary))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(chk_rect)
            p.setPen(QColor("#FFFFFF"))
            p.setFont(QFont(FONT_UI_FAMILY, 8, QFont.Weight.Bold))
            p.drawText(chk_rect, Qt.AlignmentFlag.AlignCenter, "✓")

        # Theme title & subtitle in lower half
        p.setPen(QColor(pt.text_primary))
        p.setFont(QFont(FONT_UI_FAMILY, 9, QFont.Weight.Bold))
        p.drawText(
            QRectF(outer.left() + 10.0, outer.top() + 47.0, outer.width() - 20.0, 18.0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            pt.short_name,
        )
        p.setPen(QColor(pt.text_secondary))
        p.setFont(QFont(FONT_UI_FAMILY, 8))
        p.drawText(
            QRectF(outer.left() + 10.0, outer.top() + 65.0, outer.width() - 20.0, 16.0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            pt.subtitle,
        )
        p.end()


class GlassVolumeBar(QWidget):
    """Smooth segmented translucent audio RMS meter (drop-in API: `.value()` / `.setValue()`)."""

    SEGMENTS = 20

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        tokens: ThemeTokens | None = None,
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens or get_theme_tokens(ThemeId.IOS_LIGHT_GLASS)
        self._value: int = 0
        self.setMinimumHeight(14)
        self.setMaximumHeight(16)
        self.setMinimumWidth(140)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def apply_theme_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def value(self) -> int:
        return self._value

    def setValue(self, val: int) -> None:
        clamped = max(0, min(100, int(val)))
        if clamped != self._value:
            self._value = clamped
            self.update()

    def paintEvent(self, _event: object) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        t = self._tokens

        w = float(self.width())
        h = float(self.height())
        gap = 3.0
        seg_w = max(3.0, (w - gap * (self.SEGMENTS - 1)) / self.SEGMENTS)
        lit = int(round((self._value / 100.0) * self.SEGMENTS))

        unlit_c = QColor(148, 163, 184, 48 if t.is_dark else 52)
        p.setPen(Qt.PenStyle.NoPen)

        for i in range(self.SEGMENTS):
            x = i * (seg_w + gap)
            rect = QRectF(x, 2.0, seg_w, max(6.0, h - 4.0))
            if i < lit:
                frac = i / max(1, self.SEGMENTS - 1)
                if frac < 0.55:
                    col = QColor(t.accent_emerald_dot)
                elif frac < 0.82:
                    col = QColor(t.accent_primary)
                else:
                    col = QColor(t.accent_amber_dot)
                p.setBrush(col)
            else:
                p.setBrush(unlit_c)
            p.drawRoundedRect(rect, 2.5, 2.5)
        p.end()


class StatusPillChip(QFrame):
    """Crisp frosted iOS status pill with glowing semantic indicator dot + text."""

    def __init__(
        self,
        text: str = "",
        badge_key: str = "idle",
        parent: QWidget | None = None,
        *,
        tokens: ThemeTokens | None = None,
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens or get_theme_tokens(ThemeId.IOS_LIGHT_GLASS)
        self._badge_key = badge_key

        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 2, 9, 2)
        lay.setSpacing(5)

        self._dot = QLabel("●", self)
        self._dot.setStyleSheet("font-size: 9px; background: transparent;")
        self._label = QLabel(text, self)
        self._label.setStyleSheet("font-size: 11px; font-weight: 600; background: transparent;")
        lay.addWidget(self._dot)
        lay.addWidget(self._label)
        self._restyle()

    def text(self) -> str:
        return self._label.text()

    def setText(self, text: str) -> None:
        self._label.setText(text)

    def set_status(self, text: str, badge_key: str) -> None:
        self._badge_key = badge_key
        self._label.setText(text)
        self._restyle()

    def apply_theme_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self._restyle()

    def _restyle(self) -> None:
        t = self._tokens
        key = self._badge_key
        if key == "listening":
            fg, dot = t.accent_emerald, t.accent_emerald_dot
        elif key == "active":
            fg, dot = t.accent_primary, t.accent_primary
        elif key == "warn":
            fg, dot = t.accent_amber, t.accent_amber_dot
        elif key == "danger":
            fg, dot = t.accent_rose, t.accent_rose_dot
        else:
            fg, dot = t.text_secondary, t.text_muted

        bg_c = color_with_alpha(dot, 36 if t.is_dark else 28)
        bd_c = color_with_alpha(dot, 110 if t.is_dark else 85)
        self.setStyleSheet(
            f"StatusPillChip {{ background-color: rgba({bg_c.red()},{bg_c.green()},{bg_c.blue()},{bg_c.alpha()});"
            f" border: 1px solid rgba({bd_c.red()},{bd_c.green()},{bd_c.blue()},{bd_c.alpha()});"
            f" border-radius: 10px; }}"
        )
        self._dot.setStyleSheet(f"color: {dot}; font-size: 9px; background: transparent;")
        self._label.setStyleSheet(f"color: {fg}; font-size: 11px; font-weight: 700; background: transparent;")


class GlassComboBox(QComboBox):
    """Drop-in `QComboBox` painting an antialiased iOS chevron (`∨`) on HiDPI."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        tokens: ThemeTokens | None = None,
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens or get_theme_tokens(ThemeId.IOS_LIGHT_GLASS)
        self._popup_open = False

    def apply_theme_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def showPopup(self) -> None:
        self._popup_open = True
        self.update()
        super().showPopup()

    def hidePopup(self) -> None:
        self._popup_open = False
        super().hidePopup()
        self.update()

    def paintEvent(self, event: object) -> None:
        super().paintEvent(event)  # type: ignore[arg-type]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        cx = self.width() - 14.0
        cy = self.height() / 2.0

        chevron = QPainterPath()
        chevron.moveTo(cx - 4.2, cy - 2.0)
        chevron.lineTo(cx, cy + 2.4)
        chevron.lineTo(cx + 4.2, cy - 2.0)

        col_hex = (
            self._tokens.accent_primary
            if (self._popup_open or self.hasFocus())
            else self._tokens.text_secondary
        )
        pen = QPen(
            QColor(col_hex),
            1.8,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(chevron)
        p.end()


class GlassSpinBox(QSpinBox):
    """Drop-in `QSpinBox` painting crisp antialiased stepper chevrons (`∧` / `∨`)."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        tokens: ThemeTokens | None = None,
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens or get_theme_tokens(ThemeId.IOS_LIGHT_GLASS)
        self.setMinimumWidth(112)

    def apply_theme_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def paintEvent(self, event: object) -> None:
        super().paintEvent(event)  # type: ignore[arg-type]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        btn_w = 24.0
        cx = self.width() - btn_w / 2.0 - 1.0
        mid_y = self.height() / 2.0

        # Subtle horizontal divider between up & down stepper halves
        div_col = QColor(148, 163, 184, 52) if self._tokens.is_dark else QColor(15, 23, 42, 24)
        p.setPen(QPen(div_col, 1.0))
        p.drawLine(QPointF(self.width() - btn_w, mid_y), QPointF(self.width() - 2.0, mid_y))

        # Crisp up (∧) and down (∨) chevrons
        up_cy = mid_y * 0.52
        dn_cy = mid_y + (self.height() - mid_y) * 0.48

        up_path = QPainterPath()
        up_path.moveTo(cx - 3.4, up_cy + 1.6)
        up_path.lineTo(cx, up_cy - 1.8)
        up_path.lineTo(cx + 3.4, up_cy + 1.6)

        dn_path = QPainterPath()
        dn_path.moveTo(cx - 3.4, dn_cy - 1.6)
        dn_path.lineTo(cx, dn_cy + 1.8)
        dn_path.lineTo(cx + 3.4, dn_cy - 1.6)

        pen = QPen(
            QColor(self._tokens.text_secondary),
            1.6,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(up_path)
        p.drawPath(dn_path)
        p.end()
