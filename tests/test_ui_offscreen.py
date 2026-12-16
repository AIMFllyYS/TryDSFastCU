"""Headless offscreen PySide6 UI test suite (ZERO visible desktop windows).

Runs strictly under `QT_QPA_PLATFORM=offscreen` against mock `OrchestratorProtocol`
implementations so every UI surface, Qt signal bridge, QPainter annotation renderer,
FloatingTopBar focus/drawer workflow, TraceInspectorWindow image/KPI viewer, and
MainWindow Control Hub is thoroughly verified without ever disturbing the user's desktop.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

# Hard safety belt: guarantee headless Qt offscreen backend before any Qt import!
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent, QColor, QImage, QKeyEvent, QPainter
from PySide6.QtWidgets import QApplication, QLineEdit

from try_ds_fast_cu.core.config import AppConfig, load_app_config
from try_ds_fast_cu.core.events import (
    ActionDispatchedEvent,
    AudioLevelEvent,
    ConfirmRequestEvent,
    EventBus,
    OverlayCommandEvent,
    StateChangedEvent,
    ThinkingUpdateEvent,
    ToggleStreamingEvent,
    TraceRecordedEvent,
    TranscriptEvent,
    TtsStateEvent,
    UserYieldEvent,
    VerifierUpdateEvent,
    WarningBannerEvent,
)
from try_ds_fast_cu.core.models import (
    ActionResult,
    ActionSpec,
    CollageMode,
    DiagnosticCheckResult,
    DiagnosticsReport,
    EngineState,
    InputMode,
    SessionKPIs,
    ThemeId,
    ThinkingSnapshot,
    TokenUsage,
    TraceEvent,
    VerifierVerdict,
)
from try_ds_fast_cu.main import (
    AppRuntime,
    build_runtime,
    diagnostics_report_to_dict,
    install_crash_hook,
    parse_args,
)
from try_ds_fast_cu.main import main as app_main
from try_ds_fast_cu.ui import (
    TAB_DIAGNOSTICS,
    TAB_SESSIONS,
    TAB_SETTINGS,
    THEME_ORDER,
    THEMES,
    WINDOW_TITLE,
    AnnotationOverlay,
    AsyncEngineThread,
    FloatingTopBar,
    GlassComboBox,
    GlassSpinBox,
    GlassVolumeBar,
    IosToggleSwitch,
    MainWindow,
    QtEventBridge,
    ThemeManager,
    ThemeSwatchCard,
    ThinkingGlassHud,
    TraceInspectorWindow,
    apply_dwm_glass,
    apply_theme,
    create_app_icon,
    hex_to_rgb,
    is_offscreen_platform,
    norm_to_logical,
    render_app_image,
    render_app_pixmap,
    rgb_to_win32_colorref,
)


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication(["pytest-offscreen"])
    assert isinstance(app, QApplication)
    apply_theme(app)
    return app


def _pump_events(app: QApplication, predicate: Any = None, timeout_s: float = 2.0) -> bool:
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline:
        app.processEvents()
        if predicate is not None and predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(predicate()) if predicate is not None else True


def _count_non_transparent_pixels(img: QImage) -> int:
    count = 0
    w, h = img.width(), img.height()
    # Sample every 2nd pixel for blazing fast CI while staying 100% deterministic
    for y in range(0, h, 2):
        for x in range(0, w, 2):
            if img.pixelColor(x, y).alpha() > 12:
                count += 1
    return count


def _make_sample_jpeg(path: Path, width: int, height: int, fill_hex: str, label: str) -> Path:
    img = QImage(width, height, QImage.Format.Format_RGB32)
    img.fill(QColor(fill_hex))
    p = QPainter(img)
    p.setPen(QColor("#F8FAFC"))
    p.drawRect(8, 8, width - 16, height - 16)
    p.drawText(20, 40, label)
    p.end()
    path.parent.mkdir(parents=True, exist_ok=True)
    ok = img.save(str(path), "JPG", 80)
    assert ok and path.is_file()
    return path


class MockOrchestrator:
    """Protocol-compliant mock OrchestratorEngine for pure UI testing."""

    def __init__(self, event_bus: EventBus) -> None:
        self._bus = event_bus
        self._state = EngineState.IDLE
        self._epoch = 0
        self._input_mode = InputMode.VOICE
        self.started_count = 0
        self.stopped_count = 0
        self.submitted_texts: list[tuple[str, int | None]] = []
        self.ptt_events: list[bool] = []
        self.confirm_decisions: list[bool] = []
        self.pause_count = 0
        self.resume_count = 0
        self.emergency_stops: list[str] = []
        self.diagnostics_calls = 0

    @property
    def state(self) -> EngineState:
        return self._state

    @property
    def current_epoch(self) -> int:
        return self._epoch

    @property
    def input_mode(self) -> InputMode:
        return self._input_mode

    async def start_streaming_mode(self) -> None:
        self.started_count += 1
        self._state = EngineState.LISTENING
        self._bus.publish(StateChangedEvent(state=EngineState.LISTENING, detail="流式已开启"))

    async def stop_streaming_mode(self) -> None:
        self.stopped_count += 1
        self._state = EngineState.IDLE
        self._bus.publish(StateChangedEvent(state=EngineState.IDLE, detail="已退出流式"))

    async def submit_text_intent(self, text: str, *, prev_hwnd: int | None = None) -> int:
        self._epoch += 1
        self.submitted_texts.append((text, prev_hwnd))
        return self._epoch

    def set_input_mode(self, mode: InputMode) -> None:
        self._input_mode = mode

    def set_ptt_active(self, active: bool) -> None:
        self.ptt_events.append(active)

    def confirm_pending_action(self, approved: bool) -> None:
        self.confirm_decisions.append(approved)

    def pause(self) -> None:
        self.pause_count += 1
        self._state = EngineState.PAUSED_BY_USER
        self._bus.publish(StateChangedEvent(state=EngineState.PAUSED_BY_USER, detail="已暂停"))

    def resume(self) -> None:
        self.resume_count += 1
        self._state = EngineState.LISTENING
        self._bus.publish(StateChangedEvent(state=EngineState.LISTENING, detail="继续执行"))

    def emergency_stop(self, reason: str = "user_hotkey") -> None:
        self.emergency_stops.append(reason)
        self._state = EngineState.PAUSED_BY_USER
        self._bus.publish(StateChangedEvent(state=EngineState.PAUSED_BY_USER, detail=f"急停: {reason}"))

    def reset_conversation(self) -> None:
        self._epoch = 0

    async def run_diagnostics(self) -> DiagnosticsReport:
        self.diagnostics_calls += 1
        return DiagnosticsReport(
            checks=[
                DiagnosticCheckResult(
                    name="deepseek_http2",
                    ok=True,
                    latency_ms=118.4,
                    detail="HTTP/2 pool ready (deepseek-flash)",
                ),
                DiagnosticCheckResult(
                    name="fast_track_ready",
                    ok=True,
                    latency_ms=412.0,
                    detail="deepseek-flash strict schema verified",
                ),
                DiagnosticCheckResult(
                    name="vision_capture",
                    ok=True,
                    latency_ms=21.5,
                    detail="2560x1600@1.50x BitBlt zero-copy",
                ),
                DiagnosticCheckResult(
                    name="wda_exclude_capture",
                    ok=True,
                    latency_ms=0.1,
                    detail="WDA_EXCLUDEFROMCAPTURE (0x11) verified",
                ),
                DiagnosticCheckResult(
                    name="audio_input",
                    ok=True,
                    latency_ms=6.2,
                    detail="Senary Mic Array 16kHz ready",
                ),
                DiagnosticCheckResult(
                    name="safety_hotkeys",
                    ok=True,
                    latency_ms=0.2,
                    detail="Ctrl+Shift+F12 + Alt+Shift+Esc OK",
                ),
            ]
        )


# ==============================================================================
# 1. QtEventBridge & AsyncEngineThread Tests
# ==============================================================================


def test_qt_event_bridge_thread_safe_delivery(qapp: QApplication) -> None:
    assert is_offscreen_platform() is True
    bus = EventBus()
    bridge = QtEventBridge(bus)

    received: dict[str, list[Any]] = {
        "state": [],
        "audio": [],
        "transcript": [],
        "action": [],
        "overlay": [],
        "verifier": [],
        "confirm": [],
        "trace": [],
        "warning": [],
        "yield": [],
        "toggle": [],
        "thinking": [],
        "tts": [],
    }
    delivery_threads: list[int] = []
    main_tid = threading.get_ident()

    def _rec(bucket: str) -> Any:
        def _handler(ev: Any) -> None:
            delivery_threads.append(threading.get_ident())
            received[bucket].append(ev)

        return _handler

    bridge.state_changed.connect(_rec("state"))
    bridge.audio_level.connect(_rec("audio"))
    bridge.transcript_received.connect(_rec("transcript"))
    bridge.action_dispatched.connect(_rec("action"))
    bridge.overlay_command.connect(_rec("overlay"))
    bridge.verifier_updated.connect(_rec("verifier"))
    bridge.confirm_requested.connect(_rec("confirm"))
    bridge.trace_recorded.connect(_rec("trace"))
    bridge.warning_banner.connect(_rec("warning"))
    bridge.user_yielded.connect(_rec("yield"))
    bridge.toggle_streaming_requested.connect(_rec("toggle"))
    bridge.thinking_updated.connect(_rec("thinking"))
    bridge.tts_state_changed.connect(_rec("tts"))

    act = ActionSpec(op="click", params={"x": 500, "y": 500}, label="点击按钮")
    res = ActionResult(action=act, ok=True, duration_ms=12.0, dry_run=True)
    trace_ev = TraceEvent.create(epoch_id=1, step_id=1, kind="action_exec", summary="点击按钮")

    def _publisher() -> None:
        assert threading.get_ident() != main_tid
        bus.publish(StateChangedEvent(state=EngineState.FAST_STREAMING, detail="推理中"))
        bus.publish(AudioLevelEvent(rms=120.0, rms_norm=0.45, is_speech=True))
        bus.publish(TranscriptEvent(text="打开浏览器", is_final=True, epoch_id=1, rtt_ms=520.0))
        bus.publish(ActionDispatchedEvent(epoch_id=1, step_id=1, action=act, result=res))
        bus.publish(OverlayCommandEvent(action=ActionSpec(op="annotate_box", params={"x": 100, "y": 100, "w": 200, "h": 80})))
        bus.publish(VerifierUpdateEvent(epoch_id=1, step_id=1, reasoning_chunk="检查安全..."))
        bus.publish(ConfirmRequestEvent(epoch_id=1, step_id=1, action=act, reason="测试确认"))
        bus.publish(TraceRecordedEvent(event=trace_ev, kpis=SessionKPIs(total_turns=1)))
        bus.publish(WarningBannerEvent(message="注意风险", severity="warning"))
        bus.publish(UserYieldEvent(reason="mouse_move", delta_px=55))
        bus.publish(ToggleStreamingEvent(source="ctrl+alt+s"))
        bus.publish(
            ThinkingUpdateEvent(
                snapshot=ThinkingSnapshot(
                    epoch_id=1, step_id=1, track="fast", phase="acting", headline="点击搜索框"
                )
            )
        )
        bus.publish(TtsStateEvent(speaking=True, text="正在点击搜索框", epoch_id=1, provider="deepseek"))

    worker = threading.Thread(target=_publisher, daemon=True)
    worker.start()
    worker.join(timeout=2.0)

    assert _pump_events(qapp, lambda: all(len(v) == 1 for v in received.values()))
    assert all(tid == main_tid for tid in delivery_threads)

    # Disconnecting stops further signal forwarding
    bridge.disconnect_bus()
    assert bridge.is_connected is False
    bus.publish(StateChangedEvent(state=EngineState.IDLE))
    _pump_events(qapp, timeout_s=0.05)
    assert len(received["state"]) == 1


def test_async_engine_thread_callbacks_on_main_thread(qapp: QApplication) -> None:
    engine_thread = AsyncEngineThread(name="test-async-ui")
    engine_thread.start()
    main_tid = threading.get_ident()
    done_results: list[tuple[int, int]] = []
    errors: list[tuple[str, int]] = []

    async def _compute(val: int) -> int:
        return val * 7

    async def _fail() -> None:
        raise RuntimeError("simulated_async_boom")

    try:
        engine_thread.submit(
            _compute(6),
            on_done=lambda res: done_results.append((res, threading.get_ident())),
        )
        engine_thread.submit(
            _fail(),
            on_error=lambda exc: errors.append((str(exc), threading.get_ident())),
        )
        assert _pump_events(qapp, lambda: len(done_results) == 1 and len(errors) == 1)
        assert done_results == [(42, main_tid)]
        assert errors == [("simulated_async_boom", main_tid)]
    finally:
        engine_thread.stop()
    assert engine_thread.is_running is False


# ==============================================================================
# 2. AnnotationOverlay Offscreen QPainter Tests
# ==============================================================================


def test_annotation_overlay_renders_all_four_shapes_clear_and_ttl(qapp: QApplication) -> None:
    assert norm_to_logical(500, 250, 1280, 720) == (640.0, 180.0)
    assert norm_to_logical(-50, 1500, 1000, 500) == (0.0, 500.0)

    overlay = AnnotationOverlay(AppConfig())
    overlay.resize(1280, 720)
    assert overlay.is_animating is False  # 0% CPU when empty!

    # Empty canvas renders 0 non-transparent pixels
    empty_img = overlay.render_to_image(1280, 720)
    assert _count_non_transparent_pixels(empty_img) == 0

    t0 = 100.0
    shape_actions = [
        ActionSpec(
            op="annotate_box",
            params={"id": "box1", "x": 150, "y": 150, "w": 240, "h": 120, "text": "搜索输入框", "ttl_ms": 2000},
        ),
        ActionSpec(
            op="annotate_circle",
            params={"id": "cir1", "x": 500, "y": 420, "rx": 45, "ry": 45, "text": "点击目标", "ttl_ms": 2000},
        ),
        ActionSpec(
            op="annotate_arrow",
            params={"id": "arr1", "x": 200, "y": 600, "to_x": 480, "to_y": 440, "text": "拖拽方向", "ttl_ms": 2000},
        ),
        ActionSpec(
            op="annotate_callout",
            params={"id": "cal1", "x": 760, "y": 320, "text": "AI 正在定位按钮 (Confirm)", "ttl_ms": 2000},
        ),
    ]

    # Verify each of the 4 primitives renders visible non-blank pixels individually
    for act in shape_actions:
        overlay.clear_all()
        item = overlay.handle_action(act, now_mono=t0)
        assert item is not None
        assert overlay.is_animating is True

        # Dirty rect is compact and valid
        dirty = overlay.compute_item_dirty_rect(item, 1280, 720)
        assert dirty.isValid() and dirty.width() > 0 and dirty.height() > 0

        img = overlay.render_to_image(1280, 720, now_mono=t0 + 0.1, phase=0.8)
        non_blank = _count_non_transparent_pixels(img)
        assert non_blank > 50, f"Expected visible pixels for {act.op}, got {non_blank}"

    # Add all 4 together, verify targeted clear by id, then TTL auto-expiry
    overlay.clear_all()
    for act in shape_actions:
        overlay.handle_action(act, now_mono=t0)
    assert len(overlay.active_items()) == 4

    overlay.handle_action(ActionSpec(op="annotate_clear", params={"id": "box1"}))
    assert {i.id for i in overlay.active_items()} == {"cir1", "arr1", "cal1"}

    # Before TTL (t0 + 1.0s): still active
    assert overlay.prune_expired(now_mono=t0 + 1.0) == []
    assert len(overlay.active_items()) == 3

    # After TTL (t0 + 2.5s): all expire & timer stops (0% CPU!)
    expired = overlay.prune_expired(now_mono=t0 + 2.5)
    assert set(expired) == {"cir1", "arr1", "cal1"}
    assert len(overlay.active_items()) == 0
    assert overlay.is_animating is False
    after_img = overlay.render_to_image(1280, 720, now_mono=t0 + 2.5)
    assert _count_non_transparent_pixels(after_img) == 0

    # Global clear check
    overlay.handle_action(shape_actions[0], now_mono=t0)
    assert len(overlay.active_items()) == 1
    overlay.handle_action(ActionSpec(op="annotate_clear"))
    assert len(overlay.active_items()) == 0
    assert overlay.is_animating is False
    overlay.close()


# ==============================================================================
# 3. FloatingTopBar Tests (Voice/Text Toggle, Focus Restore, Confirm Drawer)
# ==============================================================================


def test_floating_bar_voice_text_toggle_focus_and_confirm_drawer(qapp: QApplication) -> None:
    fg_calls: list[int] = []
    restored_hwnds: list[int] = []
    fake_target_hwnd = 0x55AA12

    def _fake_get_fg() -> int:
        fg_calls.append(fake_target_hwnd)
        return fake_target_hwnd

    def _fake_restore_fg(hwnd: int) -> bool:
        restored_hwnds.append(hwnd)
        return True

    cfg = AppConfig()
    cfg.audio.push_to_talk = True
    bar = FloatingTopBar(
        cfg,
        get_foreground_hwnd_fn=_fake_get_fg,
        restore_foreground_hwnd_fn=_fake_restore_fg,
    )
    bar.show()
    _pump_events(qapp, timeout_s=0.05)

    submitted: list[tuple[str, int]] = []
    decisions: list[bool] = []
    ptt_states: list[bool] = []
    pause_states: list[bool] = []
    bar.text_intent_submitted.connect(lambda txt, hwnd: submitted.append((txt, hwnd)))
    bar.confirm_decision.connect(decisions.append)
    bar.ptt_toggled.connect(ptt_states.append)
    bar.pause_toggled.connect(pause_states.append)

    # 1) Switch Voice -> Direct Text Mode: saves prev_hwnd & focuses QLineEdit
    assert bar.input_mode == InputMode.VOICE
    assert bar.is_text_focus_active is False
    bar.toggle_input_mode()
    assert bar.input_mode == InputMode.TEXT
    assert bar.is_text_focus_active is True
    assert bar.saved_prev_hwnd == fake_target_hwnd
    assert bar.center_stack.currentIndex() == 1

    # Submit via Enter -> restores prev_hwnd, exits text focus, emits text_intent_submitted
    bar.text_input.setText("帮我打开计算器")
    bar.text_input.returnPressed.emit()
    assert submitted == [("帮我打开计算器", fake_target_hwnd)]
    assert restored_hwnds == [fake_target_hwnd]
    assert bar.input_mode == InputMode.VOICE
    assert bar.is_text_focus_active is False
    assert bar.text_input.text() == ""

    # 2) Enter text mode again and cancel via Escape -> restores prev_hwnd without submitting
    bar.enter_text_mode()
    bar.text_input.setText("临时取消文本")
    esc_ev = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
    bar.eventFilter(bar.text_input, esc_ev)
    assert len(submitted) == 1
    assert len(restored_hwnds) == 2
    assert bar.input_mode == InputMode.VOICE

    # 3) Inline Safety Confirmation Drawer expand / approve / reject
    base_h = bar.height()
    assert bar.is_confirm_drawer_visible is False
    destructive_act = ActionSpec(op="hotkey", params={"keys": ["shift", "delete"]}, risk="destructive", label="永久删除文件")
    bar.show_confirm_request(
        ConfirmRequestEvent(epoch_id=2, step_id=1, action=destructive_act, reason="Shift+Delete 不可逆")
    )
    assert bar.is_confirm_drawer_visible is True
    assert bar.height() > base_h
    assert "Shift+Delete" in bar.confirm_detail.text()

    bar.confirm_approve_btn.click()
    assert decisions == [True]
    assert bar.is_confirm_drawer_visible is False
    assert bar.height() == base_h

    bar.show_confirm_request(
        ConfirmRequestEvent(epoch_id=2, step_id=2, action=destructive_act, reason="二次拦截")
    )
    bar.confirm_reject_btn.click()
    assert decisions == [True, False]
    assert bar.is_confirm_drawer_visible is False

    # 4) Live Status, Audio RMS, Ticker KPI, Verifier Badge, PTT, Pause
    bar.update_audio_level(AudioLevelEvent(rms=320.0, rms_norm=0.82, is_speech=True))
    bar.update_state(StateChangedEvent(state=EngineState.FAST_STREAMING, detail="点击搜索框"))
    kpis = SessionKPIs(
        total_turns=2,
        total_prompt_tokens=2000,
        total_cache_hit_tokens=1680,
        total_cache_miss_tokens=320,
        last_first_action_ms=482.0,
    )
    bar.update_trace_kpis(
        TraceRecordedEvent(
            event=TraceEvent.create(epoch_id=2, step_id=1, kind="fast_track_call", summary="点击搜索框"),
            kpis=kpis,
        )
    )
    assert "482ms" in bar.ticker_text
    assert "KV 84%" in bar.ticker_text

    bar.update_verifier(
        VerifierUpdateEvent(
            epoch_id=2,
            step_id=1,
            verdict=VerifierVerdict(epoch_id=2, step_id=1, status="approve", plan_summary="OK"),
        )
    )
    assert "Approve" in bar.verifier_badge_text

    bar.update_verifier(
        VerifierUpdateEvent(
            epoch_id=2,
            step_id=2,
            verdict=VerifierVerdict(epoch_id=2, step_id=2, status="correct", correction_instruction="点偏了"),
        )
    )
    assert "Correct" in bar.verifier_badge_text

    # PTT press/release & Pause toggle
    assert not bar.ptt_btn.isHidden()
    bar.ptt_btn.pressed.emit()
    bar.ptt_btn.released.emit()
    assert ptt_states == [True, False]

    bar.pause_btn.click()
    bar.pause_btn.click()
    assert pause_states == [True, False]

    # Offscreen Win32 affinity call is a clean no-op
    assert bar.set_exclude_from_capture(True) is False
    bar.close()


# ==============================================================================
# 4. TraceInspectorWindow Tests (Events, JPEG + Filmstrip Display, KPIs, Reload)
# ==============================================================================


def test_trace_inspector_live_events_images_verifier_and_session_reload(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    session_dir = tmp_path / "sessions" / "20261215_150000_abc123"
    frames_dir = session_dir / "frames"
    primary_jpg = _make_sample_jpeg(frames_dir / "step_0001.jpg", 320, 180, "#1E293B", "Primary 1280px")
    burst_jpg = _make_sample_jpeg(frames_dir / "burst_0001.jpg", 384, 216, "#0F172A", "Burst 2x2")
    filmstrip_jpg = _make_sample_jpeg(frames_dir / "filmstrip_0001.jpg", 384, 216, "#172554", "Filmstrip 1..9")

    inspector = TraceInspectorWindow(AppConfig())

    ev_asr = TraceEvent.create(
        epoch_id=1,
        step_id=0,
        kind="asr_call",
        summary="打开设置",
        latency_ms=540.0,
        payload={"text": "打开设置"},
    )
    ev_fast = TraceEvent.create(
        epoch_id=1,
        step_id=1,
        kind="fast_track_call",
        summary="点击设置图标",
        latency_ms=890.0,
        ttft_ms=410.0,
        usage=TokenUsage(
            prompt_tokens=2000,
            completion_tokens=96,
            prompt_cache_hit_tokens=1600,
            prompt_cache_miss_tokens=400,
        ),
        image_path=str(primary_jpg),
        burst_collage_path=str(burst_jpg),
        filmstrip_path=str(filmstrip_jpg),
        payload={
            "first_action_ms": 620.0,
            "say": "好的，正在为您打开设置",
            "actions": [{"op": "click", "x": 120, "y": 950}],
        },
    )
    ev_verify = TraceEvent.create(
        epoch_id=1,
        step_id=1,
        kind="medium_verify_call",
        summary="Verifier approve",
        latency_ms=2850.0,
        usage=TokenUsage(
            prompt_tokens=2100,
            completion_tokens=180,
            reasoning_tokens=110,
            prompt_cache_hit_tokens=1800,
            prompt_cache_miss_tokens=300,
        ),
        payload={
            "verdict": {
                "status": "approve",
                "safety_level": "safe",
                "intent_understood": "打开系统设置",
                "plan_summary": "点击开始菜单设置入口",
                "raw_reasoning": "确认坐标无风险，批准执行。",
            }
        },
    )

    kpis = SessionKPIs(
        total_turns=1,
        total_actions=1,
        total_asr_calls=1,
        total_fast_calls=1,
        total_verifier_calls=1,
        total_prompt_tokens=4100,
        total_cache_hit_tokens=3400,
        total_cache_miss_tokens=700,
        total_completion_tokens=276,
        total_reasoning_tokens=110,
        last_asr_ms=540.0,
        last_fast_ttft_ms=410.0,
        last_first_action_ms=620.0,
    )

    inspector.append_trace_event(ev_asr)
    inspector.append_trace_event(ev_fast, kpis=kpis)
    assert inspector.event_count == 2
    assert inspector.sent_image_view.has_image is True
    assert inspector.sent_image_view.current_path == primary_jpg
    assert inspector.filmstrip_view.has_image is True
    assert inspector.filmstrip_view.current_path == filmstrip_jpg
    assert inspector.burst_img_btn.isEnabled() is True

    # Toggle to burst collage image
    inspector.burst_img_btn.click()
    assert inspector.sent_image_view.current_path == burst_jpg

    # Stream verifier reasoning & verdict live
    inspector.append_verifier_update(
        VerifierUpdateEvent(epoch_id=1, step_id=1, reasoning_chunk="步骤1检查中...")
    )
    assert "步骤1检查中" in inspector.verifier_reasoning_text.toPlainText()
    inspector.append_trace_event(ev_verify, kpis=kpis)
    assert "Approve" in inspector.verifier_status_badge.text()

    # Verify KPI strip values
    assert "410 ms" in inspector.kpi_fast_ttft.value_lbl.text()
    assert "620 ms" in inspector.kpi_first_action.value_lbl.text()
    assert "540 ms" in inspector.kpi_asr_rtt.value_lbl.text()
    assert "82.9%" in inspector.kpi_kv_hit.value_lbl.text()
    assert "4,376" in inspector.kpi_tokens.value_lbl.text()

    # Verify Raw JSON tab holds valid JSON
    parsed_json = json.loads(inspector.raw_json_text.toPlainText())
    assert parsed_json["event_id"] == ev_verify.event_id

    # Verify flat ActionResult.to_dict() payload (as emitted by OrchestratorEngine) renders result fields
    flat_act = ActionSpec(op="click", params={"x": 420, "y": 510}, label="确认按钮")
    flat_res = ActionResult(
        action=flat_act,
        ok=True,
        duration_ms=18.5,
        physical_pos=(1075, 816),
        dry_run=True,
    )
    ev_flat_action = TraceEvent.create(
        epoch_id=1,
        step_id=1,
        kind="action_exec",
        summary="点击确认按钮",
        latency_ms=18.5,
        payload=flat_res.to_dict(),
    )
    inspector.append_trace_event(ev_flat_action, kpis=kpis)
    detail_text = inspector.action_detail_text.toPlainText()
    assert "[Execution Result]" in detail_text
    assert '"dry_run": true' in detail_text
    assert "1075" in detail_text

    # Persist trace.jsonl & verify load_session_dir reloads everything cleanly
    trace_file = session_dir / "trace.jsonl"
    trace_file.write_text(
        "\n".join(json.dumps(e.to_dict(), ensure_ascii=False) for e in (ev_asr, ev_fast, ev_verify)) + "\n",
        encoding="utf-8",
    )
    loaded_count = inspector.load_session_dir(session_dir)
    assert loaded_count == 3
    assert inspector.event_count == 3
    assert inspector.sent_image_view.has_image is True
    assert inspector.filmstrip_view.has_image is True

    # Loading before show() then showing must auto-fit image to viewport (no postage-stamp shrink!)
    inspector.show()
    _pump_events(qapp, timeout_s=0.06)
    vp_rect = inspector.sent_image_view._view.viewport().rect()
    mapped = inspector.sent_image_view._view.mapFromScene(
        inspector.sent_image_view._pixmap_item.sceneBoundingRect()
    ).boundingRect()
    assert mapped.width() >= vp_rect.width() * 0.45 or mapped.height() >= vp_rect.height() * 0.45
    assert _count_non_transparent_pixels(inspector.sent_image_view.zoom_in_btn.grab().toImage()) > 15
    assert _count_non_transparent_pixels(inspector.sent_image_view.zoom_out_btn.grab().toImage()) > 15

    # Verify 2-row QGridLayout filter bar never clips any pill label and filters cleanly
    row0_keys = ("all", "asr", "fast", "action")
    row1_keys = ("vision", "verifier", "thinking_tts")
    assert set(inspector._filter_buttons.keys()) == set(row0_keys + row1_keys)
    assert inspector._filter_buttons["verifier"].text() == "核验"
    row0_y = inspector._filter_buttons["all"].geometry().y()
    row1_y = inspector._filter_buttons["vision"].geometry().y()
    assert row1_y > row0_y
    for k, btn in inspector._filter_buttons.items():
        text_w = btn.fontMetrics().horizontalAdvance(btn.text())
        assert btn.width() >= text_w + 12, f"Filter pill {k!r} clipped: width={btn.width()} text_w={text_w}"
    inspector._filter_buttons["verifier"].click()
    assert inspector.timeline_list.count() == 1
    inspector._filter_buttons["all"].click()
    assert inspector.timeline_list.count() == 3

    # Verify right-pane detail tabs fit cleanly without clipping and display literal '&'
    tab_bar = inspector.detail_tabs.tabBar()
    assert tab_bar.tabRect(inspector.detail_tabs.count() - 1).right() <= inspector.detail_tabs.width()
    assert "&&" in inspector.detail_tabs.tabText(2)
    inspector.close()


# ==============================================================================
# 5. MainWindow Control Hub Tests (Diagnostics, Settings, Sessions, Streaming)
# ==============================================================================


def test_main_window_diagnostics_settings_sessions_and_streaming(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Ensure save_api_key_to_dotenv() never leaks test secret into process env for later tests
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    bus = EventBus()
    orch = MockOrchestrator(bus)
    env_path = tmp_path / ".env"
    config_path = tmp_path / "data" / "config.json"
    sessions_dir = tmp_path / "data" / "sessions"

    # Seed one historical session on disk
    sess_dir = sessions_dir / "20261215_151000_hist01"
    jpg = _make_sample_jpeg(sess_dir / "frames" / "step_0001.jpg", 160, 90, "#0F172A", "Hist")
    ev = TraceEvent.create(
        epoch_id=1,
        step_id=1,
        kind="fast_track_call",
        summary="历史会话测试",
        image_path=str(jpg),
    )
    (sess_dir / "trace.jsonl").write_text(json.dumps(ev.to_dict()) + "\n", encoding="utf-8")

    cfg = AppConfig()
    win = MainWindow(
        config=cfg,
        event_bus=bus,
        orchestrator=orch,
        audio_devices_provider=lambda: [{"name": "Senary Mic Array", "default_samplerate": 48000}],
        env_path=env_path,
        config_path=config_path,
        sessions_dir=sessions_dir,
    )

    try:
        # 1) Settings-First Cockpit defaults, First-Run Onboarding Banner & Header status chips
        assert win.windowTitle() == WINDOW_TITLE
        assert win.brand_title.text() == WINDOW_TITLE
        assert win.page_stack.currentIndex() == TAB_SETTINGS
        assert win.api_key_chip.badge_key == "danger" and win.api_key_chip.icon_name == "x"
        assert win.onboarding_banner.isHidden() is False
        assert "欢迎使用！这是独立便携版" in win.onboarding_banner_lbl.text()
        assert win.mic_status_chip.badge_key == "listening" and win.mic_status_chip.icon_name == "check"
        assert "普通" in win.privilege_chip.text()

        # Phase 5 defaults & updated TTS auto provider copy
        auto_tts_idx = win.tts_provider_combo.findData("auto")
        assert auto_tts_idx >= 0
        assert (
            win.tts_provider_combo.itemText(auto_tts_idx)
            == "自动优选: 极速本地反馈 (~15ms) + DeepSeek 云端语音"
        )
        assert win.burst_interval_spin.value() == cfg.vision.burst_probe_interval_ms == 120
        assert win.rms_threshold_spin.value() == int(round(cfg.audio.rms_threshold)) == 260
        assert win.mouse_yield_threshold_spin.value() == cfg.safety.mouse_yield_threshold_px == 160

        win.dry_run_btn.click()
        assert win.config.safety.dry_run is True
        assert "开" in win.dry_run_btn.text()
        assert win.tray_action_dry_run.isChecked() is True

        # 2) Inline Settings mic meter + Diagnostics mic meter both update on AudioLevelEvent
        bus.publish(AudioLevelEvent(rms=210.0, rms_norm=0.75, is_speech=True))
        assert _pump_events(
            qapp,
            lambda: (
                win.settings_mic_meter.value() == 75
                and win.diag_cards["mic"].meter.value() == 75  # type: ignore[union-attr]
            ),
        )

        # 3) Header "一键体检" switches to Tab 1 (Diagnostics) and runs async diagnostics
        reports: list[DiagnosticsReport] = []
        win.diagnostics_completed.connect(reports.append)
        win.header_diag_btn.click()
        assert win.page_stack.currentIndex() == TAB_DIAGNOSTICS
        assert _pump_events(qapp, lambda: len(reports) == 1)
        assert orch.diagnostics_calls == 1
        assert reports[0].all_ok is True
        assert "118.4 ms" in win.diag_cards["http2"].metric_lbl.text()
        assert "21.5 ms" in win.diag_cards["capture"].metric_lbl.text()

        # 4) Settings Tab (Tab 0): API key masked & saved ONLY to .env, never to config.json!
        win.select_tab(TAB_SETTINGS)
        assert win.api_key_edit.echoMode() == QLineEdit.EchoMode.Password
        saved_keys: list[str] = []
        win.api_key_saved.connect(saved_keys.append)
        win.api_key_edit.setText("sk-test-secret-key-99999")
        saved_env = win.save_api_key()
        assert saved_env == env_path
        assert saved_keys == ["sk-test-secret-key-99999"]
        assert win.api_key_chip.badge_key == "listening" and win.api_key_chip.icon_name == "check"
        assert win.onboarding_banner.isHidden() is True
        assert "DEEPSEEK_API_KEY=sk-test-secret-key-99999" in env_path.read_text(encoding="utf-8")

        # Reject text-only model deepseek-v4-pro gracefully
        win.fast_model_edit.setText("deepseek-v4-pro")
        assert win.save_settings() is None
        assert "校验失败" in win.settings_status_lbl.text()

        # Save valid settings (Single Delta collage mode, medium verifier effort, burst interval, PTT, tray)
        win.fast_model_edit.setText("deepseek-flash")
        eff_idx = win.verifier_effort_combo.findData("medium")
        win.verifier_effort_combo.setCurrentIndex(eff_idx)
        col_idx = win.collage_mode_combo.findData(CollageMode.SINGLE_DELTA_ONLY.value)
        win.collage_mode_combo.setCurrentIndex(col_idx)
        win.burst_interval_spin.setValue(350)
        win.rms_threshold_spin.setValue(320)
        win.mouse_yield_threshold_spin.setValue(200)
        win.ptt_cb.setChecked(True)
        win.minimize_to_tray_cb.setChecked(False)
        updated = win.save_settings()
        assert updated is not None
        assert updated.model.verifier_effort == "medium"
        assert updated.vision.collage_mode == CollageMode.SINGLE_DELTA_ONLY
        assert updated.vision.burst_probe_interval_ms == 350
        assert updated.audio.rms_threshold == pytest.approx(320.0)
        assert updated.safety.mouse_yield_threshold_px == 200
        assert updated.audio.push_to_talk is True
        assert updated.ui.minimize_to_tray is False

        # Ensure config.json NEVER contains the API key!
        raw_cfg_text = config_path.read_text(encoding="utf-8")
        assert "sk-test-secret-key" not in raw_cfg_text
        reloaded = load_app_config(config_path)
        assert reloaded.vision.collage_mode == CollageMode.SINGLE_DELTA_ONLY
        assert reloaded.vision.burst_probe_interval_ms == 350
        assert reloaded.audio.rms_threshold == pytest.approx(320.0)
        assert reloaded.safety.mouse_yield_threshold_px == 200
        assert reloaded.ui.minimize_to_tray is False

        # 5) Historical Sessions Tab (Tab 2) -> opens directly in TraceInspectorWindow
        win.select_tab(TAB_SESSIONS)
        assert win.sessions_list.count() == 1
        win.open_session_btn.click()
        assert win.trace_inspector.event_count == 1
        assert win.trace_inspector.sent_image_view.has_image is True

        # 5) Streaming Mode lifecycle & FloatingTopBar -> Orchestrator wiring
        win.enter_streaming_mode()
        assert win.is_streaming_mode is True
        assert _pump_events(qapp, lambda: orch.started_count == 1)

        # Submit direct text intent via FloatingTopBar
        win.floating_bar.enter_text_mode()
        win.floating_bar.text_input.setText("测试流式文本指令")
        win.floating_bar.text_input.returnPressed.emit()
        assert _pump_events(qapp, lambda: len(orch.submitted_texts) == 1)
        assert orch.submitted_texts[0][0] == "测试流式文本指令"

        # Confirm drawer decision forwarded to orchestrator
        win.floating_bar.confirm_decision.emit(True)
        assert orch.confirm_decisions == [True]

        # Emergency stop forwarded to orchestrator
        win.floating_bar.stop_btn.click()
        assert orch.emergency_stops == ["floating_bar_button"]

        # Exit streaming mode cleanly
        win.floating_bar.exit_btn.click()
        assert win.is_streaming_mode is False
        assert _pump_events(qapp, lambda: orch.stopped_count == 1)

        # ToggleStreamingEvent (Ctrl+Alt+S via SafetyMonitor -> EventBus -> QtEventBridge) toggles streaming!
        bus.publish(ToggleStreamingEvent(source="ctrl+alt+s"))
        assert _pump_events(qapp, lambda: win.is_streaming_mode is True)
        bus.publish(ToggleStreamingEvent(source="ctrl+alt+s"))
        assert _pump_events(qapp, lambda: win.is_streaming_mode is False)
    finally:
        win.shutdown()


# ==============================================================================
# 6. main.py CLI, AppRuntime Live Config Propagation & Diagnostics Serialization
# ==============================================================================


def test_main_cli_parse_args_and_diagnostics_json() -> None:
    ns = parse_args(
        [
            "--dry-run",
            "--streaming",
            "--diagnostics-only",
            "--diagnostics-out",
            "out/diag.json",
            "--smoke-offscreen",
            "--smoke-out",
            "out/smoke.json",
        ]
    )
    assert ns.dry_run is True
    assert ns.streaming is True
    assert ns.diagnostics_only is True
    assert ns.diagnostics_out == Path("out/diag.json")
    assert ns.smoke_offscreen is True
    assert ns.smoke_out == Path("out/smoke.json")

    report = DiagnosticsReport(
        checks=[DiagnosticCheckResult(name="bitblt", ok=True, latency_ms=21.4, detail="OK")]
    )
    payload = diagnostics_report_to_dict(report)
    assert payload["all_ok"] is True
    assert payload["checks"][0]["name"] == "bitblt"
    assert json.loads(json.dumps(payload))["checks"][0]["latency_ms"] == 21.4


# ==============================================================================
# 7. Phase 3 Tests: Vector App Icon, Tray Residency, Elevation, Crash Hook, Smoke
# ==============================================================================


def test_programmatic_app_icon_rendering(qapp: QApplication) -> None:
    for size in (16, 32, 128, 256):
        img = render_app_image(size)
        assert not img.isNull()
        assert img.width() == size and img.height() == size
        assert _count_non_transparent_pixels(img) > 10

        pix = render_app_pixmap(size)
        assert not pix.isNull()
        assert pix.width() == size and pix.height() == size

    icon = create_app_icon()
    assert not icon.isNull()
    assert not icon.pixmap(64, 64).isNull()


def test_system_tray_menu_close_to_tray_and_system_actions(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    bus = EventBus()
    opened_dirs: list[Path] = []
    relaunch_calls: list[bool] = []
    quit_signals: list[bool] = []

    cfg = AppConfig(data_dir=str(tmp_path / "data"))
    cfg.ui.minimize_to_tray = True

    win = MainWindow(
        config=cfg,
        event_bus=bus,
        is_elevated_provider=lambda: False,
        open_dir_fn=lambda p: (opened_dirs.append(p) or True),
        relaunch_as_admin_fn=lambda: (relaunch_calls.append(True) or True),
        tray_available_override=True,
        env_path=tmp_path / ".env",
        config_path=tmp_path / "data" / "config.json",
        sessions_dir=tmp_path / "data" / "sessions",
    )
    win.quit_requested.connect(lambda: quit_signals.append(True))

    try:
        # Tray menu exposes all required actions
        action_texts = [a.text() for a in win.tray_menu.actions() if not a.isSeparator()]
        assert "打开设置面板" in action_texts
        assert any("流式模式" in t for t in action_texts)
        assert "切换 Dry-Run 模拟模式" in action_texts
        assert "打开 Trace 上下文检视器" in action_texts
        assert "打开数据目录" in action_texts
        assert "彻底退出" in action_texts

        # Tray actions sync state and open data dir
        win.select_tab(TAB_SESSIONS)
        win.tray_action_settings.trigger()
        assert win.page_stack.currentIndex() == TAB_SETTINGS

        win.tray_action_dry_run.setChecked(True)
        assert win.dry_run_btn.isChecked() is True
        assert win.config.safety.dry_run is True

        win.open_data_dir_btn.click()
        assert opened_dirs == [tmp_path / "data"]

        # Closing window while minimize_to_tray=True ignores close and hides to tray
        win.show()
        close_ev = QCloseEvent()
        win.closeEvent(close_ev)
        assert close_ev.isAccepted() is False
        assert win.isHidden() is True
        assert win.is_force_quit is False

        # Relaunch elevated button calls relaunch_as_admin_fn and triggers clean quit
        win.relaunch_admin_btn.click()
        assert relaunch_calls == [True]
        assert win.is_force_quit is True
        assert quit_signals == [True]

        # After request_quit, closeEvent is accepted cleanly
        final_ev = QCloseEvent()
        win.closeEvent(final_ev)
        assert final_ev.isAccepted() is True
    finally:
        win.shutdown()

    # When already elevated, button is disabled and header chip displays 管理员
    win_admin = MainWindow(
        config=cfg,
        event_bus=bus,
        is_elevated_provider=lambda: True,
        env_path=tmp_path / ".env",
        config_path=tmp_path / "data" / "config.json",
        sessions_dir=tmp_path / "data" / "sessions",
    )
    try:
        assert "管理员" in win_admin.privilege_chip.text()
        assert win_admin.relaunch_admin_btn.isEnabled() is False
    finally:
        win_admin.shutdown()


def test_windowed_crash_hook_and_cli_smoke_and_diagnostics_out(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from try_ds_fast_cu.core.runtime_paths import setup_file_logging

    # 1) Crash hook works safely when sys.stderr is None (--windowed mode)
    log_path = setup_file_logging(tmp_path / "crash_test.log")
    old_hook = sys.excepthook
    try:
        install_crash_hook(log_path, interactive_gui=False)
        monkeypatch.setattr(sys, "stderr", None)
        sys.excepthook(RuntimeError, RuntimeError("windowed_boom"), None)
        assert "windowed_boom" in log_path.read_text(encoding="utf-8")
    finally:
        sys.excepthook = old_hook

    # 2) --diagnostics-only --diagnostics-out writes JSON even when sys.stdout is None
    diag_out = tmp_path / "out" / "diag.json"

    async def _fake_diag(_cfg: AppConfig) -> dict[str, Any]:
        return {"all_ok": True, "timestamp_wall": 1.0, "checks": [{"name": "mock", "ok": True}]}

    monkeypatch.setattr("try_ds_fast_cu.main._run_diagnostics_cli", _fake_diag)
    monkeypatch.setattr(sys, "stdout", None)
    rc_diag = app_main(["--diagnostics-only", "--dry-run", "--diagnostics-out", str(diag_out)])
    assert rc_diag == 0
    diag_data = json.loads(diag_out.read_text(encoding="utf-8"))
    assert diag_data["all_ok"] is True

    # 3) --smoke-offscreen --smoke-out builds full Qt + AppRuntime cleanly in offscreen mode
    smoke_out = tmp_path / "out" / "smoke.json"
    cfg_path = tmp_path / "smoke_config.json"
    smoke_cfg = AppConfig(data_dir=str(tmp_path / "smoke_data"))
    cfg_path.write_text(smoke_cfg.model_dump_json(indent=2), encoding="utf-8")

    rc_smoke = app_main(
        [
            "--smoke-offscreen",
            "--config",
            str(cfg_path),
            "--smoke-out",
            str(smoke_out),
        ]
    )
    assert rc_smoke == 0
    smoke_data = json.loads(smoke_out.read_text(encoding="utf-8"))
    assert smoke_data["ok"] is True
    assert smoke_data["window_title"] == WINDOW_TITLE
    assert smoke_data["default_tab_index"] == TAB_SETTINGS
    assert smoke_data["default_theme_id"] == ThemeId.IOS_LIGHT_GLASS.value
    assert len(smoke_data["themes_verified"]) == 4
    assert smoke_data["thinking_hud_rendered"] is True
    assert smoke_data["tts_wired"] is True
    assert smoke_data["icon_valid"] is True
    assert smoke_data["dry_run"] is True
    assert smoke_data["widgets_ok"] is True
    assert smoke_data["log_exists"] is True
    assert smoke_data["tray_menu_actions"] >= 6


# ==============================================================================
# 8. Phase 4B Tests: 4-Theme Glassmorphism, iOS Widgets, ThinkingGlassHud, TTS UI
# ==============================================================================


def test_ios_glass_widgets_dwm_helper_and_four_themes(qapp: QApplication) -> None:
    # DWM helper is offscreen-safe no-op & colorref/hex math is exact BGR
    assert (
        apply_dwm_glass(
            0x1234,
            dark=False,
            enable_acrylic=True,
            caption_rgb=hex_to_rgb("#F6F9FE"),
            text_rgb=hex_to_rgb("#0F172A"),
        )
        is False
    )
    assert hex_to_rgb("#123456") == (0x12, 0x34, 0x56)
    assert rgb_to_win32_colorref((0x12, 0x34, 0x56)) == 0x00563412

    # IosToggleSwitch toggles state and renders crisp pixels offscreen
    sw = IosToggleSwitch("启用毛玻璃")
    sw.resize(180, 28)
    assert sw.isChecked() is False
    img_off = sw.grab().toImage()
    assert _count_non_transparent_pixels(img_off) > 20
    sw.click()
    assert sw.isChecked() is True
    img_on = sw.grab().toImage()
    assert _count_non_transparent_pixels(img_on) > 20

    # GlassVolumeBar clamps & renders
    bar = GlassVolumeBar()
    bar.resize(200, 14)
    bar.setValue(135)
    assert bar.value() == 100
    bar.setValue(-10)
    assert bar.value() == 0
    bar.setValue(65)
    assert _count_non_transparent_pixels(bar.grab().toImage()) > 15

    # All 4 ThemeSwatchCards paint cleanly offscreen
    for tid in THEME_ORDER:
        swatch = ThemeSwatchCard(THEMES[tid])
        swatch.resize(160, 88)
        swatch.setChecked(tid == ThemeId.IOS_LIGHT_GLASS)
        assert _count_non_transparent_pixels(swatch.grab().toImage()) > 100

    # GlassComboBox & GlassSpinBox render crisp vector chevrons offscreen
    combo = GlassComboBox()
    combo.addItems(["选项一", "选项二"])
    combo.resize(200, 34)
    assert _count_non_transparent_pixels(combo.grab().toImage()) > 100

    spin = GlassSpinBox()
    spin.setRange(40, 95)
    spin.setValue(68)
    spin.setSuffix(" %")
    spin.resize(120, 34)
    assert _count_non_transparent_pixels(spin.grab().toImage()) > 100


def test_thinking_glass_hud_rendering_all_themes_and_tts_strip(qapp: QApplication) -> None:
    cfg = AppConfig()
    hud = ThinkingGlassHud(cfg)
    assert hud.is_enabled is True
    assert hud.is_pulsing is False

    snap = ThinkingSnapshot(
        epoch_id=2,
        step_id=3,
        track="verifier",
        phase="verifying",
        headline="定位浏览器地址栏并输入上海天气",
        bullets=["动作坐标命中搜索框", "后台核验: 安全无风险 (Approve)"],
        status="approve",
        is_streaming=True,
    )
    hud.update_thinking(ThinkingUpdateEvent(snapshot=snap))
    assert hud.is_pulsing is True
    assert hud.current_snapshot == snap

    hud.update_tts_state(
        TtsStateEvent(speaking=True, text="好，正在帮你查询上海天气", epoch_id=2, provider="deepseek")
    )
    assert hud.is_tts_speaking is True

    # Render across all 4 themes and verify visible non-transparent frosted glass pixels
    for tid in THEME_ORDER:
        hud.apply_theme_tokens(tid)
        img = hud.render_to_image()
        assert not img.isNull()
        assert _count_non_transparent_pixels(img) > 500

    # Position changes & clean clear_hud stops pulse timer (0% CPU!)
    hud.set_position("top_right")
    assert hud.hud_position == "top_right"
    hud.set_position("bottom_right")
    assert hud.hud_position == "bottom_right"
    hud.clear_hud()
    assert hud.is_pulsing is False
    assert hud.current_snapshot is None
    assert hud.isHidden() is True
    hud.close()


def test_floating_bar_tts_hud_toggles_and_trace_thinking_tts_events(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    cfg = AppConfig()
    bar = FloatingTopBar(cfg)
    tts_events: list[bool] = []
    hud_events: list[bool] = []
    bar.tts_toggled.connect(tts_events.append)
    bar.thinking_hud_toggled.connect(hud_events.append)

    assert bar.is_tts_enabled is True
    assert bar.tts_btn.text() == "" and bar.is_tts_enabled
    bar.tts_btn.click()
    assert bar.is_tts_enabled is False
    assert bar.tts_btn.text() == "" and not bar.is_tts_enabled
    bar.tts_btn.click()
    assert bar.is_tts_enabled is True
    assert tts_events == [False, True]

    bar.update_tts_state(TtsStateEvent(speaking=True, text="测试播报", epoch_id=1, provider="deepseek"))
    assert bar.is_tts_speaking is True

    bar.hud_btn.click()
    assert bar.is_hud_enabled is False
    assert hud_events == [False]

    bar.update_thinking(
        ThinkingUpdateEvent(
            snapshot=ThinkingSnapshot(epoch_id=1, step_id=1, headline="分析屏幕按钮位置")
        )
    )
    assert "分析屏幕按钮位置" in bar.ticker_text
    bar.close()

    # TraceInspector renders thinking_distilled and tts_speak events & filters them cleanly
    inspector = TraceInspectorWindow(cfg)
    ev_think = TraceEvent.create(
        epoch_id=1,
        step_id=1,
        kind="thinking_distilled",
        summary="点击设置图标",
        payload={
            "track": "fast",
            "phase": "acting",
            "headline": "点击设置图标",
            "bullets": ["打开系统设置"],
        },
    )
    ev_tts = TraceEvent.create(
        epoch_id=1,
        step_id=1,
        kind="tts_speak",
        summary="好，正在打开设置",
        latency_ms=18.0,
        payload={
            "provider": "windows_local",
            "voice": "Yaoyao",
            "text": "好，正在打开设置",
            "ttfa_ms": 18.0,
            "audio_duration_ms": 920.0,
        },
    )
    inspector.append_trace_event(ev_think)
    inspector.append_trace_event(ev_tts)
    assert "[Concurrent TTS Utterance]" in inspector.action_detail_text.toPlainText()
    assert "Yaoyao" in inspector.action_detail_text.toPlainText()
    inspector.set_filter("thinking_tts")
    assert inspector.timeline_list.count() == 2
    inspector.close()


def test_main_window_live_theme_switch_and_tts_hud_settings_persistence(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    bus = EventBus()
    cfg = AppConfig()
    cfg_path = tmp_path / "data" / "config.json"
    tm = ThemeManager(ThemeId.IOS_LIGHT_GLASS)
    win = MainWindow(
        config=cfg,
        event_bus=bus,
        theme_manager=tm,
        env_path=tmp_path / ".env",
        config_path=cfg_path,
        sessions_dir=tmp_path / "data" / "sessions",
    )
    try:
        # Default theme is iOS Light Glass across ALL 5 surfaces
        assert win.tokens.theme_id == ThemeId.IOS_LIGHT_GLASS
        assert win.tokens.is_dark is False
        assert win.floating_bar.tokens.theme_id == ThemeId.IOS_LIGHT_GLASS
        assert win.thinking_hud.tokens.theme_id == ThemeId.IOS_LIGHT_GLASS
        assert win.trace_inspector.tokens.theme_id == ThemeId.IOS_LIGHT_GLASS

        # Clicking Sky Mint swatch switches all windows LIVE without restart
        win._theme_swatches[ThemeId.SKY_MINT_GLASS].click()
        assert tm.current_theme_id == ThemeId.SKY_MINT_GLASS
        assert win.floating_bar.tokens.theme_id == ThemeId.SKY_MINT_GLASS
        assert win.thinking_hud.tokens.theme_id == ThemeId.SKY_MINT_GLASS
        assert win.trace_inspector.tokens.theme_id == ThemeId.SKY_MINT_GLASS

        # Clicking iOS Dark Glass swatch flips polarity to dark cleanly
        win._theme_swatches[ThemeId.IOS_DARK_GLASS].click()
        assert win.tokens.is_dark is True

        # Configure TTS & HUD settings and persist to config.json
        prov_idx = win.tts_provider_combo.findData("windows_local")
        win.tts_provider_combo.setCurrentIndex(prov_idx)
        voice_idx = win.tts_voice_combo.findData("Yaoyao")
        win.tts_voice_combo.setCurrentIndex(voice_idx)
        win.tts_volume_slider.setValue(60)
        pos_idx = win.thinking_hud_pos_combo.findData("top_right")
        win.thinking_hud_pos_combo.setCurrentIndex(pos_idx)

        saved = win.save_settings()
        assert saved is not None
        assert saved.ui.theme_id == ThemeId.IOS_DARK_GLASS
        assert saved.ui.theme == "dark"
        assert saved.ui.thinking_hud_position == "top_right"
        assert saved.tts.provider == "windows_local"
        assert saved.tts.voice == "Yaoyao"
        assert saved.tts.volume == pytest.approx(0.6)

        reloaded = load_app_config(cfg_path)
        assert reloaded.ui.theme_id == ThemeId.IOS_DARK_GLASS
        assert reloaded.tts.provider == "windows_local"
        assert reloaded.tts.voice == "Yaoyao"
        assert reloaded.ui.thinking_hud_position == "top_right"
    finally:
        win.shutdown()


def test_app_runtime_live_dry_run_and_apply_config_propagation() -> None:
    calls: list[tuple[str, Any]] = []

    class _Recorder:
        def __init__(self, tag: str) -> None:
            self._tag = tag
            self.dry_run = False

        def set_collage_mode(self, mode: Any) -> None:
            calls.append((f"{self._tag}.set_collage_mode", mode))

        def update_config(self, cfg: Any) -> None:
            calls.append((f"{self._tag}.update_config", cfg))

        def set_echo_gate_config(self, *, enabled: bool, tail_guard_ms: int = 150) -> None:
            calls.append((f"{self._tag}.set_echo_gate_config", (enabled, tail_guard_ms)))

        def set_api_key(self, api_key: str) -> None:
            calls.append((f"{self._tag}.set_api_key", api_key))

    cfg = AppConfig()
    exec_rec = _Recorder("executor")
    runtime = AppRuntime(
        config=cfg,
        event_bus=EventBus(),
        vision=_Recorder("vision"),  # type: ignore[arg-type]
        audio=_Recorder("audio"),  # type: ignore[arg-type]
        llm=_Recorder("llm"),  # type: ignore[arg-type]
        asr=_Recorder("asr"),  # type: ignore[arg-type]
        fast_ctx=_Recorder("fast_ctx"),  # type: ignore[arg-type]
        verifier_ctx=_Recorder("verifier_ctx"),  # type: ignore[arg-type]
        safety_guard=object(),  # type: ignore[arg-type]
        safety_monitor=_Recorder("safety_monitor"),  # type: ignore[arg-type]
        executor=exec_rec,  # type: ignore[arg-type]
        trace_store=object(),  # type: ignore[arg-type]
        orchestrator=_Recorder("orchestrator"),  # type: ignore[arg-type]
        tts=_Recorder("tts"),  # type: ignore[arg-type]
    )

    runtime.set_dry_run(True)
    assert runtime.config.safety.dry_run is True
    assert exec_rec.dry_run is True
    assert ("orchestrator.update_config", runtime.config) in calls

    calls.clear()
    updated = AppConfig()
    updated.safety.dry_run = False
    updated.vision.collage_mode = CollageMode.CUMULATIVE_1_TO_9_APPEND
    runtime.apply_config(updated)

    assert runtime.config is updated
    assert exec_rec.dry_run is False
    names = [c[0] for c in calls]
    assert names == [
        "fast_ctx.set_collage_mode",
        "verifier_ctx.set_collage_mode",
        "vision.update_config",
        "llm.update_config",
        "asr.update_config",
        "audio.update_config",
        "audio.set_echo_gate_config",
        "tts.update_config",
        "safety_monitor.update_config",
        "orchestrator.update_config",
    ]

    # Live zero-restart API key propagation across LLM, ASR, and TTS
    calls.clear()
    runtime.set_api_key("  sk-zero-restart-live-key  ")
    assert calls == [
        ("llm.set_api_key", "sk-zero-restart-live-key"),
        ("asr.set_api_key", "sk-zero-restart-live-key"),
        ("tts.set_api_key", "sk-zero-restart-live-key"),
    ]


def test_phase5_frozen_portability_and_dedicated_audio_http_pool(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Frozen mode must NEVER depend on CWD; runtime must isolate ASR/TTS onto audio_http_client."""
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    portable_dir = tmp_path / "portable_release"
    portable_dir.mkdir(parents=True, exist_ok=True)
    unrelated_cwd = tmp_path / "random_working_dir"
    unrelated_cwd.mkdir(parents=True, exist_ok=True)
    fake_exe = portable_dir / "TryDeepSeekFastComputerUse.exe"
    fake_exe.write_bytes(b"")

    # Seed distinct config.json in portable_dir vs unrelated_cwd
    (portable_dir / "data").mkdir(parents=True, exist_ok=True)
    (portable_dir / "data" / "config.json").write_text(
        json.dumps({"vision": {"burst_probe_interval_ms": 140}}),
        encoding="utf-8",
    )
    (unrelated_cwd / "data").mkdir(parents=True, exist_ok=True)
    (unrelated_cwd / "data" / "config.json").write_text(
        json.dumps({"vision": {"burst_probe_interval_ms": 999}}),
        encoding="utf-8",
    )

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe))
    monkeypatch.chdir(unrelated_cwd)

    loaded_cfg = load_app_config()
    assert loaded_cfg.resolve_data_dir() == portable_dir / "data"
    assert loaded_cfg.vision.burst_probe_interval_ms == 140

    # Verify real build_runtime wires ASR & TTS onto dedicated audio_http_client (distinct from LLM pool)
    loaded_cfg.safety.dry_run = True
    loaded_cfg.tts.volume = 0.0  # Strictly silent during tests
    runtime = build_runtime(loaded_cfg, enable_safety_hooks=False)
    try:
        audio_pool = runtime.llm.audio_http_client
        assert audio_pool is not runtime.llm.http_client
        assert getattr(runtime.asr, "_http_client", None) is audio_pool
        assert getattr(runtime.tts, "_http_client", None) is audio_pool

        runtime.set_api_key("sk-live-portable-activation")
        assert runtime.llm.http_client.headers["Authorization"] == "Bearer sk-live-portable-activation"
        assert runtime.llm.audio_http_client.headers["Authorization"] == "Bearer sk-live-portable-activation"
    finally:
        runtime.sync_close()


def test_v020_native_ios_menus_wheel_safety_hw_display_and_allow_all_risky(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    from PySide6.QtCore import QPoint, QPointF
    from PySide6.QtGui import QWheelEvent

    from try_ds_fast_cu.core.display import DisplayGeometry
    from try_ds_fast_cu.ui import IosGlassSelect, IosSegmentedMenu, NoWheelSlider

    def _wheel_down() -> QWheelEvent:
        return QWheelEvent(
            QPointF(10.0, 10.0),
            QPointF(10.0, 10.0),
            QPoint(0, 0),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )

    # 1. IosGlassSelect: native QMenu selection works, wheel scrolling NEVER changes index!
    sel = IosGlassSelect()
    sel.addItem("选项 A", "a")
    sel.addItem("选项 B", "b")
    sel.addItem("选项 C", "c")
    sel.resize(220, 34)
    assert sel.currentIndex() == 0 and sel.currentData() == "a"
    assert _count_non_transparent_pixels(sel.grab().toImage()) > 100

    ev = _wheel_down()
    sel.wheelEvent(ev)
    assert ev.isAccepted() is False
    assert sel.currentIndex() == 0

    menu = sel.build_menu()
    assert menu.objectName() == "iosGlassMenu"
    assert len(menu.actions()) == 3
    assert menu.actions()[0].isChecked() is True
    changed: list[int] = []
    sel.currentIndexChanged.connect(changed.append)
    menu.actions()[2].trigger()
    assert sel.currentIndex() == 2 and sel.currentData() == "c"
    assert changed == [2]

    # 2. IosSegmentedMenu, GlassSpinBox, GlassComboBox, NoWheelSlider all ignore mouse wheel!
    seg = IosSegmentedMenu()
    seg.add_item("分类 1")
    seg.add_item("分类 2")
    assert seg.current_index() == 0
    ev_seg = _wheel_down()
    seg.wheelEvent(ev_seg)
    assert ev_seg.isAccepted() is False
    assert seg.current_index() == 0
    seg.button_at(1).click()
    assert seg.current_index() == 1

    spin = GlassSpinBox()
    spin.setRange(10, 100)
    spin.setValue(50)
    ev_sp = _wheel_down()
    spin.wheelEvent(ev_sp)
    assert ev_sp.isAccepted() is False
    assert spin.value() == 50

    slider = NoWheelSlider(Qt.Orientation.Horizontal)
    slider.setRange(0, 100)
    slider.setValue(70)
    ev_sl = _wheel_down()
    slider.wheelEvent(ev_sl)
    assert ev_sl.isAccepted() is False
    assert slider.value() == 70

    # 3. MainWindow: native category switching, Hardware Display Card refresh, & allow_all_risky_actions
    geoms = [
        DisplayGeometry(width=2560, height=1600, dpi_scale=1.5, dpi_x=144, dpi_y=144, refresh_hz=240),
        DisplayGeometry(width=3840, height=2160, dpi_scale=2.0, dpi_x=192, dpi_y=192, refresh_hz=120),
    ]
    probe_idx = {"i": 0}

    def _mock_probe() -> DisplayGeometry:
        g = geoms[min(probe_idx["i"], len(geoms) - 1)]
        probe_idx["i"] += 1
        return g

    cfg = AppConfig(data_dir=str(tmp_path / "data"))
    cfg_path = tmp_path / "data" / "config.json"
    bus = EventBus()
    win = MainWindow(
        config=cfg,
        event_bus=bus,
        display_geometry_provider=_mock_probe,
        env_path=tmp_path / ".env",
        config_path=cfg_path,
        sessions_dir=tmp_path / "data" / "sessions",
    )
    try:
        # All selectors inside MainWindow are native IosGlassSelect (never wheel-mutated!)
        for ctrl in (
            win.verifier_effort_combo,
            win.thinking_hud_pos_combo,
            win.tts_provider_combo,
            win.tts_voice_combo,
            win.collage_mode_combo,
            win.audio_device_combo,
            win.default_input_mode_combo,
        ):
            assert isinstance(ctrl, IosGlassSelect)
        assert isinstance(win.tts_volume_slider, NoWheelSlider)

        # Segmented menu switches all 5 zero-scroll settings categories cleanly by clicking
        assert win.settings_category_menu.count() == 5
        assert win.settings_category_stack.currentIndex() == 0
        win.settings_category_menu.button_at(3).click()
        assert win.settings_category_stack.currentIndex() == 3

        # Hardware display detection card displays initial 2560x1600 (16:10) and refreshes live
        assert "2560×1600 (16:10)" in win.display_hw_summary_lbl.text()
        refreshed: list[DisplayGeometry] = []
        win.display_geometry_refreshed.connect(refreshed.append)
        win.refresh_display_hw_btn.click()
        assert len(refreshed) == 1
        assert "3840×2160 (16:9)" in win.display_hw_summary_lbl.text()

        # Security category: toggle allow_all_risky_cb -> disables confirm_destructive_cb & persists!
        win.settings_category_menu.button_at(4).click()
        assert win.settings_category_stack.currentIndex() == 4
        assert win.allow_all_risky_cb.isChecked() is False
        assert win.risky_mode_chip.isHidden() is True

        win.allow_all_risky_cb.click()
        assert win.allow_all_risky_cb.isChecked() is True
        assert win.confirm_destructive_cb.isChecked() is False
        assert win.confirm_destructive_cb.isEnabled() is False
        assert win.risky_mode_chip.isHidden() is False

        saved = win.save_settings()
        assert saved is not None
        assert saved.safety.allow_all_risky_actions is True
        assert saved.safety.confirm_destructive is False
        reloaded = load_app_config(cfg_path)
        assert reloaded.safety.allow_all_risky_actions is True
        assert reloaded.safety.confirm_destructive is False
    finally:
        win.shutdown()



def test_v030_svg_icons_density_shortcuts_and_cp1252_stdout(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify v0.3.0 SVG icon renderer, progressive disclosure, shortcuts, history, and cp1252 safety."""
    import io

    from PySide6.QtGui import QKeyEvent

    from try_ds_fast_cu.main import _safe_stdout_write
    from try_ds_fast_cu.ui.icons import ICON_NAMES, icon_pixmap, state_icon, svg_icon, svg_markup
    from try_ds_fast_cu.ui.theme import get_theme_tokens
    from try_ds_fast_cu.ui.widgets import CollapsibleSection, KeyCombo

    # 1) Every inline SVG icon renders cleanly at 2x DPR
    assert len(ICON_NAMES) >= 40
    for name in ("mic", "volume", "volume-off", "sparkles", "shield", "palette", "check", "x"):
        markup = svg_markup(name, "#007AFF")
        assert "<svg" in markup and "#007AFF" in markup
        pm = icon_pixmap(name, "#007AFF", 18)
        assert not pm.isNull()
        assert pm.devicePixelRatio() == 2.0
    assert not svg_icon("sparkles", "#007AFF", 16).isNull()
    assert not state_icon("volume", "#64748B", "#007AFF", 16).isNull()

    # 2) KeyCombo & CollapsibleSection widgets
    kc = KeyCombo("Ctrl+Shift+F12")
    assert kc.combo == "Ctrl+Shift+F12"
    kc.apply_theme_tokens(get_theme_tokens(ThemeId.IOS_DARK_GLASS))

    sec = CollapsibleSection("高级参数", "summary", expanded=False)
    assert sec.is_expanded() is False
    assert sec.body.isHidden() is True
    sec.header_btn.click()
    assert sec.is_expanded() is True
    assert sec.body.isHidden() is False
    sec.apply_theme_tokens(get_theme_tokens(ThemeId.IOS_DARK_GLASS))

    # 3) FloatingTopBar: hidden shortcuts do NOT fire; visible shortcuts & text history DO work
    bar = FloatingTopBar(AppConfig())
    assert bar.isVisible() is False
    initial_tts = bar.is_tts_enabled
    bar._shortcuts["tts"].activated.emit()
    assert bar.is_tts_enabled == initial_tts  # guarded while hidden!

    bar.show()
    qapp.processEvents()
    bar._shortcuts["tts"].activated.emit()
    assert bar.is_tts_enabled is (not initial_tts)

    # Text command history recall with Up/Down arrows
    submitted: list[str] = []
    bar.text_intent_submitted.connect(lambda txt, _hwnd: submitted.append(txt))
    bar.enter_text_mode()
    bar.text_input.setText("打开记事本")
    bar._on_text_return_pressed()
    bar.enter_text_mode()
    bar.text_input.setText("点击保存")
    bar._on_text_return_pressed()
    assert submitted == ["打开记事本", "点击保存"]

    bar.enter_text_mode()
    up_ev = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Up, Qt.KeyboardModifier.NoModifier)
    bar.eventFilter(bar.text_input, up_ev)
    assert bar.text_input.text() == "点击保存"
    bar.eventFilter(bar.text_input, up_ev)
    assert bar.text_input.text() == "打开记事本"
    dn_ev = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Down, Qt.KeyboardModifier.NoModifier)
    bar.eventFilter(bar.text_input, dn_ev)
    assert bar.text_input.text() == "点击保存"
    bar.eventFilter(bar.text_input, dn_ev)
    assert bar.text_input.text() == ""
    bar.close()

    # 4) MainWindow: risky hint syncs on config load & category/tab shortcuts work
    cfg = AppConfig(data_dir=str(tmp_path / "data"))
    cfg.safety.allow_all_risky_actions = True
    win = MainWindow(
        config=cfg,
        event_bus=EventBus(),
        env_path=tmp_path / ".env",
        config_path=tmp_path / "data" / "config.json",
        sessions_dir=tmp_path / "data" / "sessions",
    )
    try:
        assert win.allow_all_risky_cb.isChecked() is True
        assert win.allow_all_risky_hint_lbl.isHidden() is False
        win._shortcut_select_category(2)
        assert win.page_stack.currentIndex() == TAB_SETTINGS
        assert win.settings_category_stack.currentIndex() == 2
        # Progressive disclosure sections exist and default collapsed
        assert win.engine_advanced.is_expanded() is False
        assert win.privacy_section.is_expanded() is False
        # TraceInspector ZoomableImageView re-tints without error across themes
        win.select_theme(ThemeId.IOS_DARK_GLASS)
        assert not win.trace_inspector.sent_image_view.zoom_in_btn.icon().isNull()
    finally:
        win.shutdown()

    # 5) _safe_stdout_write never crashes with UnicodeEncodeError on cp1252 consoles (CI fix)
    raw_buf = io.BytesIO()
    cp1252_stream = io.TextIOWrapper(raw_buf, encoding="cp1252", errors="strict")
    monkeypatch.setattr("sys.stdout", cp1252_stream)
    _safe_stdout_write('{"display": "2560×1600 主屏 · 缩放 150%"}')
    decoded = raw_buf.getvalue().decode("utf-8")
    assert "2560×1600" in decoded and "主屏" in decoded


def test_v040_max_steps_and_verifier_interval_settings_controls(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    cfg_path = tmp_path / "data" / "config.json"
    cfg = AppConfig(data_dir=str(tmp_path / "data"))
    assert cfg.model.max_steps_per_epoch == 50

    win = MainWindow(
        config=cfg,
        event_bus=EventBus(),
        env_path=tmp_path / ".env",
        config_path=cfg_path,
        sessions_dir=tmp_path / "data" / "sessions",
    )
    try:
        assert win.max_steps_spin.value() == 50
        assert win.max_steps_spin.minimum() == 0
        assert win.max_steps_spin.maximum() == 500
        assert win.max_steps_spin.specialValueText() == "不限制"
        assert win.verifier_every_k_spin.value() == 3

        emitted: list[AppConfig] = []
        win.config_updated.connect(emitted.append)

        # Save unlimited (0) and reload
        win.max_steps_spin.setValue(0)
        win.verifier_every_k_spin.setValue(5)
        saved_unlim = win.save_settings()
        assert saved_unlim is not None
        assert saved_unlim.model.max_steps_per_epoch == 0
        assert saved_unlim.model.verifier_every_k_steps == 5
        assert load_app_config(cfg_path).model.max_steps_per_epoch == 0

        # Save complex-task limit (150 steps) and verify live signal & disk persistence
        win.max_steps_spin.setValue(150)
        saved_150 = win.save_settings()
        assert saved_150 is not None
        assert saved_150.model.max_steps_per_epoch == 150
        assert emitted[-1].model.max_steps_per_epoch == 150
        assert load_app_config(cfg_path).model.max_steps_per_epoch == 150
    finally:
        win.shutdown()


def test_v050_debug_mini_panel_floating_toggle_and_settings(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    from try_ds_fast_cu.core.events import DebugToolEvent
    from try_ds_fast_cu.ui import DebugMiniPanel

    sample_jpg = _make_sample_jpeg(tmp_path / "calib_preview.jpg", 320, 200, "#101828", "CALIB")
    cfg_path = tmp_path / "data" / "config.json"
    cfg = AppConfig(data_dir=str(tmp_path / "data"))
    bus = EventBus()

    win = MainWindow(
        config=cfg,
        event_bus=bus,
        env_path=tmp_path / ".env",
        config_path=cfg_path,
        sessions_dir=tmp_path / "data" / "sessions",
    )
    try:
        assert isinstance(win.debug_panel, DebugMiniPanel)
        assert win.enable_precision_judge_cb.isChecked() is True
        assert win.voice_barge_in_cb.isChecked() is True
        assert win.show_debug_panel_cb.isChecked() is False
        assert win.exclude_debug_panel_cb.isChecked() is True

        # Streaming debug events flow over EventBus -> QtEventBridge -> DebugMiniPanel!
        bus.publish(
            DebugToolEvent(
                epoch_id=2,
                step_id=3,
                kind="tool",
                tool_name="click",
                params_summary="(199,780)",
                trigger_reason="Judge标尺校准",
                real_cursor_norm=(199, 780),
                real_cursor_shape="HAND",
                physical_pos=(509, 1247),
                diff_mad=8.4,
                duration_ms=105.0,
                ok=True,
                context_mode="已裁剪(2轮防锚定)",
                pruned_count=2,
                preview_image_path=str(sample_jpg),
            )
        )
        assert _pump_events(qapp, lambda: win.debug_panel.event_count == 1)
        assert win.debug_panel.feed_list.count() == 1
        assert "click (199,780)" in win.debug_panel.feed_list.item(0).text()
        assert "Judge标尺校准" in win.debug_panel.feed_list.item(0).text()
        assert win.debug_panel.last_context_mode == "已裁剪(2轮防锚定)"
        assert win.debug_panel.last_preview_path == str(sample_jpg)
        assert not win.debug_panel.render_to_image().isNull()

        # FloatingTopBar bug button toggles DebugMiniPanel & syncs settings checkbox
        win.floating_bar.show()
        qapp.processEvents()
        win.floating_bar.debug_btn.click()
        assert win.show_debug_panel_cb.isChecked() is True
        assert win.debug_panel.isVisible() is True

        # Theme switch updates DebugMiniPanel cleanly across all 4 themes
        for tid in (ThemeId.IOS_DARK_GLASS, ThemeId.SKY_MINT_GLASS, ThemeId.WARM_IVORY_GLASS, ThemeId.IOS_LIGHT_GLASS):
            win.select_theme(tid)

        # Save settings persists all v0.5.0 toggles cleanly
        win.voice_barge_in_cb.setChecked(False)
        win.enable_precision_judge_cb.setChecked(False)
        saved = win.save_settings()
        assert saved is not None
        assert saved.ui.show_debug_panel is True
        assert saved.audio.enable_voice_barge_in is False
        assert saved.model.enable_precision_judge is False
        reloaded = load_app_config(cfg_path)
        assert reloaded.ui.show_debug_panel is True
        assert reloaded.audio.enable_voice_barge_in is False
        assert reloaded.model.enable_precision_judge is False
    finally:
        win.shutdown()


