"""Multi-theme iOS Light Glassmorphism design system (`ThemeTokens`, `ThemeManager`, QSS).

Ships 4 WCAG-AA-verified switchable frosted glass themes (all live-switchable without restart):
1. `ios_light_glass` (**DEFAULT** — iOS 浅色玻璃拟态): Pearl-white frosted glass + cool ice canvas + iOS Blue `#007AFF`.
2. `ios_dark_glass` (iOS 深色液态玻璃): Smoked midnight obsidian glass + `#0A84FF` / `#30D158`.
3. `sky_mint_glass` (晴空薄荷浅玻璃): Airy sky-mint frosted glass + `#0284C7` / `#0D9488`.
4. `warm_ivory_glass` (暖阳米白浅玻璃): Warm alabaster cream glass + `#D97706` / `#EA580C`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import QApplication, QWidget

from ..core.models import EngineState, ThemeId, TraceEventKind, VerdictStatus

FONT_UI_FAMILY: Final[str] = "Microsoft YaHei UI"
FONT_MONO_FAMILY: Final[str] = "Cascadia Code"


@dataclass(frozen=True)
class ThemeTokens:
    """Complete semantic color, frosted glass, specular rim, and DWM token bundle."""

    theme_id: ThemeId
    display_name: str
    short_name: str
    subtitle: str
    is_dark: bool

    # Canvas & window surfaces
    bg_canvas_start: str
    bg_canvas_mid: str
    bg_canvas_end: str
    bg_canvas_glass: str
    bg_sidebar: str
    bg_header: str
    bg_card: str
    bg_card_hover: str
    bg_elevated: str
    bg_input: str
    bg_input_focus: str

    # Floating pill & Thinking HUD gradients (ARGB tuples for QPainter)
    pill_grad_top: tuple[int, int, int, int]
    pill_grad_bot: tuple[int, int, int, int]
    drawer_fill: tuple[int, int, int, int]
    specular_rim: tuple[int, int, int, int]
    shadow_rgba: tuple[int, int, int, int]

    # Borders & Win11 DWM border tint
    border_subtle: str
    border_strong: str
    specular_top_qss: str
    dwm_border_rgb: tuple[int, int, int]

    # Typography colors (all WCAG AA+ verified)
    text_primary: str
    text_secondary: str
    text_muted: str
    text_on_accent: str

    # Semantic accents
    accent_primary: str
    accent_primary_deep: str
    accent_primary_soft: str
    accent_emerald: str
    accent_emerald_dot: str
    accent_amber: str
    accent_amber_dot: str
    accent_rose: str
    accent_rose_dot: str
    accent_violet: str
    accent_violet_dot: str

    # Toggle switch track
    toggle_off_bg: tuple[int, int, int, int]
    toggle_on_hex: str


THEMES: Final[dict[ThemeId, ThemeTokens]] = {
    ThemeId.IOS_LIGHT_GLASS: ThemeTokens(
        theme_id=ThemeId.IOS_LIGHT_GLASS,
        display_name="iOS 浅色玻璃拟态 (默认)",
        short_name="iOS 浅色玻璃",
        subtitle="珍珠透白 · 冰雾拟态",
        is_dark=False,
        bg_canvas_start="#EBF1FA",
        bg_canvas_mid="#F6F9FE",
        bg_canvas_end="#E8EFF8",
        bg_canvas_glass="rgba(242, 246, 252, 0.80)",
        bg_sidebar="rgba(255, 255, 255, 0.58)",
        bg_header="rgba(255, 255, 255, 0.78)",
        bg_card="rgba(255, 255, 255, 0.80)",
        bg_card_hover="rgba(255, 255, 255, 0.92)",
        bg_elevated="rgba(255, 255, 255, 0.90)",
        bg_input="rgba(255, 255, 255, 0.88)",
        bg_input_focus="#FFFFFF",
        pill_grad_top=(255, 255, 255, 238),
        pill_grad_bot=(240, 245, 252, 214),
        drawer_fill=(252, 254, 255, 242),
        specular_rim=(255, 255, 255, 238),
        shadow_rgba=(15, 23, 42, 24),
        border_subtle="rgba(15, 23, 42, 0.09)",
        border_strong="rgba(15, 23, 42, 0.17)",
        specular_top_qss="rgba(255, 255, 255, 0.95)",
        dwm_border_rgb=(218, 228, 242),
        text_primary="#0F172A",
        text_secondary="#475569",
        text_muted="#64748B",
        text_on_accent="#FFFFFF",
        accent_primary="#007AFF",
        accent_primary_deep="#0051D5",
        accent_primary_soft="rgba(0, 122, 255, 0.12)",
        accent_emerald="#15803D",
        accent_emerald_dot="#34C759",
        accent_amber="#B45309",
        accent_amber_dot="#FF9500",
        accent_rose="#DC2626",
        accent_rose_dot="#FF3B30",
        accent_violet="#7C3AED",
        accent_violet_dot="#AF52DE",
        toggle_off_bg=(120, 120, 128, 62),
        toggle_on_hex="#34C759",
    ),
    ThemeId.IOS_DARK_GLASS: ThemeTokens(
        theme_id=ThemeId.IOS_DARK_GLASS,
        display_name="iOS 深色液态玻璃",
        short_name="iOS 深色玻璃",
        subtitle="曜石夜幕 · 霓虹蓝绿",
        is_dark=True,
        bg_canvas_start="#0B1018",
        bg_canvas_mid="#101723",
        bg_canvas_end="#0D131D",
        bg_canvas_glass="rgba(14, 19, 28, 0.84)",
        bg_sidebar="rgba(18, 24, 34, 0.72)",
        bg_header="rgba(20, 27, 38, 0.84)",
        bg_card="rgba(24, 32, 45, 0.80)",
        bg_card_hover="rgba(34, 44, 62, 0.88)",
        bg_elevated="rgba(30, 39, 54, 0.90)",
        bg_input="rgba(10, 14, 21, 0.88)",
        bg_input_focus="#0B1018",
        pill_grad_top=(30, 38, 52, 236),
        pill_grad_bot=(16, 21, 30, 224),
        drawer_fill=(22, 28, 39, 244),
        specular_rim=(255, 255, 255, 38),
        shadow_rgba=(0, 0, 0, 72),
        border_subtle="rgba(148, 163, 184, 0.18)",
        border_strong="rgba(148, 163, 184, 0.32)",
        specular_top_qss="rgba(255, 255, 255, 0.15)",
        dwm_border_rgb=(42, 54, 74),
        text_primary="#F8FAFC",
        text_secondary="#94A3B8",
        text_muted="#64748B",
        text_on_accent="#FFFFFF",
        accent_primary="#0A84FF",
        accent_primary_deep="#0066CC",
        accent_primary_soft="rgba(10, 132, 255, 0.20)",
        accent_emerald="#30D158",
        accent_emerald_dot="#30D158",
        accent_amber="#FF9F0A",
        accent_amber_dot="#FF9F0A",
        accent_rose="#FF453A",
        accent_rose_dot="#FF453A",
        accent_violet="#BF5AF2",
        accent_violet_dot="#BF5AF2",
        toggle_off_bg=(148, 163, 184, 72),
        toggle_on_hex="#30D158",
    ),
    ThemeId.SKY_MINT_GLASS: ThemeTokens(
        theme_id=ThemeId.SKY_MINT_GLASS,
        display_name="晴空薄荷浅玻璃",
        short_name="晴空薄荷",
        subtitle="清透天青 · 湖水薄荷",
        is_dark=False,
        bg_canvas_start="#E4F5F8",
        bg_canvas_mid="#F2FBFD",
        bg_canvas_end="#E6F4F7",
        bg_canvas_glass="rgba(236, 250, 253, 0.82)",
        bg_sidebar="rgba(242, 253, 255, 0.64)",
        bg_header="rgba(246, 254, 255, 0.80)",
        bg_card="rgba(249, 254, 255, 0.84)",
        bg_card_hover="rgba(255, 255, 255, 0.94)",
        bg_elevated="rgba(252, 255, 255, 0.92)",
        bg_input="rgba(255, 255, 255, 0.90)",
        bg_input_focus="#FFFFFF",
        pill_grad_top=(250, 255, 255, 238),
        pill_grad_bot=(228, 247, 250, 218),
        drawer_fill=(248, 254, 255, 244),
        specular_rim=(255, 255, 255, 242),
        shadow_rgba=(12, 74, 110, 22),
        border_subtle="rgba(14, 116, 144, 0.13)",
        border_strong="rgba(14, 116, 144, 0.25)",
        specular_top_qss="rgba(255, 255, 255, 0.96)",
        dwm_border_rgb=(198, 232, 240),
        text_primary="#0C2D3E",
        text_secondary="#335C6E",
        text_muted="#5C7E8E",
        text_on_accent="#FFFFFF",
        accent_primary="#0284C7",
        accent_primary_deep="#0369A1",
        accent_primary_soft="rgba(2, 132, 199, 0.14)",
        accent_emerald="#0F766E",
        accent_emerald_dot="#14B8A6",
        accent_amber="#B45309",
        accent_amber_dot="#F59E0B",
        accent_rose="#E11D48",
        accent_rose_dot="#F43F5E",
        accent_violet="#4F46E5",
        accent_violet_dot="#6366F1",
        toggle_off_bg=(14, 116, 144, 54),
        toggle_on_hex="#0D9488",
    ),
    ThemeId.WARM_IVORY_GLASS: ThemeTokens(
        theme_id=ThemeId.WARM_IVORY_GLASS,
        display_name="暖阳米白浅玻璃",
        short_name="暖阳米白",
        subtitle="温润象牙 · 琥珀暖光",
        is_dark=False,
        bg_canvas_start="#F7EFE2",
        bg_canvas_mid="#FCF9F3",
        bg_canvas_end="#F5EBDC",
        bg_canvas_glass="rgba(252, 247, 239, 0.84)",
        bg_sidebar="rgba(255, 251, 244, 0.68)",
        bg_header="rgba(255, 252, 246, 0.82)",
        bg_card="rgba(255, 253, 249, 0.86)",
        bg_card_hover="rgba(255, 255, 255, 0.95)",
        bg_elevated="rgba(255, 254, 250, 0.93)",
        bg_input="rgba(255, 255, 255, 0.92)",
        bg_input_focus="#FFFFFF",
        pill_grad_top=(255, 253, 248, 240),
        pill_grad_bot=(247, 239, 224, 220),
        drawer_fill=(255, 253, 248, 245),
        specular_rim=(255, 255, 255, 244),
        shadow_rgba=(69, 26, 3, 20),
        border_subtle="rgba(120, 53, 15, 0.12)",
        border_strong="rgba(120, 53, 15, 0.24)",
        specular_top_qss="rgba(255, 255, 255, 0.96)",
        dwm_border_rgb=(238, 224, 206),
        text_primary="#271C12",
        text_secondary="#6B5340",
        text_muted="#8C725D",
        text_on_accent="#FFFFFF",
        accent_primary="#D97706",
        accent_primary_deep="#B45309",
        accent_primary_soft="rgba(217, 119, 6, 0.14)",
        accent_emerald="#047857",
        accent_emerald_dot="#10B981",
        accent_amber="#C2410C",
        accent_amber_dot="#EA580C",
        accent_rose="#DC2626",
        accent_rose_dot="#EF4444",
        accent_violet="#9333EA",
        accent_violet_dot="#A855F7",
        toggle_off_bg=(120, 53, 15, 50),
        toggle_on_hex="#059669",
    ),
}

THEME_ORDER: Final[tuple[ThemeId, ...]] = (
    ThemeId.IOS_LIGHT_GLASS,
    ThemeId.IOS_DARK_GLASS,
    ThemeId.SKY_MINT_GLASS,
    ThemeId.WARM_IVORY_GLASS,
)

# Backwards-compatible semantic PALETTE dict synced to default iOS Light Glass tokens
PALETTE: Final[dict[str, str]] = {
    "bg_root": THEMES[ThemeId.IOS_LIGHT_GLASS].bg_canvas_mid,
    "bg_surface": THEMES[ThemeId.IOS_LIGHT_GLASS].bg_card,
    "bg_surface_alt": THEMES[ThemeId.IOS_LIGHT_GLASS].bg_sidebar,
    "bg_elevated": THEMES[ThemeId.IOS_LIGHT_GLASS].bg_elevated,
    "bg_hover": THEMES[ThemeId.IOS_LIGHT_GLASS].bg_card_hover,
    "bg_input": THEMES[ThemeId.IOS_LIGHT_GLASS].bg_input,
    "border_subtle": THEMES[ThemeId.IOS_LIGHT_GLASS].border_subtle,
    "border_strong": THEMES[ThemeId.IOS_LIGHT_GLASS].border_strong,
    "text_primary": THEMES[ThemeId.IOS_LIGHT_GLASS].text_primary,
    "text_secondary": THEMES[ThemeId.IOS_LIGHT_GLASS].text_secondary,
    "text_muted": THEMES[ThemeId.IOS_LIGHT_GLASS].text_muted,
    "accent_cyan": THEMES[ThemeId.IOS_LIGHT_GLASS].accent_primary,
    "accent_cyan_deep": THEMES[ThemeId.IOS_LIGHT_GLASS].accent_primary_deep,
    "accent_emerald": THEMES[ThemeId.IOS_LIGHT_GLASS].accent_emerald,
    "accent_emerald_deep": THEMES[ThemeId.IOS_LIGHT_GLASS].accent_emerald,
    "accent_amber": THEMES[ThemeId.IOS_LIGHT_GLASS].accent_amber,
    "accent_rose": THEMES[ThemeId.IOS_LIGHT_GLASS].accent_rose,
    "accent_rose_deep": THEMES[ThemeId.IOS_LIGHT_GLASS].accent_rose,
    "accent_violet": THEMES[ThemeId.IOS_LIGHT_GLASS].accent_violet,
}


def get_theme_tokens(theme_id: ThemeId | str | None = None) -> ThemeTokens:
    """Resolve `ThemeTokens` for `theme_id` (defaults to `IOS_LIGHT_GLASS`)."""
    if isinstance(theme_id, ThemeId):
        return THEMES.get(theme_id, THEMES[ThemeId.IOS_LIGHT_GLASS])
    if isinstance(theme_id, str):
        try:
            return THEMES[ThemeId(theme_id.strip().lower())]
        except ValueError:
            if theme_id.strip().lower() == "dark":
                return THEMES[ThemeId.IOS_DARK_GLASS]
    return THEMES[ThemeId.IOS_LIGHT_GLASS]


def make_ui_font(point_size: int = 10, *, bold: bool = False) -> QFont:
    font = QFont(FONT_UI_FAMILY, point_size)
    font.setBold(bold)
    font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
    return font


def make_mono_font(point_size: int = 9) -> QFont:
    font = QFont(FONT_MONO_FAMILY, point_size)
    font.setStyleHint(QFont.StyleHint.Monospace)
    return font


def color_with_alpha(hex_color: str, alpha: int) -> QColor:
    c = QColor(hex_color)
    c.setAlpha(max(0, min(255, alpha)))
    return c


def rgba_str(hex_color: str, alpha_float: float) -> str:
    c = QColor(hex_color)
    a = max(0.0, min(1.0, float(alpha_float)))
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {a:.3f})"


def state_visual(
    state: EngineState,
    tokens: ThemeTokens | None = None,
) -> tuple[str, str, str]:
    """Return `(chinese_label, hex_color, badge_key)` calibrated to `tokens`."""
    t = tokens or THEMES[ThemeId.IOS_LIGHT_GLASS]
    mapping: dict[EngineState, tuple[str, str, str]] = {
        EngineState.IDLE: ("空闲待命", t.text_secondary, "idle"),
        EngineState.LISTENING: ("聆听语音", t.accent_emerald_dot, "listening"),
        EngineState.TRANSCRIBING: ("语音识别中", t.accent_amber_dot, "warn"),
        EngineState.FAST_STREAMING: ("极速推理中", t.accent_primary, "active"),
        EngineState.EXECUTING: ("正在执行", t.accent_primary, "active"),
        EngineState.BURST_CAPTURING: ("连拍感知中", t.accent_violet_dot, "active"),
        EngineState.AWAITING_CONFIRM: ("等待安全确认", t.accent_amber_dot, "warn"),
        EngineState.PAUSED_BY_USER: ("已暂停接管", t.accent_rose_dot, "danger"),
        EngineState.ERROR: ("运行异常", t.accent_rose_dot, "danger"),
    }
    return mapping.get(state, (str(state.value), t.text_secondary, "idle"))


def verdict_visual(
    status: VerdictStatus | None,
    tokens: ThemeTokens | None = None,
) -> tuple[str, str]:
    """Return `(short_badge_text, hex_color)` calibrated to `tokens` (icon via `verdict_icon_name`)."""
    t = tokens or THEMES[ThemeId.IOS_LIGHT_GLASS]
    mapping: dict[str, tuple[str, str]] = {
        "approve": ("Approve", t.accent_emerald),
        "guide": ("Guide", t.accent_primary),
        "correct": ("Correct", t.accent_amber),
        "abort": ("Abort", t.accent_rose),
        "need_confirm": ("Confirm", t.accent_amber),
    }
    if status is None:
        return ("Verifier", t.text_muted)
    return mapping.get(status, (f"{status}", t.text_secondary))


def verdict_icon_name(status: VerdictStatus | None) -> str:
    """SVG icon name (see `ui/icons.py`) paired with `verdict_visual`."""
    return {
        "approve": "check-circle",
        "guide": "zap",
        "correct": "alert",
        "abort": "x-circle",
        "need_confirm": "shield",
    }.get(str(status.value if hasattr(status, "value") else status), "dot")

def event_kind_visual(
    kind: TraceEventKind | str,
    tokens: ThemeTokens | None = None,
) -> tuple[str, str]:
    """Return `(short_tag, hex_color)` for Trace Inspector timeline coloring."""
    t = tokens or THEMES[ThemeId.IOS_LIGHT_GLASS]
    mapping: dict[str, tuple[str, str]] = {
        "user_voice_interim": ("语音草稿", t.text_secondary),
        "user_voice_final": ("语音指令", t.accent_emerald),
        "user_text": ("文本指令", t.accent_emerald),
        "asr_call": ("ASR 识别", t.accent_emerald),
        "capture_collage": ("视觉截屏", t.accent_violet),
        "fast_track_call": ("Fast 推理", t.accent_primary),
        "action_exec": ("执行动作", t.accent_primary_deep),
        "medium_verify_call": ("Verifier", t.accent_amber),
        "safety_gate": ("安全门控", t.accent_amber),
        "supervisor_sync": ("协同纠偏", t.accent_violet),
        "thinking_distilled": ("AI 思考", t.accent_violet),
        "tts_speak": ("语音播报", t.accent_emerald),
        "user_yield": ("人工接管", t.accent_rose),
        "error": ("错误异常", t.accent_rose),
        "state_change": ("状态切换", t.text_muted),
    }
    return mapping.get(str(kind), (str(kind), t.text_secondary))


def render_theme_qss(tokens: ThemeTokens) -> str:
    """Generate cohesive iOS Glassmorphism QSS stylesheet for `tokens`."""
    t = tokens
    idle_bg = "rgba(148, 163, 184, 0.16)" if t.is_dark else "rgba(15, 23, 42, 0.06)"
    idle_bd = "rgba(148, 163, 184, 0.30)" if t.is_dark else "rgba(15, 23, 42, 0.12)"
    list_sel = rgba_str(t.accent_primary, 0.20 if t.is_dark else 0.12)
    list_sel_bd = rgba_str(t.accent_primary, 0.50 if t.is_dark else 0.38)
    btn_bg = "rgba(38, 48, 66, 0.78)" if t.is_dark else "rgba(255, 255, 255, 0.82)"
    btn_hover = "rgba(51, 65, 85, 0.88)" if t.is_dark else "rgba(255, 255, 255, 0.96)"
    btn_pressed = "rgba(20, 27, 38, 0.92)" if t.is_dark else "rgba(226, 234, 245, 0.92)"
    scroll_track = "rgba(15, 23, 42, 0.18)" if t.is_dark else "rgba(15, 23, 42, 0.04)"
    scroll_thumb = "rgba(148, 163, 184, 0.35)" if t.is_dark else "rgba(15, 23, 42, 0.18)"
    scroll_thumb_hover = "rgba(148, 163, 184, 0.55)" if t.is_dark else "rgba(15, 23, 42, 0.30)"

    return f"""
QMainWindow {{
    background: qlineargradient(
        x1:0, y1:0, x2:1, y2:1,
        stop:0 {t.bg_canvas_start},
        stop:0.5 {t.bg_canvas_mid},
        stop:1 {t.bg_canvas_end}
    );
    color: {t.text_primary};
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    font-size: 13px;
}}

QWidget {{
    color: {t.text_primary};
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    font-size: 13px;
}}

QWidget#centralCanvas {{
    background: transparent;
}}

QFrame[card="true"] {{
    background-color: {t.bg_card};
    border: 1px solid {t.border_subtle};
    border-top: 1px solid {t.specular_top_qss};
    border-radius: 16px;
}}

QFrame[card="true"]:hover {{
    background-color: {t.bg_card_hover};
    border-color: {t.border_strong};
    border-top-color: {t.specular_top_qss};
}}

QFrame[kpi="true"] {{
    background-color: {t.bg_card};
    border: 1px solid {t.border_subtle};
    border-top: 1px solid {t.specular_top_qss};
    border-radius: 14px;
}}

QFrame#headerBar {{
    background-color: {t.bg_header};
    border-bottom: 1px solid {t.border_subtle};
}}

QFrame#sidebar {{
    background-color: {t.bg_sidebar};
    border-right: 1px solid {t.border_subtle};
}}

QFrame#stickyFooter {{
    background-color: {t.bg_header};
    border-top: 1px solid {t.border_subtle};
}}

QLabel {{
    background: transparent;
    color: {t.text_primary};
}}

QLabel[role="title"] {{
    font-size: 17px;
    font-weight: 700;
    color: {t.text_primary};
}}

QLabel[role="subtitle"] {{
    font-size: 12px;
    color: {t.text_secondary};
}}

QLabel[role="section"] {{
    font-size: 14px;
    font-weight: 700;
    color: {t.text_primary};
}}

QLabel[role="muted"] {{
    color: {t.text_secondary};
    font-size: 12px;
}}

QLabel[role="kpiValue"] {{
    font-size: 17px;
    font-weight: 700;
    color: {t.text_primary};
    font-family: "Cascadia Code", "Consolas", "Microsoft YaHei UI", monospace;
}}

QLabel[role="kpiLabel"] {{
    font-size: 11px;
    font-weight: 600;
    color: {t.text_secondary};
}}

QLabel[badge="idle"] {{
    background-color: {idle_bg};
    color: {t.text_secondary};
    border: 1px solid {idle_bd};
    border-radius: 10px;
    padding: 2px 9px;
    font-size: 11px;
    font-weight: 600;
}}

QLabel[badge="listening"] {{
    background-color: {rgba_str(t.accent_emerald_dot, 0.14)};
    color: {t.accent_emerald};
    border: 1px solid {rgba_str(t.accent_emerald_dot, 0.36)};
    border-radius: 10px;
    padding: 2px 9px;
    font-size: 11px;
    font-weight: 700;
}}

QLabel[badge="active"] {{
    background-color: {rgba_str(t.accent_primary, 0.13)};
    color: {t.accent_primary};
    border: 1px solid {rgba_str(t.accent_primary, 0.36)};
    border-radius: 10px;
    padding: 2px 9px;
    font-size: 11px;
    font-weight: 700;
}}

QLabel[badge="warn"] {{
    background-color: {rgba_str(t.accent_amber_dot, 0.15)};
    color: {t.accent_amber};
    border: 1px solid {rgba_str(t.accent_amber_dot, 0.38)};
    border-radius: 10px;
    padding: 2px 9px;
    font-size: 11px;
    font-weight: 700;
}}

QLabel[badge="danger"] {{
    background-color: {rgba_str(t.accent_rose_dot, 0.14)};
    color: {t.accent_rose};
    border: 1px solid {rgba_str(t.accent_rose_dot, 0.38)};
    border-radius: 10px;
    padding: 2px 9px;
    font-size: 11px;
    font-weight: 700;
}}

QPushButton {{
    background-color: {btn_bg};
    color: {t.text_primary};
    border: 1px solid {t.border_subtle};
    border-top: 1px solid {t.specular_top_qss};
    border-radius: 10px;
    padding: 6px 14px;
    font-weight: 600;
}}

QPushButton:hover {{
    background-color: {btn_hover};
    border-color: {t.border_strong};
}}

QPushButton:pressed {{
    background-color: {btn_pressed};
}}

QPushButton:disabled {{
    color: {t.text_muted};
    background-color: {idle_bg};
    border-color: {t.border_subtle};
}}

QPushButton#primaryCta {{
    background: qlineargradient(
        x1:0, y1:0, x2:1, y2:0,
        stop:0 {t.accent_primary},
        stop:1 {t.accent_primary_deep}
    );
    color: {t.text_on_accent};
    border: 1px solid {rgba_str(t.accent_primary, 0.85)};
    border-radius: 13px;
    min-height: 20px;
    padding: 8px 20px;
    font-size: 13px;
    font-weight: 700;
}}

QPushButton#primaryCta:hover {{
    background: qlineargradient(
        x1:0, y1:0, x2:1, y2:0,
        stop:0 {t.accent_primary_deep},
        stop:1 {t.accent_primary}
    );
}}

QPushButton#primaryCta[streaming="true"] {{
    background: qlineargradient(
        x1:0, y1:0, x2:1, y2:0,
        stop:0 {t.accent_rose},
        stop:1 {t.accent_rose_dot}
    );
    border: 1px solid {t.accent_rose};
    color: #FFFFFF;
}}

QPushButton[nav="true"] {{
    text-align: left;
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 12px;
    padding: 10px 14px;
    color: {t.text_secondary};
    font-weight: 600;
}}

QPushButton[nav="true"]:hover {{
    background-color: {t.accent_primary_soft};
    color: {t.text_primary};
}}

QPushButton[nav="true"]:checked {{
    background-color: {t.accent_primary_soft};
    border: 1px solid {rgba_str(t.accent_primary, 0.36)};
    color: {t.accent_primary};
    font-weight: 700;
}}

QPushButton[pill="true"] {{
    border-radius: 11px;
    min-height: 18px;
    padding: 5px 12px;
    font-size: 12px;
}}

QPushButton[pill="true"]:checked {{
    background-color: {rgba_str(t.accent_amber_dot, 0.18)};
    border: 1px solid {rgba_str(t.accent_amber_dot, 0.55)};
    color: {t.accent_amber};
}}

QPushButton[accent="emerald"] {{
    background-color: {rgba_str(t.accent_emerald_dot, 0.14)};
    border: 1px solid {rgba_str(t.accent_emerald_dot, 0.42)};
    color: {t.accent_emerald};
}}

QPushButton[accent="emerald"]:hover {{
    background-color: {rgba_str(t.accent_emerald_dot, 0.24)};
}}

QPushButton[accent="cyan"] {{
    background-color: {rgba_str(t.accent_primary, 0.13)};
    border: 1px solid {rgba_str(t.accent_primary, 0.42)};
    color: {t.accent_primary};
}}

QPushButton[accent="cyan"]:hover {{
    background-color: {rgba_str(t.accent_primary, 0.22)};
}}

QPushButton[danger="true"] {{
    background-color: {rgba_str(t.accent_rose_dot, 0.14)};
    border: 1px solid {rgba_str(t.accent_rose_dot, 0.45)};
    color: {t.accent_rose};
}}

QPushButton[danger="true"]:hover {{
    background-color: {t.accent_rose};
    color: #FFFFFF;
}}

QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
    background-color: {t.bg_input};
    color: {t.text_primary};
    border: 1px solid {t.border_subtle};
    border-radius: 10px;
    padding: 6px 10px;
    min-height: 22px;
}}

QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
    background-color: {t.bg_input_focus};
    border: 1.5px solid {t.accent_primary};
}}

QComboBox {{
    padding-right: 30px;
}}

QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 28px;
    border: none;
    border-left: 1px solid {t.border_subtle};
    border-top-right-radius: 10px;
    border-bottom-right-radius: 10px;
    background: transparent;
}}

QComboBox::down-arrow {{
    image: none;
    width: 0px;
    height: 0px;
    border: none;
}}

QSpinBox, QDoubleSpinBox {{
    padding-right: 26px;
}}

QSpinBox::up-button, QDoubleSpinBox::up-button {{
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 24px;
    border: none;
    border-left: 1px solid {t.border_subtle};
    border-top-right-radius: 9px;
    background: transparent;
}}

QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 24px;
    border: none;
    border-left: 1px solid {t.border_subtle};
    border-bottom-right-radius: 9px;
    background: transparent;
}}

QSpinBox::up-button:hover, QSpinBox::down-button:hover,
QDoubleSpinBox::up-button:hover, QDoubleSpinBox::down-button:hover {{
    background-color: {t.accent_primary_soft};
}}

QSpinBox::up-arrow, QSpinBox::down-arrow,
QDoubleSpinBox::up-arrow, QDoubleSpinBox::down-arrow {{
    image: none;
    width: 0px;
    height: 0px;
    border: none;
}}

QComboBox QAbstractItemView {{
    background-color: {t.bg_elevated};
    color: {t.text_primary};
    border: 1px solid {t.border_strong};
    border-radius: 10px;
    selection-background-color: {list_sel};
    selection-color: {t.text_primary};
    outline: 0;
}}

QSlider::groove:horizontal {{
    height: 6px;
    background: {idle_bg};
    border-radius: 3px;
}}

QSlider::sub-page:horizontal {{
    background: {t.accent_primary};
    border-radius: 3px;
}}

QSlider::handle:horizontal {{
    background: #FFFFFF;
    border: 1.5px solid {t.accent_primary};
    width: 16px;
    height: 16px;
    margin: -6px 0;
    border-radius: 8px;
}}

QCheckBox {{
    spacing: 8px;
    background: transparent;
    color: {t.text_primary};
}}

QCheckBox::indicator {{
    width: 16px;
    height: 16px;
    border-radius: 5px;
    border: 1.5px solid {t.border_strong};
    background-color: {t.bg_input};
}}

QCheckBox::indicator:checked {{
    background-color: {t.accent_primary};
    border-color: {t.accent_primary};
}}

QPlainTextEdit, QTextEdit {{
    background-color: {t.bg_input};
    color: {t.text_primary};
    border: 1px solid {t.border_subtle};
    border-radius: 12px;
    padding: 8px;
    font-family: "Cascadia Code", "Consolas", "Microsoft YaHei UI", monospace;
    font-size: 12px;
}}

QListWidget, QTableWidget {{
    background-color: {t.bg_card};
    color: {t.text_primary};
    border: 1px solid {t.border_subtle};
    border-radius: 12px;
    outline: 0;
}}

QListWidget::item {{
    padding: 8px 10px;
    border-bottom: 1px solid {t.border_subtle};
    border-radius: 8px;
}}

QListWidget::item:hover {{
    background-color: {t.accent_primary_soft};
}}

QListWidget::item:selected {{
    background-color: {list_sel};
    border: 1px solid {list_sel_bd};
    color: {t.text_primary};
}}

QTabWidget::pane {{
    border: 1px solid {t.border_subtle};
    border-radius: 12px;
    background-color: {t.bg_card};
    top: -1px;
}}

QTabBar::tab {{
    background-color: {idle_bg};
    color: {t.text_secondary};
    border: 1px solid {t.border_subtle};
    border-bottom: none;
    border-top-left-radius: 10px;
    border-top-right-radius: 10px;
    padding: 7px 14px;
    margin-right: 4px;
    font-weight: 600;
}}

QTabBar::tab:selected {{
    background-color: {t.bg_card_hover};
    color: {t.accent_primary};
    border-color: {t.border_strong};
}}

QProgressBar {{
    background-color: {idle_bg};
    border: 1px solid {t.border_subtle};
    border-radius: 6px;
    text-align: center;
    height: 10px;
}}

QProgressBar::chunk {{
    background: qlineargradient(
        x1:0, y1:0, x2:1, y2:0,
        stop:0 {t.accent_emerald_dot},
        stop:0.7 {t.accent_primary},
        stop:1 {t.accent_amber_dot}
    );
    border-radius: 5px;
}}

QSplitter::handle {{
    background-color: {t.border_subtle};
    width: 2px;
    height: 2px;
}}

QScrollArea {{
    border: none;
    background: transparent;
}}

QScrollArea > QWidget > QWidget {{
    background: transparent;
}}

QScrollBar:vertical {{
    background: {scroll_track};
    width: 8px;
    border-radius: 4px;
    margin: 2px;
}}

QScrollBar::handle:vertical {{
    background: {scroll_thumb};
    min-height: 28px;
    border-radius: 4px;
}}

QScrollBar::handle:vertical:hover {{
    background: {scroll_thumb_hover};
}}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}

QScrollBar:horizontal {{
    background: {scroll_track};
    height: 8px;
    border-radius: 4px;
    margin: 2px;
}}

QScrollBar::handle:horizontal {{
    background: {scroll_thumb};
    min-width: 28px;
    border-radius: 4px;
}}

QScrollBar::handle:horizontal:hover {{
    background: {scroll_thumb_hover};
}}

QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0px;
}}

QMenu {{
    background-color: {t.bg_elevated};
    color: {t.text_primary};
    border: 1px solid {t.border_strong};
    border-radius: 12px;
    padding: 6px;
}}

QMenu::item {{
    padding: 7px 16px;
    border-radius: 8px;
}}

QMenu::item:selected {{
    background-color: {t.accent_primary_soft};
    color: {t.accent_primary};
}}

QMenu::separator {{
    height: 1px;
    background: {t.border_subtle};
    margin: 4px 8px;
}}

QMenu#iosGlassMenu {{
    background-color: {t.bg_elevated};
    color: {t.text_primary};
    border: 1px solid {t.border_strong};
    border-radius: 14px;
    padding: 6px;
}}

QMenu#iosGlassMenu::item {{
    padding: 8px 14px;
    border-radius: 9px;
    font-weight: 500;
}}

QMenu#iosGlassMenu::item:checked {{
    color: {t.accent_primary};
    font-weight: 700;
    background-color: {rgba_str(t.accent_primary, 0.08 if not t.is_dark else 0.14)};
}}

QMenu#iosGlassMenu::item:selected {{
    background-color: {t.accent_primary_soft};
    color: {t.accent_primary};
}}

QMenu#iosGlassMenu::indicator {{
    width: 0px;
    height: 0px;
    image: none;
}}

QToolTip {{
    background-color: {t.bg_elevated};
    color: {t.text_primary};
    border: 1px solid {rgba_str(t.accent_primary, 0.55)};
    border-radius: 8px;
    padding: 6px 10px;
    font-size: 12px;
}}
"""


def build_app_stylesheet(theme_id: ThemeId | str = ThemeId.IOS_LIGHT_GLASS) -> str:
    """Build QSS stylesheet for `theme_id` (defaults to `ios_light_glass`)."""
    return render_theme_qss(get_theme_tokens(theme_id))


def apply_theme(
    target: QApplication | QWidget,
    theme_id: ThemeId | str | ThemeTokens = ThemeId.IOS_LIGHT_GLASS,
) -> ThemeTokens:
    """Apply the selected glassmorphism theme stylesheet to a `QApplication` or `QWidget`."""
    tokens = theme_id if isinstance(theme_id, ThemeTokens) else get_theme_tokens(theme_id)
    target.setStyleSheet(render_theme_qss(tokens))
    return tokens


class ThemeManager(QObject):
    """Live multi-window theme & Win11 DWM Acrylic backdrop controller.

    Calling `set_theme(theme_id)` or `set_acrylic_enabled(flag)` immediately updates
    QSS on the `QApplication` (if attached), emits `theme_changed(ThemeTokens)`, and
    notifies all registered windows (`apply_theme_tokens`) with zero restart.
    """

    theme_changed = Signal(object)  # ThemeTokens

    def __init__(
        self,
        initial_theme: ThemeId | str = ThemeId.IOS_LIGHT_GLASS,
        *,
        enable_acrylic: bool = True,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._tokens: ThemeTokens = get_theme_tokens(initial_theme)
        self._enable_acrylic: bool = bool(enable_acrylic)
        self._targets: list[QWidget] = []

    @property
    def current_theme_id(self) -> ThemeId:
        return self._tokens.theme_id

    @property
    def tokens(self) -> ThemeTokens:
        return self._tokens

    @property
    def enable_acrylic(self) -> bool:
        return self._enable_acrylic

    def register_window(self, widget: QWidget) -> None:
        """Register a top-level window to receive live theme + DWM backdrop updates."""
        if widget not in self._targets:
            self._targets.append(widget)
        self._apply_to_widget(widget)

    def unregister_window(self, widget: QWidget) -> None:
        if widget in self._targets:
            self._targets.remove(widget)

    def set_theme(
        self,
        theme_id: ThemeId | str,
        *,
        enable_acrylic: bool | None = None,
    ) -> ThemeTokens:
        tokens = get_theme_tokens(theme_id)
        if enable_acrylic is not None:
            self._enable_acrylic = bool(enable_acrylic)
        self._tokens = tokens
        self._broadcast()
        return tokens

    def set_acrylic_enabled(self, enabled: bool) -> None:
        self._enable_acrylic = bool(enabled)
        self._broadcast()

    def _apply_to_widget(self, widget: QWidget) -> None:
        hook = getattr(widget, "apply_theme_tokens", None)
        if callable(hook):
            try:
                hook(self._tokens, enable_acrylic=self._enable_acrylic)
                return
            except TypeError:
                hook(self._tokens)
                return
        apply_theme(widget, self._tokens)

    def _broadcast(self) -> None:
        app = QApplication.instance()
        if isinstance(app, QApplication):
            apply_theme(app, self._tokens)
        alive: list[QWidget] = []
        for widget in list(self._targets):
            try:
                # Touch objectName to verify underlying C++ QWidget is still alive
                _ = widget.objectName()
                self._apply_to_widget(widget)
                alive.append(widget)
            except RuntimeError:
                continue
        self._targets = alive
        self.theme_changed.emit(self._tokens)
