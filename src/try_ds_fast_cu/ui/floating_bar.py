"""iOS Frosted Glass Dynamic Top Pill (`FloatingTopBar`) for Streaming Mode.

Features:
- Multi-theme frosted glass capsule (`ios_light_glass` default + 3 switchable glass themes)
  with 1px inner specular highlight rim, multi-pass ambient shadow, and theme-aware controls.
- Zero focus theft in Voice Mode (`WS_EX_NOACTIVATE` + `WM_MOUSEACTIVATE -> MA_NOACTIVATE`).
- Seamless Voice / Direct Text toggle saving & restoring `prev_hwnd` on Enter / Esc.
- `WDA_EXCLUDEFROMCAPTURE (0x11)` applied safely (guarded under `offscreen`).
- Live animated RMS mic bars, distilled thought / ASR / latency & KV% ticker, Verifier badge,
  TTS Mute/Speaking toggle, Thinking HUD toggle, Push-to-Talk, Pause/Resume,
  Emergency Stop, Trace Inspector toggle, Exit button, and frosted Inline Confirm Drawer.
- All glyphs are inline SVG (`ui/icons.py`); secondary controls are icon-only with shortcut
  hints in tooltips. In-app shortcuts: Alt+M mode, Alt+T TTS, Alt+H HUD, Alt+P pause,
  Alt+I inspector, Ctrl+Enter approve / Esc reject (confirm drawer), Up/Down text history,
  double-click the pill to re-centre.
"""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable

from PySide6.QtCore import QEvent, QPoint, QPropertyAnimation, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QHideEvent,
    QKeyEvent,
    QKeySequence,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPen,
    QShortcut,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.config import AppConfig
from ..core.events import (
    ActionDispatchedEvent,
    AudioLevelEvent,
    ConfirmRequestEvent,
    StateChangedEvent,
    ThinkingUpdateEvent,
    TraceRecordedEvent,
    TranscriptEvent,
    TtsStateEvent,
    UserYieldEvent,
    VerifierUpdateEvent,
    WarningBannerEvent,
)
from ..core.models import EngineState, InputMode, SessionKPIs, ThemeId, VerdictStatus
from .bridge import (
    MA_NOACTIVATE,
    WM_MOUSEACTIVATE,
    WS_EX_NOACTIVATE,
    WS_EX_TOOLWINDOW,
    WS_EX_TOPMOST,
    apply_win32_ex_style,
    default_get_foreground_hwnd,
    default_restore_foreground_hwnd,
    default_set_exclude_from_capture,
    is_offscreen_platform,
)
from .icons import icon_pixmap, set_button_icon
from .theme import (
    ThemeTokens,
    color_with_alpha,
    get_theme_tokens,
    rgba_str,
    state_visual,
    verdict_icon_name,
    verdict_visual,
)

# In-app shortcut map (also surfaced in tooltips). Global hotkeys live in `actuator/safety.py`.
SHORTCUT_MODE = "Alt+M"
SHORTCUT_TTS = "Alt+T"
SHORTCUT_HUD = "Alt+H"
SHORTCUT_DEBUG = "Alt+B"
SHORTCUT_PAUSE = "Alt+P"
SHORTCUT_TRACE = "Alt+I"
SHORTCUT_APPROVE = "Ctrl+Return"
SHORTCUT_REJECT = "Esc"

_STATE_ICON: dict[EngineState, str] = {
    EngineState.IDLE: "mic",
    EngineState.LISTENING: "mic",
    EngineState.TRANSCRIBING: "mic",
    EngineState.FAST_STREAMING: "zap",
    EngineState.EXECUTING: "zap",
    EngineState.BURST_CAPTURING: "image-stack",
    EngineState.AWAITING_CONFIRM: "shield",
    EngineState.PAUSED_BY_USER: "pause",
    EngineState.ERROR: "x-circle",
}


def _tip(text: str, keys: str = "") -> str:
    return f"{text}  ({keys})" if keys else text


def _pretty_hotkey(spec: str) -> str:
    parts = [p.strip() for p in str(spec or "").split("+") if p.strip()]
    return "+".join(p.upper() if len(p) <= 3 and p.lower().startswith("f") else p.capitalize() for p in parts)

if sys.platform == "win32":
    import ctypes.wintypes as _wt

    class _Win32Msg(ctypes.Structure):
        _fields_ = [
            ("hwnd", _wt.HWND),
            ("message", _wt.UINT),
            ("wParam", _wt.WPARAM),
            ("lParam", _wt.LPARAM),
        ]


class _AudioPillMeter(QWidget):
    """Compact glowing status dot + 5-bar live audio RMS visualizer inside the pill."""

    def __init__(self, tokens: ThemeTokens, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(46, 26)
        self._tokens = tokens
        self._rms_norm: float = 0.0
        self._is_speech: bool = False
        self._accent: QColor = QColor(tokens.accent_emerald_dot)
        self._bars: list[float] = [0.18, 0.25, 0.22, 0.28, 0.16]

    def apply_theme_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def set_accent(self, hex_color: str) -> None:
        self._accent = QColor(hex_color)
        self.update()

    def set_level(self, rms_norm: float, is_speech: bool) -> None:
        clamped = max(0.0, min(1.0, float(rms_norm)))
        self._rms_norm = clamped
        self._is_speech = bool(is_speech)
        weights = (0.55, 0.85, 1.0, 0.78, 0.48)
        floor = 0.24 if is_speech else 0.14
        self._bars = [
            max(floor, min(1.0, floor + clamped * w * 0.82))
            for w in weights
        ]
        self.update()

    def paintEvent(self, _event: object) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        t = self._tokens
        h = self.height()

        dot_color = QColor(t.accent_emerald_dot) if self._is_speech else self._accent
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color_with_alpha(dot_color.name(), 75))
        p.drawEllipse(QRectF(1.0, h / 2.0 - 6.0, 12.0, 12.0))
        p.setBrush(dot_color)
        p.drawEllipse(QRectF(3.5, h / 2.0 - 3.5, 7.0, 7.0))

        bar_x = 18.0
        bar_w = 3.2
        gap = 2.3
        max_bar_h = h - 8.0
        bar_color = QColor(t.accent_emerald_dot) if self._is_speech else QColor(t.accent_primary)
        if not self._is_speech and self._rms_norm < 0.04:
            bar_color = QColor(t.text_muted)

        p.setBrush(bar_color)
        for level in self._bars:
            bh = max(3.0, max_bar_h * level)
            by = (h - bh) / 2.0
            p.drawRoundedRect(QRectF(bar_x, by, bar_w, bh), 1.5, 1.5)
            bar_x += bar_w + gap
        p.end()


class _IconBadge(QFrame):
    """Compact tinted badge: SVG icon + short text (replaces emoji-prefixed QLabel badges)."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(7, 2, 9, 2)
        lay.setSpacing(5)
        self._icon = QLabel(self)
        self._icon.setFixedSize(13, 13)
        self._text = QLabel(text, self)
        lay.addWidget(self._icon)
        lay.addWidget(self._text)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(24)

    def text(self) -> str:
        return self._text.text()

    def set_visual(self, text: str, hex_color: str, icon: str, *, is_dark: bool) -> None:
        self._text.setText(text)
        c = QColor(hex_color)
        bg_alpha = 46 if is_dark else 28
        bd_alpha = 150 if is_dark else 105
        self.setStyleSheet(
            f"_IconBadge {{ background-color: rgba({c.red()}, {c.green()}, {c.blue()}, {bg_alpha});"
            f" border: 1px solid rgba({c.red()}, {c.green()}, {c.blue()}, {bd_alpha});"
            " border-radius: 12px; }}"
        )
        self._text.setStyleSheet(
            f"color: {hex_color}; font-size: 11px; font-weight: 700; background: transparent;"
        )
        self._icon.setPixmap(icon_pixmap(icon, hex_color, 13, 2.2))


class _PillDivider(QFrame):
    """1px vertical hairline separating telemetry from controls."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("pillDivider")
        self.setFixedSize(1, 18)


class _PillShellFrame(QFrame):
    """Painted iOS frosted glass capsule with specular 1px inner rim & ambient shadow."""

    def __init__(self, tokens: ThemeTokens, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._accent_border: QColor | None = None
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def apply_theme_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def set_border_color(self, hex_color: str) -> None:
        self._accent_border = QColor(hex_color)
        self.update()

    def paintEvent(self, _event: object) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        t = self._tokens

        rect = QRectF(4.0, 2.0, self.width() - 8.0, self.height() - 6.0)
        radius = min(24.0, rect.height() / 2.0)

        # Ambient multi-pass cool shadow
        sr, sg, sb, sa = t.shadow_rgba
        for layer, scale in ((3, 0.32), (2, 0.58), (1, 0.85)):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(sr, sg, sb, int(sa * scale)))
            p.drawRoundedRect(
                rect.adjusted(-layer, layer, layer, layer + 1.0),
                radius + layer,
                radius + layer,
            )

        # Frosted vertical glass fill
        grad = QLinearGradient(0.0, rect.top(), 0.0, rect.bottom())
        grad.setColorAt(0.0, QColor(*t.pill_grad_top))
        grad.setColorAt(1.0, QColor(*t.pill_grad_bot))
        p.setBrush(grad)

        if self._accent_border is not None:
            bd_col = color_with_alpha(self._accent_border.name(), 155 if t.is_dark else 115)
        else:
            bd_col = QColor(148, 163, 184, 60) if t.is_dark else QColor(15, 23, 42, 28)
        p.setPen(QPen(bd_col, 1.2))
        p.drawRoundedRect(rect, radius, radius)

        # 1px inner specular highlight rim
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(*t.specular_rim), 1.15))
        p.drawRoundedRect(rect.adjusted(1.0, 1.0, -1.0, -1.0), radius - 1.0, radius - 1.0)
        p.end()


class _DrawerShellFrame(QFrame):
    """Painted frosted glass card for the expandable safety confirmation / warning drawer."""

    clicked = Signal()

    def __init__(self, tokens: ThemeTokens, accent_hex: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._accent_color = QColor(accent_hex)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def apply_theme_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def set_accent_color(self, hex_color: str) -> None:
        self._accent_color = QColor(hex_color)
        self.update()

    def paintEvent(self, _event: object) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        t = self._tokens
        rect = QRectF(4.0, 2.0, self.width() - 8.0, self.height() - 6.0)

        sr, sg, sb, sa = t.shadow_rgba
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(sr, sg, sb, int(sa * 0.7)))
        p.drawRoundedRect(rect.adjusted(-1.0, 2.0, 1.0, 3.0), 16.0, 16.0)

        p.setBrush(QColor(*t.drawer_fill))
        p.setPen(QPen(color_with_alpha(self._accent_color.name(), 200), 1.4))
        p.drawRoundedRect(rect, 15.0, 15.0)

        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(*t.specular_rim), 1.0))
        p.drawRoundedRect(rect.adjusted(1.0, 1.0, -1.0, -1.0), 14.0, 14.0)
        p.end()


class FloatingTopBar(QWidget):
    """Frosted iOS Glass floating top pill shown during Streaming Mode."""

    text_intent_submitted = Signal(str, int)  # (text, prev_hwnd)
    input_mode_changed = Signal(object)  # InputMode
    ptt_toggled = Signal(bool)
    pause_toggled = Signal(bool)  # True = pause, False = resume
    emergency_stop_clicked = Signal()
    trace_inspector_toggled = Signal(bool)
    tts_toggled = Signal(bool)  # True = TTS enabled, False = muted
    thinking_hud_toggled = Signal(bool)  # True = HUD shown, False = hidden
    debug_panel_toggled = Signal(bool)  # True = Live Debug Mini-Panel shown
    exit_streaming_clicked = Signal()
    confirm_decision = Signal(bool)  # True = approve, False = reject
    bottom_anchor_changed = Signal(int)  # Logical Y below pill for ThinkingGlassHud

    PILL_WIDTH = 896
    PILL_HEIGHT = 52

    def __init__(
        self,
        config: AppConfig | None = None,
        *,
        exclude_from_capture_fn: Callable[[int, bool], bool] | None = None,
        get_foreground_hwnd_fn: Callable[[], int] | None = None,
        restore_foreground_hwnd_fn: Callable[[int], bool] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._config = config or AppConfig()
        self._tokens: ThemeTokens = get_theme_tokens(self._config.ui.theme_id)
        self._exclude_fn = exclude_from_capture_fn or default_set_exclude_from_capture
        self._get_fg_hwnd = get_foreground_hwnd_fn or default_get_foreground_hwnd
        self._restore_fg_hwnd = restore_foreground_hwnd_fn or default_restore_foreground_hwnd

        self._exclude_from_capture = bool(self._config.ui.exclude_bar_from_capture)
        self._state: EngineState = EngineState.IDLE
        self._input_mode: InputMode = self._config.ui.default_input_mode
        self._text_focus_active: bool = False
        self._saved_prev_hwnd: int = 0
        self._is_paused: bool = False
        self._tts_enabled: bool = bool(self._config.tts.enabled)
        self._tts_speaking: bool = False
        self._hud_enabled: bool = bool(self._config.ui.show_thinking_hud)
        self._last_verdict_status: VerdictStatus | None = None
        self._pending_confirm: ConfirmRequestEvent | None = None
        self._warning_severity_color: str = ""
        self._warning_icon_name: str = "alert"
        self._last_latency_ms: float = 0.0
        self._last_kv_ratio: float | None = None
        self._last_ticker_base: str = "就绪 · 说出指令或切换文本"
        self._last_ticker_icon: str = "mic"
        self._text_history: list[str] = []
        self._history_cursor: int = 0
        self._drag_active: bool = False
        self._drag_offset_x: int = 0
        self._fade_anim: QPropertyAnimation | None = None

        self.setWindowTitle("TryDeepSeekFastComputerUse Floating Bar")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFixedWidth(self.PILL_WIDTH + 16)

        self._build_ui()
        self.apply_theme_tokens(self._tokens)
        self._install_shortcuts()

        self._warning_timer = QTimer(self)
        self._warning_timer.setSingleShot(True)
        self._warning_timer.setInterval(4200)
        self._warning_timer.timeout.connect(self._hide_warning_strip)

        self._sync_height()
        self.position_top_center()

    # ------------------------------------------------------------------
    # Properties & Public Accessors
    # ------------------------------------------------------------------
    @property
    def tokens(self) -> ThemeTokens:
        return self._tokens

    @property
    def input_mode(self) -> InputMode:
        return self._input_mode

    @property
    def is_text_focus_active(self) -> bool:
        return self._text_focus_active

    @property
    def saved_prev_hwnd(self) -> int:
        return self._saved_prev_hwnd

    @property
    def is_confirm_drawer_visible(self) -> bool:
        return not self.confirm_drawer.isHidden()

    @property
    def is_paused(self) -> bool:
        return self._is_paused

    @property
    def is_tts_enabled(self) -> bool:
        return self._tts_enabled

    @property
    def is_tts_speaking(self) -> bool:
        return self._tts_speaking

    @property
    def is_hud_enabled(self) -> bool:
        return self._hud_enabled

    @property
    def ticker_text(self) -> str:
        return self.ticker_label.text()

    @property
    def verifier_badge_text(self) -> str:
        return self.verifier_badge.text()

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 2, 6, 4)
        root.setSpacing(5)

        # 1) Main Frosted Glass Pill Capsule
        self.pill_shell = _PillShellFrame(self._tokens, self)
        self.pill_shell.setFixedHeight(self.PILL_HEIGHT)
        pill_layout = QHBoxLayout(self.pill_shell)
        pill_layout.setContentsMargins(14, 4, 12, 6)
        pill_layout.setSpacing(6)

        self.audio_meter = _AudioPillMeter(self._tokens, self.pill_shell)
        pill_layout.addWidget(self.audio_meter)

        self.mode_btn = QPushButton("语音", self.pill_shell)
        self.mode_btn.setObjectName("pillModeBtn")
        self.mode_btn.setToolTip(_tip("切换 语音 / 文本 输入", SHORTCUT_MODE))
        self.mode_btn.setFixedHeight(28)
        self.mode_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mode_btn.clicked.connect(self.toggle_input_mode)
        pill_layout.addWidget(self.mode_btn)

        self.ptt_btn = QPushButton("按住说话", self.pill_shell)
        self.ptt_btn.setObjectName("pillPttBtn")
        self.ptt_btn.setToolTip("按住说话，松开发送")
        self.ptt_btn.setFixedHeight(28)
        self.ptt_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ptt_btn.pressed.connect(self._on_ptt_pressed)
        self.ptt_btn.released.connect(self._on_ptt_released)
        self.ptt_btn.setVisible(bool(self._config.audio.push_to_talk))
        pill_layout.addWidget(self.ptt_btn)

        # Center Stacked Area: Ticker vs Direct Text Input
        self.center_stack = QStackedWidget(self.pill_shell)
        self.center_stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.center_stack.setStyleSheet("background: transparent;")

        ticker_page = QWidget(self.center_stack)
        ticker_page.setStyleSheet("background: transparent;")
        ticker_layout = QHBoxLayout(ticker_page)
        ticker_layout.setContentsMargins(2, 0, 2, 0)
        ticker_layout.setSpacing(7)
        self.ticker_icon = QLabel(ticker_page)
        self.ticker_icon.setFixedSize(15, 15)
        ticker_layout.addWidget(self.ticker_icon)
        self.ticker_label = QLabel(self._last_ticker_base, ticker_page)
        self.ticker_label.setObjectName("pillTicker")
        self.ticker_label.setMinimumWidth(140)
        ticker_layout.addWidget(self.ticker_label, 1)
        self.center_stack.addWidget(ticker_page)

        text_page = QWidget(self.center_stack)
        text_page.setStyleSheet("background: transparent;")
        text_layout = QHBoxLayout(text_page)
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(4)
        self.text_input = QLineEdit(text_page)
        self.text_input.setObjectName("pillTextInput")
        self.text_input.setPlaceholderText("输入指令，Enter 发送 · Esc 返回语音 · ↑↓ 历史")
        self.text_input.setFixedHeight(28)
        self.text_input.returnPressed.connect(self._on_text_return_pressed)
        self.text_input.installEventFilter(self)
        text_layout.addWidget(self.text_input, 1)

        self.send_text_btn = QPushButton("发送", text_page)
        self.send_text_btn.setObjectName("pillSendBtn")
        self.send_text_btn.setToolTip(_tip("发送指令", "Enter"))
        self.send_text_btn.setFixedHeight(26)
        self.send_text_btn.clicked.connect(self._on_text_return_pressed)
        text_layout.addWidget(self.send_text_btn)
        self.center_stack.addWidget(text_page)

        pill_layout.addWidget(self.center_stack, 1)

        # Verifier Status Badge
        self.verifier_badge = _IconBadge("Verifier", self.pill_shell)
        self.verifier_badge.setObjectName("pillVerifierBadge")
        self.verifier_badge.setToolTip("后台 Verifier 策略裁决状态")
        pill_layout.addWidget(self.verifier_badge)

        pill_layout.addWidget(_PillDivider(self.pill_shell))

        def _icon_btn(name: str, obj: str, tip: str, *, checkable: bool = False, w: int = 30) -> QPushButton:
            b = QPushButton("", self.pill_shell)
            b.setObjectName(obj)
            b.setCheckable(checkable)
            b.setToolTip(tip)
            b.setFixedSize(w, 28)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setProperty("icon_name", name)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            return b

        # TTS Mute/Unmute & Speaking Indicator Toggle
        self.tts_btn = _icon_btn("volume", "pillTtsBtn", _tip("语音播报 开 / 关", SHORTCUT_TTS), checkable=True)
        self.tts_btn.setChecked(self._tts_enabled)
        self.tts_btn.toggled.connect(self._on_tts_btn_toggled)
        pill_layout.addWidget(self.tts_btn)

        # Thinking HUD Toggle
        self.hud_btn = _icon_btn("sparkles", "pillHudBtn", _tip("显示 / 隐藏 AI 思考浮窗", SHORTCUT_HUD), checkable=True)
        self.hud_btn.setChecked(self._hud_enabled)
        self.hud_btn.toggled.connect(self._on_hud_btn_toggled)
        pill_layout.addWidget(self.hud_btn)

        # Live Debug Mode Mini-Panel Toggle
        self.debug_btn = _icon_btn(
            "bug",
            "pillDebugBtn",
            _tip("实时调试小面板：查看工具调用、触发机制与落点校准", SHORTCUT_DEBUG),
            checkable=True,
        )
        self.debug_btn.setChecked(bool(getattr(self._config.ui, "show_debug_panel", False)))
        self.debug_btn.toggled.connect(self.debug_panel_toggled.emit)
        pill_layout.addWidget(self.debug_btn)

        # Pause / Resume
        self.pause_btn = _icon_btn("pause", "pillIconBtn", _tip("暂停 / 继续执行", SHORTCUT_PAUSE))
        self.pause_btn.clicked.connect(self._on_pause_clicked)
        pill_layout.addWidget(self.pause_btn)

        # Trace Inspector Toggle
        self.trace_btn = _icon_btn("activity", "pillTraceBtn", _tip("上下文 / Trace 检查器", SHORTCUT_TRACE), checkable=True)
        self.trace_btn.toggled.connect(self.trace_inspector_toggled.emit)
        pill_layout.addWidget(self.trace_btn)

        pill_layout.addWidget(_PillDivider(self.pill_shell))

        # Emergency Stop
        self.stop_btn = QPushButton("急停", self.pill_shell)
        self.stop_btn.setObjectName("pillStopBtn")
        self.stop_btn.setProperty("icon_name", "stop")
        self.stop_btn.setToolTip(
            _tip("紧急停止", _pretty_hotkey(self._config.safety.emergency_hotkey) or "Ctrl+Shift+F12")
        )
        self.stop_btn.setFixedHeight(28)
        self.stop_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.stop_btn.clicked.connect(self.emergency_stop_clicked.emit)
        pill_layout.addWidget(self.stop_btn)

        # Exit Streaming Mode
        self.exit_btn = _icon_btn("log-out", "pillExitBtn", _tip("退出流式模式，返回控制面板", "Ctrl+Alt+S"))
        self.exit_btn.clicked.connect(self.exit_streaming_clicked.emit)
        pill_layout.addWidget(self.exit_btn)

        root.addWidget(self.pill_shell)

        # 2) Expandable Inline Safety Confirmation Drawer
        self.confirm_drawer = _DrawerShellFrame(self._tokens, self._tokens.accent_amber_dot, self)
        self.confirm_drawer.setObjectName("confirmDrawer")
        drawer_layout = QHBoxLayout(self.confirm_drawer)
        drawer_layout.setContentsMargins(16, 10, 14, 12)
        drawer_layout.setSpacing(10)

        self.confirm_icon = QLabel(self.confirm_drawer)
        self.confirm_icon.setFixedSize(20, 20)
        drawer_layout.addWidget(self.confirm_icon, 0, Qt.AlignmentFlag.AlignTop)

        confirm_text_col = QVBoxLayout()
        confirm_text_col.setSpacing(2)
        self.confirm_title = QLabel("高危操作需要确认", self.confirm_drawer)
        self.confirm_detail = QLabel("", self.confirm_drawer)
        self.confirm_detail.setWordWrap(True)
        confirm_text_col.addWidget(self.confirm_title)
        confirm_text_col.addWidget(self.confirm_detail)
        drawer_layout.addLayout(confirm_text_col, 1)

        self.confirm_approve_btn = QPushButton("确认执行", self.confirm_drawer)
        self.confirm_approve_btn.setObjectName("confirmApproveBtn")
        self.confirm_approve_btn.setToolTip(_tip("确认执行该动作", "Ctrl+Enter"))
        self.confirm_approve_btn.setFixedHeight(32)
        self.confirm_approve_btn.clicked.connect(lambda: self._resolve_confirm(True))
        drawer_layout.addWidget(self.confirm_approve_btn)

        self.confirm_reject_btn = QPushButton("取消拦截", self.confirm_drawer)
        self.confirm_reject_btn.setObjectName("confirmRejectBtn")
        self.confirm_reject_btn.setToolTip(_tip("取消并拦截该动作", "Esc"))
        self.confirm_reject_btn.setFixedHeight(32)
        self.confirm_reject_btn.clicked.connect(lambda: self._resolve_confirm(False))
        drawer_layout.addWidget(self.confirm_reject_btn)

        self.confirm_drawer.hide()
        root.addWidget(self.confirm_drawer)

        # 3) Transient Warning / Yield Toast Strip
        self.warning_strip = _DrawerShellFrame(self._tokens, self._tokens.accent_rose_dot, self)
        self.warning_strip.setObjectName("warningStrip")
        warn_layout = QHBoxLayout(self.warning_strip)
        warn_layout.setContentsMargins(14, 6, 14, 8)
        warn_layout.setSpacing(8)
        self.warning_icon = QLabel(self.warning_strip)
        self.warning_icon.setFixedSize(16, 16)
        warn_layout.addWidget(self.warning_icon)
        self.warning_label = QLabel("", self.warning_strip)
        warn_layout.addWidget(self.warning_label, 1)
        self.warning_strip.setToolTip("点击关闭")
        self.warning_strip.setCursor(Qt.CursorShape.PointingHandCursor)
        self.warning_strip.clicked.connect(self._hide_warning_strip)
        self.warning_strip.hide()
        root.addWidget(self.warning_strip)

        self._sync_mode_widgets(focus_text=False)

    # ------------------------------------------------------------------
    # Multi-Theme Live Styling
    # ------------------------------------------------------------------
    def apply_theme_tokens(
        self,
        tokens: ThemeTokens | ThemeId | str,
        *,
        enable_acrylic: bool | None = None,
    ) -> None:
        _ = enable_acrylic  # Layered QPainter frosted glass avoids square HWND blur corners
        t = tokens if isinstance(tokens, ThemeTokens) else get_theme_tokens(tokens)
        self._tokens = t

        self.pill_shell.apply_theme_tokens(t)
        self.confirm_drawer.apply_theme_tokens(t)
        self.warning_strip.apply_theme_tokens(t)
        self.audio_meter.apply_theme_tokens(t)

        btn_bg = "rgba(42, 54, 74, 0.78)" if t.is_dark else "rgba(15, 23, 42, 0.06)"
        btn_bd = "rgba(148, 163, 184, 0.30)" if t.is_dark else "rgba(15, 23, 42, 0.12)"
        btn_hover = "rgba(56, 72, 98, 0.90)" if t.is_dark else "rgba(15, 23, 42, 0.11)"

        self.confirm_title.setStyleSheet(
            f"color: {t.accent_amber}; font-weight: 700; font-size: 13px; background: transparent;"
        )
        self.confirm_detail.setStyleSheet(
            f"color: {t.text_primary}; font-size: 12px; background: transparent;"
        )
        self.warning_label.setStyleSheet(
            f"color: {t.text_primary}; font-size: 12px; font-weight: 600; background: transparent;"
        )

        self.setStyleSheet(
            f"""
            QWidget {{
                background: transparent;
                color: {t.text_primary};
                font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
            }}
            QLabel#pillTicker {{
                color: {t.text_primary};
                font-size: 12px;
                font-weight: 600;
                background: transparent;
            }}
            QLineEdit#pillTextInput {{
                background-color: {t.bg_input};
                color: {t.text_primary};
                border: 1.5px solid {rgba_str(t.accent_primary, 0.72)};
                border-radius: 13px;
                padding: 2px 10px;
                font-size: 12px;
            }}
            QPushButton#pillModeBtn {{
                background-color: {t.accent_primary_soft};
                color: {t.accent_primary};
                border: 1px solid {rgba_str(t.accent_primary, 0.42)};
                border-radius: 14px;
                padding: 2px 10px;
                font-size: 12px;
                font-weight: 700;
            }}
            QPushButton#pillModeBtn:hover {{
                background-color: {rgba_str(t.accent_primary, 0.24)};
            }}
            QPushButton#pillPttBtn {{
                background-color: {rgba_str(t.accent_emerald_dot, 0.16)};
                color: {t.accent_emerald};
                border: 1px solid {rgba_str(t.accent_emerald_dot, 0.46)};
                border-radius: 14px;
                padding: 2px 10px;
                font-size: 12px;
                font-weight: 700;
            }}
            QPushButton#pillPttBtn:pressed {{
                background-color: {t.accent_emerald_dot};
                color: #FFFFFF;
            }}
            QPushButton#pillSendBtn {{
                background-color: {t.accent_primary};
                color: #FFFFFF;
                border: 1px solid {t.accent_primary};
                border-radius: 12px;
                padding: 2px 10px;
                font-size: 12px;
                font-weight: 700;
            }}
            QPushButton#pillIconBtn, QPushButton#pillTraceBtn, QPushButton#pillExitBtn,
            QPushButton#pillTtsBtn, QPushButton#pillHudBtn, QPushButton#pillDebugBtn {{
                background-color: {btn_bg};
                color: {t.text_primary};
                border: 1px solid {btn_bd};
                border-radius: 14px;
                padding: 0px;
                font-size: 12px;
                font-weight: 600;
            }}
            QPushButton#pillIconBtn:hover, QPushButton#pillTraceBtn:hover,
            QPushButton#pillExitBtn:hover, QPushButton#pillTtsBtn:hover,
            QPushButton#pillHudBtn:hover, QPushButton#pillDebugBtn:hover {{
                background-color: {btn_hover};
                border-color: {rgba_str(t.accent_primary, 0.38)};
            }}
            QPushButton#pillIconBtn:pressed, QPushButton#pillTraceBtn:pressed,
            QPushButton#pillExitBtn:pressed, QPushButton#pillTtsBtn:pressed,
            QPushButton#pillHudBtn:pressed, QPushButton#pillDebugBtn:pressed {{
                background-color: {rgba_str(t.accent_primary, 0.22)};
            }}
            QPushButton#pillIconBtn:focus, QPushButton#pillTraceBtn:focus,
            QPushButton#pillExitBtn:focus, QPushButton#pillTtsBtn:focus,
            QPushButton#pillHudBtn:focus, QPushButton#pillDebugBtn:focus {{
                outline: none;
            }}
            QFrame#pillDivider {{
                background-color: {btn_bd};
                border: none;
            }}
            QPushButton#pillTraceBtn:checked, QPushButton#pillHudBtn:checked,
            QPushButton#pillDebugBtn:checked {{
                background-color: {t.accent_primary_soft};
                border-color: {rgba_str(t.accent_primary, 0.55)};
                color: {t.accent_primary};
            }}
            QPushButton#pillTtsBtn:checked {{
                background-color: {rgba_str(t.accent_emerald_dot, 0.16)};
                border-color: {rgba_str(t.accent_emerald_dot, 0.50)};
                color: {t.accent_emerald};
            }}
            QPushButton#pillStopBtn {{
                background-color: {rgba_str(t.accent_rose_dot, 0.14)};
                color: {t.accent_rose};
                border: 1px solid {rgba_str(t.accent_rose_dot, 0.52)};
                border-radius: 14px;
                padding: 2px 11px 2px 8px;
                font-size: 12px;
                font-weight: 700;
            }}
            QPushButton#pillStopBtn:hover {{
                background-color: {rgba_str(t.accent_rose_dot, 0.30)};
                border-color: {t.accent_rose_dot};
            }}
            QPushButton#pillStopBtn:pressed {{
                background-color: {rgba_str(t.accent_rose_dot, 0.46)};
            }}
            QPushButton#confirmApproveBtn {{
                background-color: {rgba_str(t.accent_emerald_dot, 0.18)};
                color: {t.accent_emerald};
                border: 1px solid {t.accent_emerald_dot};
                border-radius: 10px;
                padding: 4px 14px;
                font-weight: 700;
            }}
            QPushButton#confirmApproveBtn:hover {{
                background-color: {t.accent_emerald_dot};
                color: #FFFFFF;
            }}
            QPushButton#confirmRejectBtn {{
                background-color: {rgba_str(t.accent_rose_dot, 0.16)};
                color: {t.accent_rose};
                border: 1px solid {t.accent_rose_dot};
                border-radius: 10px;
                padding: 4px 14px;
                font-weight: 700;
            }}
            QPushButton#confirmRejectBtn:hover {{
                background-color: {t.accent_rose_dot};
                color: #FFFFFF;
            }}
            """
        )
        self.set_verifier_status(self._last_verdict_status)
        self._sync_tts_button_visual()
        self._refresh_icons()
        self._set_ticker_icon(self._last_ticker_icon)
        self._sync_confirm_icons()

    # ------------------------------------------------------------------
    # Geometry, Native Win32 No-Activate, & Capture Exclusion
    # ------------------------------------------------------------------
    def position_top_center(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is not None:
            geom = screen.availableGeometry()
            x = geom.x() + max(0, (geom.width() - self.width()) // 2)
            y = geom.y() + 12
            self.move(x, y)
        self._emit_bottom_anchor()

    def _emit_bottom_anchor(self) -> None:
        self.bottom_anchor_changed.emit(self.y() + self.height() + 6)

    def _sync_height(self) -> None:
        h = self.PILL_HEIGHT + 8
        if not self.confirm_drawer.isHidden():
            h += 74
        if not self.warning_strip.isHidden():
            h += 42
        self.setFixedHeight(h)
        self._emit_bottom_anchor()

    def apply_native_window_flags(self) -> bool:
        """Apply Win32 `WS_EX_NOACTIVATE` (in Voice Mode) and `WDA_EXCLUDEFROMCAPTURE`."""
        if is_offscreen_platform():
            return False
        try:
            hwnd = int(self.winId())
        except Exception:
            return False
        if not hwnd:
            return False
        if self._text_focus_active:
            apply_win32_ex_style(
                hwnd,
                add_bits=WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
                remove_bits=WS_EX_NOACTIVATE,
            )
        else:
            apply_win32_ex_style(
                hwnd,
                add_bits=WS_EX_NOACTIVATE | WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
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
        self.apply_native_window_flags()
        if not is_offscreen_platform():
            if self._fade_anim is not None:
                self._fade_anim.stop()
            self.setWindowOpacity(0.0)
            anim = QPropertyAnimation(self, b"windowOpacity", self)
            anim.setDuration(160)
            anim.setStartValue(0.0)
            anim.setEndValue(1.0)
            self._fade_anim = anim
            anim.start()

    def hideEvent(self, event: QHideEvent) -> None:
        if self._fade_anim is not None:
            self._fade_anim.stop()
        if not is_offscreen_platform():
            self.setWindowOpacity(1.0)
        super().hideEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.position_top_center()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def nativeEvent(self, eventType: object, message: object) -> tuple[bool, int]:
        """Prevent Windows activation on click while in Voice Mode (`MA_NOACTIVATE`)."""
        if (
            sys.platform == "win32"
            and not is_offscreen_platform()
            and not self._text_focus_active
            and eventType in (b"windows_generic_MSG", "windows_generic_MSG")
        ):
            try:
                msg_ptr = int(message)  # type: ignore[arg-type]
                if msg_ptr:
                    msg = _Win32Msg.from_address(msg_ptr)
                    if msg.message == WM_MOUSEACTIVATE:
                        return (True, MA_NOACTIVATE)
            except Exception:
                pass
        return super().nativeEvent(eventType, message)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_active = True
            self._drag_offset_x = int(event.globalPosition().x()) - self.x()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_active and (event.buttons() & Qt.MouseButton.LeftButton):
            new_x = int(event.globalPosition().x()) - self._drag_offset_x
            screen = QApplication.primaryScreen()
            if screen is not None:
                avail = screen.availableGeometry()
                min_x = avail.x()
                max_x = avail.x() + max(0, avail.width() - self.width())
                new_x = max(min_x, min(max_x, new_x))
            self.move(QPoint(new_x, self.y()))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_active = False
        super().mouseReleaseEvent(event)

    # ------------------------------------------------------------------
    # Voice / Direct Text Mode Focus Transition
    # ------------------------------------------------------------------
    def _own_hwnd(self) -> int:
        if is_offscreen_platform():
            return 0
        try:
            return int(self.winId())
        except Exception:
            return 0

    def _sync_mode_widgets(self, *, focus_text: bool) -> None:
        if self._input_mode == InputMode.TEXT:
            self.mode_btn.setText("文本")
            self.center_stack.setCurrentIndex(1)
            if focus_text:
                self.text_input.setFocus()
                self.text_input.selectAll()
        else:
            self.mode_btn.setText("语音")
            self.center_stack.setCurrentIndex(0)
        self._refresh_icons()

    def enter_text_mode(self) -> int:
        """Switch pill to Direct Text Mode, saving prior foreground HWND & enabling focus."""
        fg = int(self._get_fg_hwnd() or 0)
        own = self._own_hwnd()
        if fg and fg != own:
            self._saved_prev_hwnd = fg

        self._input_mode = InputMode.TEXT
        self._text_focus_active = True

        if not is_offscreen_platform():
            hwnd = self._own_hwnd()
            if hwnd:
                apply_win32_ex_style(hwnd, remove_bits=WS_EX_NOACTIVATE)
                self._restore_fg_hwnd(hwnd)
            self.activateWindow()

        self._sync_mode_widgets(focus_text=True)
        self.input_mode_changed.emit(InputMode.TEXT)
        return self._saved_prev_hwnd

    def enter_voice_mode(self, *, restore_focus: bool = True) -> int:
        """Return pill to non-activating Voice Mode and optionally restore prior HWND."""
        prev_hwnd = self._saved_prev_hwnd
        self._input_mode = InputMode.VOICE
        self._text_focus_active = False
        self.text_input.clearFocus()

        if not is_offscreen_platform():
            hwnd = self._own_hwnd()
            if hwnd:
                apply_win32_ex_style(hwnd, add_bits=WS_EX_NOACTIVATE)
        if restore_focus and prev_hwnd:
            self._restore_fg_hwnd(prev_hwnd)

        self._sync_mode_widgets(focus_text=False)
        self.input_mode_changed.emit(InputMode.VOICE)
        return prev_hwnd

    def toggle_input_mode(self) -> None:
        if self._input_mode == InputMode.TEXT:
            self.enter_voice_mode(restore_focus=True)
        else:
            self.enter_text_mode()

    def set_input_mode(self, mode: InputMode) -> None:
        if mode == InputMode.TEXT:
            self.enter_text_mode()
        else:
            self.enter_voice_mode(restore_focus=False)

    def set_push_to_talk_enabled(self, enabled: bool) -> None:
        self.ptt_btn.setVisible(bool(enabled))

    def eventFilter(self, watched: object, event: QEvent) -> bool:
        if watched is self.text_input and event.type() == QEvent.Type.KeyPress:
            key_event = event
            if isinstance(key_event, QKeyEvent):
                if key_event.key() == Qt.Key.Key_Escape:
                    self.cancel_text_input()
                    return True
                if key_event.key() == Qt.Key.Key_Up:
                    self._recall_history(-1)
                    return True
                if key_event.key() == Qt.Key.Key_Down:
                    self._recall_history(1)
                    return True
        return super().eventFilter(watched, event)

    def _recall_history(self, step: int) -> None:
        """Walk previously submitted text commands with Up / Down (shell-style)."""
        if not self._text_history:
            return
        self._history_cursor = max(0, min(len(self._text_history), self._history_cursor + step))
        if self._history_cursor >= len(self._text_history):
            self.text_input.clear()
        else:
            self.text_input.setText(self._text_history[self._history_cursor])
            self.text_input.end(False)

    def cancel_text_input(self) -> None:
        self.text_input.clear()
        self.enter_voice_mode(restore_focus=True)

    def _on_text_return_pressed(self) -> None:
        text = self.text_input.text().strip()
        self.text_input.clear()
        prev_hwnd = self.enter_voice_mode(restore_focus=True)
        if text:
            if not self._text_history or self._text_history[-1] != text:
                self._text_history.append(text)
                del self._text_history[:-30]
            self._history_cursor = len(self._text_history)
            self._set_ticker_base(f"文本指令: {text}", "keyboard")
            self.text_intent_submitted.emit(text, prev_hwnd)

    def _on_ptt_pressed(self) -> None:
        self.ptt_btn.setText("松开发送")
        self.ptt_toggled.emit(True)

    def _on_ptt_released(self) -> None:
        self.ptt_btn.setText("按住说话")
        self.ptt_toggled.emit(False)

    def _on_pause_clicked(self) -> None:
        self._is_paused = not self._is_paused
        self._sync_pause_visual()
        self.pause_toggled.emit(self._is_paused)

    def _sync_pause_visual(self) -> None:
        t = self._tokens
        if self._is_paused:
            set_button_icon(self.pause_btn, "play", t.accent_amber, 15)
            self.pause_btn.setToolTip(_tip("继续执行", SHORTCUT_PAUSE))
        else:
            set_button_icon(self.pause_btn, "pause", t.text_secondary, 15)
            self.pause_btn.setToolTip(_tip("暂停执行", SHORTCUT_PAUSE))

    # ------------------------------------------------------------------
    # Icons, Ticker & Shortcuts
    # ------------------------------------------------------------------
    def _refresh_icons(self) -> None:
        t = self._tokens
        in_text = self._input_mode == InputMode.TEXT
        set_button_icon(self.mode_btn, "keyboard" if in_text else "mic", t.accent_primary, 15)
        set_button_icon(self.ptt_btn, "mic", t.accent_emerald, 15)
        set_button_icon(self.send_text_btn, "send", "#FFFFFF", 13)
        set_button_icon(self.hud_btn, "sparkles", t.text_secondary, 16, on_color=t.accent_primary)
        set_button_icon(self.debug_btn, "bug", t.text_secondary, 16, on_color=t.accent_primary)
        set_button_icon(self.trace_btn, "activity", t.text_secondary, 16, on_color=t.accent_primary)
        set_button_icon(self.exit_btn, "log-out", t.text_secondary, 16)
        set_button_icon(self.stop_btn, "stop", t.accent_rose, 13, stroke=2.4)
        self._sync_pause_visual()
        self._sync_tts_button_visual()

    def _set_ticker_icon(self, name: str) -> None:
        self._last_ticker_icon = name
        self.ticker_icon.setPixmap(icon_pixmap(name, self._tokens.text_secondary, 15, 2.0))

    def _set_ticker_base(self, text: str, icon: str) -> None:
        self._last_ticker_base = text
        self._set_ticker_icon(icon)
        self._refresh_ticker()

    def _sync_confirm_icons(self) -> None:
        t = self._tokens
        self.confirm_icon.setPixmap(icon_pixmap("shield", t.accent_amber, 20, 2.0))
        sev = self._warning_severity_color or t.accent_amber_dot
        self.warning_icon.setPixmap(icon_pixmap(self._warning_icon_name, sev, 16, 2.2))

    def _install_shortcuts(self) -> None:
        """In-app shortcuts (active while streaming pill is visible & an app window is focused)."""

        def bind(keys: str, slot: Callable[[], None], *, app_wide: bool = True) -> QShortcut:
            sc = QShortcut(QKeySequence(keys), self)
            sc.setContext(
                Qt.ShortcutContext.ApplicationShortcut if app_wide else Qt.ShortcutContext.WindowShortcut
            )
            if app_wide:
                sc.activated.connect(lambda fn=slot: fn() if self.isVisible() else None)
            else:
                sc.activated.connect(slot)
            return sc

        self._shortcuts: dict[str, QShortcut] = {
            "mode": bind(SHORTCUT_MODE, self.toggle_input_mode),
            "tts": bind(SHORTCUT_TTS, self.tts_btn.toggle),
            "hud": bind(SHORTCUT_HUD, self.hud_btn.toggle),
            "debug": bind(SHORTCUT_DEBUG, self.debug_btn.toggle),
            "pause": bind(SHORTCUT_PAUSE, self.pause_btn.click),
            "trace": bind(SHORTCUT_TRACE, self.trace_btn.toggle),
            "approve": bind(SHORTCUT_APPROVE, lambda: self._confirm_via_shortcut(True), app_wide=False),
            "reject": bind(SHORTCUT_REJECT, lambda: self._confirm_via_shortcut(False), app_wide=False),
        }

    def _confirm_via_shortcut(self, approved: bool) -> None:
        if self.confirm_drawer.isHidden():
            if not approved and self._text_focus_active:
                self.cancel_text_input()
            return
        self._resolve_confirm(approved)

    # ------------------------------------------------------------------
    # TTS & Thinking HUD Pill Controls
    # ------------------------------------------------------------------
    def _sync_tts_button_visual(self) -> None:
        t = self._tokens
        if not self._tts_enabled:
            set_button_icon(self.tts_btn, "volume-off", t.text_muted, 16, on_color=t.accent_emerald)
            self.tts_btn.setStyleSheet("")
            return
        set_button_icon(self.tts_btn, "volume", t.text_secondary, 16, on_color=t.accent_emerald)
        if self._tts_speaking:
            self.tts_btn.setStyleSheet(
                f"background-color: {rgba_str(t.accent_emerald_dot, 0.30)};"
                f"border: 1px solid {t.accent_emerald_dot}; border-radius: 14px;"
            )
        else:
            self.tts_btn.setStyleSheet("")

    def _on_tts_btn_toggled(self, checked: bool) -> None:
        self._tts_enabled = bool(checked)
        if not self._tts_enabled:
            self._tts_speaking = False
        self._sync_tts_button_visual()
        self.tts_toggled.emit(self._tts_enabled)

    def set_tts_enabled(self, enabled: bool) -> None:
        self._tts_enabled = bool(enabled)
        if not self._tts_enabled:
            self._tts_speaking = False
        self.tts_btn.blockSignals(True)
        self.tts_btn.setChecked(self._tts_enabled)
        self.tts_btn.blockSignals(False)
        self._sync_tts_button_visual()

    def update_tts_state(self, event: TtsStateEvent) -> None:
        self._tts_speaking = bool(event.speaking)
        self._sync_tts_button_visual()
        if event.speaking and event.text:
            self.tts_btn.setToolTip(f"正在播报 ({event.provider}): {event.text}")
        else:
            self.tts_btn.setToolTip(_tip("语音播报 开 / 关", SHORTCUT_TTS))

    def _on_hud_btn_toggled(self, checked: bool) -> None:
        self._hud_enabled = bool(checked)
        self.thinking_hud_toggled.emit(self._hud_enabled)

    def set_hud_enabled(self, enabled: bool) -> None:
        self._hud_enabled = bool(enabled)
        self.hud_btn.blockSignals(True)
        self.hud_btn.setChecked(self._hud_enabled)
        self.hud_btn.blockSignals(False)

    def set_debug_button_checked(self, checked: bool) -> None:
        self.debug_btn.blockSignals(True)
        self.debug_btn.setChecked(bool(checked))
        self.debug_btn.blockSignals(False)

    # ------------------------------------------------------------------
    # Live Telemetry / Event Slots
    # ------------------------------------------------------------------
    def _refresh_ticker(self) -> None:
        parts = [self._last_ticker_base]
        if self._last_latency_ms > 0:
            parts.append(f"{self._last_latency_ms:.0f}ms")
        if self._last_kv_ratio is not None:
            parts.append(f"KV {self._last_kv_ratio * 100.0:.0f}%")
        full_text = " · ".join(parts)
        if len(full_text) > 60:
            full_text = full_text[:59] + "…"
        self.ticker_label.setText(full_text)
        self.ticker_label.setToolTip(" · ".join(parts))

    def update_state(self, event: StateChangedEvent) -> None:
        self._state = event.state
        label, hex_color, _ = state_visual(event.state, self._tokens)
        self.pill_shell.set_border_color(hex_color)
        self.audio_meter.set_accent(hex_color)

        self._is_paused = event.state == EngineState.PAUSED_BY_USER
        self._sync_pause_visual()

        detail = event.detail.strip()
        self._last_ticker_base = f"{label}: {detail}" if detail else label
        self._set_ticker_icon(_STATE_ICON.get(event.state, "mic"))
        self._refresh_ticker()

        if event.state != EngineState.AWAITING_CONFIRM and not self.confirm_drawer.isHidden():
            self.hide_confirm_drawer()

    def update_thinking(self, event: ThinkingUpdateEvent) -> None:
        headline = event.snapshot.headline.strip()
        if headline:
            self._set_ticker_base(headline, "sparkles")

    def update_audio_level(self, event: AudioLevelEvent) -> None:
        self.audio_meter.set_level(event.rms_norm, event.is_speech)

    def update_transcript(self, event: TranscriptEvent) -> None:
        if event.rtt_ms > 0:
            self._last_latency_ms = event.rtt_ms
        text = event.text.strip()
        self._set_ticker_base(text if event.is_final else f"{text}…", "mic" if event.is_final else "list")

    def update_action(self, event: ActionDispatchedEvent) -> None:
        desc = event.action.label or event.action.op
        if event.result.dry_run:
            desc = f"[Dry-Run] {desc}"
        self._set_ticker_base(desc, "zap")

    def update_verifier(self, event: VerifierUpdateEvent) -> None:
        if event.verdict is None:
            return
        self.set_verifier_status(
            event.verdict.status,
            event.verdict.plan_summary or event.verdict.risk_reason,
        )

    def set_verifier_status(self, status: VerdictStatus | None, tooltip: str = "") -> None:
        self._last_verdict_status = status
        text, hex_color = verdict_visual(status, self._tokens)
        self.verifier_badge.set_visual(
            text, hex_color, verdict_icon_name(status), is_dark=self._tokens.is_dark
        )
        if tooltip:
            self.verifier_badge.setToolTip(tooltip)

    def update_trace_kpis(self, event: TraceRecordedEvent) -> None:
        kpis: SessionKPIs = event.kpis
        if kpis.last_first_action_ms > 0:
            self._last_latency_ms = kpis.last_first_action_ms
        elif kpis.last_fast_ttft_ms > 0:
            self._last_latency_ms = kpis.last_fast_ttft_ms
        elif event.event.latency_ms > 0:
            self._last_latency_ms = event.event.latency_ms

        if (kpis.total_cache_hit_tokens + kpis.total_cache_miss_tokens) > 0 or kpis.total_prompt_tokens > 0:
            self._last_kv_ratio = kpis.cache_hit_ratio
        self._refresh_ticker()

    # ------------------------------------------------------------------
    # Inline Safety Confirmation Drawer & Warning Toast
    # ------------------------------------------------------------------
    def show_confirm_request(self, event: ConfirmRequestEvent) -> None:
        self._pending_confirm = event
        action_desc = event.action.label or event.action.op
        self.confirm_title.setText(f"高危操作确认 · {event.action.op}")
        detail = f"动作: {action_desc}  |  原因: {event.reason}" if event.reason else f"动作: {action_desc}"
        self.confirm_detail.setText(detail)
        self.confirm_drawer.set_accent_color(self._tokens.accent_amber_dot)
        self.confirm_drawer.show()
        self.pill_shell.set_border_color(self._tokens.accent_amber_dot)
        self._sync_height()

    def hide_confirm_drawer(self) -> None:
        self._pending_confirm = None
        self.confirm_drawer.hide()
        self._sync_height()

    def _resolve_confirm(self, approved: bool) -> None:
        self.hide_confirm_drawer()
        self.confirm_decision.emit(approved)

    def show_warning_banner(self, event: WarningBannerEvent) -> None:
        color_map = {
            "info": self._tokens.accent_primary,
            "warning": self._tokens.accent_amber_dot,
            "error": self._tokens.accent_rose_dot,
        }
        accent = color_map.get(event.severity, self._tokens.accent_amber_dot)
        self._warning_severity_color = accent
        self._warning_icon_name = {"info": "info", "error": "x-circle"}.get(event.severity, "alert")
        self._sync_confirm_icons()
        self.warning_strip.set_accent_color(accent)
        self.warning_label.setText(event.message)
        self.warning_strip.show()
        self._sync_height()
        self._warning_timer.start()

    def show_user_yield(self, event: UserYieldEvent) -> None:
        msg = f"检测到人工接管 ({event.reason})，已自动暂停执行"
        self._warning_icon_name = "hand"
        self.show_warning_banner(WarningBannerEvent(message=msg, severity="warning"))
        self._warning_icon_name = "hand"
        self._sync_confirm_icons()

    def _hide_warning_strip(self) -> None:
        self.warning_strip.hide()
        self._sync_height()

    def set_trace_button_checked(self, checked: bool) -> None:
        self.trace_btn.blockSignals(True)
        self.trace_btn.setChecked(bool(checked))
        self.trace_btn.blockSignals(False)
