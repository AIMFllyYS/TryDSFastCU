"""Live floating frosted-glass Debug Mode Mini-Panel (`DebugMiniPanel`).

Displays real-time tool execution calls, mapped physical coordinates, real Win32 cursor
telemetry (`GetCursorPos` + cursor shape), trigger mechanisms, context pruning status,
Precision Judge verdicts, voice barge-in events, and a live calibration landing preview —
while staying invisible to AI screenshots (`WDA_EXCLUDEFROMCAPTURE = 0x11`) and never
stealing focus from target desktop windows (`WS_EX_NOACTIVATE`).
"""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QPoint, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QHideEvent,
    QImage,
    QMouseEvent,
    QPainter,
    QPen,
    QPixmap,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..core.config import AppConfig
from ..core.events import DebugToolEvent
from ..core.models import ThemeId
from .bridge import (
    MA_NOACTIVATE,
    WM_MOUSEACTIVATE,
    WS_EX_NOACTIVATE,
    WS_EX_TOOLWINDOW,
    WS_EX_TOPMOST,
    apply_win32_ex_style,
    default_set_exclude_from_capture,
    is_offscreen_platform,
)
from .icons import icon_pixmap, set_button_icon
from .theme import ThemeTokens, get_theme_tokens, rgba_str

if sys.platform == "win32":
    import ctypes.wintypes as _wt

    class _Win32Msg(ctypes.Structure):
        _fields_ = [
            ("hwnd", _wt.HWND),
            ("message", _wt.UINT),
            ("wParam", _wt.WPARAM),
            ("lParam", _wt.LPARAM),
        ]


class _DebugGlassShell(QFrame):
    """Frosted rounded glass container for the floating debug panel."""

    def __init__(self, tokens: ThemeTokens, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def set_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def paintEvent(self, _event: object) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(4.0, 4.0, -4.0, -4.0)
        t = self._tokens

        # Ambient multi-pass shadow
        sr, sg, sb, sa = t.shadow_rgba
        for expand, scale in ((3.0, 0.35), (1.5, 0.72)):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(sr, sg, sb, int(sa * scale)))
            p.drawRoundedRect(rect.adjusted(-expand, expand * 0.5, expand, expand), 16.0, 16.0)

        p.setBrush(QColor(*t.drawer_fill))
        bd_col = QColor(148, 163, 184, 65) if t.is_dark else QColor(15, 23, 42, 30)
        p.setPen(QPen(bd_col, 1.1))
        p.drawRoundedRect(rect, 14.0, 14.0)

        # 1px inner specular highlight rim
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(*t.specular_rim), 1.0))
        p.drawRoundedRect(rect.adjusted(1.0, 1.0, -1.0, -1.0), 13.0, 13.0)
        p.end()


_KIND_BADGE: dict[str, str] = {
    "tool": "TOOL",
    "judge": "JUDGE",
    "context_prune": "PRUNE",
    "barge_in": "VOICE",
    "calibration": "CALIB",
}


class DebugMiniPanel(QWidget):
    """Compact movable live Debug Mode panel for inspecting tool calls & landing calibration."""

    closed = Signal()

    PANEL_WIDTH = 392
    PANEL_HEIGHT = 446
    MAX_FEED_ITEMS = 40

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
        self._exclude_from_capture: bool = bool(
            getattr(self._config.ui, "exclude_debug_panel_from_capture", True)
        )
        self._drag_offset: QPoint | None = None
        self._event_count: int = 0
        self._last_preview_path: str = ""
        self._last_context_mode: str = "KV保缓存"
        self._last_pruned_count: int = 0

        self.setObjectName("debugMiniPanel")
        self.setWindowTitle("TryDeepSeekFastComputerUse — 实时调试面板")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedSize(self.PANEL_WIDTH, self.PANEL_HEIGHT)

        self._build_ui()
        self.apply_theme_tokens(self._tokens)
        self.position_default()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self.shell = _DebugGlassShell(self._tokens, self)
        lay = QVBoxLayout(self.shell)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        # 1) Header Row (draggable)
        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        self.title_icon = QLabel(self.shell)
        self.title_icon.setFixedSize(16, 16)
        hdr.addWidget(self.title_icon)

        self.title_lbl = QLabel("实时调试面板", self.shell)
        self.title_lbl.setObjectName("debugTitle")
        hdr.addWidget(self.title_lbl)

        self.context_mode_badge = QLabel("KV保缓存", self.shell)
        self.context_mode_badge.setObjectName("debugCtxBadge")
        hdr.addWidget(self.context_mode_badge)
        hdr.addStretch(1)

        self.clear_btn = QPushButton("", self.shell)
        self.clear_btn.setObjectName("debugIconBtn")
        self.clear_btn.setFixedSize(24, 24)
        self.clear_btn.setToolTip("清空调试记录")
        self.clear_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_btn.clicked.connect(self.clear_events)
        hdr.addWidget(self.clear_btn)

        self.close_btn = QPushButton("", self.shell)
        self.close_btn.setObjectName("debugIconBtn")
        self.close_btn.setFixedSize(24, 24)
        self.close_btn.setToolTip("隐藏实时调试面板 (Alt+B)")
        self.close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.clicked.connect(self._on_close_clicked)
        hdr.addWidget(self.close_btn)
        lay.addLayout(hdr)

        # 2) Live Real-Cursor & Trigger Telemetry Strip
        self.telemetry_lbl = QLabel("光标: 等待采集中 · 触发: 待命", self.shell)
        self.telemetry_lbl.setObjectName("debugTelemetry")
        self.telemetry_lbl.setWordWrap(True)
        lay.addWidget(self.telemetry_lbl)

        # 3) Live Tool & Trigger Feed
        self.feed_list = QListWidget(self.shell)
        self.feed_list.setObjectName("debugFeedList")
        self.feed_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.feed_list.setWordWrap(True)
        self.feed_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        lay.addWidget(self.feed_list, 1)

        # 4) Compact Live Calibration / Landing Preview Thumbnail
        preview_hdr = QHBoxLayout()
        preview_hdr.setSpacing(6)
        self.preview_icon = QLabel(self.shell)
        self.preview_icon.setFixedSize(14, 14)
        preview_hdr.addWidget(self.preview_icon)
        self.preview_caption = QLabel("最新落点 / 标尺校准预览", self.shell)
        self.preview_caption.setObjectName("debugPreviewCaption")
        preview_hdr.addWidget(self.preview_caption, 1)
        lay.addLayout(preview_hdr)

        self.preview_label = QLabel("执行动作后在此显示实时落点与标尺校准图", self.shell)
        self.preview_label.setObjectName("debugPreviewBox")
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setFixedHeight(134)
        lay.addWidget(self.preview_label)

        outer.addWidget(self.shell)

    @property
    def event_count(self) -> int:
        return self._event_count

    @property
    def last_context_mode(self) -> str:
        return self._last_context_mode

    @property
    def last_preview_path(self) -> str:
        return self._last_preview_path

    def set_exclude_from_capture(self, exclude: bool) -> None:
        self._exclude_from_capture = bool(exclude)
        self.apply_native_window_flags()

    def apply_native_window_flags(self) -> None:
        if is_offscreen_platform():
            return
        try:
            hwnd = int(self.winId())
        except Exception:
            return
        if not hwnd:
            return
        apply_win32_ex_style(
            hwnd,
            add_bits=WS_EX_NOACTIVATE | WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
        )
        self._exclude_fn(hwnd, self._exclude_from_capture)

    def position_default(self) -> None:
        """Dock neatly on the right side below the top pill inside primary screen work area."""
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            self.move(960, 96)
            return
        avail = screen.availableGeometry()
        x = avail.right() - self.width() - 18
        y = avail.top() + 86
        self.move(max(avail.left() + 8, x), max(avail.top() + 8, y))

    def apply_theme_tokens(
        self,
        tokens: ThemeTokens | ThemeId | str,
        *,
        enable_acrylic: bool | None = None,
    ) -> None:
        del enable_acrylic
        t = tokens if isinstance(tokens, ThemeTokens) else get_theme_tokens(tokens)
        self._tokens = t
        self.shell.set_tokens(t)

        btn_bg = rgba_str(t.text_primary, 0.06 if not t.is_dark else 0.10)
        btn_hover = rgba_str(t.accent_primary, 0.16)
        feed_bg = rgba_str(t.bg_canvas_mid, 0.72 if not t.is_dark else 0.55)
        border_sub = rgba_str(t.text_primary, 0.10 if not t.is_dark else 0.16)
        self.setStyleSheet(
            f"""
            QLabel#debugTitle {{
                color: {t.text_primary};
                font-size: 13px;
                font-weight: 700;
            }}
            QLabel#debugCtxBadge {{
                background-color: {rgba_str(t.accent_emerald_dot, 0.16)};
                color: {t.accent_emerald};
                border: 1px solid {rgba_str(t.accent_emerald_dot, 0.45)};
                border-radius: 9px;
                padding: 1px 8px;
                font-size: 11px;
                font-weight: 700;
            }}
            QLabel#debugTelemetry, QLabel#debugPreviewCaption {{
                color: {t.text_secondary};
                font-size: 11px;
                font-weight: 600;
            }}
            QPushButton#debugIconBtn {{
                background-color: {btn_bg};
                border: 1px solid {border_sub};
                border-radius: 10px;
                padding: 0px;
            }}
            QPushButton#debugIconBtn:hover {{
                background-color: {btn_hover};
                border-color: {rgba_str(t.accent_primary, 0.45)};
            }}
            QListWidget#debugFeedList {{
                background-color: {feed_bg};
                color: {t.text_primary};
                border: 1px solid {border_sub};
                border-radius: 10px;
                padding: 4px;
                font-family: "Cascadia Mono", "Consolas", "Microsoft YaHei UI", monospace;
                font-size: 11px;
            }}
            QListWidget#debugFeedList::item {{
                padding: 4px 6px;
                border-bottom: 1px solid {border_sub};
            }}
            QLabel#debugPreviewBox {{
                background-color: {feed_bg};
                color: {t.text_muted};
                border: 1px solid {border_sub};
                border-radius: 10px;
                font-size: 11px;
            }}
            """
        )
        self.title_icon.setPixmap(icon_pixmap("bug", t.accent_primary, 16, 2.0))
        self.preview_icon.setPixmap(icon_pixmap("crosshair", t.accent_primary, 14, 2.0))
        set_button_icon(self.clear_btn, "reset", t.text_secondary, 13)
        set_button_icon(self.close_btn, "x", t.text_secondary, 13)
        self._sync_context_badge_style()

    def _sync_context_badge_style(self) -> None:
        t = self._tokens
        if self._last_pruned_count > 0:
            col = t.accent_amber
            dot = t.accent_amber_dot
        else:
            col = t.accent_emerald
            dot = t.accent_emerald_dot
        self.context_mode_badge.setStyleSheet(
            f"background-color: {rgba_str(dot, 0.16)}; color: {col}; "
            f"border: 1px solid {rgba_str(dot, 0.48)}; border-radius: 9px; "
            "padding: 1px 8px; font-size: 11px; font-weight: 700;"
        )

    def append_event(self, event: DebugToolEvent) -> None:
        """Append a live tool/judge/prune/barge-in telemetry row and update landing preview."""
        self._event_count += 1
        self._last_context_mode = event.context_mode or "KV保缓存"
        self._last_pruned_count = int(event.pruned_count or 0)
        self.context_mode_badge.setText(self._last_context_mode)
        self._sync_context_badge_style()

        cur_txt = (
            f"CUR({event.real_cursor_norm[0]},{event.real_cursor_norm[1]})"
            + (f" [{event.real_cursor_shape}]" if event.real_cursor_shape and event.real_cursor_shape != "UNKNOWN" else "")
            if event.real_cursor_norm is not None
            else "CUR(--)"
        )
        self.telemetry_lbl.setText(
            f"{cur_txt}  ·  触发: {event.trigger_reason or '--'}  ·  #{self._event_count}"
        )

        badge = _KIND_BADGE.get(event.kind, event.kind.upper())
        pos_txt = (
            f" -> px({event.physical_pos[0]},{event.physical_pos[1]})"
            if event.physical_pos is not None
            else ""
        )
        diff_txt = f" | MAD={event.diff_mad:.2f}" if event.diff_mad is not None else ""
        dur_txt = f" {event.duration_ms:.0f}ms" if event.duration_ms > 0 else ""
        status_txt = "OK" if event.ok else f"ERR:{event.error}"
        line1 = f"[E{event.epoch_id}.S{event.step_id} {badge}] {event.tool_name} {event.params_summary}{pos_txt}"
        line2 = f"  触发: {event.trigger_reason or '默认'} | {status_txt}{dur_txt}{diff_txt}"

        item = QListWidgetItem(f"{line1}\n{line2}")
        t = self._tokens
        if not event.ok:
            item.setForeground(QColor(t.accent_rose))
        elif event.kind in ("context_prune", "barge_in"):
            item.setForeground(QColor(t.accent_amber))
        elif event.kind in ("judge", "calibration"):
            item.setForeground(QColor(t.accent_primary))
        self.feed_list.insertItem(0, item)
        while self.feed_list.count() > self.MAX_FEED_ITEMS:
            self.feed_list.takeItem(self.feed_list.count() - 1)

        if event.preview_image_path:
            self._update_preview(event.preview_image_path)

    def _update_preview(self, path_str: str) -> None:
        p = Path(path_str)
        if not p.is_file():
            return
        pm = QPixmap(str(p))
        if pm.isNull():
            return
        self._last_preview_path = str(p)
        scaled = pm.scaled(
            max(120, self.preview_label.width() - 8),
            max(80, self.preview_label.height() - 6),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.preview_label.setText("")
        self.preview_label.setPixmap(scaled)
        self.preview_caption.setText(f"最新落点 / 标尺图: {p.name}")

    def clear_events(self) -> None:
        self._event_count = 0
        self._last_preview_path = ""
        self._last_pruned_count = 0
        self._last_context_mode = "KV保缓存"
        self.feed_list.clear()
        self.context_mode_badge.setText("KV保缓存")
        self._sync_context_badge_style()
        self.telemetry_lbl.setText("光标: 等待采集中 · 触发: 待命")
        self.preview_caption.setText("最新落点 / 标尺校准预览")
        self.preview_label.setPixmap(QPixmap())
        self.preview_label.setText("执行动作后在此显示实时落点与标尺校准图")

    def render_to_image(self) -> QImage:
        """Render current panel into an offscreen QImage for headless verification."""
        return self.grab().toImage()

    def _on_close_clicked(self) -> None:
        self.hide()
        self.closed.emit()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.apply_native_window_flags()

    def hideEvent(self, event: QHideEvent) -> None:
        self._drag_offset = None
        super().hideEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() <= 44:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def nativeEvent(self, event_type: object, message: object) -> tuple[bool, int]:
        if sys.platform == "win32" and not is_offscreen_platform():
            try:
                if bytes(event_type) == b"windows_generic_MSG" and message is not None:
                    msg = _Win32Msg.from_address(int(message))
                    if msg.message == WM_MOUSEACTIVATE:
                        return True, MA_NOACTIVATE
            except Exception:
                pass
        return super().nativeEvent(event_type, message)  # type: ignore[arg-type]


__all__ = ["DebugMiniPanel"]
