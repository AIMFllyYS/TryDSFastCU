"""Settings-First iOS Light Glassmorphism Control Hub (`MainWindow`) with System Tray.

Features:
- **iOS Light Glassmorphism (`ios_light_glass`)** as DEFAULT theme with instant live switching
  across 4 curated themes (`ios_light_glass`, `ios_dark_glass`, `sky_mint_glass`, `warm_ivory_glass`)
  plus Windows 11 native DWM Acrylic backdrop toggle (`enable_acrylic_blur`).
- Bespoke iOS Glass Component Kit (`GlassCard`, `IosToggleSwitch`, `ThemeSwatchCard`,
  `GlassVolumeBar`, `StatusPillChip`).
- Exact window title `"TryDeepSeekFastComputerUse"` (matching `SingleInstanceGuard`).
- Tab 0 (`核心设置`, DEFAULT), Tab 1 (`一键体检诊断`), Tab 2 (`历史会话复盘`) — all glyphs are inline SVG
  (`ui/icons.py`); rarely-used options are folded into `CollapsibleSection`s to keep density low.
- Window shortcuts: Ctrl+Alt+S streaming, Ctrl+1/2/3 tabs, Alt+1..5 settings categories,
  Ctrl+S save settings, Ctrl+D run diagnostics, Ctrl+T Trace inspector, Ctrl+Shift+D Dry-Run.
- Coordinates `FloatingTopBar`, `ThinkingGlassHud`, `AnnotationOverlay`, `TraceInspectorWindow`,
  `ThemeManager`, `QtEventBridge`, `AsyncEngineThread`, and `QSystemTrayIcon`.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QAction, QCloseEvent, QKeySequence, QShortcut, QShowEvent
from PySide6.QtWidgets import (
    QApplication,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from ..core.config import (
    AppConfig,
    get_api_key,
    save_api_key_to_dotenv,
    save_app_config,
)
from ..core.display import DisplayGeometry, probe_display_geometry
from ..core.events import (
    AudioLevelEvent,
    EventBus,
    StateChangedEvent,
    WarningBannerEvent,
)
from ..core.interfaces import OrchestratorProtocol
from ..core.models import (
    CollageMode,
    DiagnosticCheckResult,
    DiagnosticsReport,
    InputMode,
    ThemeId,
)
from ..core.runtime_paths import (
    get_app_base_dir,
    get_default_dotenv_path,
    open_directory_in_explorer,
    relaunch_as_admin,
    resolve_writable_base_dir,
)
from .bridge import AsyncEngineThread, QtEventBridge, is_offscreen_platform
from .debug_panel import DebugMiniPanel
from .dwm_glass import apply_dwm_glass, hex_to_rgb
from .floating_bar import FloatingTopBar
from .icon import create_app_icon, render_app_pixmap
from .icons import icon_pixmap, set_button_icon
from .overlay_canvas import AnnotationOverlay
from .theme import (
    THEME_ORDER,
    THEMES,
    ThemeManager,
    ThemeTokens,
    apply_theme,
    get_theme_tokens,
    rgba_str,
    state_visual,
)
from .thinking_hud import ThinkingGlassHud
from .trace_inspector import TraceInspectorWindow
from .widgets import (
    CollapsibleSection,
    GlassCard,
    GlassComboBox,
    GlassSpinBox,
    GlassVolumeBar,
    IosGlassSelect,
    IosSegmentedMenu,
    IosToggleSwitch,
    KeyCombo,
    NoWheelSlider,
    StatusPillChip,
    ThemeSwatchCard,
)

logger = logging.getLogger(__name__)

WINDOW_TITLE = "TryDeepSeekFastComputerUse"

TAB_SETTINGS = 0
TAB_DIAGNOSTICS = 1
TAB_SESSIONS = 2

_TAB_NAME_TO_INDEX: dict[str, int] = {
    "settings": TAB_SETTINGS,
    "diagnostics": TAB_DIAGNOSTICS,
    "sessions": TAB_SESSIONS,
}

COLLAGE_STRATEGY_OPTIONS: tuple[tuple[CollageMode, str, str], ...] = (
    (
        CollageMode.HYBRID_DELTA_BURST,
        "Hybrid Delta+Burst 推荐最快",
        "每步发送 1280px 清晰单帧用于精准定位，仅在动作后屏幕出现连续过渡变化时附带 1536×864 爆发拼图；兼顾极速响应与高 KV 缓存命中率。",
    ),
    (
        CollageMode.SINGLE_DELTA_ONLY,
        "Single Delta 最低Token",
        "每步仅发送当前单张 1280px 增量截图，Token 消耗最低，适合静态界面或极速单步点击任务。",
    ),
    (
        CollageMode.CUMULATIVE_1_TO_9_APPEND,
        "Cumulative 1..9 拼图模式",
        "将近期 1~9 帧按时间戳拼接为九宫格图发送给模型，便于完整回溯多阶段界面变化。",
    ),
)

TTS_PROVIDER_OPTIONS: tuple[tuple[str, str], ...] = (
    ("auto", "自动优选: 极速本地反馈 (~15ms) + DeepSeek 云端语音"),
    ("deepseek", "DeepSeek 原生流式语音 (/v1/tools/tts · 零依赖)"),
    ("windows_local", "Windows 极速本地语音 (~20ms · 零网络)"),
    ("edge", "Edge Neural 语音 (需可选安装 edge-tts)"),
)

TTS_VOICE_PRESETS: tuple[tuple[str, str], ...] = (
    ("", "默认自动 (DeepSeek: stella / 本地: Yaoyao)"),
    ("stella", "stella — DeepSeek 温柔女声"),
    ("tide", "tide — DeepSeek 清朗男声"),
    ("Yaoyao", "Yaoyao — Windows 11 中文女声 (~20ms)"),
    ("Kangkang", "Kangkang — Windows 11 中文男声 (~20ms)"),
)

HUD_POSITION_OPTIONS: tuple[tuple[str, str], ...] = (
    ("top_center", "顶部居中（悬浮条下方 · 推荐）"),
    ("top_right", "屏幕右上角"),
    ("bottom_right", "屏幕右下角"),
)


class _DiagnosticCard(QFrame):
    """Single frosted subsystem health card inside the Diagnostics grid."""

    def __init__(
        self,
        title: str,
        subtitle: str,
        *,
        with_meter: bool = False,
        tokens: ThemeTokens | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setProperty("card", True)
        self._tokens = tokens or get_theme_tokens(ThemeId.IOS_LIGHT_GLASS)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 13, 16, 13)
        lay.setSpacing(6)

        top = QHBoxLayout()
        self.title_lbl = QLabel(title, self)
        self.title_lbl.setProperty("role", "section")
        top.addWidget(self.title_lbl, 1)

        self.status_badge = StatusPillChip("待检测", "idle", self, tokens=self._tokens)
        top.addWidget(self.status_badge)
        lay.addLayout(top)

        self.metric_lbl = QLabel("—", self)
        self.metric_lbl.setProperty("role", "kpiValue")
        lay.addWidget(self.metric_lbl)

        self.detail_lbl = QLabel(subtitle, self)
        self.detail_lbl.setProperty("role", "muted")
        self.detail_lbl.setWordWrap(True)
        lay.addWidget(self.detail_lbl)

        self.meter: GlassVolumeBar | None = None
        if with_meter:
            self.meter = GlassVolumeBar(self, tokens=self._tokens)
            lay.addWidget(self.meter)

    def apply_theme_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.status_badge.apply_theme_tokens(tokens)
        if self.meter is not None:
            self.meter.apply_theme_tokens(tokens)

    def set_result(self, check: DiagnosticCheckResult) -> None:
        badge_key = "listening" if check.ok else "danger"
        self.status_badge.set_status("正常" if check.ok else "异常", badge_key, "check" if check.ok else "x")
        if check.latency_ms > 0:
            self.metric_lbl.setText(f"{check.latency_ms:.1f} ms")
        else:
            self.metric_lbl.setText("就绪" if check.ok else "未就绪")
        if check.detail:
            self.detail_lbl.setText(check.detail)

    def set_level(self, rms_norm: float, is_speech: bool) -> None:
        if self.meter is None:
            return
        pct = max(0, min(100, int(round(rms_norm * 100.0))))
        self.meter.setValue(pct)
        if is_speech:
            self.detail_lbl.setText(f"检测到人声输入 · 音量 {pct}%")


class MainWindow(QMainWindow):
    """Primary desktop Settings-First iOS Glassmorphism Control Hub with System Tray."""

    config_updated = Signal(object)  # AppConfig
    api_key_saved = Signal(str)
    dry_run_changed = Signal(bool)
    tts_enabled_changed = Signal(bool)
    theme_changed = Signal(object)  # ThemeId
    display_geometry_refreshed = Signal(object)  # DisplayGeometry
    streaming_state_changed = Signal(bool)
    diagnostics_completed = Signal(object)  # DiagnosticsReport
    quit_requested = Signal()

    def __init__(
        self,
        config: AppConfig,
        event_bus: EventBus,
        orchestrator: OrchestratorProtocol | None = None,
        *,
        bridge: QtEventBridge | None = None,
        async_thread: AsyncEngineThread | None = None,
        theme_manager: ThemeManager | None = None,
        floating_bar: FloatingTopBar | None = None,
        thinking_hud: ThinkingGlassHud | None = None,
        debug_panel: DebugMiniPanel | None = None,
        overlay: AnnotationOverlay | None = None,
        trace_inspector: TraceInspectorWindow | None = None,
        audio_devices_provider: Callable[[], list[dict[str, Any]]] | None = None,
        display_geometry_provider: Callable[[], DisplayGeometry] | None = None,
        is_elevated_provider: Callable[[], bool] | None = None,
        open_dir_fn: Callable[[Path], bool] | None = None,
        relaunch_as_admin_fn: Callable[[], bool] | None = None,
        tray_available_override: bool | None = None,
        env_path: Path | None = None,
        config_path: Path | None = None,
        sessions_dir: Path | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._config = config.model_copy(deep=True)
        self._event_bus = event_bus
        self._orchestrator = orchestrator
        self._audio_devices_provider = audio_devices_provider
        self._display_geometry_provider = display_geometry_provider or probe_display_geometry
        self._is_elevated_provider = is_elevated_provider
        self._open_dir_fn = open_dir_fn or open_directory_in_explorer
        self._relaunch_as_admin_fn = relaunch_as_admin_fn or relaunch_as_admin
        self._tray_available_override = tray_available_override
        self._env_path = env_path
        self._config_path = config_path
        self._sessions_dir = (
            Path(sessions_dir)
            if sessions_dir is not None
            else (self._config.resolve_data_dir() / "sessions")
        )

        self._owns_bridge = bridge is None
        self._bridge = bridge if bridge is not None else QtEventBridge(event_bus, self)
        self._owns_async_thread = async_thread is None
        self._async_thread = async_thread if async_thread is not None else AsyncEngineThread()
        self._theme_manager = (
            theme_manager
            if theme_manager is not None
            else ThemeManager(
                self._config.ui.theme_id,
                enable_acrylic=self._config.ui.enable_acrylic_blur,
                parent=self,
            )
        )
        self._tokens: ThemeTokens = self._theme_manager.tokens
        self._enable_acrylic: bool = bool(self._config.ui.enable_acrylic_blur)

        self._floating_bar = floating_bar if floating_bar is not None else FloatingTopBar(self._config)
        self._thinking_hud = thinking_hud if thinking_hud is not None else ThinkingGlassHud(self._config)
        self._debug_panel = debug_panel if debug_panel is not None else DebugMiniPanel(self._config)
        self._overlay = overlay if overlay is not None else AnnotationOverlay(self._config)
        self._trace_inspector = (
            trace_inspector if trace_inspector is not None else TraceInspectorWindow(self._config)
        )

        self._is_streaming_mode: bool = False
        self._force_quit: bool = False
        self._last_report: DiagnosticsReport | None = None
        self._is_elevated: bool = self._detect_elevated()
        _, self._is_portable_mode = self._detect_storage_mode()
        self._display_geometry: DisplayGeometry = self._probe_display_safe()
        self._mic_available: bool = False
        self._tray_icon: QSystemTrayIcon | None = None
        self._toggle_widgets: list[IosToggleSwitch] = []
        self._status_chips: list[StatusPillChip] = []
        self._themed_inputs: list[IosGlassSelect | GlassComboBox | GlassSpinBox] = []
        self._theme_swatches: dict[ThemeId, ThemeSwatchCard] = {}
        self._cards: list[GlassCard] = []
        self._sections: list[CollapsibleSection] = []
        self._key_combos: list[KeyCombo] = []

        self.setWindowTitle(WINDOW_TITLE)
        self.setWindowIcon(create_app_icon())
        self.resize(1180, 780)
        self.setMinimumSize(980, 640)

        self._build_ui()
        self._build_tray()
        self._wire_signals()

        # Register all 6 UI surfaces on ThemeManager for synchronized live multi-theme switching
        for surface in (
            self,
            self._floating_bar,
            self._thinking_hud,
            self._debug_panel,
            self._overlay,
            self._trace_inspector,
        ):
            self._theme_manager.register_window(surface)

        self.load_config_into_form(self._config)
        self._refresh_status_chips()
        self.refresh_sessions()

        initial_tab = _TAB_NAME_TO_INDEX.get(
            str(getattr(self._config.ui, "default_tab", "settings")).strip().lower(),
            TAB_SETTINGS,
        )
        self.select_tab(initial_tab)
        self._refresh_icons()

    # ------------------------------------------------------------------
    # Environment Probes (100% Non-Intrusive)
    # ------------------------------------------------------------------
    def _detect_elevated(self) -> bool:
        if self._is_elevated_provider is None:
            return False
        try:
            return bool(self._is_elevated_provider())
        except Exception:
            return False

    @staticmethod
    def _detect_storage_mode() -> tuple[Path, bool]:
        try:
            return resolve_writable_base_dir()
        except Exception:
            return (get_app_base_dir(), True)

    def _probe_display_safe(self) -> DisplayGeometry:
        try:
            return self._display_geometry_provider()
        except Exception:
            logger.debug("Display geometry probe failed; using default 1920x1080", exc_info=True)
            return DisplayGeometry(width=1920, height=1080, dpi_scale=1.0, refresh_hz=60)

    @property
    def display_geometry(self) -> DisplayGeometry:
        return self._display_geometry

    def _effective_dotenv_path(self) -> Path:
        if self._env_path is not None:
            return self._env_path
        return get_default_dotenv_path()

    # ------------------------------------------------------------------
    # Public Properties
    # ------------------------------------------------------------------
    @property
    def config(self) -> AppConfig:
        return self._config

    @property
    def tokens(self) -> ThemeTokens:
        return self._tokens

    @property
    def theme_manager(self) -> ThemeManager:
        return self._theme_manager

    @property
    def is_streaming_mode(self) -> bool:
        return self._is_streaming_mode

    @property
    def is_force_quit(self) -> bool:
        return self._force_quit

    @property
    def floating_bar(self) -> FloatingTopBar:
        return self._floating_bar

    @property
    def thinking_hud(self) -> ThinkingGlassHud:
        return self._thinking_hud

    @property
    def debug_panel(self) -> DebugMiniPanel:
        return self._debug_panel

    @property
    def overlay(self) -> AnnotationOverlay:
        return self._overlay

    @property
    def trace_inspector(self) -> TraceInspectorWindow:
        return self._trace_inspector

    @property
    def bridge(self) -> QtEventBridge:
        return self._bridge

    @property
    def async_thread(self) -> AsyncEngineThread:
        return self._async_thread

    @property
    def tray_icon(self) -> QSystemTrayIcon | None:
        return self._tray_icon

    # ------------------------------------------------------------------
    # Live Multi-Theme & DWM Acrylic Application
    # ------------------------------------------------------------------
    def apply_theme_tokens(
        self,
        tokens: ThemeTokens | ThemeId | str,
        *,
        enable_acrylic: bool | None = None,
    ) -> None:
        t = tokens if isinstance(tokens, ThemeTokens) else get_theme_tokens(tokens)
        self._tokens = t
        if enable_acrylic is not None:
            self._enable_acrylic = bool(enable_acrylic)

        apply_theme(self, t)
        for sw in self._toggle_widgets:
            sw.apply_theme_tokens(t)
        for chip in self._status_chips:
            chip.apply_theme_tokens(t)
        for ctrl in self._themed_inputs:
            ctrl.apply_theme_tokens(t)
        for swatch in self._theme_swatches.values():
            swatch.apply_theme_tokens(t)
            swatch.blockSignals(True)
            swatch.setChecked(swatch.theme_id == t.theme_id)
            swatch.blockSignals(False)
        if hasattr(self, "settings_mic_meter"):
            self.settings_mic_meter.apply_theme_tokens(t)
        if hasattr(self, "settings_category_menu"):
            self.settings_category_menu.apply_theme_tokens(t)
        self._apply_onboarding_banner_style(t)
        self._refresh_icons()
        for card in self._cards:
            card.apply_theme_tokens(t)
        for section in self._sections:
            section.apply_theme_tokens(t)
        for kc in self._key_combos:
            kc.apply_theme_tokens(t)
        for card in getattr(self, "diag_cards", {}).values():
            card.apply_theme_tokens(t)

        if not is_offscreen_platform():
            try:
                hwnd = int(self.winId())
                if hwnd:
                    apply_dwm_glass(
                        hwnd,
                        dark=t.is_dark,
                        enable_acrylic=self._enable_acrylic,
                        rounded=True,
                        border_rgb=t.dwm_border_rgb,
                        caption_rgb=hex_to_rgb(t.bg_canvas_mid),
                        text_rgb=hex_to_rgb(t.text_primary),
                    )
            except Exception:
                pass

    def _refresh_icons(self) -> None:
        """Re-tint every SVG icon in the window from the active theme tokens."""
        t = self._tokens
        for btn in getattr(self, "_nav_buttons", []):
            name = str(btn.property("icon_name") or "")
            if name:
                set_button_icon(btn, name, t.text_secondary, 18, on_color=t.accent_primary)
        if hasattr(self, "dry_run_btn"):
            set_button_icon(self.dry_run_btn, "flask", t.text_secondary, 14, on_color=t.accent_amber)
            set_button_icon(self.header_diag_btn, "activity", t.text_secondary, 15)
            set_button_icon(self.open_trace_btn, "list", t.text_secondary, 15)
            self._sync_cta_icon()
        icon_map = (
            ("toggle_key_vis_btn", "eye", "eye-off", t.text_secondary),
            ("save_key_btn", "save", None, t.accent_emerald),
            ("refresh_display_hw_btn", "refresh", None, t.accent_primary),
            ("open_data_dir_btn", "folder", None, t.text_secondary),
            ("relaunch_admin_btn", "shield-check", None, t.text_secondary),
            ("reset_defaults_btn", "reset", None, t.text_secondary),
            ("save_settings_btn", "save", None, t.accent_primary),
            ("run_diagnostics_btn", "play", None, t.accent_emerald),
            ("refresh_sessions_btn", "refresh", None, t.text_secondary),
            ("open_session_btn", "history", None, t.accent_primary),
            ("onboarding_focus_key_btn", "key", None, t.accent_primary),
        )
        for attr, name, on_name, color in icon_map:
            btn = getattr(self, attr, None)
            if btn is not None:
                set_button_icon(btn, name, color, 15, on_name=on_name, on_color=color if on_name else None)
        if hasattr(self, "onboarding_icon_lbl"):
            self.onboarding_icon_lbl.setPixmap(icon_pixmap("info", t.accent_primary, 20, 2.0))

    def _sync_cta_icon(self) -> None:
        if hasattr(self, "launch_streaming_btn"):
            name = "power" if self._is_streaming_mode else "play"
            set_button_icon(self.launch_streaming_btn, name, "#FFFFFF", 16, stroke=2.2)

    def select_theme(self, theme_id: ThemeId | str) -> ThemeTokens:
        """Switch theme LIVE across all windows and sync config state."""
        tokens = self._theme_manager.set_theme(theme_id, enable_acrylic=self._enable_acrylic)
        self._config.ui.theme_id = tokens.theme_id
        self._config.ui.theme = "dark" if tokens.is_dark else "light"
        self.theme_changed.emit(tokens.theme_id)
        return tokens

    def _on_acrylic_toggled(self, enabled: bool) -> None:
        self._enable_acrylic = bool(enabled)
        self._config.ui.enable_acrylic_blur = self._enable_acrylic
        self._theme_manager.set_acrylic_enabled(self._enable_acrylic)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if not is_offscreen_platform():
            try:
                hwnd = int(self.winId())
                if hwnd:
                    apply_dwm_glass(
                        hwnd,
                        dark=self._tokens.is_dark,
                        enable_acrylic=self._enable_acrylic,
                        rounded=True,
                        border_rgb=self._tokens.dwm_border_rgb,
                        caption_rgb=hex_to_rgb(self._tokens.bg_canvas_mid),
                        text_rgb=hex_to_rgb(self._tokens.text_primary),
                    )
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Helper Factories
    # ------------------------------------------------------------------
    def _make_toggle(self, text: str, parent: QWidget) -> IosToggleSwitch:
        sw = IosToggleSwitch(text, parent, tokens=self._tokens)
        self._toggle_widgets.append(sw)
        return sw

    def _make_chip(
        self,
        text: str,
        badge_key: str,
        parent: QWidget,
        *,
        icon: str | None = None,
    ) -> StatusPillChip:
        chip = StatusPillChip(text, badge_key, parent, tokens=self._tokens, icon=icon)
        self._status_chips.append(chip)
        return chip

    def _make_select(self, parent: QWidget) -> IosGlassSelect:
        sel = IosGlassSelect(parent, tokens=self._tokens)
        self._themed_inputs.append(sel)
        return sel

    def _make_combo(self, parent: QWidget) -> IosGlassSelect:
        return self._make_select(parent)

    def _make_spin(self, parent: QWidget) -> GlassSpinBox:
        sp = GlassSpinBox(parent, tokens=self._tokens)
        self._themed_inputs.append(sp)
        return sp

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        central = QWidget(self)
        central.setObjectName("centralCanvas")
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # 1) Pinned Frosted Top Header Bar
        header_frame = QFrame(central)
        header_frame.setObjectName("headerBar")
        header_frame.setFixedHeight(76)
        h_lay = QHBoxLayout(header_frame)
        h_lay.setContentsMargins(20, 8, 20, 8)
        h_lay.setSpacing(10)

        self.brand_icon_lbl = QLabel(header_frame)
        self.brand_icon_lbl.setFixedSize(40, 40)
        self.brand_icon_lbl.setPixmap(render_app_pixmap(40))
        h_lay.addWidget(self.brand_icon_lbl)

        brand_col = QVBoxLayout()
        brand_col.setSpacing(5)
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        self.brand_title = QLabel(WINDOW_TITLE, header_frame)
        self.brand_title.setProperty("role", "title")
        title_row.addWidget(self.brand_title)

        self.status_chip = self._make_chip("空闲待命", "idle", header_frame)
        title_row.addWidget(self.status_chip)
        title_row.addStretch(1)
        brand_col.addLayout(title_row)

        # Readiness chips only (API Key / Mic / TTS / risky). Environment info (privilege,
        # storage mode) lives quietly in the sidebar footer to keep the header calm.
        chips_row = QHBoxLayout()
        chips_row.setSpacing(6)
        self.api_key_chip = self._make_chip("API Key", "danger", header_frame, icon="x")
        self.mic_status_chip = self._make_chip("麦克风", "warn", header_frame, icon="x")
        self.tts_status_chip = self._make_chip("TTS 播报", "listening", header_frame, icon="check")
        self.privilege_chip = self._make_chip("普通权限", "idle", self, icon="shield")
        self.storage_mode_chip = self._make_chip("便携模式", "active", self, icon="hard-drive")
        self.risky_mode_chip = self._make_chip("全权限放行", "warn", header_frame, icon="alert")
        self.risky_mode_chip.setToolTip("已开启「允许全部风险操作」，所有高危指令将直接执行不弹窗")
        self.risky_mode_chip.setVisible(bool(self._config.safety.allow_all_risky_actions))

        for chip in (
            self.api_key_chip,
            self.mic_status_chip,
            self.tts_status_chip,
            self.risky_mode_chip,
        ):
            chips_row.addWidget(chip)
        chips_row.addStretch(1)
        brand_col.addLayout(chips_row)
        h_lay.addLayout(brand_col, 1)

        # Dry-Run Simulation Pill Toggle
        self.dry_run_btn = QPushButton("Dry-Run · 关", header_frame)
        self.dry_run_btn.setProperty("pill", True)
        self.dry_run_btn.setCheckable(True)
        self.dry_run_btn.setChecked(bool(self._config.safety.dry_run))
        self.dry_run_btn.setToolTip("模拟运行：仅截屏、推理与记录轨迹，绝不发送真实键鼠输入  (Ctrl+Shift+D)")
        self.dry_run_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.dry_run_btn.toggled.connect(self._on_dry_run_toggled)
        self._sync_dry_run_button_text(bool(self._config.safety.dry_run))
        h_lay.addWidget(self.dry_run_btn)

        # Quick One-Click Diagnostics Button (quiet secondary)
        self.header_diag_btn = QPushButton("体检", header_frame)
        self.header_diag_btn.setToolTip("切换至体检页并运行非侵入式全链路自检  (Ctrl+D)")
        self.header_diag_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.header_diag_btn.clicked.connect(self.open_and_run_diagnostics)
        h_lay.addWidget(self.header_diag_btn)

        # Open Trace Inspector Button (quiet secondary)
        self.open_trace_btn = QPushButton("Trace", header_frame)
        self.open_trace_btn.setToolTip("打开上下文与 Trace 检查器  (Ctrl+T)")
        self.open_trace_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_trace_btn.clicked.connect(self.show_trace_inspector)
        h_lay.addWidget(self.open_trace_btn)

        # Prominent Primary CTA (the only filled control in the header)
        self.launch_streaming_btn = QPushButton("开启流式模式", header_frame)
        self.launch_streaming_btn.setObjectName("primaryCta")
        self.launch_streaming_btn.setToolTip("开启 / 退出流式控屏模式  (Ctrl+Alt+S)")
        self.launch_streaming_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.launch_streaming_btn.clicked.connect(self.toggle_streaming_mode)
        h_lay.addWidget(self.launch_streaming_btn)

        outer.addWidget(header_frame)

        # 2) Body: Left Translucent Sidebar + Right Content Stack
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        sidebar = QFrame(central)
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(208)
        side_lay = QVBoxLayout(sidebar)
        side_lay.setContentsMargins(12, 16, 12, 14)
        side_lay.setSpacing(4)

        self._nav_buttons: list[QPushButton] = []
        for idx, (label, tip, icon_name) in enumerate(
            (
                ("核心设置", "外观主题、API 凭据、思考浮窗与 TTS、视觉策略与安全护栏  (Ctrl+1)", "sliders"),
                ("体检诊断", "非侵入式系统就绪检测与延迟面板  (Ctrl+2)", "activity"),
                ("历史会话", "浏览并回放 data/sessions/* 录制记录  (Ctrl+3)", "history"),
            )
        ):
            btn = QPushButton(label, sidebar)
            btn.setProperty("nav", True)
            btn.setProperty("icon_name", icon_name)
            btn.setCheckable(True)
            btn.setChecked(idx == TAB_SETTINGS)
            btn.setToolTip(tip)
            btn.setIconSize(QSize(18, 18))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, i=idx: self.select_tab(i))
            self._nav_buttons.append(btn)
            side_lay.addWidget(btn)

        side_lay.addStretch(1)

        # Compact keycap cheat-sheet (replaces the old bullet-list card)
        self.hotkey_panel = QFrame(sidebar)
        self.hotkey_panel.setObjectName("hotkeyPanel")
        hk_lay = QVBoxLayout(self.hotkey_panel)
        hk_lay.setContentsMargins(6, 4, 6, 4)
        hk_lay.setSpacing(7)
        hk_title = QLabel("快捷键", self.hotkey_panel)
        hk_title.setProperty("role", "kpiLabel")
        hk_lay.addWidget(hk_title)
        self._key_combos: list[KeyCombo] = []
        for desc, combo in (
            ("开启 / 退出流式", "Ctrl+Alt+S"),
            ("全局急停", "Ctrl+Shift+F12"),
            ("备用急停", "Alt+Shift+Esc"),
        ):
            row = QVBoxLayout()
            row.setSpacing(3)
            d_lbl = QLabel(desc, self.hotkey_panel)
            d_lbl.setProperty("role", "muted")
            d_lbl.setStyleSheet("font-size: 11px;")
            kc = KeyCombo(combo, self.hotkey_panel, tokens=self._tokens)
            self._key_combos.append(kc)
            row.addWidget(d_lbl)
            row.addWidget(kc)
            hk_lay.addLayout(row)
        hk_foot = QLabel("双击 Esc 或甩动鼠标可立即人工接管", self.hotkey_panel)
        hk_foot.setProperty("role", "muted")
        hk_foot.setWordWrap(True)
        hk_foot.setStyleSheet("font-size: 11px;")
        hk_lay.addWidget(hk_foot)
        side_lay.addWidget(self.hotkey_panel)

        env_row = QHBoxLayout()
        env_row.setSpacing(5)
        env_row.setContentsMargins(4, 6, 0, 0)
        for chip in (self.privilege_chip, self.storage_mode_chip):
            chip.setParent(sidebar)
            env_row.addWidget(chip)
        env_row.addStretch(1)
        side_lay.addLayout(env_row)

        body.addWidget(sidebar)

        self.page_stack = QStackedWidget(central)
        self.page_stack.addWidget(self._build_settings_page())
        self.page_stack.addWidget(self._build_diagnostics_page())
        self.page_stack.addWidget(self._build_sessions_page())
        body.addWidget(self.page_stack, 1)

        outer.addLayout(body, 1)

    def _wrap_category_scroll(self, content: QWidget, parent: QWidget) -> QScrollArea:
        scroll = QScrollArea(parent)
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        return scroll

    def select_settings_category(self, index: int) -> None:
        """Switch the native clickable Settings category menu without scrolling."""
        if not hasattr(self, "settings_category_stack"):
            return
        idx = max(0, min(self.settings_category_stack.count() - 1, int(index)))
        self.settings_category_stack.setCurrentIndex(idx)
        self.settings_category_menu.blockSignals(True)
        self.settings_category_menu.set_current_index(idx)
        self.settings_category_menu.blockSignals(False)

    def refresh_display_hardware(self) -> DisplayGeometry:
        """Re-probe live monitor hardware & DPI geometry and update UI + runtime."""
        geom = self._probe_display_safe()
        self._display_geometry = geom
        if hasattr(self, "display_hw_summary_lbl"):
            self.display_hw_summary_lbl.setText(geom.summary_text())
        if hasattr(self, "display_formula_lbl"):
            vdesk = "虚拟桌面模式 (VIRTUALDESK)" if geom.needs_virtual_desk_flag else "主屏直映模式"
            self.display_formula_lbl.setText(
                f"统一换算公式: [0..1000] → 物理 ({geom.origin_x}+{geom.width - 1}×x/1000, "
                f"{geom.origin_y}+{geom.height - 1}×y/1000) → SendInput [0..65535] ({vdesk}) + 落点 0px 校验"
            )
        if hasattr(self, "settings_status_lbl"):
            self.settings_status_lbl.setText(f"已刷新屏幕硬件参数: {geom.summary_text()}")
        self.display_geometry_refreshed.emit(geom)
        return geom

    def _on_allow_all_risky_toggled(self, enabled: bool) -> None:
        flag = bool(enabled)
        if hasattr(self, "confirm_destructive_cb"):
            self.confirm_destructive_cb.blockSignals(True)
            if flag:
                self.confirm_destructive_cb.setChecked(False)
                self.confirm_destructive_cb.setEnabled(False)
            else:
                self.confirm_destructive_cb.setEnabled(True)
                self.confirm_destructive_cb.setChecked(True)
            self.confirm_destructive_cb.blockSignals(False)
        if hasattr(self, "risky_mode_chip"):
            self.risky_mode_chip.setVisible(flag)
        if hasattr(self, "allow_all_risky_hint_lbl"):
            self.allow_all_risky_hint_lbl.setVisible(flag)

    def _build_settings_page(self) -> QWidget:
        wrapper = QWidget(self)
        outer = QVBoxLayout(wrapper)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # Pinned top container: Onboarding Banner (if no key) + Native Clickable Category Menu
        top_box = QWidget(wrapper)
        top_lay = QVBoxLayout(top_box)
        top_lay.setContentsMargins(22, 14, 22, 8)
        top_lay.setSpacing(10)

        # --- First-Run Portable Onboarding Banner (auto-hides once API Key is saved) ---
        self.onboarding_banner = QFrame(top_box)
        self.onboarding_banner.setObjectName("onboardingBanner")
        ob_lay = QHBoxLayout(self.onboarding_banner)
        ob_lay.setContentsMargins(16, 12, 16, 12)
        ob_lay.setSpacing(12)

        self.onboarding_banner_lbl = QLabel(
            "欢迎使用！这是独立便携版：请在下方「DeepSeek 引擎」填入 API Key 并点击「保存到 .env」，无需重启即可开启流式控屏。",
            self.onboarding_banner,
        )
        self.onboarding_banner_lbl.setWordWrap(True)
        self.onboarding_banner_lbl.setStyleSheet("font-weight: 600;")
        self.onboarding_icon_lbl = QLabel(self.onboarding_banner)
        self.onboarding_icon_lbl.setFixedSize(20, 20)
        ob_lay.addWidget(self.onboarding_icon_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        ob_lay.addWidget(self.onboarding_banner_lbl, 1)

        self.onboarding_focus_key_btn = QPushButton("填写 Key", self.onboarding_banner)
        self.onboarding_focus_key_btn.setProperty("accent", "cyan")
        self.onboarding_focus_key_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.onboarding_focus_key_btn.clicked.connect(self._focus_api_key_input)
        ob_lay.addWidget(self.onboarding_focus_key_btn)

        self._apply_onboarding_banner_style(self._tokens)
        top_lay.addWidget(self.onboarding_banner)

        # --- Native Clickable iOS Segmented Category Menu (No Mouse-Wheel Switching, Zero Scroll!) ---
        self.settings_category_menu = IosSegmentedMenu(top_box, tokens=self._tokens)
        self.settings_category_menu.add_item("外观与引擎", tooltip="主题外观、毛玻璃与 DeepSeek API 引擎  (Alt+1)", icon="palette")
        self.settings_category_menu.add_item("思考与 TTS", tooltip="AI 实时思考浮窗与并发语音播报  (Alt+2)", icon="sparkles")
        self.settings_category_menu.add_item("麦克风", tooltip="麦克风设备、实时音量监控与 VAD 断句  (Alt+3)", icon="mic")
        self.settings_category_menu.add_item("视觉与屏幕", tooltip="屏幕分辨率校准、DPI 换算与拼图策略  (Alt+4)", icon="monitor")
        self.settings_category_menu.add_item("安全与权限", tooltip="风险操作策略、热键与防截屏隐私隔离  (Alt+5)", icon="shield")
        top_lay.addWidget(self.settings_category_menu)
        outer.addWidget(top_box)

        self.settings_category_stack = QStackedWidget(wrapper)
        self.settings_category_menu.currentIndexChanged.connect(self.settings_category_stack.setCurrentIndex)

        # ==============================================================
        # Category 0: 🎨 外观与引擎
        # ==============================================================
        cat0 = QWidget(wrapper)
        lay0 = QVBoxLayout(cat0)
        lay0.setContentsMargins(22, 8, 22, 16)
        lay0.setSpacing(14)

        theme_card = GlassCard(
            "外观主题",
            "点击色卡实时切换，所有浮窗同步。",
            cat0,
            icon="palette",
            tokens=self._tokens,
        )
        self._cards.append(theme_card)
        swatch_row = QHBoxLayout()
        swatch_row.setSpacing(10)
        for tid in THEME_ORDER:
            swatch = ThemeSwatchCard(THEMES[tid], theme_card)
            swatch.setChecked(tid == self._tokens.theme_id)
            swatch.clicked.connect(lambda _c=False, t_id=tid: self.select_theme(t_id))
            self._theme_swatches[tid] = swatch
            swatch_row.addWidget(swatch, 1)
        theme_card.body_layout.addLayout(swatch_row)

        self.enable_acrylic_cb = self._make_toggle(
            "Windows 11 亚克力毛玻璃背景",
            theme_card,
        )
        self.enable_acrylic_cb.setToolTip("启用 Windows 11 原生 DWM Acrylic 模糊背景（仅 Win11 有效）")
        self.enable_acrylic_cb.toggled.connect(self._on_acrylic_toggled)
        theme_card.body_layout.addWidget(self.enable_acrylic_cb)
        lay0.addWidget(theme_card)

        engine_card = GlassCard(
            "DeepSeek 引擎",
            "密钥只写入本地 .env，不会进入 config.json。",
            parent=cat0,
            icon="zap",
            tokens=self._tokens,
        )
        self._cards.append(engine_card)
        key_row = QHBoxLayout()
        key_row.setSpacing(8)
        self.api_key_edit = QLineEdit(engine_card)
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("sk-...")
        self.api_key_edit.setClearButtonEnabled(True)
        self.api_key_edit.setText(get_api_key(self._env_path))
        self.api_key_edit.returnPressed.connect(self.save_api_key)
        key_row.addWidget(self.api_key_edit, 1)

        self.toggle_key_vis_btn = QPushButton("显示", engine_card)
        self.toggle_key_vis_btn.setCheckable(True)
        self.toggle_key_vis_btn.setToolTip("显示 / 隐藏密钥")
        self.toggle_key_vis_btn.toggled.connect(self._on_toggle_api_key_visibility)
        key_row.addWidget(self.toggle_key_vis_btn)

        self.save_key_btn = QPushButton("保存到 .env", engine_card)
        self.save_key_btn.setProperty("accent", "emerald")
        self.save_key_btn.setToolTip("写入本地 .env  (Enter)")
        self.save_key_btn.clicked.connect(self.save_api_key)
        key_row.addWidget(self.save_key_btn)
        engine_card.body_layout.addLayout(key_row)

        env_info_row = QHBoxLayout()
        self.dotenv_path_lbl = QLabel(f".env 路径: {self._effective_dotenv_path()}", engine_card)
        self.dotenv_path_lbl.setProperty("role", "muted")
        self.dotenv_path_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        env_info_row.addWidget(self.dotenv_path_lbl, 1)

        self.api_key_status_lbl = QLabel(
            "已检测到 DEEPSEEK_API_KEY" if self.api_key_edit.text().strip() else "尚未配置 DEEPSEEK_API_KEY",
            engine_card,
        )
        self.api_key_status_lbl.setProperty("role", "muted")
        env_info_row.addWidget(self.api_key_status_lbl)
        engine_card.body_layout.addLayout(env_info_row)

        steps_row = QHBoxLayout()
        steps_row.setSpacing(10)
        steps_lbl = QLabel("单任务最大步数", engine_card)
        steps_row.addWidget(steps_lbl)
        self.max_steps_spin = self._make_spin(engine_card)
        self.max_steps_spin.setRange(0, 500)
        self.max_steps_spin.setSingleStep(10)
        self.max_steps_spin.setSuffix(" 步")
        self.max_steps_spin.setSpecialValueText("不限制")
        self.max_steps_spin.setToolTip(
            "单次指令允许执行的最大步数；设为 0 表示不限制，复杂多步任务建议 50~200 步（默认 50 步）"
        )
        steps_row.addWidget(self.max_steps_spin)
        steps_hint = QLabel("0 = 不限制 · 复杂任务可调至 50~200 步", engine_card)
        steps_hint.setProperty("role", "muted")
        steps_row.addWidget(steps_hint, 1)
        engine_card.body_layout.addLayout(steps_row)

        # Rarely-changed engine parameters are folded away (progressive disclosure).
        self.engine_advanced = CollapsibleSection(
            "高级引擎参数",
            "Base URL · Fast-Track 模型 · Verifier 强度与校验间隔",
            engine_card,
            tokens=self._tokens,
        )
        self._sections.append(self.engine_advanced)
        engine_form = QFormLayout()
        engine_form.setSpacing(10)
        engine_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.base_url_edit = QLineEdit(engine_card)
        engine_form.addRow("API Base URL", self.base_url_edit)

        self.fast_model_edit = QLineEdit(engine_card)
        self.fast_model_edit.setToolTip(
            "视觉极速主轨模型，推荐 deepseek-flash（禁止纯文本模型 deepseek-v4-pro）"
        )
        engine_form.addRow("Fast-Track 模型", self.fast_model_edit)

        self.verifier_effort_combo = self._make_select(engine_card)
        self.verifier_effort_combo.addItem("low — 低思考极速校验 (推荐)", "low")
        self.verifier_effort_combo.addItem("medium — 中等思考深度校验", "medium")
        engine_form.addRow("Verifier 强度", self.verifier_effort_combo)

        self.verifier_every_k_spin = self._make_spin(engine_card)
        self.verifier_every_k_spin.setRange(1, 20)
        self.verifier_every_k_spin.setSingleStep(1)
        self.verifier_every_k_spin.setSuffix(" 步")
        self.verifier_every_k_spin.setToolTip(
            "每隔 N 步自动触发后台 Verifier 目标对齐与偏差校验（默认每 3 步）"
        )
        engine_form.addRow("后台校验间隔", self.verifier_every_k_spin)

        self.enable_precision_judge_cb = self._make_toggle(
            "启用并发快速精确裁决轨",
            engine_card,
        )
        self.enable_precision_judge_cb.setToolTip(
            "点偏或循环时并发触发 No-Think Precision Judge：自动生成标尺放大图、手术式裁剪失败上下文并校准精确坐标"
        )
        engine_form.addRow("点偏校准裁决", self.enable_precision_judge_cb)
        self.engine_advanced.body_layout.addLayout(engine_form)
        engine_card.body_layout.addWidget(self.engine_advanced)
        lay0.addWidget(engine_card)
        lay0.addStretch(1)
        self.settings_category_stack.addWidget(self._wrap_category_scroll(cat0, wrapper))

        # ==============================================================
        # Category 1: 🧠 思考与语音
        # ==============================================================
        cat1 = QWidget(wrapper)
        lay1 = QVBoxLayout(cat1)
        lay1.setContentsMargins(22, 8, 22, 16)
        lay1.setSpacing(14)

        ai_voice_card = GlassCard(
            "思考浮窗与语音播报",
            "流式模式下实时展示精炼思路，并与动作并发播报进展。",
            cat1,
            icon="sparkles",
            tokens=self._tokens,
        )
        self._cards.append(ai_voice_card)
        self.show_thinking_hud_cb = self._make_toggle(
            "显示 AI 思考浮窗",
            ai_voice_card,
        )
        self.show_thinking_hud_cb.setToolTip("点击穿透 + 防截屏隐身，不会遮挡你的操作")
        ai_voice_card.body_layout.addWidget(self.show_thinking_hud_cb)

        self.show_debug_panel_cb = self._make_toggle(
            "开启实时调试小面板 (Debug Mode)",
            ai_voice_card,
        )
        self.show_debug_panel_cb.setToolTip(
            "流式模式下自动展开悬浮调试小窗：实时显示每次工具调用、参数/物理落点、触发机制与标尺校准预览（也可在悬浮条按 Alt+B 随时开关）"
        )
        ai_voice_card.body_layout.addWidget(self.show_debug_panel_cb)

        hud_tts_form = QFormLayout()
        hud_tts_form.setSpacing(10)
        hud_tts_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.thinking_hud_pos_combo = self._make_select(ai_voice_card)
        for pos_val, pos_label in HUD_POSITION_OPTIONS:
            self.thinking_hud_pos_combo.addItem(pos_label, pos_val)
        hud_tts_form.addRow("浮窗位置", self.thinking_hud_pos_combo)

        self.tts_enabled_cb = self._make_toggle(
            "开启并发语音播报",
            ai_voice_card,
        )
        self.tts_enabled_cb.setToolTip("绝不阻塞点击 / 输入速度")
        hud_tts_form.addRow("语音播报", self.tts_enabled_cb)

        self.tts_provider_combo = self._make_select(ai_voice_card)
        for prov_val, prov_label in TTS_PROVIDER_OPTIONS:
            self.tts_provider_combo.addItem(prov_label, prov_val)
        hud_tts_form.addRow("语音引擎", self.tts_provider_combo)

        self.tts_voice_combo = self._make_select(ai_voice_card)
        for v_val, v_label in TTS_VOICE_PRESETS:
            self.tts_voice_combo.addItem(v_label, v_val)
        hud_tts_form.addRow("播报音色", self.tts_voice_combo)

        vol_row = QHBoxLayout()
        vol_row.setSpacing(10)
        self.tts_volume_slider = NoWheelSlider(Qt.Orientation.Horizontal, ai_voice_card)
        self.tts_volume_slider.setRange(0, 100)
        self.tts_volume_slider.setValue(int(round(self._config.tts.volume * 100)))
        self.tts_volume_lbl = QLabel(f"{self.tts_volume_slider.value()}%", ai_voice_card)
        self.tts_volume_lbl.setProperty("role", "muted")
        self.tts_volume_lbl.setFixedWidth(44)
        self.tts_volume_slider.valueChanged.connect(
            lambda val: self.tts_volume_lbl.setText(f"{val}%")
        )
        vol_row.addWidget(self.tts_volume_slider, 1)
        vol_row.addWidget(self.tts_volume_lbl)
        hud_tts_form.addRow("播报音量", vol_row)

        ai_voice_card.body_layout.addLayout(hud_tts_form)

        self.tts_detail_section = CollapsibleSection(
            "播报细节", "极速动作反馈 · 核验纠偏提醒 · 防回声静默麦克风", ai_voice_card, tokens=self._tokens
        )
        self._sections.append(self.tts_detail_section)
        self.tts_speak_fast_cb = self._make_toggle("播报极速动作反馈", ai_voice_card)
        self.tts_speak_fast_cb.setToolTip("Fast-Track say：边执行边播报")
        self.tts_speak_verifier_cb = self._make_toggle("播报核验纠偏与安全警告", ai_voice_card)
        self.tts_speak_verifier_cb.setToolTip("Verifier 实时提醒")
        self.tts_gate_vad_cb = self._make_toggle("播报时自动静默麦克风", ai_voice_card)
        self.tts_gate_vad_cb.setToolTip("VAD Echo Gate：防止回声自触发")
        for sw in (self.tts_speak_fast_cb, self.tts_speak_verifier_cb, self.tts_gate_vad_cb):
            self.tts_detail_section.body_layout.addWidget(sw)
        ai_voice_card.body_layout.addWidget(self.tts_detail_section)
        lay1.addWidget(ai_voice_card)
        lay1.addStretch(1)
        self.settings_category_stack.addWidget(self._wrap_category_scroll(cat1, wrapper))

        # ==============================================================
        # Category 2: 🎙 麦克风输入
        # ==============================================================
        cat_mic = QWidget(wrapper)
        lay_mic = QVBoxLayout(cat_mic)
        lay_mic.setContentsMargins(22, 8, 22, 16)
        lay_mic.setSpacing(14)

        audio_card = GlassCard(
            "语音输入",
            "自动识别麦克风，自适应底噪门限与实时字幕预览。",
            cat_mic,
            icon="mic",
            tokens=self._tokens,
        )
        self._cards.append(audio_card)
        a_form = QFormLayout()
        a_form.setSpacing(10)
        a_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.audio_device_combo = self._make_select(audio_card)
        self._populate_audio_devices()
        a_form.addRow("输入设备", self.audio_device_combo)

        meter_row = QHBoxLayout()
        meter_row.setSpacing(10)
        self.settings_mic_meter = GlassVolumeBar(audio_card, tokens=self._tokens)
        self.settings_mic_level_lbl = QLabel("音量 0% · 待机", audio_card)
        self.settings_mic_level_lbl.setProperty("role", "muted")
        self.settings_mic_level_lbl.setMinimumWidth(120)
        meter_row.addWidget(self.settings_mic_meter, 1)
        meter_row.addWidget(self.settings_mic_level_lbl)
        a_form.addRow("实时音量", meter_row)

        self.default_input_mode_combo = self._make_select(audio_card)
        self.default_input_mode_combo.addItem("语音流式 (Voice)", InputMode.VOICE.value)
        self.default_input_mode_combo.addItem("直接文本 (Text)", InputMode.TEXT.value)
        a_form.addRow("默认输入模式", self.default_input_mode_combo)

        self.rms_threshold_spin = self._make_spin(audio_card)
        self.rms_threshold_spin.setRange(20, 2000)
        self.rms_threshold_spin.setSingleStep(20)
        self.rms_threshold_spin.setSuffix(" RMS")
        self.rms_threshold_spin.setToolTip("人声能量最低门限（配合自适应底噪过滤环境杂音，默认 260 RMS）")
        a_form.addRow("人声门限", self.rms_threshold_spin)

        self.ptt_cb = self._make_toggle("按住说话 (Push-to-Talk)", audio_card)
        self.ptt_cb.setToolTip("关闭则使用全双工 VAD 自动断句")
        self.interim_asr_cb = self._make_toggle("实时字幕预览 (Interim ASR)", audio_card)
        self.interim_asr_cb.setToolTip("软停顿时即时显示临时识别结果")
        self.voice_barge_in_cb = self._make_toggle("全双工随时语音打断 (含自回声过滤)", audio_card)
        self.voice_barge_in_cb.setToolTip(
            "Agent 执行或 TTS 播报期间也保持语音监听；检测到非空真实人声（自动过滤 AI 播报自回声）立即刹车并接管，支持短停顿自动合句"
        )
        a_form.addRow("", self.ptt_cb)
        a_form.addRow("", self.interim_asr_cb)
        a_form.addRow("", self.voice_barge_in_cb)
        audio_card.body_layout.addLayout(a_form)
        lay_mic.addWidget(audio_card)
        lay_mic.addStretch(1)
        self.settings_category_stack.addWidget(self._wrap_category_scroll(cat_mic, wrapper))

        # ==============================================================
        # Category 2: 👁 视觉与屏幕（含硬件屏幕分辨率自动检测与坐标换算校准）
        # ==============================================================
        cat2 = QWidget(wrapper)
        lay2 = QVBoxLayout(cat2)
        lay2.setContentsMargins(22, 8, 22, 16)
        lay2.setSpacing(14)

        hw_card = GlassCard(
            "屏幕检测与坐标校准",
            "自动识别分辨率、比例、DPI 缩放与虚拟桌面，并同步进点击换算。",
            cat2,
            icon="monitor",
            tokens=self._tokens,
        )
        self._cards.append(hw_card)
        hw_top_row = QHBoxLayout()
        hw_top_row.setSpacing(10)
        self.display_hw_summary_lbl = QLabel(self._display_geometry.summary_text(), hw_card)
        self.display_hw_summary_lbl.setProperty("role", "kpiValue")
        self.display_hw_summary_lbl.setStyleSheet("font-size: 13px;")
        self.display_hw_summary_lbl.setWordWrap(True)
        hw_top_row.addWidget(self.display_hw_summary_lbl, 1)

        self.refresh_display_hw_btn = QPushButton("重新检测", hw_card)
        self.refresh_display_hw_btn.setProperty("accent", "cyan")
        self.refresh_display_hw_btn.setToolTip("外接显示器或更改 Windows DPI 缩放后点击，立即重新同步坐标公式")
        self.refresh_display_hw_btn.clicked.connect(self.refresh_display_hardware)
        hw_top_row.addWidget(self.refresh_display_hw_btn)
        hw_card.body_layout.addLayout(hw_top_row)

        vdesk_lbl = (
            "虚拟桌面模式 (VIRTUALDESK)"
            if self._display_geometry.needs_virtual_desk_flag
            else "主屏直映模式"
        )
        self.display_formula_section = CollapsibleSection(
            "坐标换算公式", "[0..1000] → 物理像素 → SendInput [0..65535]", hw_card, tokens=self._tokens
        )
        self._sections.append(self.display_formula_section)
        self.display_formula_lbl = QLabel(
            f"统一换算公式: [0..1000] → 物理 ({self._display_geometry.origin_x}+{self._display_geometry.width - 1}×x/1000, "
            f"{self._display_geometry.origin_y}+{self._display_geometry.height - 1}×y/1000) → "
            f"SendInput [0..65535] ({vdesk_lbl}) + 落点 0px 校验",
            hw_card,
        )
        self.display_formula_lbl.setProperty("role", "muted")
        self.display_formula_lbl.setWordWrap(True)
        self.display_formula_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.display_formula_section.body_layout.addWidget(self.display_formula_lbl)
        hw_card.body_layout.addWidget(self.display_formula_section)
        lay2.addWidget(hw_card)

        vision_card = GlassCard("视觉采集与拼图策略", parent=cat2, icon="image-stack", tokens=self._tokens)
        self._cards.append(vision_card)
        v_form = QFormLayout()
        v_form.setSpacing(10)
        v_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.collage_mode_combo = self._make_select(vision_card)
        for idx, (mode_enum, label, tip) in enumerate(COLLAGE_STRATEGY_OPTIONS):
            self.collage_mode_combo.addItem(label, mode_enum.value)
            self.collage_mode_combo.setItemData(idx, tip, Qt.ItemDataRole.ToolTipRole)
        self.collage_mode_combo.currentIndexChanged.connect(self._sync_collage_tooltip)
        v_form.addRow("拼图策略", self.collage_mode_combo)

        self.collage_hint_lbl = QLabel("", vision_card)
        self.collage_hint_lbl.setProperty("role", "muted")
        self.collage_hint_lbl.setWordWrap(True)
        v_form.addRow("", self.collage_hint_lbl)

        self.force_720p_cb = self._make_toggle("强制 1280×720 输出", vision_card)
        self.force_720p_cb.setToolTip("16:10 屏幕建议关闭，以保持 0px 精准点击")
        v_form.addRow("", self.force_720p_cb)
        vision_card.body_layout.addLayout(v_form)

        self.encoding_section = CollapsibleSection(
            "编码与连拍参数", "JPEG 质量 · 连拍间隔", vision_card, tokens=self._tokens
        )
        self._sections.append(self.encoding_section)
        quality_burst_row = QHBoxLayout()
        quality_burst_row.setSpacing(12)
        self.jpeg_quality_spin = self._make_spin(vision_card)
        self.jpeg_quality_spin.setRange(40, 95)
        self.jpeg_quality_spin.setSuffix(" %")
        quality_burst_row.addWidget(QLabel("JPEG 质量", vision_card))
        quality_burst_row.addWidget(self.jpeg_quality_spin)

        self.burst_interval_spin = self._make_spin(vision_card)
        self.burst_interval_spin.setRange(80, 2000)
        self.burst_interval_spin.setSingleStep(10)
        self.burst_interval_spin.setSuffix(" ms")
        self.burst_interval_spin.setToolTip("动作执行后连拍差分探测间隔（默认 120ms）")
        quality_burst_row.addWidget(QLabel("连拍间隔", vision_card))
        quality_burst_row.addWidget(self.burst_interval_spin)
        quality_burst_row.addStretch(1)
        self.encoding_section.body_layout.addLayout(quality_burst_row)
        vision_card.body_layout.addWidget(self.encoding_section)
        lay2.addWidget(vision_card)
        lay2.addStretch(1)
        self.settings_category_stack.addWidget(self._wrap_category_scroll(cat2, wrapper))

        # ==============================================================
        # Category 3: 🛡 安全与权限（含允许全部风险操作开关）
        # ==============================================================
        cat3 = QWidget(wrapper)
        lay3 = QVBoxLayout(cat3)
        lay3.setContentsMargins(22, 8, 22, 16)
        lay3.setSpacing(14)

        safety_card = GlassCard(
            "风险策略与隐私隔离",
            "全局热键见左侧「快捷键」。",
            parent=cat3,
            icon="shield-check",
            tokens=self._tokens,
        )
        self._cards.append(safety_card)

        self.allow_all_risky_cb = self._make_toggle(
            "允许全部风险操作",
            safety_card,
        )
        self.allow_all_risky_cb.setToolTip(
            "开启后将跳过所有 destructive / need_confirm 确认抽屉，极速直达执行；全局急停热键 (Ctrl+Shift+F12) 始终有效。"
        )
        self.allow_all_risky_cb.toggled.connect(self._on_allow_all_risky_toggled)
        safety_card.body_layout.addWidget(self.allow_all_risky_cb)

        self.allow_all_risky_hint_lbl = QLabel(
            "开启后，删除、发送、系统快捷键等高危动作不再暂停确认；可随时按 Ctrl+Shift+F12 或甩动鼠标接管。",
            safety_card,
        )
        self.allow_all_risky_hint_lbl.setProperty("role", "muted")
        self.allow_all_risky_hint_lbl.setWordWrap(True)
        self.allow_all_risky_hint_lbl.setVisible(False)
        safety_card.body_layout.addWidget(self.allow_all_risky_hint_lbl)

        self.confirm_destructive_cb = self._make_toggle("高危动作前弹出确认", safety_card)
        self.confirm_destructive_cb.setToolTip("Confirm Destructive：高危 / 破坏性动作前展开确认抽屉")
        self.double_esc_cb = self._make_toggle("双击 Esc 快速急停", safety_card)
        self.double_esc_cb.setToolTip("Double-Esc Abort")
        mouse_yield_row = QHBoxLayout()
        mouse_yield_row.setSpacing(10)
        self.mouse_yield_cb = self._make_toggle("物理甩动鼠标立即让权", safety_card)
        self.mouse_yield_cb.setToolTip("Mouse Yield：AI 执行期间移动鼠标即人工接管")
        mouse_yield_row.addWidget(self.mouse_yield_cb)
        mouse_yield_lbl = QLabel("阈值", safety_card)
        mouse_yield_lbl.setProperty("role", "muted")
        mouse_yield_row.addWidget(mouse_yield_lbl)
        self.mouse_yield_threshold_spin = self._make_spin(safety_card)
        self.mouse_yield_threshold_spin.setRange(15, 500)
        self.mouse_yield_threshold_spin.setSingleStep(10)
        self.mouse_yield_threshold_spin.setSuffix(" px")
        self.mouse_yield_threshold_spin.setToolTip(
            "仅在 AI 执行动作期间生效，物理移动鼠标超过此距离即人工接管（默认 160px）"
        )
        mouse_yield_row.addWidget(self.mouse_yield_threshold_spin)
        mouse_yield_row.addStretch(1)

        self.exclude_bar_cb = self._make_toggle("顶部悬浮条", safety_card)
        self.exclude_bar_cb.setToolTip("WDA_EXCLUDEFROMCAPTURE：悬浮条不会出现在 AI 截图中")
        self.exclude_overlay_cb = self._make_toggle("全屏标注层", safety_card)
        self.exclude_inspector_cb = self._make_toggle("Trace 检查器", safety_card)
        self.exclude_inspector_cb.setToolTip("隐身后可边运行边并排查看")
        self.exclude_thinking_hud_cb = self._make_toggle("AI 思考浮窗", safety_card)
        self.exclude_debug_panel_cb = self._make_toggle("实时调试面板", safety_card)
        self.minimize_to_tray_cb = self._make_toggle("关闭窗口时最小化到托盘", safety_card)
        self.minimize_to_tray_cb.setToolTip("后台保持全局热键待命")

        safety_card.body_layout.addWidget(self.confirm_destructive_cb)
        safety_card.body_layout.addWidget(self.double_esc_cb)
        safety_card.body_layout.addLayout(mouse_yield_row)
        safety_card.body_layout.addWidget(self.minimize_to_tray_cb)

        self.privacy_section = CollapsibleSection(
            "防截屏隐身", "哪些窗口不会出现在 AI 看到的截图中", safety_card, expanded=False, tokens=self._tokens
        )
        self._sections.append(self.privacy_section)
        for sw in (
            self.exclude_bar_cb,
            self.exclude_overlay_cb,
            self.exclude_inspector_cb,
            self.exclude_thinking_hud_cb,
            self.exclude_debug_panel_cb,
        ):
            self.privacy_section.body_layout.addWidget(sw)
        safety_card.body_layout.addWidget(self.privacy_section)

        sys_btn_row = QHBoxLayout()
        sys_btn_row.setSpacing(10)
        self.open_data_dir_btn = QPushButton("打开数据目录", safety_card)
        self.open_data_dir_btn.setToolTip("在资源管理器中打开配置、日志与会话录屏数据目录")
        self.open_data_dir_btn.clicked.connect(self.open_data_directory)
        sys_btn_row.addWidget(self.open_data_dir_btn)

        self.relaunch_admin_btn = QPushButton("以管理员身份重启", safety_card)
        self.relaunch_admin_btn.setToolTip("当需要操控管理员权限窗口（如任务管理器/终端）时提权重启")
        self.relaunch_admin_btn.clicked.connect(self.relaunch_elevated)
        if self._is_elevated:
            self.relaunch_admin_btn.setText("当前已是管理员权限")
            self.relaunch_admin_btn.setEnabled(False)
        sys_btn_row.addWidget(self.relaunch_admin_btn)
        sys_btn_row.addStretch(1)
        safety_card.body_layout.addLayout(sys_btn_row)
        lay3.addWidget(safety_card)
        lay3.addStretch(1)
        self.settings_category_stack.addWidget(self._wrap_category_scroll(cat3, wrapper))

        outer.addWidget(self.settings_category_stack, 1)

        # Sticky Frosted Footer Bar
        footer = QFrame(wrapper)
        footer.setObjectName("stickyFooter")
        f_lay = QHBoxLayout(footer)
        f_lay.setContentsMargins(22, 10, 22, 10)
        self.settings_status_lbl = QLabel("非密钥配置保存至 data/config.json", footer)
        self.settings_status_lbl.setProperty("role", "muted")
        f_lay.addWidget(self.settings_status_lbl, 1)

        self.reset_defaults_btn = QPushButton("恢复默认", footer)
        self.reset_defaults_btn.setToolTip("将表单填充为默认值（需点击「保存设置」才写入）")
        self.reset_defaults_btn.clicked.connect(self._reset_settings_to_defaults)
        f_lay.addWidget(self.reset_defaults_btn)

        self.save_settings_btn = QPushButton("保存设置", footer)
        self.save_settings_btn.setProperty("accent", "cyan")
        self.save_settings_btn.setToolTip("保存至 data/config.json  (Ctrl+S)")
        self.save_settings_btn.clicked.connect(self.save_settings)
        f_lay.addWidget(self.save_settings_btn)

        outer.addWidget(footer)
        return wrapper

    def _build_diagnostics_page(self) -> QWidget:
        page = QWidget(self)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(14)

        hero = QFrame(page)
        hero.setProperty("card", True)
        hero_lay = QHBoxLayout(hero)
        hero_lay.setContentsMargins(18, 16, 18, 16)
        hero_lay.setSpacing(14)

        hero_text = QVBoxLayout()
        hero_text.setSpacing(4)
        hero_title = QLabel("系统体检", hero)
        hero_title.setProperty("role", "title")
        hero_title.setStyleSheet("font-size: 16px;")
        self.diag_summary_lbl = QLabel(
            "非侵入式检测链路、模型、截屏、防截屏、麦克风与安全热键，不干扰桌面焦点。",
            hero,
        )
        self.diag_summary_lbl.setProperty("role", "muted")
        self.diag_summary_lbl.setWordWrap(True)
        hero_text.addWidget(hero_title)
        hero_text.addWidget(self.diag_summary_lbl)
        hero_lay.addLayout(hero_text, 1)

        self.run_diagnostics_btn = QPushButton("开始体检", hero)
        self.run_diagnostics_btn.setProperty("accent", "emerald")
        self.run_diagnostics_btn.setToolTip("运行全链路自检  (Ctrl+D)")
        self.run_diagnostics_btn.setFixedHeight(38)
        self.run_diagnostics_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.run_diagnostics_btn.clicked.connect(self.trigger_diagnostics)
        hero_lay.addWidget(self.run_diagnostics_btn)
        lay.addWidget(hero)

        grid = QGridLayout()
        grid.setSpacing(12)

        self.diag_cards: dict[str, _DiagnosticCard] = {
            "http2": _DiagnosticCard(
                "HTTP/2 DeepSeek 延迟",
                "检测 API Key 与 GET /v1/models 持久连接 RTT",
                tokens=self._tokens,
                parent=page,
            ),
            "fast_track": _DiagnosticCard(
                "Fast-Track 模型就绪",
                "确认 deepseek-flash 非思考极速通道可用性",
                tokens=self._tokens,
                parent=page,
            ),
            "capture": _DiagnosticCard(
                "BitBlt 零拷贝截屏",
                "主屏 Per-Monitor DPI v2 分辨率与单帧截屏耗时",
                tokens=self._tokens,
                parent=page,
            ),
            "wda": _DiagnosticCard(
                "WDA_EXCLUDEFROMCAPTURE",
                "验证 Win11 DWM 隐身防截屏 (0x11) 支持状态",
                tokens=self._tokens,
                parent=page,
            ),
            "mic": _DiagnosticCard(
                "麦克风 & 实时音量",
                "PortAudio 输入通道与双门限 VAD 能量监控",
                with_meter=True,
                tokens=self._tokens,
                parent=page,
            ),
            "hotkeys": _DiagnosticCard(
                "安全热键 (Ctrl+Shift+F12)",
                "验证全局 RegisterHotKey 与人工鼠标接管监控",
                tokens=self._tokens,
                parent=page,
            ),
        }

        order = ("http2", "fast_track", "capture", "wda", "mic", "hotkeys")
        for idx, key in enumerate(order):
            grid.addWidget(self.diag_cards[key], idx // 3, idx % 3)
        lay.addLayout(grid)

        self.diag_extra_lbl = QLabel("", page)
        self.diag_extra_lbl.setProperty("role", "muted")
        self.diag_extra_lbl.setWordWrap(True)
        lay.addWidget(self.diag_extra_lbl)
        lay.addStretch(1)
        return page

    def _build_sessions_page(self) -> QWidget:
        page = QWidget(self)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(12)

        top = QHBoxLayout()
        hdr = QLabel("历史会话", page)
        hdr.setProperty("role", "title")
        hdr.setStyleSheet("font-size: 16px;")
        top.addWidget(hdr, 1)

        self.refresh_sessions_btn = QPushButton("刷新", page)
        self.refresh_sessions_btn.setToolTip("刷新会话列表  (F5)")
        self.refresh_sessions_btn.clicked.connect(self.refresh_sessions)
        top.addWidget(self.refresh_sessions_btn)

        self.open_session_btn = QPushButton("在 Trace 检查器中打开", page)
        self.open_session_btn.setProperty("accent", "cyan")
        self.open_session_btn.setToolTip("打开选中的会话  (Enter / 双击)")
        self.open_session_btn.clicked.connect(self._open_selected_session)
        top.addWidget(self.open_session_btn)
        lay.addLayout(top)

        self.sessions_hint_lbl = QLabel("双击会话即可在 Trace 检查器中回放。", page)
        self.sessions_hint_lbl.setProperty("role", "muted")
        lay.addWidget(self.sessions_hint_lbl)

        self.sessions_list = QListWidget(page)
        self.sessions_list.itemDoubleClicked.connect(self._on_session_item_double_clicked)
        lay.addWidget(self.sessions_list, 1)
        return page

    # ------------------------------------------------------------------
    # System Tray Resident Mode
    # ------------------------------------------------------------------
    def _build_tray(self) -> None:
        self.tray_menu = QMenu(self)

        self.tray_action_settings = QAction("打开设置面板", self.tray_menu)
        self.tray_action_settings.triggered.connect(self.show_settings_panel)
        self.tray_menu.addAction(self.tray_action_settings)

        self.tray_action_streaming = QAction("开启流式模式 (Ctrl+Alt+S)", self.tray_menu)
        self.tray_action_streaming.triggered.connect(self.toggle_streaming_mode)
        self.tray_menu.addAction(self.tray_action_streaming)

        self.tray_action_dry_run = QAction("切换 Dry-Run 模拟模式", self.tray_menu)
        self.tray_action_dry_run.setCheckable(True)
        self.tray_action_dry_run.setChecked(bool(self._config.safety.dry_run))
        self.tray_action_dry_run.toggled.connect(self._on_tray_dry_run_toggled)
        self.tray_menu.addAction(self.tray_action_dry_run)

        self.tray_action_trace = QAction("打开 Trace 上下文检视器", self.tray_menu)
        self.tray_action_trace.triggered.connect(self.show_trace_inspector)
        self.tray_menu.addAction(self.tray_action_trace)

        self.tray_action_data_dir = QAction("打开数据目录", self.tray_menu)
        self.tray_action_data_dir.triggered.connect(self.open_data_directory)
        self.tray_menu.addAction(self.tray_action_data_dir)

        self.tray_menu.addSeparator()

        self.tray_action_quit = QAction("彻底退出", self.tray_menu)
        self.tray_action_quit.triggered.connect(self.request_quit)
        self.tray_menu.addAction(self.tray_action_quit)

        if not is_offscreen_platform() and QSystemTrayIcon.isSystemTrayAvailable():
            tray = QSystemTrayIcon(create_app_icon(), self)
            tray.setToolTip(WINDOW_TITLE)
            tray.setContextMenu(self.tray_menu)
            tray.activated.connect(self._on_tray_activated)
            tray.show()
            self._tray_icon = tray

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.show_settings_panel()

    def _on_tray_dry_run_toggled(self, checked: bool) -> None:
        if self.dry_run_btn.isChecked() != bool(checked):
            self.dry_run_btn.setChecked(bool(checked))

    def show_settings_panel(self) -> None:
        self.select_tab(TAB_SETTINGS)
        self.showNormal()
        self.show()
        if not is_offscreen_platform():
            self.raise_()
            self.activateWindow()

    def _should_minimize_to_tray(self) -> bool:
        if self._force_quit or not bool(getattr(self._config.ui, "minimize_to_tray", True)):
            return False
        if self._tray_available_override is not None:
            return bool(self._tray_available_override)
        return not is_offscreen_platform() and self._tray_icon is not None

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._should_minimize_to_tray():
            event.ignore()
            self.hide()
            return
        self.shutdown()
        super().closeEvent(event)
        app = QApplication.instance()
        if app is not None and not is_offscreen_platform():
            app.quit()

    def request_quit(self) -> None:
        self._force_quit = True
        self.quit_requested.emit()
        self.shutdown()
        self.close()
        app = QApplication.instance()
        if app is not None and not is_offscreen_platform():
            app.quit()

    # ------------------------------------------------------------------
    # Status Chips & System Actions
    # ------------------------------------------------------------------
    def _apply_onboarding_banner_style(self, tokens: ThemeTokens) -> None:
        if not hasattr(self, "onboarding_banner"):
            return
        bg = rgba_str(tokens.accent_primary, 0.14 if tokens.is_dark else 0.09)
        bd = rgba_str(tokens.accent_primary, 0.42 if tokens.is_dark else 0.32)
        self.onboarding_banner.setStyleSheet(
            f"QFrame#onboardingBanner {{ "
            f"background-color: {bg}; "
            f"border: 1px solid {bd}; "
            f"border-radius: 14px; "
            f"}}"
        )

    def _focus_api_key_input(self) -> None:
        self.select_tab(TAB_SETTINGS)
        self.select_settings_category(0)
        self.api_key_edit.setFocus()
        self.api_key_edit.selectAll()

    def _sync_onboarding_banner(self) -> None:
        if not hasattr(self, "onboarding_banner"):
            return
        has_key = bool(self.api_key_edit.text().strip())
        self.onboarding_banner.setVisible(not has_key)

    def _on_api_key_saved_ui(self, api_key: str) -> None:
        has_key = bool(api_key.strip())
        self._set_ready_chip(self.api_key_chip, "API Key", has_key, "danger")
        if hasattr(self, "onboarding_banner"):
            self.onboarding_banner.setVisible(not has_key)

    @staticmethod
    def _set_ready_chip(chip: StatusPillChip, label: str, ok: bool, bad_key: str) -> None:
        """Readiness chip: label stays constant; the SVG glyph + tint carry the state."""
        chip.set_status(label, "listening" if ok else bad_key, "check" if ok else "x")

    def _refresh_status_chips(self) -> None:
        has_key = bool(self.api_key_edit.text().strip())
        self._set_ready_chip(self.api_key_chip, "API Key", has_key, "danger")
        self._sync_onboarding_banner()
        self._set_ready_chip(self.mic_status_chip, "麦克风", self._mic_available, "warn")
        tts_on = bool(self._config.tts.enabled)
        self.tts_status_chip.set_status(
            "TTS 播报" if tts_on else "TTS 静音",
            "listening" if tts_on else "idle",
            "volume" if tts_on else "volume-off",
        )
        self.privilege_chip.set_status(
            "管理员权限" if self._is_elevated else "普通权限",
            "listening" if self._is_elevated else "idle",
            "shield-check" if self._is_elevated else "shield",
        )
        self.storage_mode_chip.set_status(
            "便携模式" if self._is_portable_mode else "本地数据",
            "active" if self._is_portable_mode else "idle",
            "hard-drive",
        )
        if hasattr(self, "risky_mode_chip"):
            self.risky_mode_chip.setVisible(bool(self._config.safety.allow_all_risky_actions))

    def open_data_directory(self) -> bool:
        target = self._config.resolve_data_dir()
        ok = bool(self._open_dir_fn(target))
        self.settings_status_lbl.setText(
            f"已打开数据目录: {target}" if ok else f"无法打开数据目录: {target}"
        )
        return ok

    def relaunch_elevated(self) -> bool:
        if self._is_elevated:
            return False
        launched = bool(self._relaunch_as_admin_fn())
        if launched:
            self.request_quit()
        else:
            self.settings_status_lbl.setText("未获取管理员提权或用户取消 UAC")
        return launched

    def open_and_run_diagnostics(self) -> None:
        self.select_tab(TAB_DIAGNOSTICS)
        self.trigger_diagnostics()

    # ------------------------------------------------------------------
    # Signal Wiring (EventBus Bridge + FloatingBar + ThinkingHUD + Orchestrator)
    # ------------------------------------------------------------------
    def _wire_signals(self) -> None:
        b = self._bridge
        b.state_changed.connect(self._on_state_changed)
        b.audio_level.connect(self._on_audio_level)
        b.transcript_received.connect(self._floating_bar.update_transcript)
        b.action_dispatched.connect(self._floating_bar.update_action)
        b.overlay_command.connect(lambda ev: self._overlay.handle_action(ev.action))
        b.verifier_updated.connect(self._floating_bar.update_verifier)
        b.verifier_updated.connect(self._trace_inspector.append_verifier_update)
        b.confirm_requested.connect(self._floating_bar.show_confirm_request)
        b.trace_recorded.connect(self._floating_bar.update_trace_kpis)
        b.trace_recorded.connect(
            lambda ev: self._trace_inspector.append_trace_event(ev.event, ev.kpis)
        )
        b.warning_banner.connect(self._floating_bar.show_warning_banner)
        b.user_yielded.connect(self._floating_bar.show_user_yield)
        b.toggle_streaming_requested.connect(lambda _ev: self.toggle_streaming_mode())
        b.thinking_updated.connect(self._thinking_hud.update_thinking)
        b.thinking_updated.connect(self._floating_bar.update_thinking)
        b.tts_state_changed.connect(self._thinking_hud.update_tts_state)
        b.tts_state_changed.connect(self._floating_bar.update_tts_state)
        b.debug_tool_received.connect(self._debug_panel.append_event)

        self._toggle_stream_shortcut = QShortcut(QKeySequence("Ctrl+Alt+S"), self)
        self._toggle_stream_shortcut.activated.connect(self.toggle_streaming_mode)
        self._install_window_shortcuts()

        fb = self._floating_bar
        fb.text_intent_submitted.connect(self._on_text_intent_submitted)
        fb.input_mode_changed.connect(self._on_input_mode_changed)
        fb.ptt_toggled.connect(self._on_ptt_toggled)
        fb.pause_toggled.connect(self._on_pause_toggled)
        fb.emergency_stop_clicked.connect(self._on_emergency_stop_clicked)
        fb.trace_inspector_toggled.connect(self._on_trace_toggled)
        fb.tts_toggled.connect(self._on_floating_tts_toggled)
        fb.thinking_hud_toggled.connect(self._on_floating_hud_toggled)
        fb.debug_panel_toggled.connect(self._on_floating_debug_toggled)
        fb.bottom_anchor_changed.connect(self._thinking_hud.set_top_anchor_y)
        fb.exit_streaming_clicked.connect(self.exit_streaming_mode)
        fb.confirm_decision.connect(self._on_confirm_decision)

        self._trace_inspector.closed.connect(
            lambda: self._floating_bar.set_trace_button_checked(False)
        )
        self._debug_panel.closed.connect(
            lambda: self._floating_bar.set_debug_button_checked(False)
        )
        self.api_key_saved.connect(self._on_api_key_saved_ui)

    def _install_window_shortcuts(self) -> None:
        """Window-level shortcuts (active while the control hub has focus)."""

        def bind(keys: str, slot: Callable[[], None], owner: QWidget | None = None, *, widget_only: bool = False) -> QShortcut:
            sc = QShortcut(QKeySequence(keys), owner or self)
            if widget_only:
                sc.setContext(Qt.ShortcutContext.WidgetShortcut)
            sc.activated.connect(slot)
            return sc

        self._window_shortcuts: list[QShortcut] = [
            bind("Ctrl+1", lambda: self.select_tab(TAB_SETTINGS)),
            bind("Ctrl+2", lambda: self.select_tab(TAB_DIAGNOSTICS)),
            bind("Ctrl+3", lambda: self.select_tab(TAB_SESSIONS)),
            bind("Ctrl+S", self._shortcut_save_settings),
            bind("Ctrl+D", self.open_and_run_diagnostics),
            bind("Ctrl+T", self.show_trace_inspector),
            bind("Ctrl+Shift+D", self.dry_run_btn.toggle),
            bind("F5", self._shortcut_refresh),
            bind("Return", self._open_selected_session, self.sessions_list, widget_only=True),
        ]
        for i in range(5):
            self._window_shortcuts.append(
                bind(f"Alt+{i + 1}", lambda idx=i: self._shortcut_select_category(idx))
            )

    def _shortcut_select_category(self, index: int) -> None:
        self.select_tab(TAB_SETTINGS)
        self.select_settings_category(index)

    def _shortcut_save_settings(self) -> None:
        if self.page_stack.currentIndex() == TAB_SETTINGS:
            self.save_settings()

    def _shortcut_refresh(self) -> None:
        if self.page_stack.currentIndex() == TAB_SESSIONS:
            self.refresh_sessions()
        elif self.page_stack.currentIndex() == TAB_DIAGNOSTICS:
            self.trigger_diagnostics()

    # ------------------------------------------------------------------
    # Navigation & Streaming Mode Control
    # ------------------------------------------------------------------
    def select_tab(self, index: int) -> None:
        idx = max(0, min(self.page_stack.count() - 1, int(index)))
        self.page_stack.setCurrentIndex(idx)
        for i, btn in enumerate(self._nav_buttons):
            btn.blockSignals(True)
            btn.setChecked(i == idx)
            btn.blockSignals(False)
        if idx == TAB_SESSIONS:
            self.refresh_sessions()

    def _sync_dry_run_button_text(self, enabled: bool) -> None:
        self.dry_run_btn.setText("Dry-Run · 开" if enabled else "Dry-Run · 关")

    def _on_dry_run_toggled(self, checked: bool) -> None:
        flag = bool(checked)
        self._config.safety.dry_run = flag
        self._sync_dry_run_button_text(flag)
        if hasattr(self, "tray_action_dry_run"):
            self.tray_action_dry_run.blockSignals(True)
            self.tray_action_dry_run.setChecked(flag)
            self.tray_action_dry_run.blockSignals(False)
        self.dry_run_changed.emit(flag)

    def _on_floating_tts_toggled(self, enabled: bool) -> None:
        flag = bool(enabled)
        self._config.tts.enabled = flag
        self.tts_enabled_cb.blockSignals(True)
        self.tts_enabled_cb.setChecked(flag)
        self.tts_enabled_cb.blockSignals(False)
        self._refresh_status_chips()
        if self._orchestrator is not None:
            setter = getattr(self._orchestrator, "set_tts_enabled", None)
            if callable(setter):
                setter(flag)
            elif not flag:
                stopper = getattr(self._orchestrator, "stop_tts", None)
                if callable(stopper):
                    stopper()
        self.tts_enabled_changed.emit(flag)

    def _on_floating_hud_toggled(self, enabled: bool) -> None:
        flag = bool(enabled)
        self._config.ui.show_thinking_hud = flag
        self.show_thinking_hud_cb.blockSignals(True)
        self.show_thinking_hud_cb.setChecked(flag)
        self.show_thinking_hud_cb.blockSignals(False)
        self._thinking_hud.set_enabled(flag)

    def _on_floating_debug_toggled(self, enabled: bool) -> None:
        flag = bool(enabled)
        self._config.ui.show_debug_panel = flag
        self.show_debug_panel_cb.blockSignals(True)
        self.show_debug_panel_cb.setChecked(flag)
        self.show_debug_panel_cb.blockSignals(False)
        self._debug_panel.set_exclude_from_capture(self._config.ui.exclude_debug_panel_from_capture)
        if flag:
            self._debug_panel.show()
            if not is_offscreen_platform():
                self._debug_panel.raise_()
        else:
            self._debug_panel.hide()

    def _sync_cta_button(self) -> None:
        self.launch_streaming_btn.setProperty("streaming", self._is_streaming_mode)
        self.launch_streaming_btn.setText("退出流式模式" if self._is_streaming_mode else "开启流式模式")
        self._sync_cta_icon()
        self.launch_streaming_btn.style().unpolish(self.launch_streaming_btn)
        self.launch_streaming_btn.style().polish(self.launch_streaming_btn)
        if hasattr(self, "tray_action_streaming"):
            self.tray_action_streaming.setText(
                "退出流式模式 (Ctrl+Alt+S)"
                if self._is_streaming_mode
                else "开启流式模式 (Ctrl+Alt+S)"
            )

    def enter_streaming_mode(self) -> None:
        if self._is_streaming_mode:
            return
        self._is_streaming_mode = True
        self._sync_cta_button()

        self._floating_bar.set_push_to_talk_enabled(self._config.audio.push_to_talk)
        self._floating_bar.set_exclude_from_capture(self._config.ui.exclude_bar_from_capture)
        self._floating_bar.set_tts_enabled(self._config.tts.enabled)
        self._floating_bar.set_hud_enabled(self._config.ui.show_thinking_hud)
        self._floating_bar.set_debug_button_checked(bool(self._config.ui.show_debug_panel))
        self._floating_bar.set_input_mode(self._config.ui.default_input_mode)
        self._floating_bar.position_top_center()

        self._overlay.set_exclude_from_capture(self._config.ui.exclude_overlay_from_capture)
        self._thinking_hud.set_exclude_from_capture(self._config.ui.exclude_thinking_hud_from_capture)
        self._thinking_hud.set_position(self._config.ui.thinking_hud_position)
        self._thinking_hud.set_enabled(self._config.ui.show_thinking_hud)
        self._debug_panel.set_exclude_from_capture(self._config.ui.exclude_debug_panel_from_capture)
        if self._config.ui.show_debug_panel:
            self._debug_panel.position_default()
            self._debug_panel.show()
        else:
            self._debug_panel.hide()

        self._overlay.show()
        self._floating_bar.show()
        if not is_offscreen_platform():
            self.hide()

        if self._orchestrator is not None:
            self._async_thread.submit(
                self._orchestrator.start_streaming_mode(),
                on_error=self._on_async_error,
            )
        self.streaming_state_changed.emit(True)

    def exit_streaming_mode(self) -> None:
        if not self._is_streaming_mode:
            return
        self._is_streaming_mode = False
        self._sync_cta_button()

        self._overlay.clear_all()
        self._overlay.hide()
        self._thinking_hud.clear_hud()
        self._debug_panel.hide()
        self._floating_bar.hide_confirm_drawer()
        self._floating_bar.hide()

        if not is_offscreen_platform():
            self.show()
            self.raise_()
            self.activateWindow()

        if self._orchestrator is not None:
            self._async_thread.submit(
                self._orchestrator.stop_streaming_mode(),
                on_error=self._on_async_error,
            )
        self.streaming_state_changed.emit(False)

    def toggle_streaming_mode(self) -> None:
        if self._is_streaming_mode:
            self.exit_streaming_mode()
        else:
            self.enter_streaming_mode()

    def show_trace_inspector(self) -> None:
        self._trace_inspector.set_exclude_from_capture(self._config.ui.exclude_inspector_from_capture)
        self._trace_inspector.show()
        if not is_offscreen_platform():
            self._trace_inspector.raise_()
        self._floating_bar.set_trace_button_checked(True)

    def _on_trace_toggled(self, checked: bool) -> None:
        if checked:
            self.show_trace_inspector()
        else:
            self._trace_inspector.hide()

    # ------------------------------------------------------------------
    # Orchestrator Callbacks
    # ------------------------------------------------------------------
    def _on_text_intent_submitted(self, text: str, prev_hwnd: int) -> None:
        if self._orchestrator is None:
            return
        hwnd_arg = prev_hwnd if prev_hwnd > 0 else None
        self._async_thread.submit(
            self._orchestrator.submit_text_intent(text, prev_hwnd=hwnd_arg),
            on_error=self._on_async_error,
        )

    def _on_input_mode_changed(self, mode: InputMode) -> None:
        if self._orchestrator is not None:
            self._orchestrator.set_input_mode(mode)

    def _on_ptt_toggled(self, active: bool) -> None:
        if self._orchestrator is not None:
            self._orchestrator.set_ptt_active(active)

    def _on_pause_toggled(self, paused: bool) -> None:
        if self._orchestrator is None:
            return
        if paused:
            self._orchestrator.pause()
        else:
            self._orchestrator.resume()

    def _on_emergency_stop_clicked(self) -> None:
        if self._orchestrator is not None:
            self._orchestrator.emergency_stop("floating_bar_button")

    def _on_confirm_decision(self, approved: bool) -> None:
        if self._orchestrator is not None:
            self._orchestrator.confirm_pending_action(approved)

    def _on_async_error(self, exc: BaseException) -> None:
        logger.exception("Async orchestrator call failed", exc_info=exc)
        self._floating_bar.show_warning_banner(
            WarningBannerEvent(message=f"引擎执行异常: {exc}", severity="error")
        )

    # ------------------------------------------------------------------
    # Live Event Slots
    # ------------------------------------------------------------------
    def _on_state_changed(self, event: StateChangedEvent) -> None:
        label, _color, badge_key = state_visual(event.state, self._tokens)
        self.status_chip.set_status(label, badge_key)
        self._floating_bar.update_state(event)

    def _on_audio_level(self, event: AudioLevelEvent) -> None:
        self._floating_bar.update_audio_level(event)
        pct = max(0, min(100, int(round(event.rms_norm * 100.0))))
        self.settings_mic_meter.setValue(pct)
        state_txt = "检测到人声" if event.is_speech else "待机"
        self.settings_mic_level_lbl.setText(f"音量 {pct}% · {state_txt}")
        if not self._mic_available and event.rms_norm > 0:
            self._mic_available = True
            self._refresh_status_chips()

        mic_card = self.diag_cards.get("mic")
        if mic_card is not None:
            mic_card.set_level(event.rms_norm, event.is_speech)

    # ------------------------------------------------------------------
    # Diagnostics Execution & Rendering
    # ------------------------------------------------------------------
    def trigger_diagnostics(self) -> None:
        if self._orchestrator is None:
            fallback = DiagnosticsReport(
                checks=[
                    DiagnosticCheckResult(
                        name="Orchestrator",
                        ok=False,
                        detail="当前为独立 UI 模式，未挂载 OrchestratorEngine。",
                    )
                ]
            )
            self.apply_diagnostics_report(fallback)
            return

        self.run_diagnostics_btn.setEnabled(False)
        self.run_diagnostics_btn.setText("正在体检...")
        self.diag_summary_lbl.setText("正在非侵入式探测本地硬件与 DeepSeek HTTP/2 链路...")
        self._async_thread.submit(
            self._orchestrator.run_diagnostics(),
            on_done=self._on_diagnostics_done,
            on_error=self._on_diagnostics_error,
        )

    def _on_diagnostics_done(self, report: DiagnosticsReport) -> None:
        self.run_diagnostics_btn.setEnabled(True)
        self.run_diagnostics_btn.setText("重新体检")
        self.apply_diagnostics_report(report)

    def _on_diagnostics_error(self, exc: BaseException) -> None:
        self.run_diagnostics_btn.setEnabled(True)
        self.run_diagnostics_btn.setText("重新体检")
        self.diag_summary_lbl.setText(f"体检过程出现异常: {exc}")

    @staticmethod
    def _map_check_to_card_key(check_name: str) -> str | None:
        low = check_name.lower()
        if any(k in low for k in ("wda", "exclude", "affinity")):
            return "wda"
        if any(k in low for k in ("http", "deepseek", "api", "warmup", "network", "tls")):
            return "http2"
        if any(k in low for k in ("fast", "flash", "model", "llm")):
            return "fast_track"
        if any(k in low for k in ("bitblt", "capture", "screen", "vision", "dpi")):
            return "capture"
        if any(k in low for k in ("mic", "audio", "vad", "asr")):
            return "mic"
        if any(k in low for k in ("hotkey", "safety", "emergency", "f12")):
            return "hotkeys"
        return None

    def apply_diagnostics_report(self, report: DiagnosticsReport) -> None:
        self._last_report = report
        passed = sum(1 for c in report.checks if c.ok)
        total = len(report.checks)
        ts = time.strftime("%H:%M:%S", time.localtime(report.timestamp_wall))
        status_txt = "全部通过" if report.all_ok else f"通过 {passed}/{total}"
        self.diag_summary_lbl.setText(f"最近体检 ({ts}): {status_txt}")

        mapped_keys: set[str] = set()
        unmapped: list[str] = []
        http2_check: DiagnosticCheckResult | None = None
        for check in report.checks:
            key = self._map_check_to_card_key(check.name)
            if key is not None and key in self.diag_cards:
                self.diag_cards[key].set_result(check)
                mapped_keys.add(key)
                if key == "http2":
                    http2_check = check
                elif key == "mic":
                    self._mic_available = bool(check.ok)
            else:
                mark = "OK" if check.ok else "FAIL"
                lat = f" ({check.latency_ms:.1f}ms)" if check.latency_ms > 0 else ""
                unmapped.append(f"[{mark}] {check.name}{lat}: {check.detail}")

        if "fast_track" not in mapped_keys and http2_check is not None:
            self.diag_cards["fast_track"].set_result(
                DiagnosticCheckResult(
                    name="fast_track",
                    ok=http2_check.ok,
                    latency_ms=http2_check.latency_ms,
                    detail=f"model={self._config.model.fast_model}, verifier={self._config.model.verifier_effort}",
                )
            )
        if "wda" not in mapped_keys:
            wda_enabled = self._config.ui.exclude_bar_from_capture
            wda_detail = (
                "已启用 WDA_EXCLUDEFROMCAPTURE (0x11)"
                if wda_enabled
                else "配置中已关闭防截屏隐身"
            )
            self.diag_cards["wda"].set_result(
                DiagnosticCheckResult(
                    name="wda",
                    ok=True,
                    latency_ms=0.0,
                    detail=wda_detail,
                )
            )

        self._refresh_status_chips()
        self.diag_extra_lbl.setText("  |  ".join(unmapped))
        self.diagnostics_completed.emit(report)

    # ------------------------------------------------------------------
    # Settings Form Load / Save
    # ------------------------------------------------------------------
    def _populate_audio_devices(self) -> None:
        self.audio_device_combo.clear()
        self.audio_device_combo.addItem("系统默认麦克风 (自动 16kHz / WASAPI 48kHz 降采样)", "")
        if self._audio_devices_provider is None:
            self._mic_available = False
            return
        try:
            devices = self._audio_devices_provider()
        except Exception:
            logger.debug("Failed to enumerate audio input devices", exc_info=True)
            self._mic_available = False
            return
        self._mic_available = len(devices) > 0
        for dev in devices:
            name = str(dev.get("name") or "").strip()
            if not name:
                continue
            sr = dev.get("default_samplerate")
            suffix = f" ({int(sr)} Hz)" if sr else ""
            self.audio_device_combo.addItem(f"{name}{suffix}", name)

    def _sync_collage_tooltip(self) -> None:
        idx = self.collage_mode_combo.currentIndex()
        if 0 <= idx < len(COLLAGE_STRATEGY_OPTIONS):
            tip = COLLAGE_STRATEGY_OPTIONS[idx][2]
            self.collage_mode_combo.setToolTip(tip)
            self.collage_hint_lbl.setText(tip)

    def _on_toggle_api_key_visibility(self, visible: bool) -> None:
        self.api_key_edit.setEchoMode(
            QLineEdit.EchoMode.Normal if visible else QLineEdit.EchoMode.Password
        )
        self.toggle_key_vis_btn.setText("隐藏" if visible else "显示")

    def save_api_key(self) -> Path | None:
        raw_key = self.api_key_edit.text().strip()
        if not raw_key:
            self.api_key_status_lbl.setText("请输入有效的 DEEPSEEK_API_KEY 后再保存。")
            self._refresh_status_chips()
            return None
        saved_path = save_api_key_to_dotenv(raw_key, self._env_path)
        self.dotenv_path_lbl.setText(f".env 路径: {saved_path}")
        self.api_key_status_lbl.setText(f"已安全写入本地 {saved_path.name}（绝不写入 config.json）")
        self._refresh_status_chips()
        self.api_key_saved.emit(raw_key)
        return saved_path

    def _current_tts_voice_value(self) -> str:
        idx = self.tts_voice_combo.currentIndex()
        cur_txt = self.tts_voice_combo.currentText().strip()
        if idx >= 0 and self.tts_voice_combo.itemText(idx) == cur_txt:
            return str(self.tts_voice_combo.itemData(idx) or "")
        return cur_txt

    def load_config_into_form(self, cfg: AppConfig) -> None:
        # Theme & Acrylic
        for tid, swatch in self._theme_swatches.items():
            swatch.blockSignals(True)
            swatch.setChecked(tid == cfg.ui.theme_id)
            swatch.blockSignals(False)
        self.enable_acrylic_cb.blockSignals(True)
        self.enable_acrylic_cb.setChecked(bool(cfg.ui.enable_acrylic_blur))
        self.enable_acrylic_cb.blockSignals(False)

        # Engine
        self.base_url_edit.setText(cfg.model.base_url)
        self.fast_model_edit.setText(cfg.model.fast_model)
        self.max_steps_spin.setValue(int(cfg.model.max_steps_per_epoch))
        self.verifier_every_k_spin.setValue(int(cfg.model.verifier_every_k_steps))
        self.enable_precision_judge_cb.setChecked(bool(cfg.model.enable_precision_judge))
        eff_idx = self.verifier_effort_combo.findData(cfg.model.verifier_effort)
        if eff_idx >= 0:
            self.verifier_effort_combo.setCurrentIndex(eff_idx)

        # Thinking HUD & TTS
        self.show_thinking_hud_cb.setChecked(bool(cfg.ui.show_thinking_hud))
        self.show_debug_panel_cb.setChecked(bool(cfg.ui.show_debug_panel))
        pos_idx = self.thinking_hud_pos_combo.findData(cfg.ui.thinking_hud_position)
        if pos_idx >= 0:
            self.thinking_hud_pos_combo.setCurrentIndex(pos_idx)
        self.tts_enabled_cb.setChecked(bool(cfg.tts.enabled))
        prov_idx = self.tts_provider_combo.findData(cfg.tts.provider)
        if prov_idx >= 0:
            self.tts_provider_combo.setCurrentIndex(prov_idx)
        v_idx = self.tts_voice_combo.findData(cfg.tts.voice)
        if v_idx >= 0:
            self.tts_voice_combo.setCurrentIndex(v_idx)
        else:
            self.tts_voice_combo.setEditText(cfg.tts.voice)
        vol_pct = max(0, min(100, int(round(cfg.tts.volume * 100))))
        self.tts_volume_slider.setValue(vol_pct)
        self.tts_volume_lbl.setText(f"{vol_pct}%")
        self.tts_speak_fast_cb.setChecked(bool(cfg.tts.speak_fast_say))
        self.tts_speak_verifier_cb.setChecked(bool(cfg.tts.speak_verifier_updates))
        self.tts_gate_vad_cb.setChecked(bool(cfg.tts.gate_vad_while_speaking))

        # Vision
        col_idx = self.collage_mode_combo.findData(cfg.vision.collage_mode.value)
        if col_idx >= 0:
            self.collage_mode_combo.setCurrentIndex(col_idx)
        self._sync_collage_tooltip()
        self.jpeg_quality_spin.setValue(int(cfg.vision.jpeg_quality))
        self.burst_interval_spin.setValue(int(cfg.vision.burst_probe_interval_ms))
        self.force_720p_cb.setChecked(bool(cfg.vision.force_720p))

        # Audio
        dev_idx = self.audio_device_combo.findData(cfg.audio.device_name)
        if dev_idx >= 0:
            self.audio_device_combo.setCurrentIndex(dev_idx)
        elif cfg.audio.device_name:
            self.audio_device_combo.addItem(cfg.audio.device_name, cfg.audio.device_name)
            self.audio_device_combo.setCurrentIndex(self.audio_device_combo.count() - 1)

        mode_idx = self.default_input_mode_combo.findData(cfg.ui.default_input_mode.value)
        if mode_idx >= 0:
            self.default_input_mode_combo.setCurrentIndex(mode_idx)
        self.rms_threshold_spin.setValue(int(round(cfg.audio.rms_threshold)))
        self.ptt_cb.setChecked(bool(cfg.audio.push_to_talk))
        self.interim_asr_cb.setChecked(bool(cfg.audio.enable_interim_asr))
        self.voice_barge_in_cb.setChecked(bool(cfg.audio.enable_voice_barge_in))

        # Safety & Privacy
        allow_all_risky = bool(cfg.safety.allow_all_risky_actions)
        self.allow_all_risky_cb.blockSignals(True)
        self.allow_all_risky_cb.setChecked(allow_all_risky)
        self.allow_all_risky_cb.blockSignals(False)
        self.confirm_destructive_cb.blockSignals(True)
        self.confirm_destructive_cb.setChecked(False if allow_all_risky else bool(cfg.safety.confirm_destructive))
        self.confirm_destructive_cb.setEnabled(not allow_all_risky)
        self.confirm_destructive_cb.blockSignals(False)
        if hasattr(self, "allow_all_risky_hint_lbl"):
            self.allow_all_risky_hint_lbl.setVisible(allow_all_risky)
        if hasattr(self, "risky_mode_chip"):
            self.risky_mode_chip.setVisible(allow_all_risky)
        self.mouse_yield_cb.setChecked(bool(cfg.safety.enable_mouse_yield))
        self.mouse_yield_threshold_spin.setValue(int(cfg.safety.mouse_yield_threshold_px))
        self.double_esc_cb.setChecked(bool(cfg.safety.enable_double_esc_abort))
        self.exclude_bar_cb.setChecked(bool(cfg.ui.exclude_bar_from_capture))
        self.exclude_overlay_cb.setChecked(bool(cfg.ui.exclude_overlay_from_capture))
        self.exclude_inspector_cb.setChecked(bool(cfg.ui.exclude_inspector_from_capture))
        self.exclude_thinking_hud_cb.setChecked(bool(cfg.ui.exclude_thinking_hud_from_capture))
        self.exclude_debug_panel_cb.setChecked(bool(cfg.ui.exclude_debug_panel_from_capture))
        self.minimize_to_tray_cb.setChecked(bool(cfg.ui.minimize_to_tray))

        self.dry_run_btn.blockSignals(True)
        self.dry_run_btn.setChecked(bool(cfg.safety.dry_run))
        self.dry_run_btn.blockSignals(False)
        self._sync_dry_run_button_text(bool(cfg.safety.dry_run))
        if hasattr(self, "tray_action_dry_run"):
            self.tray_action_dry_run.blockSignals(True)
            self.tray_action_dry_run.setChecked(bool(cfg.safety.dry_run))
            self.tray_action_dry_run.blockSignals(False)

    def build_config_from_form(self) -> AppConfig:
        raw = self._config.model_dump(mode="python")

        selected_theme = self._theme_manager.current_theme_id
        for tid, swatch in self._theme_swatches.items():
            if swatch.isChecked():
                selected_theme = tid
                break

        raw["model"]["base_url"] = self.base_url_edit.text().strip() or "https://api.deepseek.com"
        raw["model"]["fast_model"] = self.fast_model_edit.text().strip() or "deepseek-flash"
        raw["model"]["max_steps_per_epoch"] = int(self.max_steps_spin.value())
        raw["model"]["verifier_every_k_steps"] = int(self.verifier_every_k_spin.value())
        raw["model"]["enable_precision_judge"] = bool(self.enable_precision_judge_cb.isChecked())
        raw["model"]["verifier_effort"] = self.verifier_effort_combo.currentData() or "low"

        raw["vision"]["collage_mode"] = (
            self.collage_mode_combo.currentData() or CollageMode.HYBRID_DELTA_BURST.value
        )
        raw["vision"]["jpeg_quality"] = int(self.jpeg_quality_spin.value())
        raw["vision"]["burst_probe_interval_ms"] = int(self.burst_interval_spin.value())
        raw["vision"]["force_720p"] = bool(self.force_720p_cb.isChecked())

        raw["audio"]["device_name"] = str(self.audio_device_combo.currentData() or "")
        raw["audio"]["rms_threshold"] = float(self.rms_threshold_spin.value())
        raw["audio"]["push_to_talk"] = bool(self.ptt_cb.isChecked())
        raw["audio"]["enable_interim_asr"] = bool(self.interim_asr_cb.isChecked())
        raw["audio"]["enable_voice_barge_in"] = bool(self.voice_barge_in_cb.isChecked())

        raw["tts"]["enabled"] = bool(self.tts_enabled_cb.isChecked())
        raw["tts"]["provider"] = self.tts_provider_combo.currentData() or "auto"
        raw["tts"]["voice"] = self._current_tts_voice_value()
        raw["tts"]["volume"] = round(self.tts_volume_slider.value() / 100.0, 2)
        raw["tts"]["speak_fast_say"] = bool(self.tts_speak_fast_cb.isChecked())
        raw["tts"]["speak_verifier_updates"] = bool(self.tts_speak_verifier_cb.isChecked())
        raw["tts"]["gate_vad_while_speaking"] = bool(self.tts_gate_vad_cb.isChecked())

        allow_all_risky = bool(self.allow_all_risky_cb.isChecked())
        raw["safety"]["allow_all_risky_actions"] = allow_all_risky
        raw["safety"]["confirm_destructive"] = (
            False if allow_all_risky else bool(self.confirm_destructive_cb.isChecked())
        )
        raw["safety"]["enable_mouse_yield"] = bool(self.mouse_yield_cb.isChecked())
        raw["safety"]["mouse_yield_threshold_px"] = int(self.mouse_yield_threshold_spin.value())
        raw["safety"]["enable_double_esc_abort"] = bool(self.double_esc_cb.isChecked())
        raw["safety"]["dry_run"] = bool(self.dry_run_btn.isChecked())

        raw["ui"]["theme_id"] = selected_theme.value
        raw["ui"]["enable_acrylic_blur"] = bool(self.enable_acrylic_cb.isChecked())
        raw["ui"]["show_thinking_hud"] = bool(self.show_thinking_hud_cb.isChecked())
        raw["ui"]["show_debug_panel"] = bool(self.show_debug_panel_cb.isChecked())
        raw["ui"]["thinking_hud_position"] = self.thinking_hud_pos_combo.currentData() or "top_center"
        raw["ui"]["default_input_mode"] = (
            self.default_input_mode_combo.currentData() or InputMode.VOICE.value
        )
        raw["ui"]["exclude_bar_from_capture"] = bool(self.exclude_bar_cb.isChecked())
        raw["ui"]["exclude_overlay_from_capture"] = bool(self.exclude_overlay_cb.isChecked())
        raw["ui"]["exclude_inspector_from_capture"] = bool(self.exclude_inspector_cb.isChecked())
        raw["ui"]["exclude_thinking_hud_from_capture"] = bool(self.exclude_thinking_hud_cb.isChecked())
        raw["ui"]["exclude_debug_panel_from_capture"] = bool(self.exclude_debug_panel_cb.isChecked())
        raw["ui"]["minimize_to_tray"] = bool(self.minimize_to_tray_cb.isChecked())
        return AppConfig.model_validate(raw)

    def save_settings(self) -> AppConfig | None:
        try:
            updated = self.build_config_from_form()
        except ValidationError as exc:
            self.settings_status_lbl.setText(f"配置校验失败: {exc.errors()[0]['msg']}")
            return None
        path = save_app_config(updated, self._config_path)
        self._config = updated

        # Propagate live UI surfaces immediately
        self._theme_manager.set_theme(
            updated.ui.theme_id,
            enable_acrylic=updated.ui.enable_acrylic_blur,
        )
        self._floating_bar.set_push_to_talk_enabled(updated.audio.push_to_talk)
        self._floating_bar.set_exclude_from_capture(updated.ui.exclude_bar_from_capture)
        self._floating_bar.set_tts_enabled(updated.tts.enabled)
        self._floating_bar.set_hud_enabled(updated.ui.show_thinking_hud)
        self._floating_bar.set_debug_button_checked(updated.ui.show_debug_panel)
        self._thinking_hud.set_enabled(updated.ui.show_thinking_hud)
        self._thinking_hud.set_position(updated.ui.thinking_hud_position)
        self._thinking_hud.set_exclude_from_capture(updated.ui.exclude_thinking_hud_from_capture)
        self._debug_panel.set_exclude_from_capture(updated.ui.exclude_debug_panel_from_capture)
        if self._is_streaming_mode:
            if updated.ui.show_debug_panel:
                self._debug_panel.show()
            else:
                self._debug_panel.hide()
        self._overlay.set_exclude_from_capture(updated.ui.exclude_overlay_from_capture)
        self._trace_inspector.set_exclude_from_capture(updated.ui.exclude_inspector_from_capture)
        self._refresh_status_chips()

        self.settings_status_lbl.setText(f"设置已保存至 {path}")
        self.config_updated.emit(updated)
        return updated

    def _reset_settings_to_defaults(self) -> None:
        defaults = AppConfig()
        self.load_config_into_form(defaults)
        self.select_theme(defaults.ui.theme_id)
        self.settings_status_lbl.setText("已填充默认值（点击“保存设置”写入 config.json）")

    # ------------------------------------------------------------------
    # Historical Sessions Browser
    # ------------------------------------------------------------------
    def refresh_sessions(self) -> list[Path]:
        self.sessions_list.clear()
        found: list[Path] = []
        if not self._sessions_dir.is_dir():
            self.sessions_hint_lbl.setText(f"暂无历史会话记录（目录: {self._sessions_dir}）")
            return found

        candidates = sorted(
            (p for p in self._sessions_dir.iterdir() if p.is_dir() and (p / "trace.jsonl").is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for sess_dir in candidates:
            trace_file = sess_dir / "trace.jsonl"
            try:
                line_count = sum(1 for ln in trace_file.read_text(encoding="utf-8").splitlines() if ln.strip())
            except Exception:
                line_count = 0
            frames_dir = sess_dir / "frames"
            frame_count = len(list(frames_dir.glob("*.jpg"))) if frames_dir.is_dir() else 0
            mtime = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(trace_file.stat().st_mtime))
            item = QListWidgetItem(
                f"{sess_dir.name}   ·   {line_count} 条事件 · {frame_count} 张截图   ({mtime})"
            )
            item.setData(Qt.ItemDataRole.UserRole, str(sess_dir))
            self.sessions_list.addItem(item)
            found.append(sess_dir)

        if found:
            self.sessions_hint_lbl.setText(f"共找到 {len(found)} 个历史会话，双击即可在 Trace 检查器中打开。")
            self.sessions_list.setCurrentRow(0)
        else:
            self.sessions_hint_lbl.setText(f"目录 {self._sessions_dir} 中暂无已录制的 trace.jsonl。")
        return found

    def open_session(self, session_dir: Path | str) -> int:
        count = self._trace_inspector.load_session_dir(session_dir)
        self.show_trace_inspector()
        return count

    def _open_selected_session(self) -> None:
        item = self.sessions_list.currentItem()
        if item is None:
            return
        raw = item.data(Qt.ItemDataRole.UserRole)
        if raw:
            self.open_session(Path(str(raw)))

    def _on_session_item_double_clicked(self, item: QListWidgetItem) -> None:
        raw = item.data(Qt.ItemDataRole.UserRole)
        if raw:
            self.open_session(Path(str(raw)))

    # ------------------------------------------------------------------
    # Clean Shutdown
    # ------------------------------------------------------------------
    def shutdown(self) -> None:
        if self._tray_icon is not None:
            try:
                self._tray_icon.hide()
            except Exception:
                pass
        self._overlay.clear_all()
        self._overlay.close()
        self._thinking_hud.clear_hud()
        self._thinking_hud.close()
        self._debug_panel.clear_events()
        self._debug_panel.close()
        self._floating_bar.close()
        self._trace_inspector.close()
        if self._owns_bridge:
            self._bridge.disconnect_bus()
        if self._owns_async_thread:
            self._async_thread.stop()
