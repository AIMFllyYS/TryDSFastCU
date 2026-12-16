"""Unit tests for the shared `core` contract layer (models, config, events, interfaces)."""

from __future__ import annotations

import faulthandler
import json
import logging
import os
import sys
import threading
import uuid
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from try_ds_fast_cu.core import (
    ALL_ACTION_OPS,
    APP_DATA_FOLDER_NAME,
    ActionResult,
    ActionSpec,
    AppConfig,
    AudioLevelEvent,
    CollageMode,
    DiagnosticCheckResult,
    DiagnosticsReport,
    EncodedImage,
    EngineState,
    EventBus,
    InputMode,
    ModelConfig,
    MonitorSpec,
    OverlayItem,
    SafetyConfig,
    SessionKPIs,
    SingleInstanceGuard,
    StateChangedEvent,
    ThemeId,
    ThinkingSnapshot,
    ThinkingUpdateEvent,
    TokenUsage,
    TraceEvent,
    TtsConfig,
    TtsResult,
    TtsStateEvent,
    UiConfig,
    get_api_key,
    get_app_base_dir,
    get_bundle_dir,
    get_default_data_dir,
    get_default_dotenv_path,
    get_default_log_path,
    get_project_root,
    is_frozen,
    load_app_config,
    load_dotenv_file,
    open_directory_in_explorer,
    relaunch_as_admin,
    resolve_writable_base_dir,
    runtime_paths,
    save_api_key_to_dotenv,
    save_app_config,
    setup_file_logging,
)


def test_default_config_matches_empirical_findings() -> None:
    cfg = AppConfig()
    assert cfg.model.fast_model == "deepseek-flash"
    assert cfg.model.verifier_model == "deepseek-flash"
    assert cfg.model.verifier_effort == "low"
    assert cfg.model.verifier_max_tokens >= 4096
    assert cfg.model.max_context_turns == 6
    assert cfg.vision.collage_mode is CollageMode.HYBRID_DELTA_BURST
    assert cfg.vision.single_long_edge == 1280
    assert cfg.vision.collage_width == 1536
    assert cfg.vision.collage_height == 864
    assert cfg.vision.jpeg_quality == 68
    assert cfg.vision.burst_probe_interval_ms == 120
    assert cfg.vision.burst_max_window_ms == 1200
    assert cfg.vision.force_720p is False
    assert cfg.audio.rms_threshold == 260.0
    assert cfg.audio.vad_aggressiveness == 3
    assert cfg.audio.enable_interim_asr is False
    assert cfg.audio.hard_pause_ms == 400
    assert cfg.safety.emergency_hotkey == "ctrl+shift+f12"
    assert cfg.safety.secondary_hotkey == "alt+shift+esc"
    assert cfg.safety.toggle_stream_hotkey == "ctrl+alt+s"
    assert cfg.safety.mouse_yield_threshold_px == 160
    assert cfg.ui.default_input_mode is InputMode.VOICE
    assert cfg.ui.minimize_to_tray is True
    assert cfg.ui.default_tab == "settings"
    assert cfg.ui.theme_id is ThemeId.IOS_LIGHT_GLASS
    assert cfg.ui.theme == "light"
    assert cfg.ui.enable_acrylic_blur is True
    assert cfg.ui.show_thinking_hud is True
    assert cfg.ui.thinking_hud_position == "top_center"
    assert cfg.tts.enabled is True
    assert cfg.tts.provider == "auto"
    assert cfg.tts.gate_vad_while_speaking is True
    assert cfg.tts.echo_tail_guard_ms == 150


def test_rejects_deepseek_v4_pro_for_vision_tracks() -> None:
    with pytest.raises(ValidationError, match="silently drops images"):
        ModelConfig(fast_model="deepseek-v4-pro")

    with pytest.raises(ValidationError, match="silently drops images"):
        ModelConfig(verifier_model="DeepSeek-V4-Pro")


def test_rejects_low_verifier_max_tokens() -> None:
    with pytest.raises(ValidationError):
        ModelConfig(verifier_max_tokens=2048)


@pytest.mark.parametrize("bad_hotkey", ["ctrl+shift+esc", "Ctrl+Shift+Esc", "F12", "f12"])
def test_rejects_reserved_win11_hotkeys(bad_hotkey: str) -> None:
    with pytest.raises(ValidationError, match="Error 1409"):
        SafetyConfig(emergency_hotkey=bad_hotkey)


def test_config_roundtrip_never_writes_secrets(tmp_path: Path) -> None:
    cfg = AppConfig()
    cfg.vision.collage_mode = CollageMode.CUMULATIVE_1_TO_9_APPEND
    cfg.model.verifier_effort = "medium"
    cfg.safety.dry_run = True

    cfg_path = tmp_path / "config.json"
    save_app_config(cfg, cfg_path)
    raw_text = cfg_path.read_text(encoding="utf-8")
    assert "DEEPSEEK_API_KEY" not in raw_text
    assert "sk-" not in raw_text

    loaded = load_app_config(cfg_path)
    assert loaded.vision.collage_mode is CollageMode.CUMULATIVE_1_TO_9_APPEND
    assert loaded.model.verifier_effort == "medium"
    assert loaded.safety.dry_run is True


def test_dotenv_parse_and_save(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("# comment\nDEEPSEEK_API_KEY='test-dummy-key-123'\n", encoding="utf-8")

    parsed = load_dotenv_file(env_file)
    assert parsed["DEEPSEEK_API_KEY"] == "test-dummy-key-123"
    assert get_api_key(env_file) == "test-dummy-key-123"

    save_api_key_to_dotenv("test-updated-key-456", env_file)
    assert load_dotenv_file(env_file)["DEEPSEEK_API_KEY"] == "test-updated-key-456"
    assert get_api_key(env_file) == "test-updated-key-456"


def test_monitor_spec_hidpi_defaults() -> None:
    spec = MonitorSpec(width=2560, height=1600, dpi_scale=1.5)
    assert spec.logical_width == 1707
    assert spec.logical_height == 1067
    assert spec.work_area == (0, 0, 2560, 1600)


def test_action_spec_and_overlay_conversion() -> None:
    assert "click" in ALL_ACTION_OPS
    assert "annotate_circle" in ALL_ACTION_OPS

    click = ActionSpec.from_raw_dict(
        {"op": "click", "x": 500, "y": 320, "button": "left", "risk": "safe", "label": "点按钮", "text": None},
        index=0,
    )
    assert click.op == "click"
    assert click.params == {"x": 500, "y": 320, "button": "left"}
    assert not click.is_annotation
    assert OverlayItem.from_action(click) is None

    circle = ActionSpec.from_raw_dict(
        {"op": "annotate_circle", "x": 240, "y": 380, "rx": 120, "ry": 45, "text": "最新金价"},
        index=1,
    )
    assert circle.is_annotation
    item = OverlayItem.from_action(circle, now_mono=100.0)
    assert item is not None
    assert item.kind == "circle"
    assert item.x == 240
    assert item.rx == 120
    assert item.text == "最新金价"
    assert item.created_mono == 100.0


def test_token_usage_kv_cache_ratio_and_kpis() -> None:
    usage = TokenUsage.from_api_usage(
        {
            "prompt_tokens": 3171,
            "completion_tokens": 97,
            "prompt_cache_hit_tokens": 2944,
            "prompt_cache_miss_tokens": 227,
            "completion_tokens_details": {"reasoning_tokens": 412},
        }
    )
    assert usage.reasoning_tokens == 412
    assert pytest.approx(usage.cache_hit_ratio, rel=1e-3) == 2944 / 3171

    kpis = SessionKPIs()
    kpis.record_usage(usage)
    snap = kpis.snapshot()
    kpis.total_turns += 1
    assert snap.total_turns == 0
    assert snap.total_cache_hit_tokens == 2944
    assert pytest.approx(snap.cache_hit_ratio, rel=1e-3) == 2944 / 3171


def test_trace_event_jsonl_roundtrip() -> None:
    usage = TokenUsage(prompt_tokens=1000, completion_tokens=80, prompt_cache_hit_tokens=768, prompt_cache_miss_tokens=232)
    ev = TraceEvent.create(
        epoch_id=2,
        step_id=1,
        kind="fast_track_call",
        summary="点击搜索栏",
        latency_ms=612.4,
        ttft_ms=385.2,
        usage=usage,
        image_path="frames/step_0001.jpg",
        filmstrip_path="frames/filmstrip_0001.jpg",
        payload={"actions": [ActionResult(ActionSpec(op="click", params={"x": 100, "y": 200}), True, 18.5).to_dict()]},
    )
    serialized = json.dumps(ev.to_dict(), ensure_ascii=False)
    restored = TraceEvent.from_dict(json.loads(serialized))
    assert restored.event_id == ev.event_id
    assert restored.epoch_id == 2
    assert restored.usage is not None
    assert restored.usage.prompt_cache_hit_tokens == 768
    assert restored.filmstrip_path == "frames/filmstrip_0001.jpg"


def test_encoded_image_data_url() -> None:
    img = EncodedImage(jpeg_bytes=b"\xff\xd8\xff\xd9", width=1280, height=720)
    assert img.to_data_url().startswith("data:image/jpeg;base64,")
    assert img.size_kb > 0


def test_diagnostics_report_all_ok() -> None:
    ok_rep = DiagnosticsReport(checks=[DiagnosticCheckResult("http2", True, 128.0)])
    assert ok_rep.all_ok
    bad_rep = DiagnosticsReport(
        checks=[
            DiagnosticCheckResult("http2", True, 128.0),
            DiagnosticCheckResult("mic", False, 0.0, "no mic"),
        ]
    )
    assert not bad_rep.all_ok


def test_event_bus_threadsafe_wildcard_and_exception_isolation() -> None:
    bus = EventBus()
    seen_state: list[EngineState] = []
    seen_all: list[str] = []

    def bad_handler(_ev: StateChangedEvent) -> None:
        raise RuntimeError("boom")

    bus.subscribe(StateChangedEvent, bad_handler)
    unsub_state = bus.subscribe(StateChangedEvent, lambda ev: seen_state.append(ev.state))
    bus.subscribe(None, lambda ev: seen_all.append(type(ev).__name__))

    bus.publish(StateChangedEvent(state=EngineState.FAST_STREAMING, epoch_id=1))
    bus.publish(AudioLevelEvent(rms=120.0, rms_norm=0.4, is_speech=True))

    assert seen_state == [EngineState.FAST_STREAMING]
    assert seen_all == ["StateChangedEvent", "AudioLevelEvent"]

    unsub_state()
    bus.publish(StateChangedEvent(state=EngineState.IDLE, epoch_id=1))
    assert seen_state == [EngineState.FAST_STREAMING]

    # Concurrent publish safety
    errors: list[Exception] = []
    counter = 0
    lock = threading.Lock()

    def inc(_ev: AudioLevelEvent) -> None:
        nonlocal counter
        with lock:
            counter += 1

    bus.subscribe(AudioLevelEvent, inc)

    def worker() -> None:
        try:
            for _ in range(50):
                bus.publish(AudioLevelEvent(rms=10.0, rms_norm=0.1, is_speech=False))
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert counter == 200


def test_gitignore_protects_secrets_and_venvs() -> None:
    gi = (get_project_root() / ".gitignore").read_text(encoding="utf-8")
    for required_pattern in (".env", "data/", ".venv/", "**/__pycache__/", "benchmarks/**/.venv/"):
        assert required_pattern in gi


def test_runtime_paths_portable_vs_readonly_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    portable_dir = tmp_path / "portable_app"
    local_appdata = tmp_path / "local_appdata"

    # 1. Writable directory -> Portable Mode
    base, is_portable = resolve_writable_base_dir(app_dir=portable_dir, local_appdata=local_appdata)
    assert is_portable is True
    assert base == portable_dir
    assert not list(portable_dir.glob(".write_probe_*"))

    # 2. Read-only directory (e.g. Program Files) -> LOCALAPPDATA fallback
    ro_dir = tmp_path / "program_files_ro"
    monkeypatch.setattr(runtime_paths, "_is_directory_writable", lambda _p: False)
    fb_base, fb_portable = resolve_writable_base_dir(app_dir=ro_dir, local_appdata=local_appdata)
    assert fb_portable is False
    assert fb_base == local_appdata / APP_DATA_FOLDER_NAME
    assert fb_base.is_dir()


def test_installed_mode_marker_routes_to_local_appdata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    installed_dir = tmp_path / "installed_app"
    installed_dir.mkdir(parents=True)
    (installed_dir / runtime_paths.INSTALLED_MARKER_NAME).write_text("installed=1\n", encoding="utf-8")
    local_appdata = tmp_path / "local_appdata"

    assert runtime_paths.is_installed_mode(installed_dir) is True
    base, is_portable = resolve_writable_base_dir(app_dir=installed_dir, local_appdata=local_appdata)
    assert is_portable is False
    assert base == local_appdata / APP_DATA_FOLDER_NAME
    assert base.is_dir()

    # Frozen mode with `.installed` next to .exe automatically routes defaults to LOCALAPPDATA
    fake_exe = installed_dir / "TryDeepSeekFastComputerUse.exe"
    fake_exe.write_bytes(b"MZ")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe))
    monkeypatch.setenv("LOCALAPPDATA", str(local_appdata))
    assert runtime_paths.is_installed_mode() is True
    assert get_default_dotenv_path() == local_appdata / APP_DATA_FOLDER_NAME / ".env"
    assert get_default_data_dir() == local_appdata / APP_DATA_FOLDER_NAME / "data"


def test_frozen_paths_and_default_config_resolution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_exe_dir = tmp_path / "dist_exe"
    fake_meipass = fake_exe_dir / "_internal"
    fake_meipass.mkdir(parents=True)
    fake_exe = fake_exe_dir / "TryDeepSeekFastComputerUse.exe"
    fake_exe.write_bytes(b"MZ")

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(fake_meipass), raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe))
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    # Even if launched from a completely unrelated working directory, frozen mode MUST ignore CWD!
    unrelated_cwd = tmp_path / "unrelated_cwd"
    unrelated_cwd.mkdir()
    monkeypatch.chdir(unrelated_cwd)

    assert is_frozen() is True
    assert get_bundle_dir() == fake_meipass
    assert get_app_base_dir() == fake_exe_dir
    assert get_default_dotenv_path() == fake_exe_dir / ".env"
    assert get_default_data_dir() == fake_exe_dir / "data"
    assert get_default_log_path() == fake_exe_dir / "data" / "app.log"
    assert AppConfig().resolve_data_dir() == fake_exe_dir / "data"

    # Default save/load functions derive from frozen writable base without explicit paths!
    cfg = AppConfig()
    cfg.ui.minimize_to_tray = False
    saved_cfg_path = save_app_config(cfg)
    assert saved_cfg_path == fake_exe_dir / "data" / "config.json"
    assert load_app_config().ui.minimize_to_tray is False

    saved_env_path = save_api_key_to_dotenv("test-frozen-dummy-key")
    assert saved_env_path == fake_exe_dir / ".env"
    assert "test-frozen-dummy-key" not in saved_cfg_path.read_text(encoding="utf-8")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    assert get_api_key() == "test-frozen-dummy-key"


def test_setup_file_logging_safe_when_stdout_stderr_are_none(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log_file = tmp_path / "logs" / "app.log"
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)

    try:
        out1 = setup_file_logging(log_file, level=logging.INFO)
        out2 = setup_file_logging(log_file, level=logging.INFO)
        assert out1 == log_file
        assert out2 == log_file

        # Idempotent: exactly one tagged file handler on root logger
        tagged = [
            h for h in logging.getLogger().handlers
            if getattr(h, runtime_paths._HANDLER_MARKER_ATTR, False)
        ]
        assert len(tagged) == 1

        test_logger = logging.getLogger("try_ds_fast_cu.test_windowed")
        test_logger.info("无控制台日志写入测试 OK")
        for h in tagged:
            h.flush()

        content = log_file.read_text(encoding="utf-8")
        assert "无控制台日志写入测试 OK" in content
        assert log_file.with_name("app_crash.log").is_file()
    finally:
        # Clean up root handler and crash log handle so pytest teardown is spotless
        root = logging.getLogger()
        for h in list(root.handlers):
            if getattr(h, runtime_paths._HANDLER_MARKER_ATTR, False):
                root.removeHandler(h)
                h.close()
        if runtime_paths._CRASH_LOG_HANDLE is not None and not runtime_paths._CRASH_LOG_HANDLE.closed:
            faulthandler.disable()
            runtime_paths._CRASH_LOG_HANDLE.close()
            runtime_paths._CRASH_LOG_HANDLE = None


def test_single_instance_guard_primary_duplicate_and_release() -> None:
    unique_mutex = f"Local\\TryDSFastCU_TestMutex_{uuid.uuid4().hex}"
    g1 = SingleInstanceGuard(mutex_name=unique_mutex, window_title="NonExistent_TestWindow_XYZ")
    g2 = SingleInstanceGuard(mutex_name=unique_mutex, window_title="NonExistent_TestWindow_XYZ")
    g3 = SingleInstanceGuard(mutex_name=unique_mutex, window_title="NonExistent_TestWindow_XYZ")
    try:
        assert g1.acquire() is True
        assert g1.is_acquired is True
        # Idempotent second acquire on same instance
        assert g1.acquire() is True
        # Second instance sees ERROR_ALREADY_EXISTS (183)
        assert g2.acquire() is False
        assert g2.is_acquired is False

        # Mocked notify_existing_window without touching real windows
        fake_user32 = MagicMock()
        fake_user32.FindWindowW.return_value = 0x1234
        g2._dlls = (MagicMock(), fake_user32)
        assert g2.notify_existing_window() is True
        fake_user32.FindWindowW.assert_called_once_with(None, "NonExistent_TestWindow_XYZ")
        fake_user32.ShowWindow.assert_called_once_with(0x1234, runtime_paths._SW_RESTORE)
        fake_user32.SetForegroundWindow.assert_called_once_with(0x1234)

        # Releasing primary allows a fresh instance to acquire
        g1.release()
        assert g1.is_acquired is False
        assert g3.acquire() is True
    finally:
        g1.release()
        g2.release()
        g3.release()


def test_relaunch_as_admin_and_open_explorer_mocked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_shell32 = MagicMock()
    fake_shell32.ShellExecuteW.return_value = 42  # >32 = success
    monkeypatch.setattr(runtime_paths.ctypes, "WinDLL", lambda *_a, **_kw: fake_shell32)

    # 1. Dev mode (not frozen)
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert relaunch_as_admin(["--dry-run"]) is True
    call_args = fake_shell32.ShellExecuteW.call_args[0]
    assert call_args[1] == "runas"
    assert call_args[2] == sys.executable
    assert "-m try_ds_fast_cu.main --dry-run" in call_args[3]

    # 2. Frozen mode (.exe)
    fake_shell32.reset_mock()
    fake_exe = tmp_path / "TryDeepSeekFastComputerUse.exe"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe))
    assert relaunch_as_admin(["--streaming"]) is True
    call_args_frozen = fake_shell32.ShellExecuteW.call_args[0]
    assert call_args_frozen[1] == "runas"
    assert call_args_frozen[2] == str(fake_exe)
    assert call_args_frozen[3] == "--streaming"

    # 3. open_directory_in_explorer (mocked os.startfile)
    opened: list[str] = []
    monkeypatch.setattr(os, "startfile", lambda p: opened.append(p), raising=False)
    target_dir = tmp_path / "opened_data_dir"
    assert open_directory_in_explorer(target_dir) is True
    assert target_dir.is_dir()
    assert opened == [str(target_dir)]


def test_phase4_themes_thinking_and_tts_contracts(tmp_path: Path) -> None:
    # 1. All 4 ThemeId values & legacy theme polarity sync
    assert [t.value for t in ThemeId] == [
        "ios_light_glass",
        "ios_dark_glass",
        "sky_mint_glass",
        "warm_ivory_glass",
    ]
    dark_ui = UiConfig(theme_id=ThemeId.IOS_DARK_GLASS)
    assert dark_ui.theme == "dark"
    mint_ui = UiConfig(theme_id=ThemeId.SKY_MINT_GLASS)
    assert mint_ui.theme == "light"

    # 2. TtsConfig validation + AppConfig persistence round-trip
    cfg = AppConfig()
    cfg.ui.theme_id = ThemeId.WARM_IVORY_GLASS
    cfg.ui.thinking_hud_position = "top_right"
    cfg.tts = TtsConfig(enabled=True, provider="windows_local", voice="Microsoft Yaoyao", volume=0.5)
    cfg_path = tmp_path / "phase4_config.json"
    save_app_config(cfg, cfg_path)
    loaded = load_app_config(cfg_path)
    assert loaded.ui.theme_id is ThemeId.WARM_IVORY_GLASS
    assert loaded.ui.thinking_hud_position == "top_right"
    assert loaded.tts.provider == "windows_local"
    assert loaded.tts.voice == "Microsoft Yaoyao"
    assert loaded.tts.volume == 0.5

    # 3. ThinkingSnapshot, TtsResult, and EventBus delivery
    snap = ThinkingSnapshot(
        epoch_id=1,
        step_id=2,
        track="verifier",
        phase="verifying",
        headline="核验搜索框定位与安全性",
        bullets=["点击坐标已对齐搜索栏", "无高危删除风险"],
        status="approve",
        is_streaming=True,
    )
    assert snap.to_dict()["bullets"] == ["点击坐标已对齐搜索栏", "无高危删除风险"]

    tts_res = TtsResult(
        ok=True,
        text="好，我先打开浏览器",
        provider="deepseek",
        voice="stella",
        ttfa_ms=1420.5,
        total_ms=2100.0,
        audio_duration_ms=2400.0,
    )
    assert tts_res.to_dict()["provider"] == "deepseek"

    bus = EventBus()
    seen_thinking: list[ThinkingSnapshot] = []
    seen_tts: list[TtsStateEvent] = []
    bus.subscribe(ThinkingUpdateEvent, lambda ev: seen_thinking.append(ev.snapshot))
    bus.subscribe(TtsStateEvent, seen_tts.append)

    bus.publish(ThinkingUpdateEvent(snapshot=snap))
    bus.publish(TtsStateEvent(speaking=True, text=tts_res.text, epoch_id=1, provider="deepseek", rtt_ms=1420.5))
    assert seen_thinking == [snap]
    assert len(seen_tts) == 1 and seen_tts[0].speaking is True


def test_v020_display_geometry_coordinate_mapper_and_allow_all_risky(tmp_path: Path) -> None:
    from try_ds_fast_cu.core.display import (
        MOUSEEVENTF_VIRTUALDESK,
        CoordinateMapper,
        DisplayGeometry,
    )

    # 1. Special 16:10 2560x1600 @ 150% DPI display geometry + taskbar detection
    geom = DisplayGeometry(
        width=2560,
        height=1600,
        dpi_scale=1.5,
        dpi_x=144,
        dpi_y=144,
        work_area=(0, 0, 2560, 1528),
        refresh_hz=240,
    )
    assert geom.aspect_ratio_label == "16:10"
    assert geom.logical_width == 1707
    assert geom.logical_height == 1067
    assert geom.taskbar_edge == "bottom"
    assert geom.taskbar_px == 72
    assert geom.needs_virtual_desk_flag is False
    summary = geom.summary_text()
    assert "2560×1600 (16:10)" in summary
    assert "150% DPI (144)" in summary
    assert "240Hz" in summary

    mapper = CoordinateMapper(geom)
    # Round-trip accuracy on 2560x1600 across corners & center
    for nx, ny in ((0, 0), (500, 500), (667, 917), (1000, 1000)):
        px, py = mapper.norm_to_phys(nx, ny)
        rnx, rny = mapper.phys_to_norm(px, py)
        assert abs(rnx - nx) <= 1
        assert abs(rny - ny) <= 1
        ax, ay, flags = mapper.phys_to_sendinput_abs(px, py)
        assert 0 <= ax <= 65535 and 0 <= ay <= 65535
        assert flags == 0

    # Multi-monitor negative-origin virtual desktop automatically enables MOUSEEVENTF_VIRTUALDESK
    dual_geom = DisplayGeometry(
        width=2560,
        height=1600,
        dpi_scale=1.5,
        origin_x=0,
        origin_y=0,
        virtual_x=-1920,
        virtual_y=0,
        virtual_width=4480,
        virtual_height=1600,
        monitor_count=2,
    )
    assert dual_geom.needs_virtual_desk_flag is True
    dual_mapper = CoordinateMapper(dual_geom)
    ax_d, ay_d, flags_d = dual_mapper.phys_to_sendinput_abs(0, 0)
    assert flags_d == MOUSEEVENTF_VIRTUALDESK
    # x=0 in [-1920..2559] should map to ~1920 / 4479 * 65535 ≈ 28093
    assert 28000 <= ax_d <= 28200
    assert ay_d == 0

    # 2. SafetyConfig allow_all_risky_actions syncs confirm_destructive=False & round-trips JSON
    cfg = AppConfig()
    assert cfg.safety.allow_all_risky_actions is False
    assert cfg.safety.confirm_destructive is True

    cfg.safety.allow_all_risky_actions = True
    validated = AppConfig.model_validate(cfg.model_dump())
    assert validated.safety.allow_all_risky_actions is True
    assert validated.safety.confirm_destructive is False

    cfg_path = tmp_path / "risky_cfg.json"
    save_app_config(validated, cfg_path)
    reloaded = load_app_config(cfg_path)
    assert reloaded.safety.allow_all_risky_actions is True
    assert reloaded.safety.confirm_destructive is False



