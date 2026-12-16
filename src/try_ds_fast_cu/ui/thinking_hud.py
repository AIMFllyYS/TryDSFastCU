"""On-Screen Distilled AI Thinking Glass HUD (`ui/thinking_hud.py`).

Click-through (`WS_EX_TRANSPARENT | WS_EX_NOACTIVATE`), capture-excluded
(`WDA_EXCLUDEFROMCAPTURE = 0x11`) frosted iOS glass floating card that displays
real-time distilled AI reasoning milestones (`ThinkingSnapshot`) and live TTS
speaking status without ever obstructing clicks or leaking into AI screenshots.
"""

from __future__ import annotations

import math
from collections.abc import Callable

from PySide6.QtCore import QEasingCurve, QPointF, QPropertyAnimation, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QLinearGradient,
    QPainter,
    QPen,
    QShowEvent,
)
from PySide6.QtWidgets import QApplication, QWidget

from ..core.config import AppConfig
from ..core.events import ThinkingUpdateEvent, TtsStateEvent
from ..core.models import ThemeId, ThinkingHudPosition, ThinkingSnapshot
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
from .icons import paint_icon
from .theme import (
    FONT_UI_FAMILY,
    ThemeTokens,
    color_with_alpha,
    get_theme_tokens,
)


def _phase_badge_info(snapshot: ThinkingSnapshot, tokens: ThemeTokens) -> tuple[str, str]:
    """Return `(badge_text, accent_hex)` for a `ThinkingSnapshot`."""
    status = (snapshot.status or "").strip().lower()
    if status == "approve":
        return ("已核实", tokens.accent_emerald_dot)
    if status == "guide":
        return ("策略引导", tokens.accent_primary)
    if status == "correct":
        return ("正在纠偏", tokens.accent_amber_dot)
    if status == "abort":
        return ("已中止", tokens.accent_rose_dot)
    if status == "need_confirm":
        return ("等待确认", tokens.accent_amber_dot)

    phase_map: dict[str, tuple[str, str]] = {
        "listening": ("聆听指令", tokens.accent_emerald_dot),
        "planning": ("极速规划中...", tokens.accent_primary),
        "acting": ("快轨执行", tokens.accent_primary),
        "verifying": ("深度核实中...", tokens.accent_violet_dot),
        "correcting": ("正在纠偏", tokens.accent_amber_dot),
        "confirming": ("安全确认", tokens.accent_amber_dot),
        "done": ("任务完成", tokens.accent_emerald_dot),
        "paused": ("已暂停接管", tokens.accent_rose_dot),
    }
    if snapshot.phase in phase_map:
        return phase_map[snapshot.phase]
    if snapshot.track == "verifier":
        return ("后台核验", tokens.accent_violet_dot)
    return ("AI 思路", tokens.accent_primary)


def _phase_badge_icon(snapshot: ThinkingSnapshot) -> str:
    """SVG icon name (see `ui/icons.py`) shown inside the phase badge; `""` = none."""
    status = (snapshot.status or "").strip().lower()
    by_status = {
        "approve": "check",
        "guide": "zap",
        "correct": "zap",
        "abort": "x",
        "need_confirm": "shield",
    }
    if status in by_status:
        return by_status[status]
    return {"correcting": "zap", "confirming": "shield", "done": "check", "paused": "pause"}.get(
        snapshot.phase or "", ""
    )


class ThinkingGlassHud(QWidget):
    """Click-through frosted glass floating HUD rendering live distilled AI thinking."""

    HUD_WIDTH = 460
    MIN_HEIGHT = 96
    AUTO_FADE_MS = 4500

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
        self._exclude_from_capture = bool(self._config.ui.exclude_thinking_hud_from_capture)
        self._enabled = bool(self._config.ui.show_thinking_hud)
        self._position: ThinkingHudPosition = self._config.ui.thinking_hud_position
        self._top_anchor_y: int = 72

        self._snapshot: ThinkingSnapshot | None = None
        self._tts_speaking: bool = False
        self._tts_text: str = ""
        self._pulse_phase: float = 0.0

        self.setWindowTitle("TryDeepSeekFastComputerUse Thinking HUD")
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
        self.setFixedWidth(self.HUD_WIDTH)
        self.setFixedHeight(self.MIN_HEIGHT)

        # 20fps pulse timer runs ONLY while streaming or speaking (0% CPU when idle!)
        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(50)
        self._pulse_timer.timeout.connect(self._on_pulse_tick)

        self._idle_timer = QTimer(self)
        self._idle_timer.setSingleShot(True)
        self._idle_timer.setInterval(self.AUTO_FADE_MS)
        self._idle_timer.timeout.connect(self._begin_fade_out)

        self._fade_anim = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade_anim.finished.connect(self._on_fade_finished)

        self.reposition()

    # ------------------------------------------------------------------
    # Properties & Configuration
    # ------------------------------------------------------------------
    @property
    def tokens(self) -> ThemeTokens:
        return self._tokens

    @property
    def is_enabled(self) -> bool:
        return self._enabled

    @property
    def hud_position(self) -> ThinkingHudPosition:
        return self._position

    @property
    def current_snapshot(self) -> ThinkingSnapshot | None:
        return self._snapshot

    @property
    def is_pulsing(self) -> bool:
        return self._pulse_timer.isActive()

    @property
    def is_tts_speaking(self) -> bool:
        return self._tts_speaking

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        if not self._enabled:
            self.clear_hud()

    def set_position(self, position: ThinkingHudPosition) -> None:
        self._position = position
        self.reposition()

    def set_top_anchor_y(self, y: int) -> None:
        self._top_anchor_y = max(12, int(y))
        if self._position == "top_center":
            self.reposition()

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

    def apply_theme_tokens(
        self,
        tokens: ThemeTokens | ThemeId | str,
        *,
        enable_acrylic: bool | None = None,
    ) -> None:
        _ = enable_acrylic  # Layered QPainter frosted glass avoids square HWND blur corners
        self._tokens = tokens if isinstance(tokens, ThemeTokens) else get_theme_tokens(tokens)
        self.update()

    # ------------------------------------------------------------------
    # Native Win32 Click-Through + Capture Exclusion
    # ------------------------------------------------------------------
    def apply_native_window_flags(self) -> bool:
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

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.apply_native_window_flags()

    def reposition(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        if self._position == "top_right":
            x = avail.x() + max(0, avail.width() - self.width() - 18)
            y = avail.y() + 18
        elif self._position == "bottom_right":
            x = avail.x() + max(0, avail.width() - self.width() - 18)
            y = avail.y() + max(0, avail.height() - self.height() - 18)
        else:  # top_center directly beneath FloatingTopBar
            x = avail.x() + max(0, (avail.width() - self.width()) // 2)
            y = avail.y() + self._top_anchor_y
        self.move(x, y)

    # ------------------------------------------------------------------
    # Live Update Slots
    # ------------------------------------------------------------------
    def _compute_target_height(self) -> int:
        bullets = (self._snapshot.bullets[:3] if self._snapshot else [])
        h = 74 + len(bullets) * 20
        if self._tts_speaking and self._tts_text:
            h += 24
        return max(self.MIN_HEIGHT, min(192, h))

    def _sync_pulse_timer(self) -> None:
        should_pulse = (
            self._enabled
            and (
                (self._snapshot is not None and self._snapshot.is_streaming)
                or self._tts_speaking
            )
            and not self.isHidden()
        )
        if should_pulse and not self._pulse_timer.isActive():
            self._pulse_timer.start()
        elif not should_pulse and self._pulse_timer.isActive():
            self._pulse_timer.stop()

    def _reveal(self) -> None:
        self._idle_timer.stop()
        self._fade_anim.stop()
        self.setFixedHeight(self._compute_target_height())
        self.reposition()
        if self.isHidden():
            if is_offscreen_platform():
                self.setWindowOpacity(1.0)
                self.show()
            else:
                self.setWindowOpacity(0.0)
                self.show()
                self._fade_anim.setDuration(150)
                self._fade_anim.setStartValue(0.0)
                self._fade_anim.setEndValue(1.0)
                self._fade_anim.start()
        else:
            self.setWindowOpacity(1.0)
        self._sync_pulse_timer()
        self.update()

    def update_thinking(self, event: ThinkingUpdateEvent | ThinkingSnapshot) -> None:
        """Accept a `ThinkingUpdateEvent` or raw `ThinkingSnapshot` and refresh HUD."""
        snap = event.snapshot if isinstance(event, ThinkingUpdateEvent) else event
        self._snapshot = snap
        if not self._enabled:
            return
        self._reveal()
        if not snap.is_streaming and not self._tts_speaking:
            self._idle_timer.start()
        else:
            self._idle_timer.stop()

    def update_tts_state(self, event: TtsStateEvent) -> None:
        """Reflect live concurrent TTS speaking waveform and subtitle strip."""
        self._tts_speaking = bool(event.speaking)
        self._tts_text = event.text.strip() if event.speaking else ""
        if not self._enabled:
            return
        if self._tts_speaking and self._tts_text:
            self._reveal()
            self._idle_timer.stop()
        else:
            self.setFixedHeight(self._compute_target_height())
            self.reposition()
            self._sync_pulse_timer()
            self.update()
            if self._snapshot is not None and not self._snapshot.is_streaming and not self.isHidden():
                self._idle_timer.start()

    def clear_hud(self) -> None:
        """Immediately stop animations, clear state, and hide HUD (0% CPU)."""
        self._idle_timer.stop()
        self._fade_anim.stop()
        if self._pulse_timer.isActive():
            self._pulse_timer.stop()
        self._snapshot = None
        self._tts_speaking = False
        self._tts_text = ""
        self.hide()

    def _begin_fade_out(self) -> None:
        if self.isHidden():
            return
        if is_offscreen_platform():
            self.clear_hud()
            return
        self._fade_anim.stop()
        self._fade_anim.setDuration(280)
        self._fade_anim.setStartValue(self.windowOpacity())
        self._fade_anim.setEndValue(0.0)
        self._fade_anim.start()

    def _on_fade_finished(self) -> None:
        if self.windowOpacity() <= 0.02:
            if self._pulse_timer.isActive():
                self._pulse_timer.stop()
            self.hide()

    def _on_pulse_tick(self) -> None:
        self._pulse_phase = (self._pulse_phase + 0.32) % math.tau
        self.update()

    # ------------------------------------------------------------------
    # Painting (Widget + Offscreen QImage Reusable Renderer)
    # ------------------------------------------------------------------
    def paintEvent(self, _event: object) -> None:
        if self._snapshot is None and not self._tts_speaking:
            return
        p = QPainter(self)
        try:
            self.render_to_painter(p, self.width(), self.height())
        finally:
            p.end()

    def render_to_image(
        self,
        width: int | None = None,
        height: int | None = None,
        *,
        dpr: float = 1.0,
    ) -> QImage:
        """Render the frosted Thinking HUD card onto a transparent offscreen `QImage`."""
        w = int(width or self.width() or self.HUD_WIDTH)
        h = int(height or self.height() or self._compute_target_height())
        img = QImage(
            max(1, int(round(w * dpr))),
            max(1, int(round(h * dpr))),
            QImage.Format.Format_ARGB32_Premultiplied,
        )
        img.setDevicePixelRatio(dpr)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        try:
            self.render_to_painter(p, w, h)
        finally:
            p.end()
        return img

    def render_to_painter(self, p: QPainter, width: int, height: int) -> None:
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        t = self._tokens

        card = QRectF(6.0, 4.0, max(20.0, width - 12.0), max(20.0, height - 10.0))
        rad = 18.0

        # 1) Soft layered ambient shadow
        sr, sg, sb, sa = t.shadow_rgba
        for layer, alpha_scale in ((3, 0.35), (2, 0.62), (1, 0.90)):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(sr, sg, sb, int(sa * alpha_scale)))
            p.drawRoundedRect(
                card.adjusted(-layer, layer, layer, layer + 1.0),
                rad + layer,
                rad + layer,
            )

        # 2) Frosted iOS glass gradient fill
        grad = QLinearGradient(0.0, card.top(), 0.0, card.bottom())
        grad.setColorAt(0.0, QColor(*t.pill_grad_top))
        grad.setColorAt(1.0, QColor(*t.pill_grad_bot))
        p.setBrush(grad)
        outer_bd = QColor(148, 163, 184, 58) if t.is_dark else QColor(15, 23, 42, 26)
        p.setPen(QPen(outer_bd, 1.0))
        p.drawRoundedRect(card, rad, rad)

        # 3) Signature 1px inner specular highlight rim
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(*t.specular_rim), 1.2))
        p.drawRoundedRect(card.adjusted(1.0, 1.0, -1.0, -1.0), rad - 1.0, rad - 1.0)

        snap = self._snapshot
        badge_text, accent_hex = (
            _phase_badge_info(snap, t) if snap is not None else ("语音播报", t.accent_emerald_dot)
        )

        # 4) Header row: pulsing dot + phase badge + epoch/step + TTS speaking pill
        x_cur = card.left() + 14.0
        header_y = card.top() + 11.0

        pulse = 0.5 + 0.5 * math.sin(self._pulse_phase)
        dot_cy = header_y + 10.0
        p.setPen(Qt.PenStyle.NoPen)
        if snap is not None and snap.is_streaming:
            p.setBrush(color_with_alpha(accent_hex, int(45 + 75 * pulse)))
            p.drawEllipse(QPointF(x_cur + 5.0, dot_cy), 7.5 + 2.0 * pulse, 7.5 + 2.0 * pulse)
        p.setBrush(QColor(accent_hex))
        p.drawEllipse(QPointF(x_cur + 5.0, dot_cy), 4.0, 4.0)
        x_cur += 16.0

        badge_font = QFont(FONT_UI_FAMILY, 9, QFont.Weight.Bold)
        p.setFont(badge_font)
        bfm = QFontMetricsF(badge_font)
        badge_icon = _phase_badge_icon(snap) if snap is not None else ""
        icon_w = 14.0 if badge_icon else 0.0
        bw = bfm.horizontalAdvance(badge_text) + 16.0 + icon_w
        badge_rect = QRectF(x_cur, header_y, bw, 20.0)
        p.setBrush(color_with_alpha(accent_hex, 34 if not t.is_dark else 48))
        p.setPen(QPen(color_with_alpha(accent_hex, 110), 1.0))
        p.drawRoundedRect(badge_rect, 10.0, 10.0)
        text_rect = badge_rect.adjusted(icon_w, 0.0, 0.0, 0.0)
        label_col = accent_hex if t.is_dark else t.text_primary
        if badge_icon:
            paint_icon(
                p, badge_icon, QRectF(badge_rect.left() + 7.0, header_y + 4.5, 11.0, 11.0), accent_hex, stroke=2.4
            )
        p.setPen(QColor(label_col))
        p.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, badge_text)
        x_cur += bw + 8.0

        if snap is not None and (snap.epoch_id > 0 or snap.step_id > 0):
            meta_font = QFont(FONT_UI_FAMILY, 8, QFont.Weight.DemiBold)
            p.setFont(meta_font)
            p.setPen(QColor(t.text_muted))
            p.drawText(
                QRectF(x_cur, header_y, 70.0, 20.0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                f"E{snap.epoch_id}·S{snap.step_id}",
            )

        if self._tts_speaking:
            tts_pill = QRectF(card.right() - 86.0, header_y, 72.0, 20.0)
            p.setBrush(color_with_alpha(t.accent_emerald_dot, 36))
            p.setPen(QPen(color_with_alpha(t.accent_emerald_dot, 130), 1.0))
            p.drawRoundedRect(tts_pill, 10.0, 10.0)
            p.setFont(QFont(FONT_UI_FAMILY, 8, QFont.Weight.Bold))
            p.setPen(QColor(t.accent_emerald))
            paint_icon(p, "volume", QRectF(tts_pill.left() + 9.0, header_y + 4.5, 11.0, 11.0), t.accent_emerald, stroke=2.2)
            p.drawText(tts_pill.adjusted(12.0, 0.0, 0.0, 0.0), Qt.AlignmentFlag.AlignCenter, "播报中")

        # 5) Distilled Headline (bold 13px)
        y_cur = header_y + 26.0
        inner_w = card.width() - 28.0
        headline_text = (snap.headline.strip() if snap else "") or (
            f"正在播报: {self._tts_text}" if self._tts_text else "AI 正在分析当前界面..."
        )
        hl_font = QFont(FONT_UI_FAMILY, 10, QFont.Weight.Bold)
        p.setFont(hl_font)
        hl_fm = QFontMetricsF(hl_font)
        elided_hl = hl_fm.elidedText(headline_text, Qt.TextElideMode.ElideRight, inner_w)
        p.setPen(QColor(t.text_primary))
        p.drawText(
            QRectF(card.left() + 14.0, y_cur, inner_w, 22.0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            elided_hl,
        )
        y_cur += 24.0

        # 6) Up to 3 concise distilled thinking bullets
        if snap is not None and snap.bullets:
            b_font = QFont(FONT_UI_FAMILY, 9)
            p.setFont(b_font)
            b_fm = QFontMetricsF(b_font)
            p.setPen(QColor(t.text_secondary))
            for raw_bullet in snap.bullets[:3]:
                cleaned = raw_bullet.strip()
                if not cleaned:
                    continue
                line = cleaned.lstrip("•").strip()
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(color_with_alpha(accent_hex, 190))
                p.drawEllipse(QPointF(card.left() + 18.0, y_cur + 9.5), 2.2, 2.2)
                p.setPen(QColor(t.text_secondary))
                elided = b_fm.elidedText(line, Qt.TextElideMode.ElideRight, inner_w - 14.0)
                p.drawText(
                    QRectF(card.left() + 28.0, y_cur, inner_w - 14.0, 19.0),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    elided,
                )
                y_cur += 20.0

        # 7) Optional live TTS subtitle strip at bottom
        if self._tts_speaking and self._tts_text:
            y_cur = max(y_cur + 2.0, card.bottom() - 26.0)
            tts_font = QFont(FONT_UI_FAMILY, 9, QFont.Weight.DemiBold)
            p.setFont(tts_font)
            t_fm = QFontMetricsF(tts_font)
            spoken = t_fm.elidedText(f"「{self._tts_text}」", Qt.TextElideMode.ElideRight, inner_w - 20.0)
            p.setPen(QColor(t.accent_emerald))
            paint_icon(p, "volume", QRectF(card.left() + 14.0, y_cur + 4.0, 12.0, 12.0), t.accent_emerald, stroke=2.2)
            p.drawText(
                QRectF(card.left() + 32.0, y_cur, inner_w - 18.0, 20.0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                spoken,
            )
