"""Bespoke iOS Liquid Glass PySide6 Component Kit (`ui/widgets.py`).

Zero third-party UI dependencies — pure `PySide6-Essentials` `QPainter` widgets:
- `IosToggleSwitch`: Animated springy pill toggle replacing native checkboxes.
- `IosGlassSelect`: Native frosted button + custom `QMenu` popup selector (ignores mouse wheel!).
- `IosSegmentedMenu`: Native iOS segmented category menu bar (click-only, ignores mouse wheel!).
- `NoWheelSlider`: Wheel-safe horizontal slider preventing accidental scroll mutations.
- `GlassCard`: Frosted translucent rounded card with 1px top specular highlight.
- `ThemeSwatchCard`: Visual mini-preview tile for instant 4-theme switching.
- `GlassVolumeBar`: Smooth 20-segment translucent audio RMS visualizer.
- `StatusPillChip`: High-contrast frosted pill badge with glowing semantic dot.
- `GlassComboBox` / `GlassSpinBox`: HiDPI vector-chevron inputs that ignore mouse wheel scrolling.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import (
    QEasingCurve,
    QPoint,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..core.models import ThemeId
from .icons import icon_pixmap, paint_icon, set_button_icon, svg_icon
from .theme import FONT_UI_FAMILY, ThemeTokens, color_with_alpha, get_theme_tokens, rgba_str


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
        *,
        icon: str = "",
        tokens: ThemeTokens | None = None,
    ) -> None:
        super().__init__(parent)
        self.setProperty("card", True)
        self._icon_name = icon
        self._tokens = tokens or get_theme_tokens(ThemeId.IOS_LIGHT_GLASS)
        self.icon_lbl: QLabel | None = None
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(18, 14, 18, 16)
        self._layout.setSpacing(12)

        if title:
            hdr_row = QHBoxLayout()
            hdr_row.setSpacing(9)
            hdr_row.setContentsMargins(0, 0, 0, 0)
            if icon:
                self.icon_lbl = QLabel(self)
                self.icon_lbl.setFixedSize(18, 18)
                self.icon_lbl.setPixmap(icon_pixmap(icon, self._tokens.accent_primary, 18))
                hdr_row.addWidget(self.icon_lbl, 0, Qt.AlignmentFlag.AlignTop)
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
            hdr_row.addLayout(hdr_col, 1)
            self._layout.addLayout(hdr_row)

    def apply_theme_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        if self.icon_lbl is not None and self._icon_name:
            self.icon_lbl.setPixmap(icon_pixmap(self._icon_name, tokens.accent_primary, 18))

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
            paint_icon(p, "check", chk_rect.adjusted(3.0, 3.0, -3.0, -3.0), "#FFFFFF", stroke=3.0)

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
        icon: str | None = None,
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens or get_theme_tokens(ThemeId.IOS_LIGHT_GLASS)
        self._badge_key = badge_key

        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 2, 9, 2)
        lay.setSpacing(5)

        self._icon_name = icon or "dot"
        self._dot = QLabel(self)
        self._dot.setFixedSize(12, 12)
        self._dot.setStyleSheet("background: transparent; border: none;")
        self._label = QLabel(text, self)
        self._label.setStyleSheet("font-size: 11px; font-weight: 600; background: transparent;")
        lay.addWidget(self._dot)
        lay.addWidget(self._label)
        self._restyle()

    def text(self) -> str:
        return self._label.text()

    def setText(self, text: str) -> None:
        self._label.setText(text)

    @property
    def badge_key(self) -> str:
        return self._badge_key

    @property
    def icon_name(self) -> str:
        return self._icon_name

    def set_status(self, text: str, badge_key: str, icon: str | None = None) -> None:
        self._badge_key = badge_key
        if icon is not None:
            self._icon_name = icon or "dot"
        self._label.setText(text)
        self._restyle()

    def set_icon(self, icon: str) -> None:
        self._icon_name = icon or "dot"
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
        self._dot.setPixmap(icon_pixmap(self._icon_name, dot, 12, 2.4 if self._icon_name != "dot" else 1.9))
        self._label.setStyleSheet(f"color: {fg}; font-size: 11px; font-weight: 700; background: transparent;")


@dataclass
class _GlassSelectItem:
    text: str
    data: Any = None
    tooltip: str = ""


class IosGlassSelect(QPushButton):
    """Native bespoke iOS frosted menu selector (click-only QMenu popup, NEVER mutates on wheel!).

    Provides a drop-in API compatible with `QComboBox` (`addItem`, `findData`, `currentData`,
    `setCurrentIndex`, `currentIndexChanged`) while completely replacing native wheel-prone
    combo boxes with a bespoke frosted button + custom `QMenu`.
    """

    currentIndexChanged = Signal(int)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        tokens: ThemeTokens | None = None,
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens or get_theme_tokens(ThemeId.IOS_LIGHT_GLASS)
        self._items: list[_GlassSelectItem] = []
        self._current_index: int = -1
        self._menu_open: bool = False
        self._hovered: bool = False

        self.setObjectName("iosGlassSelect")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(34)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.clicked.connect(self.open_menu)

    def apply_theme_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def wheelEvent(self, event: QWheelEvent) -> None:
        # Explicitly ignore wheel scrolling so users NEVER accidentally switch options!
        event.ignore()

    def enterEvent(self, event: object) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)  # type: ignore[arg-type]

    def leaveEvent(self, event: object) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)  # type: ignore[arg-type]

    def addItem(self, text: str, userData: Any = None) -> None:
        self._items.append(_GlassSelectItem(text=str(text), data=userData))
        if self._current_index < 0:
            self._current_index = 0
        self.update()

    def addItems(self, texts: list[str] | tuple[str, ...]) -> None:
        for txt in texts:
            self.addItem(str(txt), str(txt))

    def clear(self) -> None:
        self._items.clear()
        self._current_index = -1
        self.update()

    def count(self) -> int:
        return len(self._items)

    def currentIndex(self) -> int:
        return self._current_index

    def setCurrentIndex(self, index: int) -> None:
        idx = int(index)
        if not (0 <= idx < len(self._items)):
            return
        changed = idx != self._current_index
        self._current_index = idx
        tip = self._items[idx].tooltip
        if tip:
            self.setToolTip(tip)
        self.update()
        if changed:
            self.currentIndexChanged.emit(idx)

    def currentData(self) -> Any:
        if 0 <= self._current_index < len(self._items):
            return self._items[self._current_index].data
        return None

    def currentText(self) -> str:
        if 0 <= self._current_index < len(self._items):
            return self._items[self._current_index].text
        return ""

    def itemText(self, index: int) -> str:
        if 0 <= index < len(self._items):
            return self._items[index].text
        return ""

    def itemData(self, index: int, role: int = int(Qt.ItemDataRole.UserRole)) -> Any:
        if 0 <= index < len(self._items):
            if role == int(Qt.ItemDataRole.ToolTipRole):
                return self._items[index].tooltip
            return self._items[index].data
        return None

    def setItemData(self, index: int, value: Any, role: int = int(Qt.ItemDataRole.UserRole)) -> None:
        if 0 <= index < len(self._items):
            if role == int(Qt.ItemDataRole.ToolTipRole):
                self._items[index].tooltip = str(value or "")
                if index == self._current_index and self._items[index].tooltip:
                    self.setToolTip(self._items[index].tooltip)
            else:
                self._items[index].data = value

    def findData(self, data: Any) -> int:
        for idx, item in enumerate(self._items):
            if item.data == data:
                return idx
        return -1

    def setEditText(self, text: str) -> None:
        cleaned = str(text or "").strip()
        idx = self.findData(cleaned)
        if idx >= 0:
            self.setCurrentIndex(idx)
            return
        if not cleaned:
            if self._items:
                self.setCurrentIndex(0)
            return
        self.addItem(f"自定义: {cleaned}", cleaned)
        self.setCurrentIndex(len(self._items) - 1)

    def build_menu(self) -> QMenu:
        """Build a bespoke frosted native `QMenu` containing all items with active checkmark."""
        menu = QMenu(self)
        menu.setObjectName("iosGlassMenu")
        menu.setToolTipsVisible(True)
        menu.setMinimumWidth(max(220, self.width()))
        for idx, item in enumerate(self._items):
            is_cur = idx == self._current_index
            act = QAction(item.text, menu)
            act.setIcon(svg_icon("check" if is_cur else "blank", self._tokens.accent_primary, 14, 2.4))
            act.setCheckable(True)
            act.setChecked(is_cur)
            act.setData(idx)
            if item.tooltip:
                act.setToolTip(item.tooltip)
            act.triggered.connect(lambda _checked=False, i=idx: self.setCurrentIndex(i))
            menu.addAction(act)
        return menu

    def open_menu(self) -> None:
        if not self._items:
            return
        menu = self.build_menu()
        self._menu_open = True
        self.update()
        try:
            pos = self.mapToGlobal(QPoint(0, self.height() + 4))
            menu.exec(pos)
        finally:
            self._menu_open = False
            self.update()

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        max_w = max((fm.horizontalAdvance(it.text) for it in self._items), default=120)
        return QSize(max(160, min(420, max_w + 54)), 34)

    def paintEvent(self, _event: object) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        t = self._tokens

        rect = QRectF(0.75, 0.75, self.width() - 1.5, self.height() - 1.5)
        radius = 10.0

        # Background glass fill
        if self._menu_open:
            bg = QColor(t.bg_input_focus)
        elif self._hovered:
            bg = QColor(t.bg_input_focus) if not t.is_dark else QColor(34, 44, 62, 232)
        else:
            bg = QColor(255, 255, 255, 224) if not t.is_dark else QColor(14, 20, 30, 224)

        if not self.isEnabled():
            bg.setAlpha(int(bg.alpha() * 0.55))

        p.setBrush(bg)
        if self._menu_open or self.hasFocus():
            pen = QPen(QColor(t.accent_primary), 1.6)
        elif self._hovered:
            pen = QPen(QColor(15, 23, 42, 46 if not t.is_dark else 90), 1.1)
        else:
            pen = QPen(QColor(15, 23, 42, 26 if not t.is_dark else 58), 1.0)
        p.setPen(pen)
        p.drawRoundedRect(rect, radius, radius)

        # Subtle top specular edge
        spec = QColor(255, 255, 255, 195 if not t.is_dark else 34)
        p.setPen(QPen(spec, 1.0))
        p.drawLine(QPointF(rect.left() + radius, rect.top() + 0.6), QPointF(rect.right() - radius, rect.top() + 0.6))

        # Subtle divider before right chevron zone
        div_x = self.width() - 30.0
        div_c = QColor(15, 23, 42, 22) if not t.is_dark else QColor(148, 163, 184, 44)
        p.setPen(QPen(div_c, 1.0))
        p.drawLine(QPointF(div_x, rect.top() + 6.0), QPointF(div_x, rect.bottom() - 6.0))

        # Current selected text (elided cleanly)
        text_rect = QRectF(12.0, 0.0, max(20.0, div_x - 18.0), float(self.height()))
        p.setFont(self.font())
        elided = p.fontMetrics().elidedText(
            self.currentText(),
            Qt.TextElideMode.ElideRight,
            int(text_rect.width()),
        )
        p.setPen(QColor(t.text_primary if self.isEnabled() else t.text_muted))
        p.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)

        # Antialiased chevron (flips up gently when menu is open)
        cx = self.width() - 15.0
        cy = self.height() / 2.0
        chevron = QPainterPath()
        if self._menu_open:
            chevron.moveTo(cx - 4.2, cy + 2.0)
            chevron.lineTo(cx, cy - 2.4)
            chevron.lineTo(cx + 4.2, cy + 2.0)
        else:
            chevron.moveTo(cx - 4.2, cy - 2.0)
            chevron.lineTo(cx, cy + 2.4)
            chevron.lineTo(cx + 4.2, cy - 2.0)

        col_hex = t.accent_primary if (self._menu_open or self._hovered or self.hasFocus()) else t.text_secondary
        p.setPen(
            QPen(
                QColor(col_hex),
                1.8,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(chevron)
        p.end()


class IosSegmentedMenu(QFrame):
    """Native iOS frosted segmented menu bar for instant click-based category switching."""

    currentIndexChanged = Signal(int)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        tokens: ThemeTokens | None = None,
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens or get_theme_tokens(ThemeId.IOS_LIGHT_GLASS)
        self._buttons: list[QPushButton] = []
        self._current_index: int = -1

        self.setObjectName("iosSegmentTrack")
        self._lay = QHBoxLayout(self)
        self._lay.setContentsMargins(5, 5, 5, 5)
        self._lay.setSpacing(6)
        self._restyle()

    def wheelEvent(self, event: QWheelEvent) -> None:
        # Click-only native menu bar: scrolling NEVER switches categories!
        event.ignore()

    def add_item(self, label: str, *, tooltip: str = "", icon: str = "") -> QPushButton:
        idx = len(self._buttons)
        btn = QPushButton(label, self)
        btn.setProperty("segment", True)
        btn.setProperty("icon_name", icon)
        btn.setIconSize(QSize(15, 15))
        btn.setCheckable(True)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        if tooltip:
            btn.setToolTip(tooltip)
        btn.clicked.connect(lambda _checked=False, i=idx: self.set_current_index(i))
        self._buttons.append(btn)
        self._lay.addWidget(btn, 1)
        self._restyle()
        if self._current_index < 0:
            self.set_current_index(0)
        return btn

    def count(self) -> int:
        return len(self._buttons)

    def current_index(self) -> int:
        return self._current_index

    def button_at(self, index: int) -> QPushButton:
        return self._buttons[index]

    def set_current_index(self, index: int) -> None:
        if not (0 <= index < len(self._buttons)):
            return
        changed = index != self._current_index
        self._current_index = index
        for i, btn in enumerate(self._buttons):
            btn.blockSignals(True)
            btn.setChecked(i == index)
            btn.blockSignals(False)
        if changed:
            self.currentIndexChanged.emit(index)

    def apply_theme_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self._restyle()

    def _restyle(self) -> None:
        t = self._tokens
        for btn in self._buttons:
            name = str(btn.property("icon_name") or "")
            if name:
                set_button_icon(btn, name, t.text_secondary, 15, on_color=t.accent_primary)
        track_bg = "rgba(15, 23, 42, 0.34)" if t.is_dark else "rgba(15, 23, 42, 0.055)"
        active_bg = "rgba(38, 48, 66, 0.96)" if t.is_dark else "rgba(255, 255, 255, 0.96)"
        hover_bg = "rgba(255, 255, 255, 0.08)" if t.is_dark else "rgba(255, 255, 255, 0.60)"
        active_bd = rgba_str(t.accent_primary, 0.42)
        self.setStyleSheet(
            f"QFrame#iosSegmentTrack {{"
            f" background-color: {track_bg};"
            f" border: 1px solid {t.border_subtle};"
            f" border-radius: 14px;"
            f"}}"
            f"QPushButton[segment='true'] {{"
            f" background-color: transparent;"
            f" border: 1px solid transparent;"
            f" border-radius: 10px;"
            f" padding: 7px 12px;"
            f" color: {t.text_secondary};"
            f" font-weight: 600;"
            f" font-size: 13px;"
            f"}}"
            f"QPushButton[segment='true']:hover {{"
            f" background-color: {hover_bg};"
            f" color: {t.text_primary};"
            f"}}"
            f"QPushButton[segment='true']:checked {{"
            f" background-color: {active_bg};"
            f" border: 1px solid {active_bd};"
            f" color: {t.accent_primary};"
            f" font-weight: 700;"
            f"}}"
        )


class NoWheelSlider(QSlider):
    """`QSlider` ignoring mouse wheel events so scrolling never mutates slider values."""

    def wheelEvent(self, event: QWheelEvent) -> None:
        event.ignore()


class GlassComboBox(QComboBox):
    """Drop-in `QComboBox` painting an antialiased iOS chevron (`∨`) and ignoring wheel scroll."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        tokens: ThemeTokens | None = None,
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens or get_theme_tokens(ThemeId.IOS_LIGHT_GLASS)
        self._popup_open = False

    def wheelEvent(self, event: QWheelEvent) -> None:
        event.ignore()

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
    """Drop-in `QSpinBox` painting crisp antialiased stepper chevrons (`∧` / `∨`) and ignoring wheel scroll."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        tokens: ThemeTokens | None = None,
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens or get_theme_tokens(ThemeId.IOS_LIGHT_GLASS)
        self.setMinimumWidth(112)

    def wheelEvent(self, event: QWheelEvent) -> None:
        event.ignore()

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


class KeyCombo(QWidget):
    """Row of keycap chips for a shortcut string, e.g. `KeyCombo("Ctrl+Shift+F12")`."""

    def __init__(
        self,
        combo: str,
        parent: QWidget | None = None,
        *,
        tokens: ThemeTokens | None = None,
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens or get_theme_tokens(ThemeId.IOS_LIGHT_GLASS)
        self._combo = combo
        self._lay = QHBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(3)
        self._caps: list[QLabel] = []
        for part in [s.strip() for s in combo.split("+") if s.strip()]:
            cap = QLabel(part, self)
            cap.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._caps.append(cap)
            self._lay.addWidget(cap)
        self._lay.addStretch(1)
        self._restyle()

    @property
    def combo(self) -> str:
        return self._combo

    def apply_theme_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self._restyle()

    def _restyle(self) -> None:
        t = self._tokens
        bg = "rgba(148, 163, 184, 0.16)" if t.is_dark else "rgba(15, 23, 42, 0.05)"
        bd = "rgba(148, 163, 184, 0.34)" if t.is_dark else "rgba(15, 23, 42, 0.14)"
        for cap in self._caps:
            cap.setStyleSheet(
                f"background-color: {bg}; border: 1px solid {bd}; border-bottom-width: 2px;"
                f" border-radius: 5px; padding: 0px 5px; min-height: 16px;"
                f" color: {t.text_secondary}; font-size: 10px; font-weight: 700;"
                ' font-family: "Cascadia Code", "Consolas", "Segoe UI", monospace;'
            )


class CollapsibleSection(QFrame):
    """Quiet disclosure row (chevron + title + optional summary) hiding advanced controls.

    Used to progressively disclose rarely-touched options and cut visual density.
    """

    toggled = Signal(bool)

    def __init__(
        self,
        title: str,
        summary: str = "",
        parent: QWidget | None = None,
        *,
        expanded: bool = False,
        tokens: ThemeTokens | None = None,
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens or get_theme_tokens(ThemeId.IOS_LIGHT_GLASS)
        self.setObjectName("collapsibleSection")
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        self.header_btn = QPushButton(title, self)
        self.header_btn.setObjectName("collapsibleHeader")
        self.header_btn.setCheckable(True)
        self.header_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.header_btn.setIconSize(QSize(14, 14))
        self.header_btn.setToolTip(summary)
        self.header_btn.toggled.connect(self._on_toggled)
        root.addWidget(self.header_btn)

        self.body = QWidget(self)
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(2, 2, 2, 2)
        self.body_layout.setSpacing(10)
        root.addWidget(self.body)

        self.body.setVisible(False)
        self.set_expanded(expanded)
        self._restyle()

    def is_expanded(self) -> bool:
        return self.header_btn.isChecked()

    def set_expanded(self, expanded: bool) -> None:
        self.header_btn.setChecked(bool(expanded))
        self.body.setVisible(bool(expanded))
        self._sync_icon()

    def apply_theme_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self._restyle()

    def _on_toggled(self, checked: bool) -> None:
        self.body.setVisible(bool(checked))
        self._sync_icon()
        self.toggled.emit(bool(checked))

    def _sync_icon(self) -> None:
        name = "chevron-down" if self.header_btn.isChecked() else "chevron-right"
        self.header_btn.setIcon(svg_icon(name, self._tokens.text_secondary, 14, 2.2))

    def _restyle(self) -> None:
        t = self._tokens
        self.setStyleSheet(
            "QPushButton#collapsibleHeader {"
            " background: transparent; border: none; text-align: left;"
            f" padding: 4px 2px; color: {t.text_secondary}; font-weight: 700; font-size: 12px; }}"
            f"QPushButton#collapsibleHeader:hover {{ color: {t.text_primary}; }}"
        )
        self._sync_icon()
