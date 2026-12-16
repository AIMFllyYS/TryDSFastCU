"""Cross-module wiring audit tests & Full Live Non-Intrusive Dry-Run Integration Suite.

CRITICAL SAFETY INVARIANT:
- 100% NON-INTRUSIVE: NEVER runs `ActionExecutor(dry_run=False)`, NEVER sends Win32
  mouse/keyboard/focus events, NEVER installs global low-level desktop hooks, and
  ALWAYS runs PySide6 strictly under `QT_QPA_PLATFORM=offscreen`.
- Default `uv run pytest -v` executes the offline cross-module wiring & safety regression
  tests.
- Opt-in `uv run pytest tests/test_integration_live_dry_run.py -m live_api -v -s` runs
  the full live DeepSeek HTTP/2 + ASR + Win32 BitBlt + Dual-Track + Dry-Run + TraceStore +
  offscreen TraceInspectorWindow end-to-end integration test!
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
import wave
from pathlib import Path
from typing import Any

# Hard safety belt: guarantee headless Qt offscreen backend before any PySide6 import!
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication

from try_ds_fast_cu.actuator import ActionExecutor, LocalSafetyGuard, SafetyMonitor
from try_ds_fast_cu.audio import DeepSeekAsrClient, TtsService, VadSegmenter
from try_ds_fast_cu.core.config import (
    AppConfig,
    AudioConfig,
    SafetyConfig,
    get_api_key,
    get_project_root,
    load_dotenv_file,
)
from try_ds_fast_cu.core.events import (
    ConfirmRequestEvent,
    EventBus,
    OverlayCommandEvent,
    ThinkingUpdateEvent,
    ToggleStreamingEvent,
    TraceRecordedEvent,
    TtsStateEvent,
)
from try_ds_fast_cu.core.models import (
    ActionResult,
    ActionSpec,
    AsrResult,
    CollageMode,
    EncodedImage,
    InputMode,
    TraceEvent,
)
from try_ds_fast_cu.llm import ContextManager, DeepSeekClient
from try_ds_fast_cu.llm.schemas import parse_verifier_verdict_json
from try_ds_fast_cu.main import build_runtime
from try_ds_fast_cu.orchestrator import (
    OrchestratorEngine,
    ThinkingDistiller,
    TraceStore,
    load_session_events,
)
from try_ds_fast_cu.ui import (
    AnnotationOverlay,
    AsyncEngineThread,
    FloatingTopBar,
    MainWindow,
    QtEventBridge,
    ThinkingGlassHud,
    TraceInspectorWindow,
    apply_theme,
    is_offscreen_platform,
)
from try_ds_fast_cu.vision import VisionPipeline, Win32BitBltCapturer, create_default_capturer


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication(["pytest-integration-offscreen"])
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


def _load_or_synthesize_voice_pcm16() -> tuple[bytes, int, str]:
    """Load real benchmark Chinese voice WAV (16kHz mono PCM16) or synthesize fallback."""
    wav_path = get_project_root() / "benchmarks" / "api_probe" / "assets" / "audio" / "zh_seg2_mid.wav"
    if wav_path.is_file():
        with wave.open(str(wav_path), "rb") as wf:
            channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            sr = wf.getframerate()
            raw = wf.readframes(wf.getnframes())
        assert channels == 1 and sampwidth == 2 and sr == 16000
        return raw, sr, wav_path.name

    # Synthetic voiced fallback if benchmark audio assets are not present
    sr = 16000
    t = np.arange(int(1.2 * sr), dtype=np.float64) / float(sr)
    sig = (
        0.45 * np.sin(2.0 * np.pi * 180.0 * t)
        + 0.30 * np.sin(2.0 * np.pi * 540.0 * t)
        + 0.15 * np.sin(2.0 * np.pi * 1200.0 * t)
    )
    pcm = np.clip(sig * 14000.0, -32768, 32767).astype(np.int16).tobytes()
    return pcm, sr, "synthetic_fallback"


# ==============================================================================
# 1. Offline Cross-Module Wiring & Safety Regression Tests (Run by Default)
# ==============================================================================


async def test_runtime_wiring_shared_http2_pool_isolated_contexts_and_live_config_propagation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify `build_runtime` wiring invariants and `AppRuntime.apply_config` live propagation."""
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-initial-dummy-key-0001")
    cfg = AppConfig(data_dir=str(tmp_path))
    cfg.safety.dry_run = True

    runtime = build_runtime(cfg, enable_safety_hooks=False)
    try:
        # 1) Phase 5 dedicated persistent HTTP/2 audio pool shared by ASR & TTS (isolated from LLM streaming)
        assert runtime.asr.http_client is runtime.llm.audio_http_client
        assert runtime.asr.http_client is not runtime.llm.http_client
        assert runtime.tts._http_client is runtime.llm.audio_http_client  # noqa: SLF001

        # 2) Strictly separate append-only ContextManager instances per track
        assert runtime.fast_ctx is not runtime.verifier_ctx
        assert runtime.fast_ctx.track == "fast"
        assert runtime.verifier_ctx.track == "verifier"

        # 3) Dry-run strictly honored
        assert runtime.executor.dry_run is True

        # 4) Live API key propagation across LLM, ASR, and TTS (zero-restart standalone onboarding)
        runtime.set_api_key("sk-runtime-live-rotated-0002")
        assert runtime.llm.http_client.headers.get("Authorization") == "Bearer sk-runtime-live-rotated-0002"
        assert runtime.llm.audio_http_client.headers.get("Authorization") == "Bearer sk-runtime-live-rotated-0002"
        assert runtime.asr.http_client.headers.get("Authorization") == "Bearer sk-runtime-live-rotated-0002"

        # 5) Live config propagation across ALL subsystems
        updated = cfg.model_copy(deep=True)
        updated.safety.dry_run = False
        updated.safety.enable_mouse_yield = False
        updated.safety.enable_double_esc_abort = False
        updated.safety.confirm_destructive = False
        updated.model.verifier_effort = "medium"
        updated.model.base_url = "https://custom.deepseek.example"
        updated.vision.collage_mode = CollageMode.CUMULATIVE_1_TO_9_APPEND
        updated.vision.jpeg_quality = 85
        updated.vision.force_720p = True
        updated.audio.push_to_talk = True
        updated.audio.device_name = "Test Virtual Mic"
        updated.audio.enable_interim_asr = False
        updated.ui.default_input_mode = InputMode.TEXT

        runtime.apply_config(updated)

        assert runtime.config.model.verifier_effort == "medium"
        assert runtime.executor.dry_run is False
        assert runtime.fast_ctx.collage_mode is CollageMode.CUMULATIVE_1_TO_9_APPEND
        assert runtime.verifier_ctx.collage_mode is CollageMode.CUMULATIVE_1_TO_9_APPEND
        assert runtime.vision.config.collage_mode is CollageMode.CUMULATIVE_1_TO_9_APPEND
        assert runtime.vision.config.jpeg_quality == 85
        assert runtime.vision.collage_builder.jpeg_quality == 85
        assert runtime.vision.config.force_720p is True
        assert runtime.audio.config.push_to_talk is True
        assert runtime.audio.vad.config.push_to_talk is True
        assert runtime.audio.config.device_name == "Test Virtual Mic"
        assert runtime.llm._config.model.verifier_effort == "medium"  # noqa: SLF001
        assert str(runtime.llm.http_client.base_url).rstrip("/") == "https://custom.deepseek.example"
        assert str(runtime.llm.audio_http_client.base_url).rstrip("/") == "https://custom.deepseek.example"
        assert runtime.orchestrator._config.safety.confirm_destructive is False  # noqa: SLF001

        # SafetyMonitor immediately respects disabled double-Esc & mouse yield toggles
        runtime.safety_monitor.set_ai_active(True)
        assert runtime.safety_monitor.process_key_event(0x1B, 0, now_mono=1.0) is False
        assert runtime.safety_monitor.process_key_event(0x1B, 0, now_mono=1.1) is False
        assert runtime.safety_monitor.process_mouse_event(500, 500, 0) is None
        assert runtime.safety_monitor.process_mouse_event(900, 900, 0) is None

        # Restore dry_run=True before teardown
        updated.safety.dry_run = True
        runtime.apply_config(updated)
        assert runtime.executor.dry_run is True
    finally:
        await runtime.aclose()


def test_verifier_rejects_non_annotation_suggest_annotation_safety() -> None:
    """Background Verifier MUST NEVER inject executable non-annotation actions via suggest_annotation."""
    malicious_json = json.dumps(
        {
            "status": "approve",
            "safety_level": "safe",
            "intent_understood": "测试安全护栏",
            "plan_summary": "安全检查",
            "suggest_annotation": {"op": "hotkey", "keys": ["alt", "f4"], "label": "bad"},
        }
    )
    verdict = parse_verifier_verdict_json(malicious_json, epoch_id=1, step_id=1)
    assert verdict.suggest_annotation is None

    valid_json = json.dumps(
        {
            "status": "guide",
            "safety_level": "safe",
            "intent_understood": "标出按钮",
            "plan_summary": "高亮目标区域",
            "suggest_annotation": {
                "op": "annotate_box",
                "x": 200,
                "y": 300,
                "w": 150,
                "h": 60,
                "label": "目标按钮",
            },
        }
    )
    verdict_ok = parse_verifier_verdict_json(valid_json, epoch_id=1, step_id=1)
    assert verdict_ok.suggest_annotation is not None
    assert verdict_ok.suggest_annotation.is_annotation is True
    assert verdict_ok.suggest_annotation.op == "annotate_box"


def test_mainwindow_api_key_toggle_streaming_overlay_and_action_result_wiring(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify MainWindow API key -> DeepSeekClient, ToggleStreamingEvent, Overlay, and TraceInspector."""
    assert is_offscreen_platform() is True
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    cfg = AppConfig(data_dir=str(tmp_path))
    cfg.safety.dry_run = True
    env_path = tmp_path / ".env"
    config_path = tmp_path / "data" / "config.json"

    runtime = build_runtime(cfg, enable_safety_hooks=False)
    async_thread = AsyncEngineThread(name="test-wiring-async")
    async_thread.start()
    bridge = QtEventBridge(runtime.event_bus)

    bar = FloatingTopBar(cfg)
    overlay = AnnotationOverlay(cfg)
    inspector = TraceInspectorWindow(cfg)
    win = MainWindow(
        config=cfg,
        event_bus=runtime.event_bus,
        orchestrator=runtime.orchestrator,
        bridge=bridge,
        async_thread=async_thread,
        floating_bar=bar,
        overlay=overlay,
        trace_inspector=inspector,
        env_path=env_path,
        config_path=config_path,
        sessions_dir=tmp_path / "sessions",
    )
    win.api_key_saved.connect(runtime.set_api_key)
    win.dry_run_changed.connect(runtime.set_dry_run)
    win.config_updated.connect(runtime.apply_config)

    try:
        # 1) First-run onboarding banner visible when key missing; saving key hides banner & updates all 3 services
        assert not win.onboarding_banner.isHidden()
        win.api_key_edit.setText("sk-live-wire-check-987654321")
        saved = win.save_api_key()
        assert saved == env_path
        assert win.onboarding_banner.isHidden()
        assert runtime.llm.http_client.headers.get("Authorization") == "Bearer sk-live-wire-check-987654321"
        assert runtime.llm.audio_http_client.headers.get("Authorization") == "Bearer sk-live-wire-check-987654321"
        assert runtime.asr.http_client is runtime.llm.audio_http_client
        assert runtime.asr.http_client is not runtime.llm.http_client
        assert runtime.tts._http_client is runtime.llm.audio_http_client  # noqa: SLF001

        # 2) ToggleStreamingEvent from background thread (simulating Ctrl+Alt+S SafetyMonitor)
        assert win.is_streaming_mode is False
        bg_enter = threading.Thread(
            target=lambda: runtime.event_bus.publish(ToggleStreamingEvent(source="hotkey")),
            daemon=True,
        )
        bg_enter.start()
        bg_enter.join(timeout=2.0)
        assert _pump_events(qapp, lambda: win.is_streaming_mode is True, timeout_s=2.0)

        # Toggle again to exit streaming mode cleanly
        bg_exit = threading.Thread(
            target=lambda: runtime.event_bus.publish(ToggleStreamingEvent(source="hotkey")),
            daemon=True,
        )
        bg_exit.start()
        bg_exit.join(timeout=2.0)
        assert _pump_events(qapp, lambda: win.is_streaming_mode is False, timeout_s=2.0)

        # 3) OverlayCommandEvent -> QtEventBridge -> AnnotationOverlay
        ann = ActionSpec(
            op="annotate_box",
            params={"id": "wire_box", "x": 300, "y": 300, "w": 240, "h": 120, "text": "联调框"},
        )
        runtime.event_bus.publish(OverlayCommandEvent(action=ann))
        assert _pump_events(qapp, lambda: len(overlay.active_items()) == 1, timeout_s=2.0)
        rendered = overlay.render_to_image(1280, 720)
        non_empty = sum(
            1
            for y in range(0, rendered.height(), 4)
            for x in range(0, rendered.width(), 4)
            if rendered.pixelColor(x, y).alpha() > 12
        )
        assert non_empty > 30

        # 4) TraceInspector renders flat ActionResult.to_dict() fields in Actions & Results tab
        click_act = ActionSpec(op="click", params={"x": 450, "y": 500}, label="测试按钮")
        click_res = ActionResult(
            action=click_act,
            ok=True,
            duration_ms=14.5,
            physical_pos=(1152, 800),
            dry_run=True,
        )
        act_ev = TraceEvent.create(
            epoch_id=1,
            step_id=1,
            kind="action_exec",
            summary="click OK (测试按钮)",
            latency_ms=14.5,
            payload=click_res.to_dict(),
        )
        inspector.append_trace_event(act_ev)
        detail_txt = inspector.action_detail_text.toPlainText()
        assert "dry_run" in detail_txt
        assert "1152" in detail_txt
        assert '"ok": true' in detail_txt.lower() or "ok" in detail_txt.lower()
    finally:
        win.shutdown()
        bridge.disconnect_bus()
        runtime.sync_close(async_loop_runner=async_thread)
        async_thread.stop()


async def test_vad_to_orchestrator_audio_duration_unit_consistency(tmp_path: Path) -> None:
    """Verify VadSegmenter (dur_ms) -> OrchestratorEngine records realistic audio_duration_ms."""
    cfg = AppConfig(data_dir=str(tmp_path))
    cfg.safety.dry_run = True
    bus = EventBus()
    trace = TraceStore(tmp_path)

    class _ZeroDurAsr:
        async def transcribe_pcm16(
            self,
            pcm16_bytes: bytes,
            *,
            sample_rate: int = 16000,
            is_final: bool = True,
        ) -> AsrResult:
            # Return audio_duration_ms=0.0 to exercise OrchestratorEngine's fallback calculation!
            return AsrResult(text="", is_final=is_final, audio_duration_ms=0.0, rtt_ms=15.0)

    class _StubVision:
        def get_monitor_spec(self) -> Any:
            from try_ds_fast_cu.core.models import MonitorSpec

            return MonitorSpec(width=1920, height=1080)

        def capture_single(self, **_: Any) -> tuple[EncodedImage, Any]:
            return EncodedImage(jpeg_bytes=b"\xff\xd8\xff\xd9", width=1280, height=720), None

        async def capture_adaptive_burst(self, prev_frame: Any, **_: Any) -> tuple[Any, Any]:
            raise AssertionError("Not expected")

        def build_filmstrip(self, frames: Any, **_: Any) -> None:
            return None

        def close(self) -> None:
            pass

    class _StubLlm:
        async def warmup(self) -> float:
            return 5.0

        async def stream_fast_track(self, *_: Any, **__: Any) -> Any:
            raise AssertionError("Not expected")

        async def call_verifier(self, *_: Any, **__: Any) -> Any:
            raise AssertionError("Not expected")

        async def aclose(self) -> None:
            pass

    engine = OrchestratorEngine(
        config=cfg,
        event_bus=bus,
        vision=_StubVision(),  # type: ignore[arg-type]
        llm=_StubLlm(),  # type: ignore[arg-type]
        fast_ctx=ContextManager("fast"),
        verifier_ctx=ContextManager("verifier"),
        executor=ActionExecutor(dry_run=True),
        trace_store=trace,
        asr=_ZeroDurAsr(),  # type: ignore[arg-type]
    )
    await engine.start_streaming_mode()
    try:
        # Feed 1.0s voiced 4-formant speech + 0.6s trailing silence through real VadSegmenter (mode 3) -> _on_audio_final
        vad = VadSegmenter(
            AudioConfig(hard_pause_ms=400, min_speech_ms=200),
            on_final_audio=engine._on_audio_final,  # noqa: SLF001
        )
        sr = 16000
        t = np.arange(sr, dtype=np.float64) / float(sr)
        rng = np.random.default_rng(42)
        sig = (
            0.45 * np.sin(2.0 * np.pi * 180.0 * t)
            + 0.30 * np.sin(2.0 * np.pi * 540.0 * t)
            + 0.15 * np.sin(2.0 * np.pi * 1200.0 * t)
            + 0.08 * np.sin(2.0 * np.pi * 2400.0 * t)
            + 0.02 * rng.standard_normal(sr)
        )
        speech = np.clip(sig * 16000.0, -32768, 32767).astype(np.int16)
        silence = np.zeros(int(0.6 * sr), dtype=np.int16)
        vad.process_pcm(np.concatenate([speech, silence]))

        await asyncio.sleep(0.05)
        await engine.wait_for_idle(timeout=3.0)

        asr_events = [e for e in trace.list_events() if e.kind == "asr_call"]
        assert len(asr_events) == 1
        assert asr_events[0].payload.get("ignored_noise") is True
        assert engine.current_epoch == 0, "Empty ASR noise must NOT preempt or increment epoch!"
        recorded_ms = float(asr_events[0].payload.get("audio_duration_ms") or 0.0)
        # Must be ~1400ms (1.0s speech + 0.4s trailing silence), NEVER 1,400,000ms!
        assert 500.0 <= recorded_ms <= 3000.0, f"Unexpected audio_duration_ms={recorded_ms}"
    finally:
        await engine.stop_streaming_mode()


# ==============================================================================
# 2. Full Live Non-Intrusive Dry-Run Integration Test (@pytest.mark.live_api)
# ==============================================================================


@pytest.mark.live_api
async def test_full_live_non_intrusive_voice_to_trace_dry_run(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    """Full live end-to-end integration test exercising ALL 6 real modules in `dry_run=True`.

    100% NON-INTRUSIVE:
    - Real `Win32BitBltCapturer` (read-only) + `VisionPipeline`
    - Real `VadSegmenter` -> `DeepSeekAsrClient` (reusing `DeepSeekClient.http_client`)
    - Real `DeepSeekClient` (HTTP/2 warmup, Fast-Track streaming, Background Verifier)
    - Real isolated `ContextManager("fast")` + `ContextManager("verifier")`
    - Real `ActionExecutor(dry_run=True)` + `LocalSafetyGuard` + `TraceStore(tmp_path)`
    - Real `OrchestratorEngine` + `QtEventBridge` + offscreen `AnnotationOverlay` & `TraceInspectorWindow`
    """
    assert is_offscreen_platform() is True
    load_dotenv_file(populate_env=True)
    api_key = get_api_key()
    if not api_key:
        pytest.skip("DEEPSEEK_API_KEY not configured in environment or local .env")

    # 1. Load real benchmark Chinese audio clip and pass through real VadSegmenter
    raw_pcm, sr, clip_name = _load_or_synthesize_voice_pcm16()
    vad_segments: list[tuple[bytes, float]] = []
    vad = VadSegmenter(
        AudioConfig(sample_rate=sr, hard_pause_ms=420, min_speech_ms=200),
        on_final_audio=lambda pcm, dur_ms: vad_segments.append((pcm, dur_ms)),
    )
    silence_pad = np.zeros(int(0.6 * sr), dtype=np.int16).tobytes()
    vad.process_pcm(raw_pcm + silence_pad)
    if vad_segments:
        voice_pcm, voice_dur_ms = vad_segments[-1]
    else:
        voice_pcm = raw_pcm
        voice_dur_ms = len(raw_pcm) / (2.0 * sr) * 1000.0

    # 2. Build real wired stack with dry_run=True, SILENT TTS (volume=0.0), and ZERO global desktop hooks
    cfg = AppConfig(data_dir=str(tmp_path))
    cfg.safety.dry_run = True
    cfg.vision.collage_mode = CollageMode.HYBRID_DELTA_BURST
    cfg.tts.enabled = True
    cfg.tts.volume = 0.0  # SLEEP-SAFE: real HTTP/2 PCM + PortAudio pipeline with ZERO audible sound!

    bus = EventBus()
    capturer = create_default_capturer()
    if sys.platform == "win32":
        assert isinstance(capturer, Win32BitBltCapturer)
    vision = VisionPipeline(cfg.vision, capturer=capturer)
    monitor_spec = vision.get_monitor_spec()

    llm = DeepSeekClient(cfg, api_key=api_key)
    asr = DeepSeekAsrClient(llm.audio_http_client, config=cfg)
    tts = TtsService(cfg, http_client=llm.audio_http_client)
    distiller = ThinkingDistiller()
    assert asr.http_client is llm.audio_http_client, "ASR must use DeepSeekClient's dedicated audio HTTP/2 pool"
    assert asr.http_client is not llm.http_client, "Audio HTTP/2 pool must be isolated from LLM streaming pool"

    fast_ctx = ContextManager("fast", collage_mode=cfg.vision.collage_mode)
    verifier_ctx = ContextManager("verifier", collage_mode=cfg.vision.collage_mode)
    assert fast_ctx is not verifier_ctx

    safety_guard = LocalSafetyGuard()
    safety_monitor = SafetyMonitor(SafetyConfig(dry_run=True), enable_hooks=False)
    executor = ActionExecutor(monitor_spec, safety_guard=safety_guard, dry_run=True)
    trace_store = TraceStore(tmp_path)

    engine = OrchestratorEngine(
        config=cfg,
        event_bus=bus,
        vision=vision,
        llm=llm,
        fast_ctx=fast_ctx,
        verifier_ctx=verifier_ctx,
        executor=executor,
        trace_store=trace_store,
        audio=None,
        asr=asr,
        tts=tts,
        thinking_distiller=distiller,
        safety_monitor=safety_monitor,
        max_steps_per_epoch=1,  # Keep live dry-run bounded to 1 step per epoch
    )

    # Wire offscreen Qt UI observers (ZERO visible windows!)
    bridge = QtEventBridge(bus)
    live_inspector = TraceInspectorWindow(cfg)
    overlay = AnnotationOverlay(cfg)
    thinking_hud = ThinkingGlassHud(cfg)
    bridge.trace_recorded.connect(lambda ev: live_inspector.append_trace_event(ev.event, ev.kpis))
    bridge.verifier_updated.connect(live_inspector.append_verifier_update)
    bridge.overlay_command.connect(lambda ev: overlay.handle_action(ev.action))
    bridge.thinking_updated.connect(thinking_hud.update_thinking)
    bridge.tts_state_changed.connect(thinking_hud.update_tts_state)

    # Safety net: if the live model ever emits a destructive action, auto-decline so test never hangs
    confirm_events: list[ConfirmRequestEvent] = []

    def _auto_decline_confirm(ev: ConfirmRequestEvent) -> None:
        confirm_events.append(ev)
        engine.confirm_pending_action(False)

    bus.subscribe(ConfirmRequestEvent, _auto_decline_confirm)

    live_trace_events: list[TraceRecordedEvent] = []
    thinking_events: list[ThinkingUpdateEvent] = []
    tts_events: list[TtsStateEvent] = []
    bus.subscribe(TraceRecordedEvent, live_trace_events.append)
    bus.subscribe(ThinkingUpdateEvent, thinking_events.append)
    bus.subscribe(TtsStateEvent, tts_events.append)

    try:
        # 3. Warm HTTP/2 pool via start_streaming_mode()
        await engine.start_streaming_mode()

        # 4. Epoch 1: Live voice segment -> Parallel ASR + Win32 BitBlt -> Dual-Track Fast + Verifier -> Dry-Run
        t_ep1 = time.perf_counter()
        ep1 = await engine.handle_final_audio(voice_pcm, duration_s=voice_dur_ms / 1000.0)
        assert ep1 == 1
        await engine.wait_for_idle(timeout=45.0)
        ep1_wall_ms = (time.perf_counter() - t_ep1) * 1000.0

        # 5. Epoch 2: Follow-up direct text turn testing append-only KV Cache hit + annotate_box overlay
        t_ep2 = time.perf_counter()
        ep2 = await engine.submit_text_intent(
            "仅用 annotate_box 框出屏幕中央区域(x=400,y=400,w=200,h=100,label='中心区域')，然后立即设置 done=true，不要执行点击或键盘输入。"
        )
        assert ep2 == 2
        await engine.wait_for_idle(timeout=45.0)
        ep2_wall_ms = (time.perf_counter() - t_ep2) * 1000.0

        # Pump offscreen Qt event queue so QtEventBridge delivers all queued signals
        _pump_events(
            qapp,
            lambda: live_inspector.event_count >= len(trace_store.list_events()),
            timeout_s=2.0,
        )

        # 6. Verify TraceStore persistence, secret redaction, JPEGs, filmstrip, and live metrics
        trace_file = trace_store.session_dir / "trace.jsonl"
        assert trace_file.is_file()
        raw_jsonl = trace_file.read_text(encoding="utf-8")
        assert len(raw_jsonl.strip()) > 0
        # ZERO leaked API keys in persisted trace.jsonl!
        assert api_key not in raw_jsonl, "Raw DEEPSEEK_API_KEY leaked into trace.jsonl!"
        if len(api_key) >= 12:
            assert api_key[:12] not in raw_jsonl, "Partial DEEPSEEK_API_KEY prefix leaked into trace.jsonl!"

        persisted_events = load_session_events(trace_store.session_dir)
        assert len(persisted_events) == len(trace_store.list_events())
        assert live_inspector.event_count == len(persisted_events)

        asr_calls = [e for e in persisted_events if e.kind == "asr_call"]
        capture_calls = [e for e in persisted_events if e.kind == "capture_collage"]
        fast_calls = [e for e in persisted_events if e.kind == "fast_track_call"]
        verifier_calls = [e for e in persisted_events if e.kind == "medium_verify_call"]
        action_calls = [e for e in persisted_events if e.kind == "action_exec"]
        thinking_calls = [e for e in persisted_events if e.kind == "thinking_distilled"]
        tts_calls = [e for e in persisted_events if e.kind == "tts_speak"]

        assert len(thinking_events) >= 2, "Expected ThinkingDistiller ThinkingUpdateEvent emissions"
        assert len(thinking_calls) >= 2, "Expected persisted thinking_distilled trace events"
        assert thinking_hud.current_snapshot is not None
        assert len(tts_events) >= 1, "Expected silent concurrent TtsStateEvent emissions"
        assert len(tts_calls) >= 1, "Expected persisted tts_speak trace events"

        # Verify [SPOKEN_TO_USER] was injected cleanly into append-only context if Ep1 spoke
        all_fast_msgs = json.dumps(fast_ctx.build_messages(), ensure_ascii=False)
        spoken_synced = "[SPOKEN_TO_USER:" in all_fast_msgs

        assert len(asr_calls) >= 1, "Expected live DeepSeek ASR call"
        assert asr_calls[0].summary and asr_calls[0].summary != "(空识别结果)"
        assert asr_calls[0].latency_ms > 0

        assert len(capture_calls) >= 2, "Expected real Win32 BitBlt capture_collage events for both epochs"
        for cap_ev in capture_calls:
            assert cap_ev.image_path is not None and Path(cap_ev.image_path).is_file()
            primary_bytes = Path(cap_ev.image_path).read_bytes()
            assert primary_bytes[:2] == b"\xff\xd8" and len(primary_bytes) > 5_000
            assert cap_ev.filmstrip_path is not None and Path(cap_ev.filmstrip_path).is_file()
            fs_bytes = Path(cap_ev.filmstrip_path).read_bytes()
            assert fs_bytes[:2] == b"\xff\xd8" and len(fs_bytes) > 5_000

        assert len(fast_calls) >= 2, "Expected real Fast-Track responses for Epoch 1 & Epoch 2"
        for fc in fast_calls:
            assert fc.ttft_ms > 0
            assert fc.latency_ms > 0
            assert fc.usage is not None and fc.usage.prompt_tokens > 0

        # Verify Turn 2 append-only KV Cache hit!
        turn2_usage = fast_calls[1].usage
        assert turn2_usage is not None
        assert turn2_usage.prompt_cache_hit_tokens > 0, (
            f"Expected Turn 2 KV cache hit > 0, got {turn2_usage}"
        )

        assert len(verifier_calls) >= 1, "Expected real Background Verifier verdict"
        v_status = verifier_calls[0].payload.get("status")
        assert v_status in ("approve", "guide", "correct", "abort", "need_confirm")
        assert verifier_calls[0].latency_ms > 0

        # Every executed action MUST be dry_run=True (zero real desktop mutations!)
        assert len(action_calls) >= 1, "Expected at least one dry-run action_exec"
        for act_ev in action_calls:
            assert act_ev.payload.get("dry_run") is True

        # Separate context histories verified after live turns
        assert fast_ctx.turn_count >= 2
        assert verifier_ctx.turn_count >= 1
        assert len(fast_ctx.build_messages()) != len(verifier_ctx.build_messages()) or (
            fast_ctx.build_messages()[0]["content"] != verifier_ctx.build_messages()[0]["content"]
        )

        # 7. Verify offscreen TraceInspectorWindow.load_session_dir(...) reload
        reloaded_inspector = TraceInspectorWindow(cfg)
        try:
            loaded_n = reloaded_inspector.load_session_dir(trace_store.session_dir)
            assert loaded_n == len(persisted_events)
            assert reloaded_inspector.event_count == len(persisted_events)
            assert reloaded_inspector.sent_image_view.has_image is True
            assert reloaded_inspector.filmstrip_view.has_image is True
            assert reloaded_inspector.kpis.total_turns >= 2
            assert reloaded_inspector.kpis.total_asr_calls >= 1
            assert reloaded_inspector.kpis.total_verifier_calls >= 1
            assert reloaded_inspector.kpis.total_prompt_tokens > 0
        finally:
            reloaded_inspector.close()

        # Print clean summary for `-s` audit log
        t1_fc = fast_calls[0]
        t2_fc = fast_calls[1]
        v1 = verifier_calls[0]
        print(
            "\n=== LIVE NON-INTRUSIVE DRY-RUN INTEGRATION METRICS ===\n"
            f"Audio Clip       : {clip_name} (VAD seg={voice_dur_ms:.0f}ms)\n"
            f"ASR Transcript   : {asr_calls[0].summary!r} (RTT={asr_calls[0].latency_ms:.1f}ms)\n"
            f"Screen Capture   : {monitor_spec.width}x{monitor_spec.height}@{monitor_spec.dpi_scale:.2f}x "
            f"(Ep1 cap+enc={capture_calls[0].latency_ms:.1f}ms)\n"
            f"Fast-Track Ep1   : ttft={t1_fc.ttft_ms:.1f}ms, first_act={t1_fc.payload.get('first_action_ms')}ms, "
            f"tot={t1_fc.latency_ms:.1f}ms, actions={t1_fc.payload.get('action_count')}\n"
            f"Fast-Track Ep2   : ttft={t2_fc.ttft_ms:.1f}ms, tot={t2_fc.latency_ms:.1f}ms, "
            f"KV_hit={turn2_usage.prompt_cache_hit_tokens}/{turn2_usage.prompt_tokens} "
            f"({turn2_usage.cache_hit_ratio * 100:.1f}%)\n"
            f"Verifier Ep1     : status={v_status}, ttft_r={v1.ttft_ms:.1f}ms, tot={v1.latency_ms:.1f}ms, "
            f"r_tok={v1.usage.reasoning_tokens if v1.usage else 0}\n"
            f"Thinking & TTS   : thinking_events={len(thinking_events)}, tts_calls={len(tts_calls)} "
            f"(silent vol=0.0, spoken_synced={spoken_synced})\n"
            f"Dry-Run Actions  : {len(action_calls)} executed (all dry_run=True, overlay_items={len(overlay.active_items())})\n"
            f"Wall Times       : Ep1={ep1_wall_ms:.1f}ms, Ep2={ep2_wall_ms:.1f}ms\n"
            f"Trace Persisted  : {len(persisted_events)} events, TraceInspector reload OK, 0 leaked secrets\n"
        )
    finally:
        bridge.disconnect_bus()
        live_inspector.close()
        overlay.close()
        thinking_hud.close()
        tts.stop_immediately()
        await engine.stop_streaming_mode()
        await tts.aclose()
        await llm.aclose()
        vision.close()
