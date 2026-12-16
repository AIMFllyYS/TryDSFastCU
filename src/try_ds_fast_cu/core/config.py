"""Application configuration (Pydantic v2) and zero-leak secret (.env) management.

Security invariant:
- `DEEPSEEK_API_KEY` is NEVER stored on `AppConfig` and NEVER written to `data/config.json`.
- Non-secret runtime settings persist cleanly in `data/config.json`.
- Secrets are read from environment variables first, falling back to local gitignored `.env`.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from .models import CollageMode, InputMode, ThemeId, ThinkingHudPosition, TtsProviderId
from .runtime_paths import (
    get_bundle_dir,
    get_default_data_dir,
    get_default_dotenv_path,
    resolve_writable_base_dir,
)

DISALLOWED_VISION_MODELS: frozenset[str] = frozenset({"deepseek-v4-pro"})
RESERVED_WIN11_HOTKEYS: frozenset[str] = frozenset({"ctrl+shift+esc", "f12"})


def _normalize_hotkey(value: str) -> str:
    parts = [p.strip().lower() for p in value.split("+") if p.strip()]
    return "+".join(parts)


class ModelConfig(BaseModel):
    base_url: str = "https://api.deepseek.com"
    fast_model: str = "deepseek-flash"
    verifier_model: str = "deepseek-flash"
    verifier_effort: Literal["low", "medium"] = "low"
    fast_max_tokens: int = Field(default=768, ge=128, le=8192)
    verifier_max_tokens: int = Field(default=4096, ge=4096, le=32768)
    max_context_turns: int = Field(default=6, ge=2, le=100)
    max_steps_per_epoch: int = Field(default=50, ge=0, le=500)
    verifier_every_k_steps: int = Field(default=3, ge=1, le=20)
    enable_precision_judge: bool = True
    request_timeout_s: float = Field(default=60.0, ge=5.0, le=300.0)

    @field_validator("fast_model", "verifier_model")
    @classmethod
    def _reject_text_only_vision_model(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Model ID cannot be empty.")
        if cleaned.lower() in DISALLOWED_VISION_MODELS:
            raise ValueError(
                f"Model '{cleaned}' is text-only and silently drops images with HTTP 200; "
                "use 'deepseek-flash' for vision tracks."
            )
        return cleaned


class VisionConfig(BaseModel):
    collage_mode: CollageMode = CollageMode.HYBRID_DELTA_BURST
    single_long_edge: int = Field(default=1280, ge=640, le=1920)
    force_720p: bool = False
    collage_width: int = Field(default=1536, ge=1024, le=1920)
    collage_height: int = Field(default=864, ge=576, le=1080)
    jpeg_quality: int = Field(default=68, ge=40, le=95)
    burst_probe_interval_ms: int = Field(default=120, ge=80, le=2000)
    burst_max_frames: int = Field(default=9, ge=1, le=9)
    burst_max_window_ms: int = Field(default=1200, ge=300, le=10000)
    diff_change_threshold: float = Field(default=1.8, ge=0.1, le=50.0)
    diff_settle_threshold: float = Field(default=0.8, ge=0.05, le=20.0)
    draw_cursor_marker: bool = True
    draw_click_markers: bool = True


class AudioConfig(BaseModel):
    device_name: str = ""
    sample_rate: int = Field(default=16000)
    frame_ms: Literal[10, 20, 30] = 20
    pre_roll_ms: int = Field(default=250, ge=0, le=1000)
    vad_aggressiveness: int = Field(default=3, ge=0, le=3)
    rms_threshold: float = Field(default=260.0, ge=0.0, le=5000.0)
    soft_pause_ms: int = Field(default=300, ge=150, le=1500)
    hard_pause_ms: int = Field(default=400, ge=200, le=3000)
    min_speech_ms: int = Field(default=300, ge=100, le=2000)
    max_utterance_s: float = Field(default=15.0, ge=3.0, le=115.0)
    enable_interim_asr: bool = False
    push_to_talk: bool = False
    enable_voice_barge_in: bool = True
    utterance_merge_window_ms: int = Field(default=2400, ge=0, le=8000)


class SafetyConfig(BaseModel):
    emergency_hotkey: str = "ctrl+shift+f12"
    secondary_hotkey: str = "alt+shift+esc"
    toggle_stream_hotkey: str = "ctrl+alt+s"
    enable_double_esc_abort: bool = True
    double_esc_window_ms: int = Field(default=350, ge=150, le=1000)
    enable_mouse_yield: bool = True
    mouse_yield_threshold_px: int = Field(default=160, ge=15, le=500)
    confirm_destructive: bool = True
    allow_all_risky_actions: bool = False
    dry_run: bool = False

    @model_validator(mode="after")
    def _sync_risky_action_policy(self) -> SafetyConfig:
        # When allow_all_risky_actions is explicitly enabled, skip all destructive confirmation gates.
        if self.allow_all_risky_actions:
            self.confirm_destructive = False
        return self

    @field_validator("emergency_hotkey", "secondary_hotkey", "toggle_stream_hotkey")
    @classmethod
    def _reject_reserved_win11_hotkeys(cls, value: str) -> str:
        norm = _normalize_hotkey(value)
        if not norm:
            raise ValueError("Hotkey string cannot be empty.")
        if norm in RESERVED_WIN11_HOTKEYS:
            raise ValueError(
                f"Hotkey '{value}' is reserved by Windows 11 (RegisterHotKey Error 1409); "
                "use 'ctrl+shift+f12', 'alt+shift+esc', or 'ctrl+alt+s'."
            )
        return norm


class TtsConfig(BaseModel):
    enabled: bool = True
    provider: TtsProviderId = "auto"
    voice: str = ""
    rate: str = "+10%"
    volume: float = Field(default=0.85, ge=0.0, le=1.0)
    speak_fast_say: bool = True
    speak_verifier_updates: bool = True
    gate_vad_while_speaking: bool = True
    echo_tail_guard_ms: int = Field(default=150, ge=0, le=1000)
    max_chars_per_utterance: int = Field(default=80, ge=10, le=500)


class UiConfig(BaseModel):
    exclude_bar_from_capture: bool = True
    exclude_overlay_from_capture: bool = True
    exclude_inspector_from_capture: bool = True
    exclude_thinking_hud_from_capture: bool = True
    exclude_debug_panel_from_capture: bool = True
    default_input_mode: InputMode = InputMode.VOICE
    overlay_fps: int = Field(default=25, ge=10, le=60)
    theme_id: ThemeId = ThemeId.IOS_LIGHT_GLASS
    theme: Literal["dark", "light"] = "light"
    enable_acrylic_blur: bool = True
    show_thinking_hud: bool = True
    show_debug_panel: bool = False
    thinking_hud_position: ThinkingHudPosition = "top_center"
    minimize_to_tray: bool = True
    default_tab: str = "settings"

    @model_validator(mode="after")
    def _sync_legacy_theme_polarity(self) -> UiConfig:
        self.theme = "dark" if self.theme_id is ThemeId.IOS_DARK_GLASS else "light"
        return self


class AppConfig(BaseModel):
    model: ModelConfig = Field(default_factory=ModelConfig)
    vision: VisionConfig = Field(default_factory=VisionConfig)
    audio: AudioConfig = Field(default_factory=AudioConfig)
    tts: TtsConfig = Field(default_factory=TtsConfig)
    safety: SafetyConfig = Field(default_factory=SafetyConfig)
    ui: UiConfig = Field(default_factory=UiConfig)
    data_dir: str = "data"

    def resolve_data_dir(self, base_dir: Path | None = None) -> Path:
        p = Path(self.data_dir)
        if p.is_absolute():
            return p
        if base_dir is not None:
            return base_dir / p
        if self.data_dir == "data":
            return get_default_data_dir()
        writable_base, _ = resolve_writable_base_dir()
        return writable_base / p


def get_project_root() -> Path:
    """Locate repository/bundle root (folder containing `pyproject.toml`), falling back to CWD."""
    return get_bundle_dir()


def load_dotenv_file(env_path: Path | None = None, *, populate_env: bool = False) -> dict[str, str]:
    """Parse a local `.env` file without third-party deps."""
    path = env_path if env_path is not None else get_default_dotenv_path()
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            values[key] = val
            if populate_env and key not in os.environ:
                os.environ[key] = val
    return values


def get_api_key(env_path: Path | None = None) -> str:
    """Resolve `DEEPSEEK_API_KEY` from process environment first, then local `.env`."""
    from_env = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if from_env:
        return from_env
    parsed = load_dotenv_file(env_path, populate_env=False)
    return parsed.get("DEEPSEEK_API_KEY", "").strip()


def save_api_key_to_dotenv(api_key: str, env_path: Path | None = None) -> Path:
    """Persist `DEEPSEEK_API_KEY` into local gitignored `.env` (never `config.json`)."""
    path = env_path if env_path is not None else get_default_dotenv_path()
    cleaned = api_key.strip()
    existing_lines: list[str] = []
    replaced = False
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("DEEPSEEK_API_KEY="):
                existing_lines.append(f"DEEPSEEK_API_KEY={cleaned}")
                replaced = True
            else:
                existing_lines.append(line)
    if not replaced:
        existing_lines.append(f"DEEPSEEK_API_KEY={cleaned}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(existing_lines) + "\n", encoding="utf-8")
    if cleaned:
        os.environ["DEEPSEEK_API_KEY"] = cleaned
    return path


def load_app_config(config_path: Path | None = None) -> AppConfig:
    """Load `AppConfig` from `data/config.json`, falling back to validated defaults."""
    path = config_path if config_path is not None else (get_default_data_dir() / "config.json")
    if not path.is_file():
        return AppConfig()
    raw = json.loads(path.read_text(encoding="utf-8"))
    # Defensive strip: never allow secrets inside config.json
    if isinstance(raw, dict):
        raw.pop("api_key", None)
        raw.pop("DEEPSEEK_API_KEY", None)
    return AppConfig.model_validate(raw)


def save_app_config(config: AppConfig, config_path: Path | None = None) -> Path:
    """Save non-secret `AppConfig` to JSON cleanly."""
    path = config_path if config_path is not None else (config.resolve_data_dir() / "config.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = config.model_dump(mode="json")
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path
