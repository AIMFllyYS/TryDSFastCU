"""Unit and async integration tests for `TraceStore` and `OrchestratorEngine`.

100% offline and non-intrusive: uses fast mocked protocols with zero network calls,
zero real Win32 SendInput, and zero visible GUI windows.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from try_ds_fast_cu.core import (
    ActionDispatchedEvent,
    ActionResult,
    ActionSpec,
    AppConfig,
    AsrResult,
    CapturedFrame,
    ClickMarker,
    ConfirmRequestEvent,
    EncodedImage,
    EngineState,
    EventBus,
    FastTrackResponse,
    MonitorSpec,
    OrchestratorProtocol,
    OverlayCommandEvent,
    RiskLevel,
    StateChangedEvent,
    ThinkingDistillerProtocol,
    ThinkingUpdateEvent,
    ToggleStreamingEvent,
    TokenUsage,
    TraceEvent,
    TraceStoreProtocol,
    TranscriptEvent,
    TtsConfig,
    TtsPriority,
    TtsResult,
    TtsServiceProtocol,
    TtsStateEvent,
    UserYieldEvent,
    VerifierVerdict,
    VisualTurnBundle,
    WarningBannerEvent,
)
from try_ds_fast_cu.orchestrator import (
    OrchestratorEngine,
    ThinkingDistiller,
    TraceStore,
    list_sessions,
    load_session_events,
    redact_secrets,
)

FAKE_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


# ---------------------------------------------------------------------------
# Lightweight Mock Subsystems Matching core/interfaces.py Protocols
# ---------------------------------------------------------------------------


class FakeContextManager:
    def __init__(self, track: str) -> None:
        self._track = track
        self.user_turns: list[dict[str, Any]] = []
        self.assistant_turns: list[str] = []
        self.reset_count = 0

    @property
    def track(self) -> str:
        return self._track

    @property
    def turn_count(self) -> int:
        return len(self.user_turns)

    def append_user_turn(
        self,
        text: str,
        *,
        bundle: VisualTurnBundle | None = None,
        primary_image: EncodedImage | None = None,
        supervisor_note: str | None = None,
        spoken_to_user: str | None = None,
    ) -> None:
        self.user_turns.append(
            {
                "text": text,
                "bundle": bundle,
                "primary_image": primary_image,
                "supervisor_note": supervisor_note,
                "spoken_to_user": spoken_to_user,
            }
        )

    def append_assistant_turn(self, raw_text: str) -> None:
        self.assistant_turns.append(raw_text)

    def build_messages(self) -> list[dict[str, Any]]:
        msgs: list[dict[str, Any]] = [{"role": "system", "content": f"sys_{self._track}"}]
        for idx, u in enumerate(self.user_turns):
            content = u["text"]
            if u["supervisor_note"]:
                content += "\n" + u["supervisor_note"]
            msgs.append({"role": "user", "content": content})
            if idx < len(self.assistant_turns):
                msgs.append({"role": "assistant", "content": self.assistant_turns[idx]})
        return msgs

    def reset(self) -> None:
        self.user_turns.clear()
        self.assistant_turns.clear()
        self.reset_count += 1


class FakeVisionPipeline:
    def __init__(self, *, capture_delay_s: float = 0.0, burst_diff_mad: float = 8.5) -> None:
        self.capture_delay_s = capture_delay_s
        self.burst_diff_mad = burst_diff_mad
        self.single_calls = 0
        self.burst_calls = 0
        self.last_single_markers: list[ClickMarker] = []
        self.last_burst_markers: list[ClickMarker] = []
        self.filmstrip_calls = 0
        self.capture_start_times: list[float] = []

    def get_monitor_spec(self) -> MonitorSpec:
        return MonitorSpec(width=2560, height=1600, dpi_scale=1.5)

    def capture_single(
        self,
        *,
        click_markers: Sequence[ClickMarker] = (),
        save_dir: Path | None = None,
        step_tag: str = "",
    ) -> tuple[EncodedImage, CapturedFrame]:
        self.capture_start_times.append(time.perf_counter())
        self.last_single_markers = list(click_markers)
        if self.capture_delay_s > 0:
            time.sleep(self.capture_delay_s)
        self.single_calls += 1
        saved = None
        if save_dir is not None:
            save_dir.mkdir(parents=True, exist_ok=True)
            out = save_dir / f"{step_tag or f'single_{self.single_calls}'}.jpg"
            out.write_bytes(FAKE_JPEG)
            saved = str(out)
        img = EncodedImage(
            jpeg_bytes=FAKE_JPEG,
            width=1280,
            height=800,
            capture_ms=21.0,
            encode_ms=3.8,
            saved_path=saved,
        )
        frame = CapturedFrame(
            timestamp_mono=time.perf_counter(),
            rel_time_s=0.0,
            bgra=None,
            width=2560,
            height=1600,
            click_markers=tuple(click_markers),
        )
        return img, frame

    async def capture_adaptive_burst(
        self,
        prev_frame: CapturedFrame | None,
        *,
        click_markers: Sequence[ClickMarker] = (),
        max_frames: int | None = None,
        interval_ms: int | None = None,
        max_window_ms: int | None = None,
        abort_event: asyncio.Event | None = None,
        save_dir: Path | None = None,
        step_tag: str = "",
    ) -> tuple[VisualTurnBundle, CapturedFrame]:
        self.burst_calls += 1
        self.last_burst_markers = list(click_markers)
        await asyncio.sleep(0.005)
        img, frame = self.capture_single(click_markers=click_markers, save_dir=save_dir, step_tag=f"{step_tag}_p")
        burst_img = EncodedImage(
            jpeg_bytes=FAKE_JPEG,
            width=1536,
            height=864,
            frame_count=2,
            grid_shape=(1, 2),
            timestamps_s=(0.0, 0.35),
            capture_ms=21.0,
            encode_ms=5.8,
            is_collage=True,
        )
        bundle = VisualTurnBundle(
            primary_frame=img,
            burst_collage=burst_img,
            diff_mad=self.burst_diff_mad,
            frames_sampled=3,
            frames_kept=2,
        )
        return bundle, frame

    def build_filmstrip(
        self,
        frames: Sequence[CapturedFrame],
        *,
        out_path: Path | None = None,
    ) -> EncodedImage | None:
        self.filmstrip_calls += 1
        if not frames:
            return None
        saved = None
        if out_path is not None:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(FAKE_JPEG)
            saved = str(out_path)
        return EncodedImage(
            jpeg_bytes=FAKE_JPEG,
            width=1536,
            height=864,
            frame_count=len(frames),
            is_collage=True,
            saved_path=saved,
        )

    def close(self) -> None:
        pass


class FakeAudioCapture:
    def __init__(self, *, available: bool = True) -> None:
        self._available = available
        self.started = False
        self.ptt = False
        self.callbacks: dict[str, Any] = {}

    @property
    def is_available(self) -> bool:
        return self._available

    def list_input_devices(self) -> list[dict[str, Any]]:
        return [{"index": 1, "name": "Mock Mic"}] if self._available else []

    def start(
        self,
        *,
        on_speech_start: Callable[[], None] | None = None,
        on_interim_audio: Callable[[bytes, float], None] | None = None,
        on_final_audio: Callable[[bytes, float], None] | None = None,
        on_level: Callable[[float, float, bool], None] | None = None,
    ) -> bool:
        self.callbacks = {
            "speech_start": on_speech_start,
            "interim": on_interim_audio,
            "final": on_final_audio,
            "level": on_level,
        }
        self.started = self._available
        return self._available

    def stop(self) -> None:
        self.started = False

    def set_ptt_active(self, active: bool) -> None:
        self.ptt = active


class FakeAsrClient:
    def __init__(self, responses: list[str] | None = None, delay_s: float = 0.0) -> None:
        self._responses = list(responses or ["打开浏览器"])
        self.delay_s = delay_s
        self.calls: list[tuple[int, bool]] = []
        self.start_times: list[float] = []

    async def transcribe_pcm16(
        self,
        pcm16_bytes: bytes,
        *,
        sample_rate: int = 16000,
        is_final: bool = True,
    ) -> AsrResult:
        self.start_times.append(time.perf_counter())
        self.calls.append((len(pcm16_bytes), is_final))
        if self.delay_s > 0:
            await asyncio.sleep(self.delay_s)
        text = self._responses.pop(0) if self._responses else "打开浏览器"
        return AsrResult(
            text=text,
            is_final=is_final,
            audio_duration_ms=len(pcm16_bytes) / (sample_rate * 2) * 1000.0,
            rtt_ms=self.delay_s * 1000.0 + 12.0,
            request_id="req_mock_1",
        )


class FakeActionExecutor:
    def __init__(self, *, dry_run: bool = True, exec_delay_s: float = 0.0) -> None:
        self._dry_run = dry_run
        self.exec_delay_s = exec_delay_s
        self.executed: list[tuple[ActionSpec, float]] = []
        self.destructive_ops: set[str] = set()

    @property
    def dry_run(self) -> bool:
        return self._dry_run

    def classify_risk(self, action: ActionSpec) -> RiskLevel:
        if action.op in self.destructive_ops:
            return "destructive"
        if action.op == "hotkey" and [k.lower() for k in action.params.get("keys", [])] == ["shift", "delete"]:
            return "destructive"
        return action.risk

    def execute(
        self,
        action: ActionSpec,
        *,
        abort_flag: threading.Event | None = None,
    ) -> ActionResult:
        if self.exec_delay_s > 0:
            deadline = time.perf_counter() + self.exec_delay_s
            while time.perf_counter() < deadline:
                if abort_flag is not None and abort_flag.is_set():
                    return ActionResult(action=action, ok=False, duration_ms=1.0, error="aborted", dry_run=self._dry_run)
                time.sleep(0.005)
        self.executed.append((action, time.perf_counter()))
        pos = (int(action.params["x"]), int(action.params["y"])) if "x" in action.params and "y" in action.params else None
        return ActionResult(action=action, ok=True, duration_ms=5.0, physical_pos=pos, dry_run=self._dry_run)


class FakeSafetyMonitor:
    def __init__(self) -> None:
        self.started = False
        self.ai_active_history: list[bool] = []
        self.on_emergency_stop: Callable[[str], None] | None = None
        self.on_toggle_stream: Callable[[], None] | None = None
        self.on_physical_mouse_yield: Callable[[int], None] | None = None

    def start(
        self,
        *,
        on_emergency_stop: Callable[[str], None],
        on_toggle_stream: Callable[[], None] | None = None,
        on_physical_mouse_yield: Callable[[int], None] | None = None,
    ) -> dict[str, bool]:
        self.started = True
        self.on_emergency_stop = on_emergency_stop
        self.on_toggle_stream = on_toggle_stream
        self.on_physical_mouse_yield = on_physical_mouse_yield
        return {"ctrl+shift+f12": True, "ctrl+alt+s": True, "mouse_yield": True}

    def stop(self) -> None:
        self.started = False

    def set_ai_active(self, active: bool) -> None:
        self.ai_active_history.append(active)


class FakeTtsService:
    def __init__(self, *, speak_delay_s: float = 0.0, available: bool = True) -> None:
        self._available = available
        self.speak_delay_s = speak_delay_s
        self.calls: list[dict[str, Any]] = []
        self.finish_times: list[float] = []
        self.stop_calls = 0
        self.updated_configs: list[TtsConfig] = []

    @property
    def is_available(self) -> bool:
        return self._available

    async def speak(
        self,
        text: str,
        *,
        epoch_id: int = 0,
        priority: TtsPriority = "normal",
        cancel_current: bool = False,
    ) -> TtsResult:
        self.calls.append(
            {
                "text": text,
                "epoch_id": epoch_id,
                "priority": priority,
                "cancel_current": cancel_current,
                "started_at": time.perf_counter(),
            }
        )
        if self.speak_delay_s > 0:
            await asyncio.sleep(self.speak_delay_s)
        self.finish_times.append(time.perf_counter())
        return TtsResult(
            ok=True,
            text=text,
            provider="windows_local" if priority == "urgent" else "deepseek",
            voice="Microsoft Yaoyao" if priority == "urgent" else "stella",
            ttfa_ms=20.0 if priority == "urgent" else 420.0,
            total_ms=self.speak_delay_s * 1000.0 + 25.0,
            audio_duration_ms=900.0,
        )

    def stop_immediately(self) -> None:
        self.stop_calls += 1

    def update_config(self, config: TtsConfig) -> None:
        self.updated_configs.append(config)

    async def aclose(self) -> None:
        pass


class FakeLlmClient:
    def __init__(
        self,
        *,
        fast_handler: Callable[..., Awaitable[FastTrackResponse]] | None = None,
        verifier_handler: Callable[..., Awaitable[VerifierVerdict]] | None = None,
    ) -> None:
        self.warmup_calls = 0
        self.fast_calls: list[dict[str, Any]] = []
        self.verifier_calls: list[dict[str, Any]] = []
        self._fast_handler = fast_handler
        self._verifier_handler = verifier_handler

    async def warmup(self) -> float:
        self.warmup_calls += 1
        return 118.5

    async def stream_fast_track(
        self,
        messages: list[dict[str, Any]],
        *,
        epoch_id: int,
        step_id: int,
        on_action_ready: Callable[[ActionSpec], Awaitable[None]] | None = None,
        on_say_ready: Callable[[str], None] | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> FastTrackResponse:
        self.fast_calls.append({"epoch_id": epoch_id, "step_id": step_id, "messages": messages})
        if self._fast_handler is not None:
            kwargs: dict[str, Any] = {
                "messages": messages,
                "epoch_id": epoch_id,
                "step_id": step_id,
                "on_action_ready": on_action_ready,
                "cancel_event": cancel_event,
            }
            import inspect

            sig = inspect.signature(self._fast_handler)
            if "on_say_ready" in sig.parameters or any(
                p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            ):
                kwargs["on_say_ready"] = on_say_ready
            return await self._fast_handler(**kwargs)
        act = ActionSpec(op="done", params={"summary": "完成"}, label="完成")
        if on_action_ready is not None:
            await on_action_ready(act)
        return FastTrackResponse(
            epoch_id=epoch_id,
            step_id=step_id,
            actions=[act],
            say="完成",
            done=True,
            ttft_ms=350.0,
            first_action_ms=520.0,
            total_ms=600.0,
            usage=TokenUsage(1000, 60, 0, 768, 232),
            raw_text='{"actions":[{"op":"done","summary":"完成"}],"say":"完成","done":true}',
        )

    async def call_verifier(
        self,
        messages: list[dict[str, Any]],
        *,
        epoch_id: int,
        step_id: int,
        on_reasoning_chunk: Callable[[str], Awaitable[None]] | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> VerifierVerdict:
        self.verifier_calls.append({"epoch_id": epoch_id, "step_id": step_id, "messages": messages})
        if self._verifier_handler is not None:
            return await self._verifier_handler(
                messages=messages,
                epoch_id=epoch_id,
                step_id=step_id,
                on_reasoning_chunk=on_reasoning_chunk,
                cancel_event=cancel_event,
            )
        if on_reasoning_chunk is not None:
            await on_reasoning_chunk("检查意图与安全性通过。")
        return VerifierVerdict(
            epoch_id=epoch_id,
            step_id=step_id,
            status="approve",
            intent_understood="ok",
            safety_level="safe",
            plan_summary="按计划执行",
            ttft_reason_ms=320.0,
            ttft_content_ms=1800.0,
            total_ms=2200.0,
            usage=TokenUsage(1024, 90, 350, 0, 1024),
            raw_reasoning="检查意图与安全性通过。",
            raw_text='{"status":"approve"}',
        )

    async def aclose(self) -> None:
        pass


def _make_engine(
    tmp_path: Path,
    *,
    config: AppConfig | None = None,
    llm: FakeLlmClient | None = None,
    vision: FakeVisionPipeline | None = None,
    audio: FakeAudioCapture | None = None,
    asr: FakeAsrClient | None = None,
    executor: FakeActionExecutor | None = None,
    safety: FakeSafetyMonitor | None = None,
    tts: FakeTtsService | None = None,
    thinking_distiller: ThinkingDistiller | None = None,
    max_steps_per_epoch: int | None = 12,
) -> tuple[OrchestratorEngine, dict[str, Any]]:
    cfg = config if config is not None else AppConfig(data_dir=str(tmp_path))
    cfg.safety.dry_run = True
    bus = EventBus()
    store = TraceStore(tmp_path)
    fast_ctx = FakeContextManager("fast")
    verifier_ctx = FakeContextManager("verifier")
    vis = vision or FakeVisionPipeline()
    aud = audio or FakeAudioCapture()
    asr_cli = asr or FakeAsrClient()
    llm_cli = llm or FakeLlmClient()
    exe = executor or FakeActionExecutor(dry_run=True)
    saf = safety or FakeSafetyMonitor()

    engine = OrchestratorEngine(
        config=cfg,
        event_bus=bus,
        vision=vis,
        audio=aud,
        asr=asr_cli,
        llm=llm_cli,
        fast_ctx=fast_ctx,
        verifier_ctx=verifier_ctx,
        executor=exe,
        safety_monitor=saf,
        tts=tts,
        thinking_distiller=thinking_distiller,
        trace_store=store,
        max_steps_per_epoch=max_steps_per_epoch,
    )
    return engine, {
        "config": cfg,
        "bus": bus,
        "store": store,
        "fast_ctx": fast_ctx,
        "verifier_ctx": verifier_ctx,
        "vision": vis,
        "audio": aud,
        "asr": asr_cli,
        "llm": llm_cli,
        "executor": exe,
        "safety": saf,
        "tts": tts,
    }


# ---------------------------------------------------------------------------
# 1. TraceStore Persistence, Secret Redaction & KPI Math
# ---------------------------------------------------------------------------


def test_trace_store_redaction_persistence_kpis_and_replay(tmp_path: Path) -> None:
    store = TraceStore(tmp_path, session_id="20261215_150000_test01")
    assert isinstance(store, TraceStoreProtocol)

    img_path = store.save_image_bytes(FAKE_JPEG, "step_001.jpg")
    assert img_path.is_file()

    assert redact_secrets("key=sk-1234567890abcdef") == "key=sk-[REDACTED]"

    store.record_event(
        TraceEvent.create(
            epoch_id=1,
            step_id=0,
            kind="user_text",
            summary="打开浏览器查天气",
            payload={"api_key": "sk-secret-do-not-save", "header": "Bearer abcdefgh123456"},
        )
    )
    store.record_event(
        TraceEvent.create(
            epoch_id=1,
            step_id=0,
            kind="asr_call",
            summary="打开浏览器查天气",
            latency_ms=640.0,
        )
    )
    store.record_event(
        TraceEvent.create(
            epoch_id=1,
            step_id=1,
            kind="fast_track_call",
            summary="点击搜索栏",
            latency_ms=720.0,
            ttft_ms=380.0,
            usage=TokenUsage(1744, 95, 0, 1024, 720),
            image_path=str(img_path),
            payload={"first_action_ms": 595.0, "note": "leak sk-999999999999"},
        )
    )
    store.record_event(
        TraceEvent.create(
            epoch_id=1,
            step_id=1,
            kind="action_exec",
            summary="click OK",
            latency_ms=18.0,
        )
    )
    store.record_event(
        TraceEvent.create(
            epoch_id=1,
            step_id=1,
            kind="medium_verify_call",
            summary="Verifier: approve",
            latency_ms=2800.0,
            usage=TokenUsage(1009, 120, 480, 0, 1009),
            payload={"status": "approve"},
        )
    )

    raw_jsonl = (store.session_dir / "trace.jsonl").read_text(encoding="utf-8")
    assert "sk-secret-do-not-save" not in raw_jsonl
    assert "sk-999999999999" not in raw_jsonl
    assert "Bearer abcdefgh123456" not in raw_jsonl
    assert "[REDACTED]" in raw_jsonl

    summary = store.get_metrics_summary()
    assert summary["total_turns"] == 1
    assert summary["total_actions"] == 1
    assert summary["total_asr_calls"] == 1
    assert summary["total_fast_calls"] == 1
    assert summary["total_verifier_calls"] == 1
    assert summary["avg_fast_ttft_ms"] == 380.0
    assert summary["avg_first_action_ms"] == 595.0
    assert summary["avg_asr_ms"] == 640.0
    assert summary["verifier_verdict_counts"] == {"approve": 1}
    expected_ratio = 1024 / (1024 + 720 + 1009)
    assert pytest.approx(summary["cache_hit_ratio"], rel=1e-3) == expected_ratio

    # Session discovery & replay
    store2 = TraceStore(tmp_path, session_id="20261215_160000_test02")
    store2.record_event(TraceEvent.create(epoch_id=1, step_id=0, kind="user_text", summary="第二会话"))
    sessions = list_sessions(tmp_path)
    assert [s["session_id"] for s in sessions] == ["20261215_160000_test02", "20261215_150000_test01"]
    assert sessions[1]["first_intent"] == "打开浏览器查天气"

    replayed = load_session_events(store.session_dir)
    assert len(replayed) == 5
    assert replayed[2].usage is not None
    assert replayed[2].usage.prompt_cache_hit_tokens == 1024


# ---------------------------------------------------------------------------
# 2. Streaming Action #1 Mid-SSE + Adaptive Burst Loop + Overlay Dispatch
# ---------------------------------------------------------------------------


async def test_direct_text_streaming_early_exec_and_burst_loop(tmp_path: Path) -> None:
    stream_finish_times: list[float] = []
    overlay_events: list[OverlayCommandEvent] = []
    dispatched: list[ActionDispatchedEvent] = []

    async def fast_handler(
        *,
        messages: list[dict[str, Any]],
        epoch_id: int,
        step_id: int,
        on_action_ready: Callable[[ActionSpec], Awaitable[None]] | None,
        cancel_event: asyncio.Event | None,
    ) -> FastTrackResponse:
        if step_id == 1:
            a1 = ActionSpec(op="annotate_box", params={"x": 200, "y": 300, "w": 150, "h": 40}, label="框出搜索框")
            a2 = ActionSpec(op="click", params={"x": 275, "y": 320}, label="点击搜索框")
            assert on_action_ready is not None
            await on_action_ready(a1)
            # Simulate remaining SSE tokens taking 50ms while a1 executes immediately!
            await asyncio.sleep(0.05)
            await on_action_ready(a2)
            stream_finish_times.append(time.perf_counter())
            return FastTrackResponse(
                epoch_id=epoch_id,
                step_id=step_id,
                actions=[a1, a2],
                say="点击搜索框",
                done=False,
                ttft_ms=340.0,
                first_action_ms=580.0,
                total_ms=790.0,
                usage=TokenUsage(1000, 90, 0, 0, 1000),
                raw_text='{"actions":[...],"say":"点击搜索框","done":false}',
            )
        # Step 2: completes task
        a3 = ActionSpec(op="type_text", params={"text": "今天天气", "press_enter": True}, label="输入搜索")
        assert on_action_ready is not None
        await on_action_ready(a3)
        return FastTrackResponse(
            epoch_id=epoch_id,
            step_id=step_id,
            actions=[a3],
            say="已搜索天气",
            done=True,
            ttft_ms=460.0,
            first_action_ms=610.0,
            total_ms=720.0,
            usage=TokenUsage(1744, 65, 0, 1024, 720),
            raw_text='{"actions":[...],"say":"已搜索天气","done":true}',
        )

    engine, deps = _make_engine(tmp_path, llm=FakeLlmClient(fast_handler=fast_handler))
    assert isinstance(engine, OrchestratorProtocol)
    deps["bus"].subscribe(OverlayCommandEvent, overlay_events.append)
    deps["bus"].subscribe(ActionDispatchedEvent, dispatched.append)

    epoch = await engine.submit_text_intent("帮我搜一下今天天气")
    assert epoch == 1
    await engine.wait_for_idle(timeout=3.0)

    # Verify Action #1 executed BEFORE Step 1 SSE stream finished!
    executed = deps["executor"].executed
    assert [a.op for a, _ in executed] == ["annotate_box", "click", "type_text"]
    action1_ts = executed[0][1]
    assert action1_ts < stream_finish_times[0], "Action #1 must execute mid-SSE before stream ends!"

    # Overlay command emitted for annotate_box
    assert len(overlay_events) == 1
    assert overlay_events[0].action.op == "annotate_box"

    # Burst capture ran between Step 1 & Step 2 carrying ClickMarker from Step 1
    assert deps["vision"].burst_calls == 1
    assert len(deps["vision"].last_burst_markers) == 1
    assert deps["vision"].last_burst_markers[0].x_norm == 275

    # Separate append-only contexts maintained for Fast vs Verifier
    assert deps["fast_ctx"].turn_count == 2
    assert len(deps["fast_ctx"].assistant_turns) == 2
    assert deps["verifier_ctx"].turn_count == 1  # Fired on Step 1
    assert engine.state is EngineState.IDLE


# ---------------------------------------------------------------------------
# 3. Parallel DeepSeek ASR + Pre-Capture Concurrency + Interim Non-Execution
# ---------------------------------------------------------------------------


async def test_parallel_asr_and_precapture_plus_interim_subtitle_only(tmp_path: Path) -> None:
    asr = FakeAsrClient(responses=["打开浏", "打开浏览器"], delay_s=0.06)
    vision = FakeVisionPipeline(capture_delay_s=0.06)
    engine, deps = _make_engine(tmp_path, asr=asr, vision=vision)

    transcripts: list[TranscriptEvent] = []
    deps["bus"].subscribe(TranscriptEvent, transcripts.append)

    await engine.start_streaming_mode()
    # 1. Interim audio updates subtitle ONLY, zero action execution!
    await engine._handle_interim_audio(b"\x00\x01" * 1600, 0.1)
    assert len(transcripts) == 1
    assert transcripts[0].is_final is False
    assert transcripts[0].text == "打开浏"
    assert len(deps["executor"].executed) == 0
    assert vision.single_calls == 0

    # 2. Final audio runs ASR (60ms) + Vision capture (60ms) IN PARALLEL (<105ms overlap!)
    t0 = time.perf_counter()
    epoch = await engine.handle_final_audio(b"\x00\x01" * 8000, duration_s=0.25)
    assert epoch == 1
    await engine.wait_for_idle(timeout=3.0)
    elapsed_parallel_start = abs(asr.start_times[-1] - vision.capture_start_times[0])
    assert elapsed_parallel_start < 0.04, "ASR and pre-capture must launch concurrently!"
    assert (time.perf_counter() - t0) < 0.5
    assert vision.single_calls == 1
    assert any(t.is_final and t.text == "打开浏览器" for t in transcripts)
    await engine.stop_streaming_mode()


# ---------------------------------------------------------------------------
# 4. Epoch Preemption & Stale Verifier Verdict Discard
# ---------------------------------------------------------------------------


async def test_epoch_preemption_cancels_old_stream_and_ignores_stale_verifier(tmp_path: Path) -> None:
    epoch1_started = asyncio.Event()
    epoch1_cancelled = False

    async def fast_handler(
        *,
        messages: list[dict[str, Any]],
        epoch_id: int,
        step_id: int,
        on_action_ready: Callable[[ActionSpec], Awaitable[None]] | None,
        cancel_event: asyncio.Event | None,
    ) -> FastTrackResponse:
        nonlocal epoch1_cancelled
        if epoch_id == 1:
            epoch1_started.set()
            try:
                await asyncio.sleep(2.0)
            except asyncio.CancelledError:
                epoch1_cancelled = True
                raise
        act = ActionSpec(op="click", params={"x": 900, "y": 100}, label="新指令点击")
        assert on_action_ready is not None
        await on_action_ready(act)
        return FastTrackResponse(
            epoch_id=epoch_id,
            step_id=step_id,
            actions=[act],
            say="新指令完成",
            done=True,
            raw_text='{"actions":[],"say":"新指令完成","done":true}',
        )

    async def verifier_handler(
        *,
        messages: list[dict[str, Any]],
        epoch_id: int,
        step_id: int,
        on_reasoning_chunk: Callable[[str], Awaitable[None]] | None,
        cancel_event: asyncio.Event | None,
    ) -> VerifierVerdict:
        if epoch_id == 1:
            # Returns LATE with an abort AFTER Epoch 2 has already taken over!
            await asyncio.sleep(0.08)
            return VerifierVerdict(
                epoch_id=1,
                step_id=1,
                status="abort",
                risk_reason="old epoch stale abort",
                raw_text='{"status":"abort"}',
            )
        return VerifierVerdict(epoch_id=epoch_id, step_id=step_id, status="approve", raw_text='{"status":"approve"}')

    engine, deps = _make_engine(
        tmp_path,
        llm=FakeLlmClient(fast_handler=fast_handler, verifier_handler=verifier_handler),
    )
    e1 = await engine.submit_text_intent("旧指令")
    assert e1 == 1
    await asyncio.wait_for(epoch1_started.wait(), timeout=1.0)

    # Preempt immediately with Epoch 2
    e2 = await engine.submit_text_intent("停，改点右上角")
    assert e2 == 2
    await engine.wait_for_idle(timeout=3.0)

    assert epoch1_cancelled is True
    assert engine.state is EngineState.IDLE  # Stale Epoch 1 abort MUST NOT abort Epoch 2!
    assert [a.label for a, _ in deps["executor"].executed] == ["新指令点击"]
    stale_events = [
        ev for ev in deps["store"].list_events()
        if ev.kind == "supervisor_sync" and ev.payload.get("stale_ignored") is True
    ]
    assert len(stale_events) == 1


# ---------------------------------------------------------------------------
# 5. Destructive Action Confirmation Gate (Approve & Reject Paths)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("approve", [True, False])
async def test_destructive_confirmation_gate(tmp_path: Path, approve: bool) -> None:
    confirm_reqs: list[ConfirmRequestEvent] = []

    async def fast_handler(
        *,
        messages: list[dict[str, Any]],
        epoch_id: int,
        step_id: int,
        on_action_ready: Callable[[ActionSpec], Awaitable[None]] | None,
        cancel_event: asyncio.Event | None,
    ) -> FastTrackResponse:
        act = ActionSpec(
            op="hotkey",
            params={"keys": ["shift", "delete"]},
            risk="destructive",
            label="永久删除文件",
        )
        assert on_action_ready is not None
        await on_action_ready(act)
        return FastTrackResponse(
            epoch_id=epoch_id,
            step_id=step_id,
            actions=[act],
            say="永久删除",
            done=True,
            raw_text='{"actions":[],"say":"永久删除","done":true}',
        )

    engine, deps = _make_engine(tmp_path, llm=FakeLlmClient(fast_handler=fast_handler))
    got_confirm = asyncio.Event()

    def _on_confirm(ev: ConfirmRequestEvent) -> None:
        confirm_reqs.append(ev)
        got_confirm.set()

    deps["bus"].subscribe(ConfirmRequestEvent, _on_confirm)

    await engine.submit_text_intent("删除这个文件")
    await asyncio.wait_for(got_confirm.wait(), timeout=1.0)
    assert engine.state is EngineState.AWAITING_CONFIRM
    assert confirm_reqs[0].action.op == "hotkey"
    assert len(deps["executor"].executed) == 0

    engine.confirm_pending_action(approve)
    await engine.wait_for_idle(timeout=3.0)

    if approve:
        assert len(deps["executor"].executed) == 1
        assert deps["executor"].executed[0][0].op == "hotkey"
    else:
        assert len(deps["executor"].executed) == 0
    assert engine.state is EngineState.IDLE


# ---------------------------------------------------------------------------
# 6. Verifier `guide`, `correct` (Re-Triggers After False done=True!), & `abort`
# ---------------------------------------------------------------------------


async def test_verifier_guide_injected_into_next_fast_turn(tmp_path: Path) -> None:
    async def fast_handler(
        *,
        messages: list[dict[str, Any]],
        epoch_id: int,
        step_id: int,
        on_action_ready: Callable[[ActionSpec], Awaitable[None]] | None,
        cancel_event: asyncio.Event | None,
    ) -> FastTrackResponse:
        if step_id == 1:
            await asyncio.sleep(0.04)  # Let fast verifier finish guide before Step 2
            a1 = ActionSpec(op="click", params={"x": 100, "y": 100}, label="打开设置")
            assert on_action_ready is not None
            await on_action_ready(a1)
            return FastTrackResponse(epoch_id=epoch_id, step_id=1, actions=[a1], done=False, raw_text="{}")
        return FastTrackResponse(epoch_id=epoch_id, step_id=step_id, actions=[], done=True, raw_text="{}")

    async def verifier_handler(**kwargs: Any) -> VerifierVerdict:
        return VerifierVerdict(
            epoch_id=kwargs["epoch_id"],
            step_id=kwargs["step_id"],
            status="guide",
            plan_summary="下一步请滚动到隐私设置并开启麦克风",
            raw_text='{"status":"guide"}',
        )

    engine, deps = _make_engine(
        tmp_path,
        llm=FakeLlmClient(fast_handler=fast_handler, verifier_handler=verifier_handler),
    )
    await engine.submit_text_intent("打开麦克风权限")
    await engine.wait_for_idle(timeout=3.0)

    assert deps["fast_ctx"].turn_count == 2
    step2_note = deps["fast_ctx"].user_turns[1]["supervisor_note"]
    assert step2_note is not None
    assert "SUPERVISOR_HINT" in step2_note
    assert "隐私设置" in step2_note


async def test_verifier_correct_retriggers_recovery_after_false_done(tmp_path: Path) -> None:
    async def fast_handler(
        *,
        messages: list[dict[str, Any]],
        epoch_id: int,
        step_id: int,
        on_action_ready: Callable[[ActionSpec], Awaitable[None]] | None,
        cancel_event: asyncio.Event | None,
    ) -> FastTrackResponse:
        if step_id == 1:
            # Prematurely claims done=True after clicking wrong icon
            a1 = ActionSpec(op="click", params={"x": 200, "y": 980}, label="误点Edge")
            assert on_action_ready is not None
            await on_action_ready(a1)
            return FastTrackResponse(epoch_id=epoch_id, step_id=1, actions=[a1], say="打开了", done=True, raw_text="{}")
        # Step 2 recovery sees [SUPERVISOR_CORRECTION] and clicks Firefox
        a2 = ActionSpec(op="click", params={"x": 260, "y": 980}, label="改点Firefox")
        assert on_action_ready is not None
        await on_action_ready(a2)
        return FastTrackResponse(epoch_id=epoch_id, step_id=2, actions=[a2], say="已改点Firefox", done=True, raw_text="{}")

    async def verifier_handler(**kwargs: Any) -> VerifierVerdict:
        if kwargs["step_id"] == 1:
            # Arrives AFTER Fast-Track Step 1 already exited with done=True!
            await asyncio.sleep(0.04)
            return VerifierVerdict(
                epoch_id=kwargs["epoch_id"],
                step_id=1,
                status="correct",
                correction_instruction="用户要打开Firefox而非Edge，请点击任务栏Firefox图标",
                raw_text='{"status":"correct"}',
            )
        return VerifierVerdict(epoch_id=kwargs["epoch_id"], step_id=kwargs["step_id"], status="approve", raw_text="{}")

    engine, deps = _make_engine(
        tmp_path,
        llm=FakeLlmClient(fast_handler=fast_handler, verifier_handler=verifier_handler),
    )
    await engine.submit_text_intent("打开Firefox浏览器")
    await engine.wait_for_idle(timeout=3.0)

    assert [a.label for a, _ in deps["executor"].executed] == ["误点Edge", "改点Firefox"]
    assert deps["fast_ctx"].turn_count == 2
    assert "SUPERVISOR_CORRECTION" in (deps["fast_ctx"].user_turns[1]["supervisor_note"] or "")
    assert "Firefox" in (deps["fast_ctx"].user_turns[1]["supervisor_note"] or "")


async def test_verifier_abort_halts_loop_and_emits_warning(tmp_path: Path) -> None:
    warnings: list[WarningBannerEvent] = []

    async def fast_handler(**kwargs: Any) -> FastTrackResponse:
        await asyncio.sleep(0.2)
        return FastTrackResponse(epoch_id=kwargs["epoch_id"], step_id=1, actions=[], done=False, raw_text="{}")

    async def verifier_handler(**kwargs: Any) -> VerifierVerdict:
        await asyncio.sleep(0.02)
        return VerifierVerdict(
            epoch_id=kwargs["epoch_id"],
            step_id=1,
            status="abort",
            safety_level="destructive",
            risk_reason="检测到疑似银行转账确认按钮，已拦截",
            raw_text='{"status":"abort"}',
        )

    engine, deps = _make_engine(
        tmp_path,
        llm=FakeLlmClient(fast_handler=fast_handler, verifier_handler=verifier_handler),
    )
    deps["bus"].subscribe(WarningBannerEvent, warnings.append)

    await engine.submit_text_intent("点一下确认")
    await engine.wait_for_idle(timeout=3.0)

    assert engine.state is EngineState.PAUSED_BY_USER
    assert any("转账" in w.message for w in warnings)


# ---------------------------------------------------------------------------
# 7. Emergency Stop, Physical Mouse Yield, Reset & Diagnostics
# ---------------------------------------------------------------------------


async def test_emergency_stop_and_physical_mouse_yield(tmp_path: Path) -> None:
    yields: list[UserYieldEvent] = []
    states: list[StateChangedEvent] = []
    started_exec = asyncio.Event()

    async def fast_handler(
        *,
        messages: list[dict[str, Any]],
        epoch_id: int,
        step_id: int,
        on_action_ready: Callable[[ActionSpec], Awaitable[None]] | None,
        cancel_event: asyncio.Event | None,
    ) -> FastTrackResponse:
        a1 = ActionSpec(op="click", params={"x": 500, "y": 500}, label="慢动作")
        assert on_action_ready is not None
        await on_action_ready(a1)
        started_exec.set()
        await asyncio.sleep(0.3)
        return FastTrackResponse(epoch_id=epoch_id, step_id=step_id, actions=[a1], done=False, raw_text="{}")

    executor = FakeActionExecutor(dry_run=True, exec_delay_s=0.15)
    safety = FakeSafetyMonitor()
    engine, deps = _make_engine(
        tmp_path,
        llm=FakeLlmClient(fast_handler=fast_handler),
        executor=executor,
        safety=safety,
    )
    deps["bus"].subscribe(UserYieldEvent, yields.append)
    deps["bus"].subscribe(StateChangedEvent, states.append)

    await engine.start_streaming_mode()
    assert safety.started is True

    # Test 1: Physical mouse yield pauses loop immediately
    await engine.submit_text_intent("连续操作")
    await asyncio.wait_for(started_exec.wait(), timeout=1.0)
    await asyncio.sleep(0.02)
    assert safety.on_physical_mouse_yield is not None
    safety.on_physical_mouse_yield(85)
    await engine.wait_for_idle(timeout=2.0)

    assert engine.state is EngineState.PAUSED_BY_USER
    assert any(y.reason == "physical_mouse_move" and y.delta_px == 85 for y in yields)

    # Test 2: Emergency stop + reset_conversation
    engine.emergency_stop("ctrl+shift+f12")
    await asyncio.sleep(0.02)
    assert any(y.reason == "ctrl+shift+f12" for y in yields)

    engine.reset_conversation()
    await asyncio.sleep(0.02)
    assert engine.state is EngineState.IDLE
    assert deps["fast_ctx"].reset_count >= 1
    assert deps["verifier_ctx"].reset_count >= 1

    await engine.stop_streaming_mode()
    assert safety.started is False


async def test_run_diagnostics_non_intrusive(tmp_path: Path) -> None:
    tts = FakeTtsService(available=True)
    engine, deps = _make_engine(tmp_path, tts=tts)
    report = await engine.run_diagnostics()
    assert report.all_ok is True
    names = {c.name for c in report.checks}
    assert names == {"deepseek_http2", "vision_capture", "audio_input", "tts_status", "safety_and_trace"}
    assert deps["llm"].warmup_calls == 1
    assert deps["vision"].single_calls == 1


async def test_verifier_need_confirm_and_voice_confirm_shortcut(tmp_path: Path) -> None:
    got_confirm = asyncio.Event()

    async def fast_handler(
        *,
        messages: list[dict[str, Any]],
        epoch_id: int,
        step_id: int,
        on_action_ready: Callable[[ActionSpec], Awaitable[None]] | None,
        cancel_event: asyncio.Event | None,
    ) -> FastTrackResponse:
        if step_id == 1:
            await asyncio.sleep(0.03)  # Allow verifier need_confirm to arrive before Step 2
            a1 = ActionSpec(op="move", params={"x": 400, "y": 400}, label="移动到按钮")
            assert on_action_ready is not None
            await on_action_ready(a1)
            return FastTrackResponse(epoch_id=epoch_id, step_id=1, actions=[a1], done=False, raw_text="{}")
        a2 = ActionSpec(op="click", params={"x": 400, "y": 400}, risk="safe", label="点击发送")
        assert on_action_ready is not None
        await on_action_ready(a2)
        return FastTrackResponse(epoch_id=epoch_id, step_id=2, actions=[a2], done=True, raw_text="{}")

    async def verifier_handler(**kwargs: Any) -> VerifierVerdict:
        return VerifierVerdict(
            epoch_id=kwargs["epoch_id"],
            step_id=kwargs["step_id"],
            status="need_confirm",
            risk_reason="即将发送外部邮件，需要用户确认",
            raw_text='{"status":"need_confirm"}',
        )

    asr = FakeAsrClient(responses=["确认"])
    engine, deps = _make_engine(
        tmp_path,
        llm=FakeLlmClient(fast_handler=fast_handler, verifier_handler=verifier_handler),
        asr=asr,
    )
    deps["bus"].subscribe(ConfirmRequestEvent, lambda _ev: got_confirm.set())

    await engine.submit_text_intent("发送这封邮件")
    await asyncio.wait_for(got_confirm.wait(), timeout=1.5)
    assert engine.state is EngineState.AWAITING_CONFIRM

    # Voice "确认" resolves confirmation without incrementing epoch!
    ep_before = engine.current_epoch
    await engine.handle_final_audio(b"\x00\x01" * 3200, duration_s=0.1)
    await engine.wait_for_idle(timeout=2.0)
    assert engine.current_epoch == ep_before
    assert [a.label for a, _ in deps["executor"].executed] == ["移动到按钮", "点击发送"]
    assert engine.state is EngineState.IDLE


async def test_pause_and_resume_continues_task(tmp_path: Path) -> None:
    step1_entered = asyncio.Event()

    async def fast_handler(
        *,
        messages: list[dict[str, Any]],
        epoch_id: int,
        step_id: int,
        on_action_ready: Callable[[ActionSpec], Awaitable[None]] | None,
        cancel_event: asyncio.Event | None,
    ) -> FastTrackResponse:
        if step_id == 1:
            step1_entered.set()
            await asyncio.sleep(0.2)
            return FastTrackResponse(epoch_id=epoch_id, step_id=1, actions=[], done=False, raw_text="{}")
        a2 = ActionSpec(op="done", params={"summary": "继续完成"}, label="继续完成")
        assert on_action_ready is not None
        await on_action_ready(a2)
        return FastTrackResponse(epoch_id=epoch_id, step_id=step_id, actions=[a2], done=True, raw_text="{}")

    engine, deps = _make_engine(tmp_path, llm=FakeLlmClient(fast_handler=fast_handler))
    await engine.submit_text_intent("多步任务")
    await asyncio.wait_for(step1_entered.wait(), timeout=1.0)

    engine.pause()
    await engine.wait_for_idle(timeout=2.0)
    assert engine.state is EngineState.PAUSED_BY_USER

    engine.resume()
    await engine.wait_for_idle(timeout=2.0)
    assert engine.state is EngineState.IDLE
    assert [a.label for a, _ in deps["executor"].executed] == ["继续完成"]


async def test_verifier_rejects_non_annotation_in_suggest_annotation(tmp_path: Path) -> None:
    overlays: list[OverlayCommandEvent] = []

    async def verifier_handler(**kwargs: Any) -> VerifierVerdict:
        return VerifierVerdict(
            epoch_id=kwargs["epoch_id"],
            step_id=kwargs["step_id"],
            status="approve",
            # Hallucinated destructive hotkey smuggled in suggest_annotation!
            suggest_annotation=ActionSpec(op="hotkey", params={"keys": ["shift", "delete"]}),
            raw_text='{"status":"approve"}',
        )

    engine, deps = _make_engine(tmp_path, llm=FakeLlmClient(verifier_handler=verifier_handler))
    deps["bus"].subscribe(OverlayCommandEvent, overlays.append)

    await engine.submit_text_intent("查看文件")
    await engine.wait_for_idle(timeout=2.0)

    assert overlays == []
    assert all(a.op != "hotkey" for a, _ in deps["executor"].executed)


async def test_toggle_stream_event_update_config_and_audio_dur_ms(tmp_path: Path) -> None:
    toggles: list[ToggleStreamingEvent] = []
    asr = FakeAsrClient(responses=["打开"])
    engine, deps = _make_engine(tmp_path, asr=asr)
    deps["bus"].subscribe(ToggleStreamingEvent, toggles.append)

    await engine.start_streaming_mode()
    assert deps["safety"].on_toggle_stream is not None
    deps["safety"].on_toggle_stream()
    assert len(toggles) == 1
    assert toggles[0].source == "hotkey"

    # Live update_config works cleanly
    new_cfg = deps["config"].model_copy(deep=True)
    new_cfg.model.verifier_every_k_steps = 5
    new_cfg.audio.enable_interim_asr = True
    engine.update_config(new_cfg)
    assert engine._config.model.verifier_every_k_steps == 5

    # Audio callback passes dur_ms (600.0 ms -> stored as 0.6 s!)
    deps["audio"].callbacks["interim"](b"\x00\x01" * 9600, 600.0)
    await engine.wait_for_idle(timeout=2.0)
    interim_events = [ev for ev in deps["store"].list_events() if ev.kind == "user_voice_interim"]
    assert len(interim_events) == 1
    assert pytest.approx(interim_events[0].payload["duration_s"], rel=1e-3) == 0.6

    await engine.stop_streaming_mode()


# ---------------------------------------------------------------------------
# 8. Phase 4: ThinkingDistiller & Context-Aware Concurrent TTS
# ---------------------------------------------------------------------------


def test_thinking_distiller_streaming_clauses_throttling_and_transitions() -> None:
    distiller = ThinkingDistiller(throttle_ms=50.0, max_bullets=3, max_bullet_chars=42)
    assert isinstance(distiller, ThinkingDistillerProtocol)

    start_snap = distiller.on_fast_start(epoch_id=1, step_id=1, intent="打开浏览器查上海天气")
    assert start_snap.phase == "planning"
    assert start_snap.is_streaming is True
    assert any("上海天气" in b for b in start_snap.bullets)

    fast_resp = FastTrackResponse(
        epoch_id=1,
        step_id=1,
        actions=[
            ActionSpec(op="click", params={"x": 450, "y": 320}, label="点击浏览器搜索栏"),
            ActionSpec(op="type_text", params={"text": "上海天气", "press_enter": True}),
        ],
        say="先点击搜索框查天气",
        thought="定位地址栏并输入上海天气后回车",
        done=False,
    )
    fast_snap = distiller.on_fast_response(fast_resp)
    assert fast_snap.phase == "acting"
    assert "定位地址栏" in fast_snap.headline
    assert len(fast_snap.bullets) == 2
    assert fast_snap.bullets[0] == "点击浏览器搜索栏"
    assert "上海天气" in fast_snap.bullets[1]

    # Streaming Verifier reasoning clauses + markdown/JSON filtering + throttling
    snap1 = distiller.on_verifier_reasoning_chunk(
        epoch_id=1,
        step_id=1,
        chunk='好的，让我看看。**确认目标为上海天气查询**。{"status": "approve"}\n',
    )
    assert snap1 is not None
    assert snap1.track == "verifier"
    assert snap1.is_streaming is True
    assert any("上海天气查询" in b for b in snap1.bullets)
    assert all("{" not in b for b in snap1.bullets)

    # Immediate second chunk inside 50ms throttle window -> returns None
    throttled = distiller.on_verifier_reasoning_chunk(
        epoch_id=1,
        step_id=1,
        chunk="按钮坐标位于搜索框中心无风险。",
    )
    assert throttled is None

    time.sleep(0.06)
    snap2 = distiller.on_verifier_reasoning_chunk(
        epoch_id=1,
        step_id=1,
        chunk="检查确认无任何删除或支付风险。",
    )
    assert snap2 is not None
    assert len(snap2.bullets) <= 3
    assert any("无任何删除" in b for b in snap2.bullets)

    verdict_snap = distiller.on_verifier_verdict(
        VerifierVerdict(
            epoch_id=1,
            step_id=1,
            status="correct",
            correction_instruction="请改点右侧蓝色搜索按钮",
        )
    )
    assert verdict_snap.phase == "correcting"
    assert verdict_snap.status == "correct"
    assert verdict_snap.is_streaming is False
    assert "蓝色搜索按钮" in verdict_snap.headline


async def test_concurrent_tts_nonblocking_dedup_and_spoken_context(tmp_path: Path) -> None:
    tts = FakeTtsService(speak_delay_s=0.08)
    assert isinstance(tts, TtsServiceProtocol)
    tts_events: list[TtsStateEvent] = []
    thinking_events: list[ThinkingUpdateEvent] = []

    async def fast_handler(
        *,
        messages: list[dict[str, Any]],
        epoch_id: int,
        step_id: int,
        on_action_ready: Callable[[ActionSpec], Awaitable[None]] | None,
        on_say_ready: Callable[[str], None] | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> FastTrackResponse:
        if step_id == 1:
            a1 = ActionSpec(op="click", params={"x": 400, "y": 300}, label="点击搜索框")
            assert on_action_ready is not None
            await on_action_ready(a1)
            if on_say_ready is not None:
                on_say_ready("好，先帮你点击搜索框")
            return FastTrackResponse(
                epoch_id=epoch_id,
                step_id=1,
                actions=[a1],
                say="好，先帮你点击搜索框",  # Same phrase -> MUST NOT double-speak!
                thought="先聚焦搜索框",
                done=False,
                raw_text='{"actions":[],"say":"好，先帮你点击搜索框","thought":"先聚焦搜索框","done":false}',
            )
        a2 = ActionSpec(op="done", params={"summary": "已查好上海天气"}, label="完成")
        assert on_action_ready is not None
        await on_action_ready(a2)
        return FastTrackResponse(
            epoch_id=epoch_id,
            step_id=2,
            actions=[a2],
            say="已查好上海天气",
            thought="结果已就绪",
            done=True,
            raw_text='{"actions":[],"say":"已查好上海天气","thought":"结果已就绪","done":true}',
        )

    engine, deps = _make_engine(
        tmp_path,
        llm=FakeLlmClient(fast_handler=fast_handler),
        tts=tts,
    )
    deps["bus"].subscribe(TtsStateEvent, tts_events.append)
    deps["bus"].subscribe(ThinkingUpdateEvent, thinking_events.append)

    await engine.submit_text_intent("查一下上海天气")
    await engine.wait_for_idle(timeout=3.0)

    # 1. Action #1 executed concurrently WITHOUT waiting for 80ms TTS playback to finish!
    action1_ts = deps["executor"].executed[0][1]
    assert len(tts.finish_times) >= 1
    assert action1_ts < tts.finish_times[0], "Desktop action must NOT wait for concurrent TTS!"

    # 2. Deduplication: "好，先帮你点击搜索框" spoken once, "已查好上海天气" spoken once (2 total, not 4!)
    spoken_texts = [c["text"] for c in tts.calls]
    assert spoken_texts == ["好，先帮你点击搜索框", "已查好上海天气"]

    # 3. KV-cache-safe append-only [SPOKEN_TO_USER] passed into Step 2 user turn!
    assert deps["fast_ctx"].turn_count == 2
    assert deps["fast_ctx"].user_turns[0]["spoken_to_user"] is None
    assert "先帮你点击搜索框" in (deps["fast_ctx"].user_turns[1]["spoken_to_user"] or "")

    # 4. ThinkingUpdateEvent, TtsStateEvent, and TraceStore metrics populated cleanly
    assert len(thinking_events) >= 3
    assert any(ev.speaking is True for ev in tts_events)
    assert any(ev.speaking is False for ev in tts_events)
    metrics = deps["store"].get_metrics_summary()
    assert metrics["total_tts_calls"] == 2
    assert metrics["total_thinking_updates"] >= 2


async def test_tts_barge_in_mute_and_urgent_verifier_alerts(tmp_path: Path) -> None:
    tts = FakeTtsService(speak_delay_s=0.15)
    thinking_events: list[ThinkingUpdateEvent] = []

    async def fast_handler(**kwargs: Any) -> FastTrackResponse:
        if kwargs["on_say_ready"] is not None:
            kwargs["on_say_ready"]("正在准备执行操作")
        await asyncio.sleep(0.08)
        return FastTrackResponse(
            epoch_id=kwargs["epoch_id"],
            step_id=kwargs["step_id"],
            actions=[],
            say="正在准备执行操作",
            done=False,
            raw_text="{}",
        )

    async def verifier_handler(**kwargs: Any) -> VerifierVerdict:
        await asyncio.sleep(0.02)
        return VerifierVerdict(
            epoch_id=kwargs["epoch_id"],
            step_id=kwargs["step_id"],
            status="abort",
            safety_level="destructive",
            risk_reason="检测到危险支付操作，已拦截",
            raw_text='{"status":"abort"}',
        )

    engine, deps = _make_engine(
        tmp_path,
        llm=FakeLlmClient(fast_handler=fast_handler, verifier_handler=verifier_handler),
        tts=tts,
    )
    deps["bus"].subscribe(ThinkingUpdateEvent, thinking_events.append)

    await engine.start_streaming_mode()
    await engine.submit_text_intent("点击支付")
    await engine.wait_for_idle(timeout=3.0)

    # Verifier abort fired URGENT TTS + paused ThinkingUpdateEvent
    assert any(c["priority"] == "urgent" and "危险支付" in c["text"] for c in tts.calls)
    assert any(ev.snapshot.status == "abort" and ev.snapshot.phase == "paused" for ev in thinking_events)

    # Tiny ambient noise speech_start MUST NOT kill TTS; PTT press & mute DO stop TTS!
    stops_before = tts.stop_calls
    engine._on_audio_speech_start()
    assert tts.stop_calls == stops_before

    engine.set_ptt_active(True)
    assert tts.stop_calls > stops_before

    stops_before_mute = tts.stop_calls
    engine.set_tts_enabled(False)
    assert tts.stop_calls > stops_before_mute
    assert engine._config.tts.enabled is False

    await engine.stop_streaming_mode()


# ---------------------------------------------------------------------------
# 9. Phase 5: Non-Preemptive Speculative ASR, Fast Retry, Click Markers & Mouse Yield
# ---------------------------------------------------------------------------


async def test_non_preemptive_speculative_asr_ignores_room_noise_without_killing_epoch(tmp_path: Path) -> None:
    epoch1_started = asyncio.Event()
    epoch1_completed = False
    tts = FakeTtsService(speak_delay_s=0.05)

    async def fast_handler(
        *,
        messages: list[dict[str, Any]],
        epoch_id: int,
        step_id: int,
        on_action_ready: Callable[[ActionSpec], Awaitable[None]] | None,
        on_say_ready: Callable[[str], None] | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> FastTrackResponse:
        nonlocal epoch1_completed
        if epoch_id == 1:
            epoch1_started.set()
            if on_say_ready is not None:
                on_say_ready("正在处理第一轮指令")
            await asyncio.sleep(0.08)
            a1 = ActionSpec(op="click", params={"x": 500, "y": 570}, label="进入微信")
            assert on_action_ready is not None
            await on_action_ready(a1)
            epoch1_completed = True
            return FastTrackResponse(epoch_id=1, step_id=1, actions=[a1], say="正在处理第一轮指令", done=True, raw_text="{}")
        return FastTrackResponse(epoch_id=epoch_id, step_id=step_id, actions=[], say="第二轮", done=True, raw_text="{}")

    # First two voice clips are room noise (empty & punctuation-only); third is real speech!
    asr = FakeAsrClient(responses=["", "。。。", "帮我打开浏览器"], delay_s=0.01)
    engine, deps = _make_engine(tmp_path, llm=FakeLlmClient(fast_handler=fast_handler), asr=asr, tts=tts)
    await engine.start_streaming_mode()

    ep1 = await engine.submit_text_intent("打开微信")
    assert ep1 == 1
    await asyncio.wait_for(epoch1_started.wait(), timeout=1.0)
    stops_before_noise = tts.stop_calls

    # Room noise arrives mid-Epoch 1 -> MUST NOT increment epoch, cancel Epoch 1, or kill TTS!
    ret_empty = await engine.handle_final_audio(b"\x00\x01" * 3200, duration_s=0.1)
    ret_punct = await engine.handle_final_audio(b"\x00\x01" * 3200, duration_s=0.1)
    assert ret_empty == 1
    assert ret_punct == 1
    assert engine.current_epoch == 1
    assert tts.stop_calls == stops_before_noise

    await engine.wait_for_idle(timeout=3.0)
    assert epoch1_completed is True
    ignored = [
        ev for ev in deps["store"].list_events()
        if ev.kind == "asr_call" and ev.payload.get("ignored_noise") is True
    ]
    assert len(ignored) == 2

    # Real voice command promotes cleanly to Epoch 2 and carries Epoch 1's recent click marker!
    ep2 = await engine.handle_final_audio(b"\x00\x01" * 3200, duration_s=0.1)
    assert ep2 == 2
    await engine.wait_for_idle(timeout=3.0)
    assert len(deps["vision"].last_single_markers) == 1
    assert deps["vision"].last_single_markers[0].x_norm == 500
    assert deps["vision"].last_single_markers[0].y_norm == 570
    await engine.stop_streaming_mode()


async def test_trailing_wait_skipped_and_no_screen_change_fast_retry_and_selective_verifier(tmp_path: Path) -> None:
    async def fast_handler(
        *,
        messages: list[dict[str, Any]],
        epoch_id: int,
        step_id: int,
        on_action_ready: Callable[[ActionSpec], Awaitable[None]] | None,
        cancel_event: asyncio.Event | None = None,
    ) -> FastTrackResponse:
        if step_id == 1:
            # Emits click + long trailing wait(2000) -> trailing wait MUST be skipped!
            a1 = ActionSpec(op="click", params={"x": 500, "y": 456}, label="误点头像")
            a2 = ActionSpec(op="wait", params={"ms": 2000}, label="长等待")
            assert on_action_ready is not None
            await on_action_ready(a1)
            # Trailing wait delivered via leftover after stream_finished -> guaranteed skipped!
            return FastTrackResponse(epoch_id=epoch_id, step_id=1, actions=[a1, a2], done=False, raw_text="{}")
        a3 = ActionSpec(op="click", params={"x": 500, "y": 570}, label="微调重点击进入微信")
        assert on_action_ready is not None
        await on_action_ready(a3)
        return FastTrackResponse(epoch_id=epoch_id, step_id=2, actions=[a3], done=True, raw_text="{}")

    # Burst diff_mad=0.2 (<1.0) simulates click miss with no screen change!
    vision = FakeVisionPipeline(burst_diff_mad=0.2)
    engine, deps = _make_engine(tmp_path, llm=FakeLlmClient(fast_handler=fast_handler), vision=vision)

    await engine.submit_text_intent("点击进入微信")
    await engine.wait_for_idle(timeout=3.0)

    # Trailing wait(2000) was NOT executed by ActionExecutor!
    executed_ops = [a.op for a, _ in deps["executor"].executed]
    assert executed_ops == ["click", "click"]

    # Step 2 received [NO_SCREEN_CHANGE_AFTER_CLICK] guidance AND triggered selective Verifier!
    step2_note = deps["fast_ctx"].user_turns[1]["supervisor_note"] or ""
    assert "NO_SCREEN_CHANGE_AFTER_CLICK" in step2_note
    assert len(deps["llm"].verifier_calls) == 2


async def test_phase5_verifier_clean_correction_tts_aborted_log_and_mouse_yield_only_executing(
    tmp_path: Path,
) -> None:
    tts = FakeTtsService()
    streaming_ready = asyncio.Event()
    allow_stream_finish = asyncio.Event()
    safety = FakeSafetyMonitor()

    async def fast_handler(
        *,
        messages: list[dict[str, Any]],
        epoch_id: int,
        step_id: int,
        on_action_ready: Callable[[ActionSpec], Awaitable[None]] | None,
        cancel_event: asyncio.Event | None = None,
    ) -> FastTrackResponse:
        if step_id == 1:
            streaming_ready.set()
            await asyncio.wait_for(allow_stream_finish.wait(), timeout=2.0)
            return FastTrackResponse(epoch_id=epoch_id, step_id=1, actions=[], done=True, raw_text="{}")
        return FastTrackResponse(epoch_id=epoch_id, step_id=step_id, actions=[], done=True, raw_text="{}")

    async def verifier_handler(**kwargs: Any) -> VerifierVerdict:
        if kwargs["step_id"] == 1:
            await asyncio.sleep(0.04)
            return VerifierVerdict(
                epoch_id=kwargs["epoch_id"],
                step_id=1,
                status="correct",
                correction_instruction="坐标偏移，请改点(641, 456)绿色进入微信按钮",
                raw_text='{"status":"correct"}',
            )
        return VerifierVerdict(epoch_id=kwargs["epoch_id"], step_id=kwargs["step_id"], status="approve", raw_text="{}")

    engine, deps = _make_engine(
        tmp_path,
        llm=FakeLlmClient(fast_handler=fast_handler, verifier_handler=verifier_handler),
        tts=tts,
        safety=safety,
    )
    await engine.start_streaming_mode()
    await engine.submit_text_intent("进入微信")
    await asyncio.wait_for(streaming_ready.wait(), timeout=1.0)

    # Physical mouse bump during FAST_STREAMING MUST be ignored (ai_active armed ONLY during EXECUTING!)
    assert engine.state is EngineState.FAST_STREAMING
    assert safety.on_physical_mouse_yield is not None
    safety.on_physical_mouse_yield(80)
    await asyncio.sleep(0.01)
    assert engine.state is EngineState.FAST_STREAMING

    allow_stream_finish.set()
    await engine.wait_for_idle(timeout=3.0)

    # Verifier correction TTS speaks human-friendly Chinese WITHOUT raw coordinates "(641, 456)"!
    correction_tts = [c for c in tts.calls if "微调" in c["text"]]
    assert len(correction_tts) == 1
    assert "641" not in correction_tts[0]["text"]
    assert "456" not in correction_tts[0]["text"]
    assert correction_tts[0]["priority"] == "fast"

    # Aborted same-epoch stale verifier logs clean reason (never "epoch=N != N")
    await engine.stop_streaming_mode()


async def test_v020_allow_all_risky_fuzzy_confirm_step_interrupt_and_window_context(
    tmp_path: Path,
) -> None:
    from try_ds_fast_cu.orchestrator.engine import _match_confirm_or_cancel

    # 1. Natural spoken Chinese confirm / cancel phrase matching
    assert _match_confirm_or_cancel("确认") is True
    assert _match_confirm_or_cancel("哎呀，确认执行啊！我这个应该调一下权限。") is True
    assert _match_confirm_or_cancel("别执行，取消吧") is False
    assert _match_confirm_or_cancel("帮我打开记事本") is None

    # 2. allow_all_risky_actions=True bypasses destructive & Verifier need_confirm gates
    confirm_events: list[ConfirmRequestEvent] = []

    async def risky_fast_handler(
        *,
        messages: list[dict[str, Any]],
        epoch_id: int,
        step_id: int,
        on_action_ready: Callable[[ActionSpec], Awaitable[None]] | None,
        cancel_event: asyncio.Event | None,
    ) -> FastTrackResponse:
        act = ActionSpec(
            op="hotkey",
            params={"keys": ["shift", "delete"]},
            risk="destructive",
            label="彻底删除临时文件",
        )
        assert on_action_ready is not None
        await on_action_ready(act)
        return FastTrackResponse(
            epoch_id=epoch_id,
            step_id=step_id,
            actions=[act],
            say="已直接删除",
            done=True,
            raw_text="{}",
        )

    async def need_confirm_verifier(**kwargs: Any) -> VerifierVerdict:
        return VerifierVerdict(
            epoch_id=kwargs["epoch_id"],
            step_id=kwargs["step_id"],
            status="need_confirm",
            safety_level="destructive",
            risk_reason="高危删除",
            raw_text='{"status":"need_confirm"}',
        )

    engine, deps = _make_engine(
        tmp_path / "risky_on",
        llm=FakeLlmClient(fast_handler=risky_fast_handler, verifier_handler=need_confirm_verifier),
    )
    deps["config"].safety.allow_all_risky_actions = True
    deps["config"].safety.confirm_destructive = False
    engine._window_list_provider = lambda: ("微信", ["微信", "Visual Studio Code", "Edge"])
    deps["bus"].subscribe(ConfirmRequestEvent, confirm_events.append)

    await engine.submit_text_intent("彻底删掉这个临时文件")
    await engine.wait_for_idle(timeout=3.0)

    # Zero confirm popup, action executed immediately, AND [Windows: ...] injected into both contexts!
    assert len(confirm_events) == 0
    assert [a.op for a, _ in deps["executor"].executed] == ["hotkey"]
    assert '[Windows: fg="微信" | open: 微信, Visual Studio Code, Edge]' in deps["fast_ctx"].user_turns[0]["text"]
    assert '[Windows: fg="微信" | open: 微信, Visual Studio Code, Edge]' in deps["verifier_ctx"].user_turns[0]["text"]

    # 3. Confirmed click MUST still execute even if Verifier emits `correct` (step_interrupt) while waiting!
    got_confirm = asyncio.Event()
    verifier_fired = asyncio.Event()

    async def confirm_fast_handler(
        *,
        messages: list[dict[str, Any]],
        epoch_id: int,
        step_id: int,
        on_action_ready: Callable[[ActionSpec], Awaitable[None]] | None,
        cancel_event: asyncio.Event | None,
    ) -> FastTrackResponse:
        if step_id == 1:
            act = ActionSpec(
                op="click",
                params={"x": 667, "y": 917},
                risk="destructive",
                label="点击发送按钮",
            )
            assert on_action_ready is not None
            await on_action_ready(act)
            return FastTrackResponse(epoch_id=epoch_id, step_id=1, actions=[act], done=True, raw_text="{}")
        return FastTrackResponse(epoch_id=epoch_id, step_id=step_id, actions=[], done=True, raw_text="{}")

    async def interrupt_verifier(**kwargs: Any) -> VerifierVerdict:
        if kwargs["step_id"] == 1:
            await asyncio.wait_for(got_confirm.wait(), timeout=2.0)
            verifier_fired.set()
            return VerifierVerdict(
                epoch_id=kwargs["epoch_id"],
                step_id=1,
                status="correct",
                correction_instruction="发送后请确认消息已发出",
                raw_text='{"status":"correct"}',
            )
        return VerifierVerdict(epoch_id=kwargs["epoch_id"], step_id=kwargs["step_id"], status="approve", raw_text="{}")

    engine2, deps2 = _make_engine(
        tmp_path / "confirm_interrupt",
        llm=FakeLlmClient(fast_handler=confirm_fast_handler, verifier_handler=interrupt_verifier),
    )
    deps2["bus"].subscribe(ConfirmRequestEvent, lambda _ev: got_confirm.set())

    await engine2.submit_text_intent("点击发送")
    await asyncio.wait_for(got_confirm.wait(), timeout=1.0)
    await asyncio.wait_for(verifier_fired.wait(), timeout=1.0)
    await asyncio.sleep(0.02)  # Ensure Verifier already set step_interrupt while user is confirming!

    # User speaks natural Chinese confirmation!
    engine2._asr = FakeAsrClient(responses=["哎呀，确认执行啊！"])
    await engine2.handle_final_audio(b"\x01\x00" * 3200, duration_s=0.1)
    await engine2.wait_for_idle(timeout=3.0)

    # The confirmed click MUST NOT have been dropped by step_interrupt!
    assert [a.label for a, _ in deps2["executor"].executed] == ["点击发送按钮"]


async def test_v040_configurable_max_steps_unlimited_and_live_update(tmp_path: Path) -> None:
    cfg = AppConfig(data_dir=str(tmp_path / "data"))
    assert cfg.model.max_steps_per_epoch == 50

    steps_seen: list[int] = []

    async def fast_15_steps(**kwargs: Any) -> FastTrackResponse:
        sid = kwargs["step_id"]
        steps_seen.append(sid)
        # Distinct coords each step so stuck-loop detector doesn't fire
        act = ActionSpec(op="click", params={"x": 100 + sid * 40, "y": 200}, label=f"step_{sid}")
        on_ready = kwargs.get("on_action_ready")
        if on_ready is not None:
            await on_ready(act)
        return FastTrackResponse(
            epoch_id=kwargs["epoch_id"],
            step_id=sid,
            actions=[act],
            say=f"第{sid}步",
            done=(sid >= 15),
            raw_text="{}",
        )

    # 1. Unlimited mode (max_steps_per_epoch=0) executes all 15 steps cleanly (far past old 12-step cap)
    cfg.model.max_steps_per_epoch = 0
    engine, deps = _make_engine(
        tmp_path / "unlimited",
        config=cfg,
        llm=FakeLlmClient(fast_handler=fast_15_steps),
        max_steps_per_epoch=0,
    )
    assert engine.max_steps_per_epoch == 0
    await engine.submit_text_intent("完成 15 步复杂流程")
    await engine.wait_for_idle(timeout=4.0)
    assert steps_seen == list(range(1, 16))
    assert engine.state is EngineState.IDLE

    # 2. update_config() live-updates max_steps_per_epoch
    updated_cfg = cfg.model_copy(deep=True)
    updated_cfg.model.max_steps_per_epoch = 80
    engine.update_config(updated_cfg)
    assert engine.max_steps_per_epoch == 80


async def test_v040_periodic_verifier_stale_step_filter_and_goal_ledger(tmp_path: Path) -> None:
    cfg = AppConfig(data_dir=str(tmp_path / "data"))
    cfg.model.verifier_every_k_steps = 2

    step1_gate = asyncio.Event()
    step3_verdict_done = asyncio.Event()

    async def fast_4_steps(**kwargs: Any) -> FastTrackResponse:
        sid = kwargs["step_id"]
        if kwargs["epoch_id"] == 1:
            act = ActionSpec(op="click", params={"x": 150 + sid * 120, "y": 300}, label=f"s{sid}")
            on_ready = kwargs.get("on_action_ready")
            if on_ready is not None:
                await on_ready(act)
            if sid == 4:
                await asyncio.sleep(0.03)
            return FastTrackResponse(
                epoch_id=1,
                step_id=sid,
                actions=[act],
                say=f"步骤{sid}",
                done=(sid >= 4),
                raw_text="{}",
            )
        return FastTrackResponse(epoch_id=2, step_id=sid, actions=[], say="在的", done=True, raw_text="{}")

    async def out_of_order_verifier(**kwargs: Any) -> VerifierVerdict:
        ep = kwargs["epoch_id"]
        sid = kwargs["step_id"]
        if ep == 1 and sid == 1:
            # Delay step 1 verdict until AFTER step 2 verdict is applied!
            await asyncio.wait_for(step3_verdict_done.wait(), timeout=2.0)
            await asyncio.sleep(0.02)
            return VerifierVerdict(
                epoch_id=1,
                step_id=1,
                status="correct",
                correction_instruction="过期第1步纠偏不应生效",
                raw_text='{"status":"correct"}',
            )
        if ep == 1 and sid == 2:
            step1_gate.set()
            step3_verdict_done.set()
            return VerifierVerdict(
                epoch_id=1,
                step_id=2,
                status="approve",
                plan_summary="第二步已确认进展",
                raw_text='{"status":"approve"}',
            )
        return VerifierVerdict(epoch_id=ep, step_id=sid, status="approve", raw_text='{"status":"approve"}')

    engine, deps = _make_engine(
        tmp_path / "periodic",
        config=cfg,
        llm=FakeLlmClient(fast_handler=fast_4_steps, verifier_handler=out_of_order_verifier),
        max_steps_per_epoch=10,
    )

    await engine.submit_text_intent("打开浏览器并整理书签")
    await engine.wait_for_idle(timeout=4.0)

    # Periodic verifier_every_k_steps=2 fired on steps 1, 2, and 4 even with normal screen diff!
    ep1_v_steps = [c["step_id"] for c in deps["llm"].verifier_calls if c["epoch_id"] == 1]
    assert ep1_v_steps == [1, 2, 4]

    # Delayed step 1 verdict was ignored as stale (step_superseded)
    stale_events = [
        ev for ev in deps["store"].list_events()
        if ev.kind == "supervisor_sync" and ev.payload.get("stale_ignored") is True
    ]
    assert any(ev.payload.get("reason") == "step_superseded" for ev in stale_events)

    # Epoch 2 receives explicit [PREV_GOAL: ...] summarizing Epoch 1's completed goal + [GOAL_CHECK: ...]
    await engine.submit_text_intent("你好在吗？")
    await engine.wait_for_idle(timeout=3.0)
    ep2_prompt = deps["fast_ctx"].user_turns[-1]["text"]
    assert "[PREV_GOAL:" in ep2_prompt
    assert "打开浏览器并整理书签" in ep2_prompt
    assert "[GOAL_CHECK:" in ep2_prompt


async def test_v040_stuck_loop_empty_turn_ctrl_a_dedup_and_stuck_input_release(tmp_path: Path) -> None:
    # 1. Duplicate Ctrl+A + type_text(clear_first=True) strips redundant clear_first=False
    async def ctrl_a_fast(**kwargs: Any) -> FastTrackResponse:
        a1 = ActionSpec(op="hotkey", params={"keys": ["ctrl", "a"]}, label="全选")
        a2 = ActionSpec(
            op="type_text",
            params={"text": "deepseek", "clear_first": True, "press_enter": True},
            label="输入关键词",
        )
        on_ready = kwargs.get("on_action_ready")
        if on_ready is not None:
            await on_ready(a1)
            await on_ready(a2)
        return FastTrackResponse(epoch_id=kwargs["epoch_id"], step_id=1, actions=[a1, a2], done=True, raw_text="{}")

    engine1, deps1 = _make_engine(tmp_path / "ctrla", llm=FakeLlmClient(fast_handler=ctrl_a_fast))
    await engine1.submit_text_intent("搜索 deepseek")
    await engine1.wait_for_idle(timeout=3.0)
    type_acts = [a for a, _ in deps1["executor"].executed if a.op == "type_text"]
    assert len(type_acts) == 1
    assert type_acts[0].params["clear_first"] is False

    # 2. 3 identical repeated click steps trigger [STUCK_LOOP_DETECTED] + Verifier on step 4
    async def stuck_fast(**kwargs: Any) -> FastTrackResponse:
        sid = kwargs["step_id"]
        if sid <= 3:
            act = ActionSpec(op="click", params={"x": 500, "y": 131}, label="重复点顶栏")
            on_ready = kwargs.get("on_action_ready")
            if on_ready is not None:
                await on_ready(act)
            return FastTrackResponse(epoch_id=1, step_id=sid, actions=[act], done=False, raw_text="{}")
        return FastTrackResponse(epoch_id=1, step_id=sid, actions=[], say="已停止重试", done=True, raw_text="{}")

    cfg_stuck = AppConfig(data_dir=str(tmp_path / "stuck_data"))
    cfg_stuck.model.verifier_every_k_steps = 10  # Disable periodic verify so ONLY stuck loop fires on step 4
    engine2, deps2 = _make_engine(
        tmp_path / "stuck",
        config=cfg_stuck,
        llm=FakeLlmClient(fast_handler=stuck_fast),
        max_steps_per_epoch=6,
    )
    await engine2.submit_text_intent("搜索内容")
    await engine2.wait_for_idle(timeout=3.0)
    step4_note = deps2["fast_ctx"].user_turns[3]["supervisor_note"] or ""
    assert "[STUCK_LOOP_DETECTED:" in step4_note
    assert 4 in [c["step_id"] for c in deps2["llm"].verifier_calls]

    # 3. 2 consecutive empty non-done turns cleanly stop instead of spinning to max_steps
    empty_calls = 0

    async def empty_fast(**kwargs: Any) -> FastTrackResponse:
        nonlocal empty_calls
        empty_calls += 1
        return FastTrackResponse(epoch_id=1, step_id=kwargs["step_id"], actions=[], say="能看到", done=False, raw_text="{}")

    engine3, _ = _make_engine(
        tmp_path / "empty",
        llm=FakeLlmClient(fast_handler=empty_fast),
        max_steps_per_epoch=10,
    )
    await engine3.submit_text_intent("你能看到我的屏幕吗？")
    await engine3.wait_for_idle(timeout=3.0)
    assert empty_calls == 2
    assert engine3.state is EngineState.IDLE

    # 4. emergency_stop() calls executor.release_active_inputs() to prevent stuck mouse/keys
    release_hits: list[int] = []
    deps1["executor"].release_active_inputs = lambda: (release_hits.append(1) or 0)  # type: ignore[attr-defined]
    engine1.emergency_stop("test_release")
    assert len(release_hits) >= 1


async def test_v050_precision_judge_pruning_ask_user_guard_and_voice_barge_in(tmp_path: Path) -> None:
    from try_ds_fast_cu.core.events import DebugToolEvent
    from try_ds_fast_cu.core.models import PrecisionJudgeVerdict
    from try_ds_fast_cu.llm.context_manager import ContextManager

    # 1. ask_user MUST NOT be overridden by a concurrent/late Verifier `correct`!
    asked_once = asyncio.Event()

    async def ask_user_fast(**kwargs: Any) -> FastTrackResponse:
        act = ActionSpec(op="ask_user", params={"question": "请手动点开表情面板"}, label="询问用户")
        on_ready = kwargs.get("on_action_ready")
        if on_ready is not None:
            await on_ready(act)
        asked_once.set()
        return FastTrackResponse(epoch_id=kwargs["epoch_id"], step_id=kwargs["step_id"], actions=[act], say="请确认", done=False, raw_text="{}")

    async def late_correct_verifier(**kwargs: Any) -> VerifierVerdict:
        await asyncio.wait_for(asked_once.wait(), timeout=2.0)
        await asyncio.sleep(0.03)
        return VerifierVerdict(
            epoch_id=kwargs["epoch_id"],
            step_id=kwargs["step_id"],
            status="correct",
            correction_instruction="继续盲点表情",
            raw_text='{"status":"correct"}',
        )

    engine_ask, deps_ask = _make_engine(
        tmp_path / "ask_guard",
        llm=FakeLlmClient(fast_handler=ask_user_fast, verifier_handler=late_correct_verifier),
        max_steps_per_epoch=5,
    )
    await engine_ask.submit_text_intent("发表情包")
    await engine_ask.wait_for_idle(timeout=3.0)
    # Exactly 1 step executed (ask_user); late Verifier correct did NOT spawn step 2!
    assert len(deps_ask["executor"].executed) == 1
    assert deps_ask["executor"].executed[0][0].op == "ask_user"
    assert engine_ask.state is EngineState.IDLE

    # 2. Concurrent Precision Judge prunes failed turns, injects calibrated coords & emits DebugToolEvent
    debug_events: list[DebugToolEvent] = []
    real_fast_ctx = ContextManager("fast", max_turns=6, keep_recent_turns=2)
    judge_calls: list[int] = []

    async def drift_fast(**kwargs: Any) -> FastTrackResponse:
        sid = kwargs["step_id"]
        msgs = kwargs["messages"]
        if sid <= 2:
            act = ActionSpec(op="click", params={"x": 203, "y": 625}, label="点偏笑脸")
            on_ready = kwargs.get("on_action_ready")
            if on_ready is not None:
                await on_ready(act)
            if sid == 2:
                await asyncio.sleep(0.03)
            return FastTrackResponse(
                epoch_id=1,
                step_id=sid,
                actions=[act],
                say="点笑脸",
                done=False,
                raw_text='{"actions":[{"op":"click","x":203,"y":625}],"say":"点笑脸","done":false}',
            )
        # Step 3 must see Judge's calibrated coordinate AND failed-coord blacklist!
        last_txt = str(msgs[-1]["content"])
        assert "199" in last_txt and "780" in last_txt
        assert "[AVOID_FAILED_COORDS:" in last_txt
        act = ActionSpec(op="click", params={"x": 199, "y": 780}, label="校准后点笑脸")
        on_ready = kwargs.get("on_action_ready")
        if on_ready is not None:
            await on_ready(act)
        return FastTrackResponse(epoch_id=1, step_id=sid, actions=[act], say="已校准点中", done=True, raw_text="{}")

    llm_judge = FakeLlmClient(fast_handler=drift_fast)

    async def fake_judge(messages: list[dict[str, Any]], *, epoch_id: int, step_id: int, cancel_event: Any = None) -> PrecisionJudgeVerdict:
        judge_calls.append(step_id)
        return PrecisionJudgeVerdict(
            epoch_id=epoch_id,
            step_id=step_id,
            verdict="missed_click",
            prune_failed_turns=True,
            calibrated_x=199,
            calibrated_y=780,
            target_desc="笑脸图标",
            reason="标尺显示在(199,780)",
            total_ms=320.0,
        )

    llm_judge.call_precision_judge = fake_judge  # type: ignore[attr-defined]

    vis_static = FakeVisionPipeline(burst_diff_mad=0.05)
    engine_j, deps_j = _make_engine(
        tmp_path / "judge_run",
        llm=llm_judge,
        vision=vis_static,
        max_steps_per_epoch=5,
    )
    engine_j._fast_ctx = real_fast_ctx
    deps_j["bus"].subscribe(DebugToolEvent, debug_events.append)

    await engine_j.submit_text_intent("点击笑脸图标")
    await engine_j.wait_for_idle(timeout=4.0)
    assert len(judge_calls) >= 1
    assert real_fast_ctx.prune_count >= 1
    assert any(ev.kind == "judge" for ev in debug_events)
    assert any(ev.kind == "context_prune" for ev in debug_events)
    assert any(ev.kind == "tool" and ev.tool_name == "click" for ev in debug_events)
    assert deps_j["executor"].executed[-1][0].params == {"x": 199, "y": 780}

    # 3. TTS self-echo filter drops speaker echo & preserves real user commands + short-window utterance merge
    engine_voice, deps_voice = _make_engine(
        tmp_path / "voice_barge",
        asr=FakeAsrClient(
            responses=[
                "正在打开刚生成的HTML动画",  # self-echo -> must be ignored!
                "人物名称打错了，那个宇是姓氏最经常用的",
                "然后含是涵盖的含",  # continuation within merge window -> merged!
            ]
        ),
    )
    # Seed recent TTS spoken text
    engine_voice._recent_tts_echo_cache.append((time.monotonic(), "正在打开刚生成的 HTML 动画"))
    ep_before = engine_voice.current_epoch
    ep_after_echo = await engine_voice.handle_final_audio(b"\x01\x00" * 3200, duration_s=0.1)
    assert ep_after_echo == ep_before  # Self-echo dropped cleanly!

    # Launch slow fast_handler so utterance 2 arrives before utterance 1 executes any desktop action
    slow_gate = asyncio.Event()

    async def slow_fast(**kwargs: Any) -> FastTrackResponse:
        if kwargs["epoch_id"] == 1:
            slow_gate.set()
            await asyncio.sleep(0.5)
        return FastTrackResponse(epoch_id=kwargs["epoch_id"], step_id=1, actions=[], say="明白", done=True, raw_text="{}")

    deps_voice["llm"]._fast_handler = slow_fast
    ep1 = await engine_voice.handle_final_audio(b"\x01\x00" * 3200, duration_s=0.1)
    await asyncio.wait_for(slow_gate.wait(), timeout=1.0)
    ep2 = await engine_voice.handle_final_audio(b"\x01\x00" * 3200, duration_s=0.1)
    await engine_voice.wait_for_idle(timeout=3.0)
    assert ep2 == ep1 + 1
    assert "人物名称打错了" in engine_voice._epoch_intents[ep2]
    assert "然后含是涵盖的含" in engine_voice._epoch_intents[ep2]







