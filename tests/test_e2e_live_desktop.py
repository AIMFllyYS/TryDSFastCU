"""Opt-in Interactive Live-Desktop E2E Test Suite (`@pytest.mark.live_desktop`).

IMPORTANT:
- Every test in this module is marked `@pytest.mark.live_desktop` and is SKIPPED
  by default (`pyproject.toml` `addopts = "-m 'not live_desktop and not live_api'"`).
- Run ONLY when the user is away from the keyboard / desktop is idle:
    uv run pytest -m live_desktop -v -s
- Exercises real Windows 11 GUI windows, `WDA_EXCLUDEFROMCAPTURE (0x11)`,
  fullscreen click-through `AnnotationOverlay`, `FloatingTopBar` zero-focus-theft,
  live Notepad Chinese+Emoji typing & click, and full end-to-end streaming loop!
"""

from __future__ import annotations

import os
import subprocess
import time

import pytest

pytestmark = pytest.mark.live_desktop


@pytest.fixture(scope="module")
def live_qapp() -> object:
    """Create a real Win32 GUI `QApplication` with Per-Monitor DPI v2 initialized."""
    from try_ds_fast_cu.actuator import init_dpi_awareness

    init_dpi_awareness()
    # Explicitly clear offscreen override for live desktop verification
    os.environ.pop("QT_QPA_PLATFORM", None)

    from PySide6.QtWidgets import QApplication

    from try_ds_fast_cu.ui import apply_theme

    app = QApplication.instance()
    if app is None:
        app = QApplication(["pytest-live-desktop"])
    apply_theme(app)
    return app


def test_live_overlay_and_wda_exclude_from_capture(live_qapp: object) -> None:
    """Verify visible FloatingTopBar + AnnotationOverlay apply WDA_EXCLUDEFROMCAPTURE (0x11)
    and do NOT steal foreground focus on show()."""
    from PySide6.QtWidgets import QApplication

    from try_ds_fast_cu.actuator import (
        WDA_EXCLUDEFROMCAPTURE,
        get_foreground_hwnd,
        get_window_display_affinity,
        set_window_exclude_from_capture,
    )
    from try_ds_fast_cu.core.config import AppConfig
    from try_ds_fast_cu.core.models import ActionSpec
    from try_ds_fast_cu.ui import AnnotationOverlay, FloatingTopBar
    from try_ds_fast_cu.vision import create_default_capturer

    assert isinstance(live_qapp, QApplication)
    cfg = AppConfig()
    fg_before = get_foreground_hwnd()

    bar = FloatingTopBar(cfg, exclude_from_capture_fn=set_window_exclude_from_capture)
    overlay = AnnotationOverlay(cfg, exclude_from_capture_fn=set_window_exclude_from_capture)

    try:
        overlay.show()
        bar.show()
        for _ in range(10):
            live_qapp.processEvents()
            time.sleep(0.03)

        # 1) Foreground window must NOT be stolen by FloatingTopBar or Overlay
        fg_after = get_foreground_hwnd()
        assert fg_after == fg_before

        # 2) Verify Win11 WDA_EXCLUDEFROMCAPTURE (0x11) readback on both windows
        bar_hwnd = int(bar.winId())
        ov_hwnd = int(overlay.winId())
        assert get_window_display_affinity(bar_hwnd) == WDA_EXCLUDEFROMCAPTURE
        assert get_window_display_affinity(ov_hwnd) == WDA_EXCLUDEFROMCAPTURE

        # 3) Paint all 4 annotation shapes visibly and confirm capture succeeds cleanly
        overlay.handle_action(
            ActionSpec(op="annotate_box", params={"x": 350, "y": 300, "w": 300, "h": 140, "text": "Live Box 验证"})
        )
        overlay.handle_action(
            ActionSpec(op="annotate_circle", params={"x": 500, "y": 370, "rx": 40, "ry": 40, "text": "脉冲圈"})
        )
        overlay.handle_action(
            ActionSpec(op="annotate_arrow", params={"x": 220, "y": 220, "to_x": 350, "to_y": 300, "text": "指示箭头"})
        )
        overlay.handle_action(
            ActionSpec(op="annotate_callout", params={"x": 700, "y": 320, "text": "点击穿透 + 防截屏隐身测试"})
        )
        for _ in range(15):
            live_qapp.processEvents()
            time.sleep(0.04)

        capturer = create_default_capturer()
        try:
            frame = capturer.capture_bgra()
            assert frame.ndim == 3 and frame.shape[2] == 4
        finally:
            capturer.close()
    finally:
        overlay.clear_all()
        overlay.close()
        bar.close()
        live_qapp.processEvents()


def test_live_notepad_chinese_typing_and_click() -> None:
    """Launch Notepad, type mixed Chinese/English/Emoji via Win32 SendInput, click, and close cleanly."""
    from try_ds_fast_cu.actuator import (
        ActionExecutor,
        focus_window_by_title,
        get_primary_monitor_spec,
        init_dpi_awareness,
    )
    from try_ds_fast_cu.core.models import ActionSpec

    init_dpi_awareness()
    spec = get_primary_monitor_spec()
    executor = ActionExecutor(spec, dry_run=False)

    proc = subprocess.Popen(["notepad.exe"])
    try:
        # Wait for Notepad window to appear and focus it
        focused = False
        for _ in range(25):
            if focus_window_by_title("记事本") or focus_window_by_title("Notepad"):
                focused = True
                break
            time.sleep(0.15)
        assert focused, "Failed to focus Notepad window"
        time.sleep(0.25)

        # Click center of screen (or Notepad area) then type Chinese + English + Emoji
        click_res = executor.execute(ActionSpec(op="click", params={"x": 500, "y": 420}))
        assert click_res.ok is True

        text_sample = "你好 DeepSeek 极速桌面操控测试 🚀 2026"
        type_res = executor.execute(
            ActionSpec(op="type_text", params={"text": text_sample, "method": "auto", "press_enter": True})
        )
        assert type_res.ok is True
        time.sleep(0.3)

        # Select all + Delete so closing Notepad does not prompt to save
        assert executor.execute(ActionSpec(op="hotkey", params={"keys": ["ctrl", "a"]})).ok
        assert executor.execute(ActionSpec(op="key_press", params={"key": "backspace"})).ok
        time.sleep(0.15)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_live_streaming_loop_end_to_end(live_qapp: object) -> None:
    """Verify full wired AppRuntime + MainWindow + FloatingTopBar + TraceInspector in live mode.

    Uses `dry_run=True` for safety so it exercises real Win32 capture + live DeepSeek API
    (if `DEEPSEEK_API_KEY` is configured) without mutating arbitrary desktop apps.
    """
    from PySide6.QtWidgets import QApplication

    from try_ds_fast_cu.actuator import (
        get_foreground_hwnd,
        restore_foreground_hwnd,
        set_window_exclude_from_capture,
    )
    from try_ds_fast_cu.core.config import AppConfig, get_api_key, load_dotenv_file
    from try_ds_fast_cu.main import build_runtime
    from try_ds_fast_cu.ui import (
        AnnotationOverlay,
        AsyncEngineThread,
        FloatingTopBar,
        MainWindow,
        QtEventBridge,
        TraceInspectorWindow,
    )

    assert isinstance(live_qapp, QApplication)
    load_dotenv_file(populate_env=True)
    cfg = AppConfig()
    cfg.safety.dry_run = True
    cfg.tts.volume = 0.0  # Sleep-safe silent audio during unattended E2E runs

    runtime = build_runtime(cfg, enable_safety_hooks=False)
    async_thread = AsyncEngineThread()
    async_thread.start()
    bridge = QtEventBridge(runtime.event_bus)

    bar = FloatingTopBar(
        cfg,
        exclude_from_capture_fn=set_window_exclude_from_capture,
        get_foreground_hwnd_fn=get_foreground_hwnd,
        restore_foreground_hwnd_fn=restore_foreground_hwnd,
    )
    overlay = AnnotationOverlay(cfg, exclude_from_capture_fn=set_window_exclude_from_capture)
    inspector = TraceInspectorWindow(cfg, exclude_from_capture_fn=set_window_exclude_from_capture)
    win = MainWindow(
        config=cfg,
        event_bus=runtime.event_bus,
        orchestrator=runtime.orchestrator,
        bridge=bridge,
        async_thread=async_thread,
        floating_bar=bar,
        overlay=overlay,
        trace_inspector=inspector,
    )

    try:
        # 1) Run non-intrusive live diagnostics through the GUI button
        reports = []
        win.diagnostics_completed.connect(reports.append)
        win.trigger_diagnostics()
        deadline = time.perf_counter() + 10.0
        while time.perf_counter() < deadline and not reports:
            live_qapp.processEvents()
            time.sleep(0.05)
        assert len(reports) == 1

        # 2) Enter streaming mode visibly and verify live loop if API key exists
        win.enter_streaming_mode()
        for _ in range(10):
            live_qapp.processEvents()
            time.sleep(0.05)

        if get_api_key():
            async_thread.run_sync(
                runtime.orchestrator.submit_text_intent("请用框标出屏幕中央区域，然后直接完成"),
                timeout=20.0,
            )
            async_thread.run_sync(runtime.orchestrator.wait_for_idle(timeout=20.0), timeout=22.0)
            live_qapp.processEvents()
            assert inspector.event_count >= 1

        win.exit_streaming_mode()
        live_qapp.processEvents()
    finally:
        win.shutdown()
        bridge.disconnect_bus()
        runtime.sync_close(async_loop_runner=async_thread)
        async_thread.stop()
