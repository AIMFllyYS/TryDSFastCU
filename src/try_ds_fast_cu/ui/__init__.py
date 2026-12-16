"""PySide6-Essentials iOS Light Glassmorphism Multi-Theme Desktop UI surfaces."""

from .bridge import (
    AsyncEngineThread,
    QtEventBridge,
    apply_win32_ex_style,
    default_get_foreground_hwnd,
    default_restore_foreground_hwnd,
    default_set_exclude_from_capture,
    is_offscreen_platform,
)
from .debug_panel import DebugMiniPanel
from .dwm_glass import apply_dwm_glass, hex_to_rgb, rgb_to_win32_colorref
from .floating_bar import FloatingTopBar
from .icon import DEFAULT_ICON_SIZES, create_app_icon, render_app_image, render_app_pixmap
from .main_window import TAB_DIAGNOSTICS, TAB_SESSIONS, TAB_SETTINGS, WINDOW_TITLE, MainWindow
from .overlay_canvas import AnnotationOverlay, norm_size_to_logical, norm_to_logical
from .theme import (
    PALETTE,
    THEME_ORDER,
    THEMES,
    ThemeManager,
    ThemeTokens,
    apply_theme,
    build_app_stylesheet,
    event_kind_visual,
    get_theme_tokens,
    render_theme_qss,
    state_visual,
    verdict_visual,
)
from .thinking_hud import ThinkingGlassHud
from .trace_inspector import TraceInspectorWindow, ZoomableImageView
from .widgets import (
    GlassCard,
    GlassComboBox,
    GlassSpinBox,
    GlassVolumeBar,
    IosGlassSelect,
    IosSegmentedMenu,
    IosToggleSwitch,
    NoWheelSlider,
    StatusPillChip,
    ThemeSwatchCard,
)

__all__ = [
    "AnnotationOverlay",
    "AsyncEngineThread",
    "DEFAULT_ICON_SIZES",
    "DebugMiniPanel",
    "FloatingTopBar",
    "GlassCard",
    "GlassComboBox",
    "GlassSpinBox",
    "GlassVolumeBar",
    "IosGlassSelect",
    "IosSegmentedMenu",
    "IosToggleSwitch",
    "MainWindow",
    "NoWheelSlider",
    "PALETTE",
    "QtEventBridge",
    "StatusPillChip",
    "TAB_DIAGNOSTICS",
    "TAB_SESSIONS",
    "TAB_SETTINGS",
    "THEMES",
    "THEME_ORDER",
    "ThemeManager",
    "ThemeSwatchCard",
    "ThemeTokens",
    "ThinkingGlassHud",
    "TraceInspectorWindow",
    "WINDOW_TITLE",
    "ZoomableImageView",
    "apply_dwm_glass",
    "apply_theme",
    "apply_win32_ex_style",
    "build_app_stylesheet",
    "create_app_icon",
    "default_get_foreground_hwnd",
    "default_restore_foreground_hwnd",
    "default_set_exclude_from_capture",
    "event_kind_visual",
    "get_theme_tokens",
    "hex_to_rgb",
    "is_offscreen_platform",
    "norm_size_to_logical",
    "norm_to_logical",
    "render_app_image",
    "render_app_pixmap",
    "render_theme_qss",
    "rgb_to_win32_colorref",
    "state_visual",
    "verdict_visual",
]
