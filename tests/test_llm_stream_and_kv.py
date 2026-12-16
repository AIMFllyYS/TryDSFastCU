"""Unit tests and opt-in live DeepSeek API tests for the `llm` subsystem."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import cv2
import httpx
import numpy as np
import pytest

from try_ds_fast_cu.core.config import AppConfig, get_api_key
from try_ds_fast_cu.core.interfaces import ContextManagerProtocol, LlmClientProtocol
from try_ds_fast_cu.core.models import (
    ActionSpec,
    CollageMode,
    EncodedImage,
    VisualTurnBundle,
)
from try_ds_fast_cu.llm import (
    ALL_ACTION_OPS,
    FAST_ACTION_JSON_SCHEMA,
    FAST_TRACK_SYSTEM_PROMPT,
    VERIFIER_SYSTEM_PROMPT,
    ContextManager,
    DeepSeekApiError,
    DeepSeekClient,
    IncrementalActionStreamParser,
    parse_verifier_verdict_json,
)


def _make_synthetic_jpeg(step: int = 0, width: int = 1280, height: int = 720) -> EncodedImage:
    """Create a crisp synthetic desktop-like JPEG in memory via OpenCV (zero desktop disturbance)."""
    img = np.full((height, width, 3), (38, 30, 24), dtype=np.uint8)
    # Simulated browser window
    cv2.rectangle(img, (120, 48), (1160, 660), (248, 248, 250), -1)
    cv2.rectangle(img, (120, 48), (1160, 88), (225, 230, 240), -1)
    # Search input box
    cv2.rectangle(img, (340, 220), (840, 268), (255, 255, 255), -1)
    cv2.rectangle(img, (340, 220), (840, 268), (230, 115, 50), 2)
    label = f"Step {step}: Search Box" if step == 0 else f"Step {step}: Weather 14C Sunny"
    cv2.putText(img, label, (356, 252), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (40, 40, 40), 2)
    # Blue search button
    cv2.rectangle(img, (856, 220), (980, 268), (235, 105, 45), -1)
    cv2.putText(img, "Search", (878, 252), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (255, 255, 255), 2)
    # Bottom confirm button (changes per step)
    if step % 2 == 0:
        cv2.rectangle(img, (940, 560), (1110, 610), (92, 158, 34), -1)
        cv2.putText(img, "Confirm", (970, 592), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    else:
        cv2.rectangle(img, (340, 320), (980, 460), (255, 244, 232), -1)
        cv2.putText(img, "Shanghai Today: 14C Sunny AQI 32", (365, 390), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (120, 50, 20), 2)

    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
    assert ok
    return EncodedImage(
        jpeg_bytes=buf.tobytes(),
        width=width,
        height=height,
        frame_count=1,
        grid_shape=(1, 1),
        timestamps_s=(step * 0.8,),
    )


class _ChunkedAsyncStream(httpx.AsyncByteStream):
    """Deterministic SSE byte stream yielding chunks with tiny awaits for cancellation tests."""

    def __init__(self, chunks: list[str]) -> None:
        self._chunks = [c.encode("utf-8") for c in chunks]

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for raw in self._chunks:
            yield raw
            await asyncio.sleep(0)


def _sse_line(payload: dict[str, Any] | str) -> str:
    if isinstance(payload, str):
        return f"data: {payload}\n\n"
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


# ---------------------------------------------------------------------------
# 1. Schema, Prompts & Protocol Conformance Tests
# ---------------------------------------------------------------------------


def test_schema_and_prompts_invariants() -> None:
    assert FAST_ACTION_JSON_SCHEMA["strict"] is True
    props = FAST_ACTION_JSON_SCHEMA["schema"]["properties"]
    # Strict key order: actions (1st) -> say (2nd) -> thought (3rd) -> done (4th)
    assert list(props.keys())[:4] == ["actions", "say", "thought", "done"]
    assert FAST_ACTION_JSON_SCHEMA["schema"]["required"] == ["actions", "say", "done"]
    assert FAST_ACTION_JSON_SCHEMA["schema"]["additionalProperties"] is False

    item_schema = props["actions"]["items"]
    assert item_schema["additionalProperties"] is False
    assert item_schema["required"] == ["op"]
    assert tuple(item_schema["properties"]["op"]["enum"]) == ALL_ACTION_OPS
    assert len(ALL_ACTION_OPS) == 17

    # Compact byte-constant prompts unifying strict [0..1000] coords, no long wait, & short thinking
    assert 600 < len(FAST_TRACK_SYSTEM_PROMPT) < 2200
    assert "[SPOKEN_TO_USER]" in FAST_TRACK_SYSTEM_PROMPT
    assert "[NO_SCREEN_CHANGE_AFTER_CLICK]" in FAST_TRACK_SYSTEM_PROMPT
    assert "wait > 200ms" in FAST_TRACK_SYSTEM_PROMPT
    assert '"thought"' in FAST_TRACK_SYSTEM_PROMPT
    assert "[0, 1000]" in FAST_TRACK_SYSTEM_PROMPT
    assert "[Windows:" in FAST_TRACK_SYSTEM_PROMPT
    assert "[0, 1000]" in VERIFIER_SYSTEM_PROMPT
    assert "<50 token" in VERIFIER_SYSTEM_PROMPT
    assert "NEVER write numeric" in VERIFIER_SYSTEM_PROMPT
    assert FAST_TRACK_SYSTEM_PROMPT != VERIFIER_SYSTEM_PROMPT


def test_v040_goal_summary_preserved_across_rollover_and_prompt_hygiene() -> None:
    # Prompt hygiene checks (anti-hallucination, Ctrl+A / clear_first guard, right-click guard)
    assert 600 < len(FAST_TRACK_SYSTEM_PROMPT) < 2200
    assert "[GOAL_CHECK]" in FAST_TRACK_SYSTEM_PROMPT
    assert "[PREV_GOAL]" in FAST_TRACK_SYSTEM_PROMPT
    assert "clear_first:false" in FAST_TRACK_SYSTEM_PROMPT
    assert "ask_user" in FAST_TRACK_SYSTEM_PROMPT
    assert "[STUCK_LOOP_DETECTED]" in FAST_TRACK_SYSTEM_PROMPT
    assert 'button:"right"' in FAST_TRACK_SYSTEM_PROMPT
    assert "GOAL ALIGNMENT" in VERIFIER_SYSTEM_PROMPT
    assert "Ctrl+A" in VERIFIER_SYSTEM_PROMPT

    # ContextManager preserves goal ledger verbatim across rollover compaction
    ctx = ContextManager("fast", max_turns=3, keep_recent_turns=1)
    ctx.set_goal_summary('E10活跃目标="整理本月报销单" (已确认: 已打开Excel) | 前序E9="在吗" [已完成]')
    for step in range(1, 5):
        ctx.append_user_turn(f"步骤 {step} 操作")
        ctx.append_assistant_turn(f'{{"actions":[],"say":"第{step}步","done":false}}')

    assert ctx.compaction_count >= 1
    msgs = ctx.build_messages()
    summary_msgs = [m for m in msgs if isinstance(m.get("content"), str) and "[PRIOR_CONTEXT_SUMMARY]" in m["content"]]
    assert len(summary_msgs) == 1
    assert "整理本月报销单" in summary_msgs[0]["content"]
    assert "已打开Excel" in summary_msgs[0]["content"]

    ctx.set_max_turns(8)
    assert ctx.needs_compaction is False
    ctx.reset()
    assert ctx.turn_count == 0
    assert ctx._goal_summary == ""


async def test_v050_modular_context_pruning_and_precision_judge_client() -> None:
    from try_ds_fast_cu.llm import (
        PRECISION_JUDGE_JSON_SCHEMA,
        PRECISION_JUDGE_SYSTEM_PROMPT,
        parse_precision_judge_json,
    )

    assert PRECISION_JUDGE_JSON_SCHEMA["strict"] is True
    assert "Zoom Calibration Grid" in PRECISION_JUDGE_SYSTEM_PROMPT
    assert 600 < len(FAST_TRACK_SYSTEM_PROMPT) < 2200
    assert "[JUDGE_CALIBRATED_TARGET]" in FAST_TRACK_SYSTEM_PROMPT
    assert "[AVOID_FAILED_COORDS]" in FAST_TRACK_SYSTEM_PROMPT

    # 1. Modular surgical pruning drops poisoned failed turns & builds failed_coords_summary
    ctx = ContextManager("fast", max_turns=6, keep_recent_turns=2)
    ctx.append_user_turn("E1 成功步", epoch_id=1, step_id=1)
    ctx.append_assistant_turn('{"actions":[{"op":"click","x":110,"y":510}],"say":"点中","done":true}')
    ctx.append_user_turn("E2 失败步1", epoch_id=2, step_id=1)
    ctx.append_assistant_turn('{"actions":[{"op":"click","x":203,"y":625}],"say":"点笑脸","done":false}')
    ctx.mark_last_turn_failed(clicked_xy=(203, 625))
    ctx.append_user_turn("E2 失败步2", epoch_id=2, step_id=2)
    ctx.append_assistant_turn('{"actions":[{"op":"click","x":203,"y":625}],"say":"再点笑脸","done":false}')
    ctx.mark_last_turn_failed(clicked_xy=(203, 625))

    pruned = ctx.prune_failed_turns(epoch_id=2)
    assert pruned == 2
    assert ctx.prune_count == 2
    assert ctx.turn_count == 1  # E1 kept, poisoned E2 clicks purged!
    assert "(203,625)x2" in ctx.failed_coords_summary
    msgs_after = ctx.build_messages()
    assert "203" not in json.dumps(msgs_after, ensure_ascii=False)

    # 2. Calibration image & extra_blocks attach cleanly on next turn
    cal_img = EncodedImage(jpeg_bytes=b"\xff\xd8\xff\xe0cal", width=768, height=480)
    pri_img = EncodedImage(jpeg_bytes=b"\xff\xd8\xff\xe0pri", width=1280, height=800)
    ctx.append_user_turn(
        "E2 校准步",
        primary_image=pri_img,
        calibration_image=cal_img,
        epoch_id=2,
        step_id=3,
        extra_blocks=["[REAL_CURSOR: norm=(203,625) shape=ARROW]", ctx.failed_coords_summary],
    )
    last_user = ctx.build_messages()[-1]["content"]
    assert isinstance(last_user, list)
    assert sum(1 for b in last_user if b.get("type") == "image_url") == 2
    assert "Zoom Calibration Grid" in last_user[-1]["text"]
    assert "[AVOID_FAILED_COORDS:" in last_user[-1]["text"]

    # 3. Parse + live-mock HTTP call_precision_judge (thinking=disabled + strict schema)
    parsed = parse_precision_judge_json(
        '{"verdict":"missed_click","prune_failed_turns":true,"calibrated_x":199,"calibrated_y":780,"target_desc":"笑脸图标","reason":"标尺显示在下方"}',
        epoch_id=2,
        step_id=3,
    )
    assert parsed.verdict == "missed_click"
    assert parsed.prune_failed_turns is True
    assert (parsed.calibrated_x, parsed.calibrated_y) == (199, 780)

    captured_payload: dict[str, Any] = {}

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        captured_payload.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "verdict": "missed_click",
                                    "prune_failed_turns": True,
                                    "calibrated_x": 199,
                                    "calibrated_y": 780,
                                    "target_desc": "笑脸图标",
                                    "reason": "光标偏上，笑脸在(199,780)",
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ],
                "usage": {"prompt_tokens": 900, "completion_tokens": 45},
            },
        )

    client = DeepSeekClient(
        AppConfig(),
        api_key="test-key-placeholder",
        transport=httpx.MockTransport(_mock_handler),
    )
    try:
        res = await client.call_precision_judge(
            [{"role": "system", "content": PRECISION_JUDGE_SYSTEM_PROMPT}, {"role": "user", "content": "check"}],
            epoch_id=2,
            step_id=3,
        )
        assert captured_payload["thinking"] == {"type": "disabled"}
        assert captured_payload["response_format"]["json_schema"]["name"] == "precision_grounding_verdict"
        assert res.verdict == "missed_click"
        assert (res.calibrated_x, res.calibrated_y) == (199, 780)
    finally:
        await client.aclose()


def test_protocol_conformance() -> None:
    cfg = AppConfig()
    ctx = ContextManager("fast")
    client = DeepSeekClient(cfg, api_key="test-key-placeholder")
    assert isinstance(ctx, ContextManagerProtocol)
    assert isinstance(client, LlmClientProtocol)
    # repr must never leak credential material
    assert "test-key-placeholder" not in repr(client)


# ---------------------------------------------------------------------------
# 2. IncrementalActionStreamParser Edge-Case Tests
# ---------------------------------------------------------------------------


def test_incremental_parser_one_char_chunks_utf8_quotes_braces() -> None:
    payload = {
        "actions": [
            {"op": "annotate_box", "x": 270, "y": 312, "w": 388, "h": 64, "label": "搜索框 {高亮}"},
            {"op": "click", "x": 464, "y": 344, "button": "left", "risk": "safe"},
            {
                "op": "type_text",
                "text": '上海 "天气" \\ {test} [1,2]',
                "press_enter": True,
                "method": "auto",
            },
            {"op": "hotkey", "keys": ["ctrl", "shift", "t"], "label": "恢复标签页"},
        ],
        "say": "已搜索今天上海天气",
        "done": False,
        "confidence": 0.96,
        "wait_hint_ms": 600,
    }
    raw = json.dumps(payload, ensure_ascii=False)
    parser = IncrementalActionStreamParser()

    emitted_at_pos: list[tuple[int, ActionSpec]] = []
    for idx, ch in enumerate(raw):
        ready = parser.feed(ch)
        for act in ready:
            emitted_at_pos.append((idx, act))

    assert parser.actions_complete is True
    assert parser.full_text == raw
    assert len(emitted_at_pos) == 4
    # Action #0 must be emitted well before the end of the JSON string
    assert emitted_at_pos[0][0] < len(raw) // 2
    assert emitted_at_pos[0][1].op == "annotate_box"
    assert emitted_at_pos[0][1].label == "搜索框 {高亮}"
    assert emitted_at_pos[0][1].index == 0
    assert emitted_at_pos[2][1].op == "type_text"
    assert emitted_at_pos[2][1].params["text"] == '上海 "天气" \\ {test} [1,2]'
    assert emitted_at_pos[3][1].params["keys"] == ["ctrl", "shift", "t"]
    assert emitted_at_pos[3][1].index == 3


def test_incremental_parser_empty_actions_and_reordered_keys_decoy() -> None:
    # Empty actions array
    p_empty = IncrementalActionStreamParser()
    out = p_empty.feed('{"actions": [], "say": "已完成", "done": true}')
    assert out == []
    assert p_empty.actions == []
    assert p_empty.actions_complete is True

    # Preceding key with a decoy string containing `"actions": [{"op":"click"}]`
    decoy_json = (
        '```json\n'
        '{"say": "ignored \\"actions\\": [{\\"op\\":\\"click\\"}]", '
        '"done": false, '
        '"meta": {"nested": [1, {"actions": [{"op": "wait"}]}]}, '
        '"actions": [{"op": "click", "x": 100, "y": 200}, {"op": "done", "summary": "ok"}]}\n'
        '```'
    )
    p_decoy = IncrementalActionStreamParser()
    found: list[ActionSpec] = []
    for i in range(0, len(decoy_json), 5):
        found.extend(p_decoy.feed(decoy_json[i : i + 5]))
    assert [a.op for a in found] == ["click", "done"]
    assert found[0].params == {"x": 100, "y": 200}
    assert found[1].params == {"summary": "ok"}


def test_incremental_parser_skips_corrupted_action_gracefully() -> None:
    parser = IncrementalActionStreamParser()
    found = parser.feed('{"actions":[{bad json},{"op":"wait","ms":250}],"say":"ok","done":false}')
    assert len(found) == 1
    assert found[0].op == "wait"
    assert found[0].params["ms"] == 250


def test_incremental_parser_midstream_say_and_thought_extraction() -> None:
    payload = {
        "actions": [
            {"op": "click", "x": 464, "y": 344, "label": "搜索框"},
            {"op": "type_text", "text": "上海天气", "press_enter": True},
        ],
        "say": '好，先帮你搜一下 "上海天气"！',
        "thought": "点搜索框输入上海天气并回车",
        "done": False,
        "confidence": 0.95,
        "wait_hint_ms": 450,
    }
    raw = json.dumps(payload, ensure_ascii=False)
    cb_says: list[str] = []
    parser = IncrementalActionStreamParser(on_say_ready=cb_says.append)

    say_pos: int | None = None
    thought_pos: int | None = None
    field_says: list[str] = []
    field_thoughts: list[str] = []

    for idx, ch in enumerate(raw):
        _acts, s, t = parser.feed_with_fields(ch)
        if s is not None:
            say_pos = idx
            field_says.append(s)
        if t is not None:
            thought_pos = idx
            field_thoughts.append(t)

    assert cb_says == ['好，先帮你搜一下 "上海天气"！']
    assert field_says == ['好，先帮你搜一下 "上海天气"！']
    assert field_thoughts == ["点搜索框输入上海天气并回车"]
    assert parser.extract_say() == '好，先帮你搜一下 "上海天气"！'
    assert parser.extract_thought() == "点搜索框输入上海天气并回车"
    assert say_pos is not None and thought_pos is not None
    # `say` MUST arrive strictly before `thought` and well before end-of-JSON!
    assert say_pos < thought_pos < len(raw) - 20


# ---------------------------------------------------------------------------
# 3. ContextManager Append-Only KV Cache Invariance Tests
# ---------------------------------------------------------------------------


def test_context_manager_strictly_append_only_prefix_across_5_turns() -> None:
    ctx = ContextManager("fast", collage_mode=CollageMode.HYBRID_DELTA_BURST, max_turns=6)
    prefix_snapshots: list[list[str]] = []

    for turn in range(1, 6):
        primary = _make_synthetic_jpeg(step=turn, width=1280, height=720)
        burst = (
            EncodedImage(
                jpeg_bytes=primary.jpeg_bytes + b"\x00",
                width=1536,
                height=864,
                frame_count=3,
                grid_shape=(1, 3),
                is_collage=True,
            )
            if turn >= 2
            else None
        )
        bundle = VisualTurnBundle(primary_frame=primary, burst_collage=burst)
        note = "[SUPERVISOR_HINT] Focus address bar first." if turn == 3 else None
        ctx.append_user_turn(f"Turn {turn} intent", bundle=bundle, supervisor_note=note)
        ctx.append_assistant_turn(json.dumps({"actions": [], "say": f"t{turn}", "done": False}))

        msgs = ctx.build_messages()
        serialized = [json.dumps(m, sort_keys=True, ensure_ascii=False) for m in msgs]

        # Every prior turn's serialized prefix MUST remain 100% byte-identical!
        for prior in prefix_snapshots:
            assert serialized[: len(prior)] == prior
        prefix_snapshots.append(serialized)

    assert ctx.turn_count == 5
    assert ctx.token_estimate > 3500
    assert ctx.needs_compaction is False

    # Turn 6 hits max_turns=6
    ctx.append_user_turn("Turn 6")
    assert ctx.needs_compaction is True

    # Reset clears turns while preserving byte-identical system message
    sys_before = ctx.build_messages()[0]
    ctx.reset()
    assert ctx.turn_count == 0
    assert ctx.build_messages() == [sys_before]


def test_context_manager_collage_modes_and_track_isolation() -> None:
    img_primary = _make_synthetic_jpeg(step=0, width=1280, height=720)
    img_collage = _make_synthetic_jpeg(step=1, width=1536, height=864)
    bundle = VisualTurnBundle(primary_frame=img_primary, burst_collage=img_collage)

    # SINGLE_DELTA_ONLY -> 1 image block only
    c_single = ContextManager("fast", collage_mode=CollageMode.SINGLE_DELTA_ONLY)
    c_single.append_user_turn("click search", bundle=bundle)
    blocks_single = c_single.build_messages()[1]["content"]
    assert sum(1 for b in blocks_single if b["type"] == "image_url") == 1

    # HYBRID_DELTA_BURST -> burst collage + primary standalone (2 image blocks)
    c_hybrid = ContextManager("fast", collage_mode=CollageMode.HYBRID_DELTA_BURST)
    c_hybrid.append_user_turn("click search", bundle=bundle, supervisor_note="Check popup first")
    blocks_hybrid = c_hybrid.build_messages()[1]["content"]
    assert sum(1 for b in blocks_hybrid if b["type"] == "image_url") == 2
    assert "[SUPERVISOR_HINT] Check popup first" in blocks_hybrid[-1]["text"]

    # CUMULATIVE_1_TO_9_APPEND deduplicates when primary == collage bytes
    dup_bundle = VisualTurnBundle(primary_frame=img_primary, burst_collage=img_primary)
    c_cum = ContextManager("verifier", collage_mode=CollageMode.CUMULATIVE_1_TO_9_APPEND)
    c_cum.append_user_turn("verify step", bundle=dup_bundle)
    blocks_cum = c_cum.build_messages()[1]["content"]
    assert sum(1 for b in blocks_cum if b["type"] == "image_url") == 1
    assert c_cum.track == "verifier"
    assert c_cum.build_messages()[0]["content"] == VERIFIER_SYSTEM_PROMPT


def test_context_manager_spoken_to_user_kv_cache_invariance() -> None:
    ctx = ContextManager("fast")
    img1 = _make_synthetic_jpeg(step=0, width=1280, height=720)
    img2 = _make_synthetic_jpeg(step=1, width=1280, height=720)

    ctx.append_user_turn("打开浏览器查天气", primary_image=img1)
    ctx.append_assistant_turn('{"actions":[],"say":"好，先打开浏览器","done":false}')
    snap_t1 = [json.dumps(m, sort_keys=True, ensure_ascii=False) for m in ctx.build_messages()]

    ctx.append_user_turn(
        "页面已打开",
        primary_image=img2,
        spoken_to_user='好，先打开浏览器\n"马上查天气"',
    )
    snap_t2 = [json.dumps(m, sort_keys=True, ensure_ascii=False) for m in ctx.build_messages()]
    # Prefix MUST stay 100% byte-identical for KV cache hits
    assert snap_t2[: len(snap_t1)] == snap_t1
    t2_text = ctx.build_messages()[-1]["content"][-1]["text"]
    assert """[SPOKEN_TO_USER: "好，先打开浏览器 '马上查天气'"]""" in t2_text

    # Pre-formatted marker is not double-wrapped
    ctx.append_user_turn("继续", spoken_to_user='[SPOKEN_TO_USER: "已完成"]')
    assert ctx.build_messages()[-1]["content"].endswith('[SPOKEN_TO_USER: "已完成"]')


def test_context_manager_rollover_compaction_caps_tokens_under_5000() -> None:
    ctx = ContextManager("fast", collage_mode=CollageMode.SINGLE_DELTA_ONLY, max_turns=6)
    img = _make_synthetic_jpeg(step=0, width=1280, height=800)

    for turn in range(1, 7):
        ctx.append_user_turn(f"步骤{turn}: 点击按钮", primary_image=img)
        ctx.append_assistant_turn(json.dumps({"actions": [], "say": f"步骤{turn}", "done": False}))

    assert ctx.turn_count == 6
    assert ctx.compaction_count == 0
    assert ctx.needs_compaction is True

    # Turn 7 triggers automatic rollover: keeps byte-constant system prompt + 1-line summary + recent 2 turns + Turn 7
    sys_before = ctx.build_messages()[0]
    ctx.append_user_turn("步骤7: 继续检查", primary_image=img)
    ctx.append_assistant_turn(json.dumps({"actions": [], "say": "步骤7", "done": False}))

    assert ctx.compaction_count == 1
    assert ctx.turn_count == 3  # 2 kept recent + 1 new
    assert ctx.token_estimate < 5000
    msgs = ctx.build_messages()
    assert msgs[0] == sys_before
    assert "[PRIOR_CONTEXT_SUMMARY]" in msgs[1]["content"]
    # Verify continued rollover across 12 turns never exceeds 5,000 estimated tokens
    for turn in range(8, 13):
        ctx.append_user_turn(f"步骤{turn}: 微调重试", primary_image=img)
        ctx.append_assistant_turn(json.dumps({"actions": [], "say": f"步骤{turn}", "done": False}))
        assert ctx.token_estimate < 5000
    assert ctx.compaction_count >= 2


async def test_client_dedicated_audio_pool_and_nonempty_transport_error() -> None:
    def fail_transport(_req: httpx.Request) -> httpx.Response:
        raise httpx.WriteTimeout("")

    cfg = AppConfig()
    async with DeepSeekClient(
        cfg,
        api_key="sk-initial-key",
        transport=httpx.MockTransport(fail_transport),
    ) as client:
        assert client.audio_http_client is not client.http_client
        assert client.audio_http_client.headers["Authorization"] == "Bearer sk-initial-key"

        # Live key propagation updates BOTH pools
        client.set_api_key("sk-updated-key")
        assert client.http_client.headers["Authorization"] == "Bearer sk-updated-key"
        assert client.audio_http_client.headers["Authorization"] == "Bearer sk-updated-key"

        # Live base_url update updates BOTH pools
        updated_cfg = cfg.model_copy(
            update={"model": cfg.model.model_copy(update={"base_url": "https://mirror.deepseek.local/"})}
        )
        client.update_config(updated_cfg)
        assert str(client.http_client.base_url).rstrip("/") == "https://mirror.deepseek.local"
        assert str(client.audio_http_client.base_url).rstrip("/") == "https://mirror.deepseek.local"

        # Empty-message transport exception MUST format cleanly with class name (never blank!)
        with pytest.raises(DeepSeekApiError) as exc_info:
            await client.warmup()
        assert "WriteTimeout" in str(exc_info.value)

    assert client.http_client.is_closed
    assert client.audio_http_client.is_closed


# ---------------------------------------------------------------------------
# 4. DeepSeekClient Mocked SSE, Cancellation & Guard Tests
# ---------------------------------------------------------------------------


async def test_client_warmup_and_error_redaction() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/v1/models"
        assert req.headers["Authorization"] == "Bearer sk-mock-secret-999"
        return httpx.Response(
            200,
            json={"object": "list", "data": [{"id": "deepseek-flash"}, {"id": "deepseek-v4-pro"}]},
        )

    cfg = AppConfig()
    async with DeepSeekClient(
        cfg, api_key="sk-mock-secret-999", transport=httpx.MockTransport(handler)
    ) as client:
        rtt = await client.warmup()
        assert rtt >= 0.0
        assert client.http_client.headers["Authorization"] == "Bearer sk-mock-secret-999"

    # 401 auth failure raises DeepSeekApiError without leaking key
    def handler_401(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={"error": {"message": "Authentication Fails", "request_id": "req_auth_1"}},
        )

    async with DeepSeekClient(
        cfg, api_key="sk-mock-secret-999", transport=httpx.MockTransport(handler_401)
    ) as client:
        with pytest.raises(DeepSeekApiError) as exc_info:
            await client.warmup()
        assert exc_info.value.status_code == 401
        assert "sk-mock-secret-999" not in str(exc_info.value)


async def test_client_stream_fast_track_mocked_sse_and_midstream_cancel() -> None:
    captured_body: dict[str, Any] = {}
    full_json = json.dumps(
        {
            "actions": [
                {"op": "annotate_box", "x": 340, "y": 220, "w": 500, "h": 48, "label": "搜索框"},
                {"op": "click", "x": 590, "y": 244, "button": "left"},
                {"op": "type_text", "text": "今天天气", "press_enter": True},
            ],
            "say": "正在搜索今天天气",
            "thought": "框选并点击搜索框输入天气",
            "done": False,
            "confidence": 0.94,
            "wait_hint_ms": 450,
        },
        ensure_ascii=False,
    )

    # Split JSON into 12-char SSE deltas + trailing usage chunk
    sse_chunks = [
        _sse_line({"choices": [{"delta": {"content": full_json[i : i + 12]}}]})
        for i in range(0, len(full_json), 12)
    ]
    sse_chunks.append(
        _sse_line(
            {
                "choices": [],
                "usage": {
                    "prompt_tokens": 1744,
                    "completion_tokens": 88,
                    "prompt_cache_hit_tokens": 1024,
                    "prompt_cache_miss_tokens": 720,
                },
            }
        )
    )
    sse_chunks.append(_sse_line("[DONE]"))

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal captured_body
        captured_body = json.loads(req.content.decode("utf-8"))
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_ChunkedAsyncStream(sse_chunks),
        )

    cfg = AppConfig()
    ctx = ContextManager("fast")
    ctx.append_user_turn("搜索今天天气", primary_image=_make_synthetic_jpeg(0))

    seen_actions: list[ActionSpec] = []
    seen_says: list[str] = []

    async def on_ready(act: ActionSpec) -> None:
        seen_actions.append(act)

    def on_say(text: str) -> None:
        seen_says.append(text)

    async with DeepSeekClient(cfg, api_key="sk-test", transport=httpx.MockTransport(handler)) as client:
        res = await client.stream_fast_track(
            ctx.build_messages(),
            epoch_id=7,
            step_id=2,
            on_action_ready=on_ready,
            on_say_ready=on_say,
        )

    assert captured_body["model"] == "deepseek-flash"
    assert captured_body["thinking"] == {"type": "disabled"}
    assert captured_body["temperature"] == 0.0
    assert captured_body["stream"] is True
    assert captured_body["stream_options"] == {"include_usage": True}
    assert captured_body["response_format"]["type"] == "json_schema"
    assert captured_body["response_format"]["json_schema"]["strict"] is True

    assert [a.op for a in seen_actions] == ["annotate_box", "click", "type_text"]
    assert seen_says == ["正在搜索今天天气"]
    assert [a.op for a in res.actions] == ["annotate_box", "click", "type_text"]
    assert res.epoch_id == 7 and res.step_id == 2
    assert res.say == "正在搜索今天天气"
    assert res.thought == "框选并点击搜索框输入天气"
    assert res.done is False
    assert res.confidence == pytest.approx(0.94)
    assert res.wait_hint_ms == 450
    assert res.ttft_ms > 0.0
    assert res.first_action_ms >= res.ttft_ms
    assert res.usage.prompt_cache_hit_tokens == 1024
    assert res.usage.cache_hit_ratio == pytest.approx(1024 / 1744)

    # Test mid-stream cancellation right after Action #0 arrives
    cancel_ev = asyncio.Event()
    cancelled_seen: list[ActionSpec] = []

    async def on_ready_cancel(act: ActionSpec) -> None:
        cancelled_seen.append(act)
        cancel_ev.set()

    async with DeepSeekClient(cfg, api_key="sk-test", transport=httpx.MockTransport(handler)) as client:
        res_cancel = await client.stream_fast_track(
            ctx.build_messages(),
            epoch_id=8,
            step_id=1,
            on_action_ready=on_ready_cancel,
            cancel_event=cancel_ev,
        )

    assert [a.op for a in cancelled_seen] == ["annotate_box"]
    assert len(res_cancel.actions) == 1


async def test_client_call_verifier_mocked_sse_and_resilient_parsing() -> None:
    captured_body: dict[str, Any] = {}
    verdict_json = json.dumps(
        {
            "status": "correct",
            "target_epoch": 3,
            "target_step": 1,
            "intent_understood": "搜索上海今天天气",
            "safety_level": "safe",
            "risk_reason": "",
            "plan_summary": "先关闭弹窗再点击搜索框",
            "correction_instruction": "按 Escape 关闭遮挡弹窗，然后重新点击 (590, 244)",
            "suggest_annotation": {"op": "annotate_circle", "x": 590, "y": 244, "rx": 35, "ry": 35},
        },
        ensure_ascii=False,
    )
    fenced = f"```json\n{verdict_json}\n```"
    sse_chunks = [
        _sse_line({"choices": [{"delta": {"reasoning_content": "Step 1: check modal. "}}]}),
        _sse_line({"choices": [{"delta": {"reasoning_content": "Step 2: safe click."}}]}),
        _sse_line({"choices": [{"delta": {"content": fenced[:45]}}]}),
        _sse_line({"choices": [{"delta": {"content": fenced[45:]}}]}),
        _sse_line(
            {
                "choices": [],
                "usage": {
                    "prompt_tokens": 1100,
                    "completion_tokens": 390,
                    "prompt_cache_hit_tokens": 768,
                    "prompt_cache_miss_tokens": 332,
                    "completion_tokens_details": {"reasoning_tokens": 310},
                },
            }
        ),
        _sse_line("[DONE]"),
    ]

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal captured_body
        captured_body = json.loads(req.content.decode("utf-8"))
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_ChunkedAsyncStream(sse_chunks),
        )

    cfg = AppConfig()
    vctx = ContextManager("verifier")
    vctx.append_user_turn("核查 Fast-Track 动作", primary_image=_make_synthetic_jpeg(0))

    reasoning_chunks: list[str] = []

    async def on_reason(rc: str) -> None:
        reasoning_chunks.append(rc)

    async with DeepSeekClient(cfg, api_key="sk-test", transport=httpx.MockTransport(handler)) as client:
        verdict = await client.call_verifier(
            vctx.build_messages(),
            epoch_id=3,
            step_id=1,
            on_reasoning_chunk=on_reason,
        )

    assert captured_body["model"] == "deepseek-flash"
    assert captured_body["thinking"] == {"type": "enabled"}
    assert captured_body["reasoning_effort"] == "low"
    assert captured_body["max_tokens"] >= 4096
    assert "temperature" not in captured_body  # Thinking calls MUST NOT send temperature

    assert "".join(reasoning_chunks) == "Step 1: check modal. Step 2: safe click."
    assert verdict.status == "correct"
    assert verdict.safety_level == "safe"
    assert "Escape" in verdict.correction_instruction
    assert verdict.suggest_annotation is not None
    assert verdict.suggest_annotation.op == "annotate_circle"
    assert verdict.usage.reasoning_tokens == 310
    assert verdict.usage.prompt_cache_hit_tokens == 768
    assert verdict.ttft_reason_ms > 0.0
    assert verdict.ttft_content_ms >= verdict.ttft_reason_ms

    # Resilient fallback on malformed/empty JSON
    fallback = parse_verifier_verdict_json("not valid json at all", epoch_id=9, step_id=4)
    assert fallback.status == "approve"
    assert fallback.safety_level == "safe"
    assert fallback.epoch_id == 9 and fallback.step_id == 4

    # Safety: non-annotation op inside suggest_annotation MUST be rejected (None)
    injected_click = json.dumps(
        {
            "status": "guide",
            "suggest_annotation": {"op": "click", "x": 500, "y": 500},
        }
    )
    sanitized = parse_verifier_verdict_json(injected_click, epoch_id=9, step_id=5)
    assert sanitized.status == "guide"
    assert sanitized.suggest_annotation is None


async def test_client_update_config_live_base_url_and_effort() -> None:
    seen_urls: list[str] = []
    seen_efforts: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_urls.append(str(req.url))
        body = json.loads(req.content.decode("utf-8"))
        seen_efforts.append(body["reasoning_effort"])
        chunks = [
            _sse_line({"choices": [{"delta": {"content": '{"status":"approve"}'}}]}),
            _sse_line("[DONE]"),
        ]
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_ChunkedAsyncStream(chunks),
        )

    cfg = AppConfig()
    vctx = ContextManager("verifier")
    vctx.append_user_turn("check")

    async with DeepSeekClient(cfg, api_key="sk-test", transport=httpx.MockTransport(handler)) as client:
        await client.call_verifier(vctx.build_messages(), epoch_id=1, step_id=1)

        updated = cfg.model_copy(
            update={
                "model": cfg.model.model_copy(
                    update={
                        "base_url": "https://proxy.deepseek.local/api/",
                        "verifier_effort": "medium",
                        "request_timeout_s": 90.0,
                    }
                )
            }
        )
        client.update_config(updated)
        assert str(client.http_client.base_url).rstrip("/") == "https://proxy.deepseek.local/api"
        assert client.http_client.timeout.read == 90.0

        await client.call_verifier(vctx.build_messages(), epoch_id=1, step_id=2)

    assert seen_efforts == ["low", "medium"]
    assert seen_urls[0].startswith("https://api.deepseek.com/")
    assert seen_urls[1] == "https://proxy.deepseek.local/api/v1/chat/completions"


async def test_client_hard_rejects_deepseek_v4_pro_on_vision_tracks() -> None:
    called = False

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={})

    cfg = AppConfig()
    # Bypass Pydantic validator intentionally to verify DeepSeekClient's own runtime guard
    object.__setattr__(cfg.model, "fast_model", "deepseek-v4-pro")
    object.__setattr__(cfg.model, "verifier_model", "deepseek-v4-pro")

    ctx = ContextManager("fast")
    ctx.append_user_turn("click", primary_image=_make_synthetic_jpeg(0))

    async with DeepSeekClient(cfg, api_key="sk-test", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError, match="deepseek-v4-pro"):
            await client.stream_fast_track(ctx.build_messages(), epoch_id=1, step_id=1)
        with pytest.raises(ValueError, match="deepseek-v4-pro"):
            await client.call_verifier(ctx.build_messages(), epoch_id=1, step_id=1)
    assert called is False


# ---------------------------------------------------------------------------
# 5. Opt-In Non-Intrusive Live DeepSeek API Integration Test
# ---------------------------------------------------------------------------


@pytest.mark.live_api
async def test_live_deepseek_warmup_dual_track_and_kv_cache() -> None:
    """100% network-only non-intrusive live test validating warmup, strict schema streaming,
    parallel Fast + Verifier execution, and 2-turn multimodal KV cache hits."""
    api_key = get_api_key()
    if not api_key:
        pytest.skip("DEEPSEEK_API_KEY not found in environment or .env")

    cfg = AppConfig()
    frame1 = _make_synthetic_jpeg(step=0, width=1280, height=720)
    frame2 = _make_synthetic_jpeg(step=1, width=1280, height=720)

    fast_ctx = ContextManager("fast", collage_mode=CollageMode.HYBRID_DELTA_BURST)
    verifier_ctx = ContextManager("verifier", collage_mode=CollageMode.HYBRID_DELTA_BURST)

    fast_ctx.append_user_turn(
        "用户语音指令：先用框高亮 Search Box，然后点击输入框输入 'Shanghai weather' 并回车。",
        primary_image=frame1,
    )
    verifier_ctx.append_user_turn(
        "用户语音指令：搜索 Shanghai weather。Fast-Track 正在准备点击搜索框并输入查询。请并行审查安全性与计划。",
        primary_image=frame1,
    )

    streamed_actions: list[ActionSpec] = []
    streamed_says: list[str] = []
    reason_chunks: list[str] = []

    async def on_action(act: ActionSpec) -> None:
        streamed_actions.append(act)

    def on_say(say_text: str) -> None:
        streamed_says.append(say_text)

    async def on_reason(rc: str) -> None:
        reason_chunks.append(rc)

    async with DeepSeekClient(cfg, api_key=api_key) as client:
        # 1. Warmup over HTTP/2
        warmup_ms = await client.warmup()
        assert warmup_ms > 0.0

        # 2. Parallel Fast-Track + Background Verifier over ONE persistent HTTP/2 client
        fast_t1, verdict_t1 = await asyncio.gather(
            client.stream_fast_track(
                fast_ctx.build_messages(),
                epoch_id=1,
                step_id=1,
                on_action_ready=on_action,
                on_say_ready=on_say,
            ),
            client.call_verifier(
                verifier_ctx.build_messages(),
                epoch_id=1,
                step_id=1,
                on_reasoning_chunk=on_reason,
            ),
        )

        assert len(streamed_actions) >= 1
        assert len(fast_t1.actions) == len(streamed_actions)
        assert all(a.op in ALL_ACTION_OPS for a in fast_t1.actions)
        assert fast_t1.ttft_ms > 0.0
        assert 0.0 < fast_t1.first_action_ms <= fast_t1.total_ms
        assert fast_t1.usage.prompt_tokens > 500
        assert fast_t1.usage.reasoning_tokens == 0
        if fast_t1.say.strip():
            assert streamed_says == [fast_t1.say]

        assert verdict_t1.status in ("approve", "guide", "correct", "abort", "need_confirm")
        assert verdict_t1.usage.reasoning_tokens > 0
        assert len("".join(reason_chunks)) > 0

        # 3. Turn 2 Append-Only KV Cache Hit + [SPOKEN_TO_USER] verification on Fast-Track
        fast_ctx.append_assistant_turn(fast_t1.raw_text)
        await asyncio.sleep(0.5)
        fast_ctx.append_user_turn(
            "动作已执行，已采集最新截图(T+0.8s)。页面已显示 'Shanghai Today: 14C Sunny AQI 32'，请确认任务是否完成。",
            primary_image=frame2,
            spoken_to_user=fast_t1.say or "好，我先帮你搜一下上海天气",
        )
        fast_t2 = await client.stream_fast_track(
            fast_ctx.build_messages(),
            epoch_id=1,
            step_id=2,
        )

        assert fast_t2.usage.prompt_tokens > fast_t1.usage.prompt_tokens
        assert fast_t2.usage.prompt_cache_hit_tokens > 0
        assert fast_t2.usage.prompt_cache_hit_tokens % 128 == 0

        print(
            f"\n[LIVE_API] warmup={warmup_ms:.1f}ms | "
            f"Fast T1: ttft={fast_t1.ttft_ms:.1f}ms 1st_act={fast_t1.first_action_ms:.1f}ms "
            f"tot={fast_t1.total_ms:.1f}ms ops={[a.op for a in fast_t1.actions]} "
            f"say={fast_t1.say!r} thought={fast_t1.thought!r} "
            f"pt={fast_t1.usage.prompt_tokens} hit={fast_t1.usage.prompt_cache_hit_tokens} | "
            f"Verifier T1: status={verdict_t1.status} ttft_r={verdict_t1.ttft_reason_ms:.1f}ms "
            f"ttft_c={verdict_t1.ttft_content_ms:.1f}ms tot={verdict_t1.total_ms:.1f}ms "
            f"r_tok={verdict_t1.usage.reasoning_tokens} | "
            f"Fast T2 KV: pt={fast_t2.usage.prompt_tokens} "
            f"hit={fast_t2.usage.prompt_cache_hit_tokens} ({fast_t2.usage.cache_hit_ratio*100:.1f}%) "
            f"miss={fast_t2.usage.prompt_cache_miss_tokens} ttft={fast_t2.ttft_ms:.1f}ms "
            f"thought={fast_t2.thought!r} done={fast_t2.done}"
        )
