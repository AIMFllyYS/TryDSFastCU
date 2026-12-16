"""End-to-end latency squeeze audit:
1. Exact token breakdown of current FAST_TRACK_SYSTEM_PROMPT vs FAST_ACTION_JSON_SCHEMA vs Compact Prompt.
2. Adding optional `thought` field (actions-first vs thought-first) -> 1st-action ms & HUD quality.
3. 16:10 display squeeze: 1280x800 vs force_720p (1280x720) x JPEG q=65 vs q=75 (encode ms, tokens, TTFT, click error, OCR).
4. Adaptive burst probe interval (150ms vs 250ms) settle latency benchmark.
"""

from __future__ import annotations

import asyncio
import copy
import json
import math
import time
from pathlib import Path

import cv2
import numpy as np

from try_ds_fast_cu.core.config import AppConfig, VisionConfig, get_api_key
from try_ds_fast_cu.core.models import CapturedFrame, EncodedImage, MonitorSpec
from try_ds_fast_cu.llm import (
    ALL_ACTION_OPS,
    FAST_ACTION_JSON_SCHEMA,
    FAST_TRACK_SYSTEM_PROMPT,
    DeepSeekClient,
    IncrementalActionStreamParser,
)
from try_ds_fast_cu.vision.collage import encode_single_frame
from try_ds_fast_cu.vision.pipeline import VisionPipeline

OUT_DIR = Path("benchmarks/tts_probe")
OUT_DIR.mkdir(parents=True, exist_ok=True)

# Trimmed, high-density byte-constant system prompt preserving all 17 ops & safety/coord rules.
COMPACT_FAST_SYSTEM_PROMPT: str = """Windows Fast-Track Desktop Executor ("我用嘴说话, AI干活").
Coords: normalized integers 0..1000 (0,0 top-left, 1000,1000 bottom-right).
If both a burst collage and a standalone latest screen are attached, use collage ONLY for timeline context and ALWAYS compute coords from the latest standalone screen. Red/cyan pins show prior clicks.

Ops (strict enum):
- Mouse: click/double_click(x,y,button), move(x,y), drag(x,y,to_x,to_y,duration_ms), scroll(x,y,dx,dy; dy>0 up)
- Keys: type_text(text,clear_first,press_enter,method=auto|unicode|paste), hotkey(keys:[...]), key_press(key,repeat)
- Flow: focus_window(title), wait(ms), ask_user(question), done(summary)
- Overlay: annotate_box(x,y,w,h,color,ttl_ms,label), annotate_circle(x,y,rx,ry,color,ttl_ms,label), annotate_arrow(x,y,to_x,to_y,color,ttl_ms,label), annotate_callout(x,y,text,color,ttl_ms), annotate_clear

Rules:
1. Batch ALL safe consecutive actions executable on the current screen.
2. Put "actions" FIRST so Action #1 executes mid-stream.
3. Tag destructive/irreversible ops (delete, payment, send, shutdown, dangerous shell) with "risk":"destructive".
4. Obey [SUPERVISOR_HINT]/[SUPERVISOR_CORRECTION] notes immediately; avoid repeating [SPOKEN_TO_USER] verbatim.
5. Set "done":true only when visibly completed; else set "wait_hint_ms" (250-1200).
6. Keep "say" <=20 Chinese chars (spoken aloud) and "thought" <=28 Chinese chars (on-screen HUD)."""

# Schema with concise optional `thought` placed AFTER `actions` and `say`
SCHEMA_ACTIONS_FIRST_WITH_THOUGHT = copy.deepcopy(FAST_ACTION_JSON_SCHEMA)
SCHEMA_ACTIONS_FIRST_WITH_THOUGHT["schema"]["properties"] = {
    "actions": FAST_ACTION_JSON_SCHEMA["schema"]["properties"]["actions"],
    "say": {"type": "string"},
    "thought": {"type": "string"},
    "done": {"type": "boolean"},
    "confidence": {"type": "number"},
    "wait_hint_ms": {"type": "integer"},
}
SCHEMA_ACTIONS_FIRST_WITH_THOUGHT["schema"]["required"] = ["actions", "say", "thought", "done"]

# Negative control: `thought` placed FIRST before `actions` (to quantify exact 1st-action delay!)
SCHEMA_THOUGHT_FIRST = copy.deepcopy(SCHEMA_ACTIONS_FIRST_WITH_THOUGHT)
SCHEMA_THOUGHT_FIRST["schema"]["properties"] = {
    "thought": {"type": "string"},
    "say": {"type": "string"},
    "actions": FAST_ACTION_JSON_SCHEMA["schema"]["properties"]["actions"],
    "done": {"type": "boolean"},
    "confidence": {"type": "number"},
    "wait_hint_ms": {"type": "integer"},
}


def make_2560x1600_bgra() -> tuple[np.ndarray, dict]:
    """Synthetic 2560x1600 (16:10) BGRA desktop matching target laptop resolution with exact GT targets."""
    w, h = 2560, 1600
    bgr = np.full((h, w, 3), (44, 34, 26), dtype=np.uint8)
    # Taskbar
    cv2.rectangle(bgr, (0, 1528), (w, h), (28, 22, 18), -1)
    # Browser window
    cv2.rectangle(bgr, (220, 96), (2340, 1460), (249, 250, 252), -1)
    cv2.rectangle(bgr, (220, 96), (2340, 160), (226, 232, 240), -1)
    cv2.putText(bgr, "Chrome - DeepSeek Search Portal", (260, 140), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (40, 45, 55), 2)

    # Search input: x=[640..1680], y=[460..550] -> center (1160, 505) -> norm (453, 316)
    cv2.rectangle(bgr, (640, 460), (1680, 550), (255, 255, 255), -1)
    cv2.rectangle(bgr, (640, 460), (1680, 550), (235, 118, 42), 3)
    cv2.putText(bgr, "Type query here...", (670, 518), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (145, 150, 160), 2)

    # Search button: x=[1700..1920], y=[460..550] -> center (1810, 505) -> norm (707, 316)
    cv2.rectangle(bgr, (1700, 460), (1920, 550), (235, 110, 40), -1)
    cv2.putText(bgr, "SEARCH", (1740, 518), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2)

    # Dense small info text for OCR check
    cv2.putText(bgr, "Order ID: DS-2026-94821 | Room: B-304 | Status: READY", (640, 660), cv2.FONT_HERSHEY_SIMPLEX, 0.78, (50, 55, 65), 2)

    # Confirm button bottom-right: x=[1960..2260], y=[1280..1370] -> center (2110, 1325) -> norm (824, 828)
    cv2.rectangle(bgr, (1960, 1280), (2260, 1370), (88, 162, 34), -1)
    cv2.putText(bgr, "CONFIRM", (2025, 1338), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2)

    bgra = cv2.cvtColor(bgr, cv2.COLOR_BGR2BGRA)
    gt = {
        "search_input_norm": (round(1160 / w * 1000), round(505 / h * 1000)),
        "search_btn_norm": (round(1810 / w * 1000), round(505 / h * 1000)),
        "confirm_btn_norm": (round(2110 / w * 1000), round(1325 / h * 1000)),
        "order_id": "DS-2026-94821",
    }
    return bgra, gt


async def stream_raw_fast(
    client,
    *,
    system_prompt: str,
    user_text: str,
    img: EncodedImage | None,
    schema: dict | None,
) -> dict:
    if img is None:
        user_content: object = user_text
    else:
        user_content = [
            {"type": "image_url", "image_url": {"url": img.to_data_url()}},
            {"type": "text", "text": user_text},
        ]
    payload: dict = {
        "model": "deepseek-flash",
        "thinking": {"type": "disabled"},
        "temperature": 0.0,
        "max_tokens": 384,
        "stream": True,
        "stream_options": {"include_usage": True},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
    }
    if schema is not None:
        payload["response_format"] = {"type": "json_schema", "json_schema": schema}

    parser = IncrementalActionStreamParser()
    t0 = time.perf_counter()
    ttft_ms = None
    first_action_ms = None
    usage = None
    async with client.stream("POST", "/v1/chat/completions", json=payload) as resp:
        assert resp.status_code == 200, (resp.status_code, (await resp.aread()).decode("utf-8", "replace")[:300])
        async for line in resp.aiter_lines():
            if not line.startswith("data:"):
                continue
            ds = line[5:].strip()
            if ds == "[DONE]":
                break
            ch = json.loads(ds)
            if ch.get("usage"):
                usage = ch["usage"]
            choices = ch.get("choices") or []
            if not choices:
                continue
            delta = (choices[0].get("delta") or {}).get("content")
            if not delta:
                continue
            now = (time.perf_counter() - t0) * 1000.0
            if ttft_ms is None:
                ttft_ms = now
            acts = parser.feed(delta)
            if acts and first_action_ms is None:
                first_action_ms = (time.perf_counter() - t0) * 1000.0

    total_ms = (time.perf_counter() - t0) * 1000.0
    parsed = {}
    try:
        parsed = json.loads(parser.full_text)
    except Exception:
        pass
    return {
        "ttft_ms": round(ttft_ms or total_ms, 1),
        "first_action_ms": round(first_action_ms or total_ms, 1),
        "total_ms": round(total_ms, 1),
        "early_save_ms": round(total_ms - (first_action_ms or total_ms), 1),
        "usage": usage or {},
        "actions": [a.to_dict() for a in parser.actions],
        "say": parsed.get("say", ""),
        "thought": parsed.get("thought", ""),
        "raw": parser.full_text,
    }


class _SyntheticTransitionCapturer:
    """Deterministic in-memory capturer simulating a UI transition settling after N ms."""

    def __init__(self, frame_a: np.ndarray, frame_b: np.ndarray, change_at_s: float = 0.12) -> None:
        self._a = frame_a
        self._b = frame_b
        self._change_at_s = change_at_s
        self._t0 = time.perf_counter()
        self._spec = MonitorSpec(width=frame_a.shape[1], height=frame_a.shape[0], dpi_scale=1.5)

    def reset_clock(self) -> None:
        self._t0 = time.perf_counter()

    def get_monitor_spec(self) -> MonitorSpec:
        return self._spec

    def capture_bgra(self) -> np.ndarray:
        # Simulate real 21ms BitBlt capture time accurately? Keep real 0ms in-memory + note +21ms/probe
        if (time.perf_counter() - self._t0) >= self._change_at_s:
            return self._b
        return self._a

    def close(self) -> None:
        pass


async def bench_burst_intervals(bgra_a: np.ndarray) -> list[dict]:
    bgra_b = bgra_a.copy()
    cv2.rectangle(bgra_b, (640, 620), (1920, 1180), (245, 235, 220, 255), -1)
    cv2.putText(bgra_b, "RESULTS LOADED", (880, 900), cv2.FONT_HERSHEY_SIMPLEX, 2.0, (20, 90, 200, 255), 4)

    prev = CapturedFrame(timestamp_mono=time.perf_counter(), rel_time_s=0.0, bgra=bgra_a, width=2560, height=1600)
    rows = []
    print("\n=== 4. Adaptive Burst Probe Interval (150ms vs 250ms) ===")
    for scenario, change_at_s in [("fast_ui_120ms", 0.12), ("slow_page_450ms", 0.45), ("static_no_change", 9.9)]:
        for interval_ms in (150, 250):
            cap = _SyntheticTransitionCapturer(bgra_a, bgra_b, change_at_s=change_at_s)
            vcfg = VisionConfig(burst_probe_interval_ms=interval_ms, burst_max_window_ms=1800)
            pipe = VisionPipeline(vcfg, capturer=cap, read_cursor=False)
            cap.reset_clock()
            t0 = time.perf_counter()
            bundle, _latest = await pipe.capture_adaptive_burst(prev)
            dt = round((time.perf_counter() - t0) * 1000.0, 1)
            row = {
                "scenario": scenario,
                "interval_ms": interval_ms,
                "wall_ms": dt,
                "frames_sampled": bundle.frames_sampled,
                "frames_kept": bundle.frames_kept,
                "diff_mad": bundle.diff_mad,
                "has_collage": bundle.burst_collage is not None,
            }
            rows.append(row)
            print(
                f"  {scenario:17s} interval={interval_ms:3d}ms | wall={dt:6.1f}ms | "
                f"sampled={bundle.frames_sampled} kept={bundle.frames_kept} collage={bundle.burst_collage is not None}"
            )
    return rows


async def main() -> None:
    api_key = get_api_key()
    assert api_key, "DEEPSEEK_API_KEY missing"

    bgra_2k, gt = make_2560x1600_bgra()
    frame_2k = CapturedFrame(timestamp_mono=time.perf_counter(), rel_time_s=0.0, bgra=bgra_2k, width=2560, height=1600)
    results: dict = {"gt": gt, "prompt_schema_audit": [], "thought_ordering": [], "vision_squeeze": [], "burst_intervals": []}

    cfg = AppConfig()
    async with DeepSeekClient(cfg, api_key=api_key) as llm_client:
        await llm_client.warmup()
        hc = llm_client.http_client

        # 1. Prompt & Schema Token Breakdown (text-only vs with 1280x720 image)
        print("=== 1. System Prompt + Strict Schema Token Audit ===")
        enc_720 = encode_single_frame(frame_2k, force_720p=True, jpeg_quality=75, draw_cursor=False, draw_clicks=False)
        nonce = int(time.time())
        audit_cases = [
            ("current_prompt_no_schema", FAST_TRACK_SYSTEM_PROMPT, None, None),
            ("current_prompt_plus_schema", FAST_TRACK_SYSTEM_PROMPT, FAST_ACTION_JSON_SCHEMA, None),
            ("compact_prompt_no_schema", COMPACT_FAST_SYSTEM_PROMPT, None, None),
            ("compact_prompt_plus_schema", COMPACT_FAST_SYSTEM_PROMPT, FAST_ACTION_JSON_SCHEMA, None),
            ("compact_prompt_plus_thought_schema", COMPACT_FAST_SYSTEM_PROMPT, SCHEMA_ACTIONS_FIRST_WITH_THOUGHT, None),
        ]
        for label, sp, sch, im in audit_cases:
            r = await stream_raw_fast(
                hc,
                system_prompt=sp,
                user_text=f"[audit_{nonce}_{label}] Click SEARCH and confirm.",
                img=im,
                schema=sch,
            )
            pt = r["usage"].get("prompt_tokens", 0)
            row = {"label": label, "prompt_chars": len(sp), "prompt_tokens": pt, "ttft_ms": r["ttft_ms"]}
            results["prompt_schema_audit"].append(row)
            print(f"  {label:36s} | chars={len(sp):4d} | prompt_tokens={pt:4d} | TTFT={r['ttft_ms']:6.1f}ms")

        # 2. Actions-First vs Thought-First with Vision (1280x720 q=75)
        print("\n=== 2. Actions-First (+thought 3rd) vs Thought-First (1280x720 q=75) ===")
        user_cmd = (
            "用户说：'帮我先框出搜索框，点击搜索框输入上海天气并回车，再点 SEARCH 按钮'。"
            "请按 schema 输出完整动作，并给出简短 say 与 thought。"
        )
        for label, sp, sch in [
            ("current_prompt_current_schema", FAST_TRACK_SYSTEM_PROMPT, FAST_ACTION_JSON_SCHEMA),
            ("compact_actions_first_with_thought", COMPACT_FAST_SYSTEM_PROMPT, SCHEMA_ACTIONS_FIRST_WITH_THOUGHT),
            ("compact_thought_first_control", COMPACT_FAST_SYSTEM_PROMPT, SCHEMA_THOUGHT_FIRST),
        ]:
            # Run 2 trials (1st warms system prefix, 2nd measures warm prefix + unique user nonce!)
            for t in range(2):
                r = await stream_raw_fast(
                    hc,
                    system_prompt=sp,
                    user_text=f"[ord_{nonce}_{label}_t{t}] {user_cmd}",
                    img=enc_720,
                    schema=sch,
                )
                row = {
                    "label": label,
                    "trial": t,
                    "prompt_tokens": r["usage"].get("prompt_tokens"),
                    "hit_tokens": r["usage"].get("prompt_cache_hit_tokens", 0),
                    "comp_tokens": r["usage"].get("completion_tokens"),
                    "ttft_ms": r["ttft_ms"],
                    "first_action_ms": r["first_action_ms"],
                    "total_ms": r["total_ms"],
                    "early_save_ms": r["early_save_ms"],
                    "ops": [a["op"] for a in r["actions"]],
                    "say": r["say"],
                    "thought": r["thought"],
                }
                results["thought_ordering"].append(row)
                print(
                    f"  {label:35s} t{t} | pt={row['prompt_tokens']:4d} hit={row['hit_tokens']:4d} | "
                    f"TTFT={row['ttft_ms']:6.1f}ms | 1st_act={row['first_action_ms']:6.1f}ms | "
                    f"tot={row['total_ms']:6.1f}ms | save={row['early_save_ms']:5.1f}ms | "
                    f"thought='{row['thought'][:24]}'"
                )

        # 3. Vision Resolution & JPEG Quality Squeeze on 2560x1600 (16:10) Source
        print("\n=== 3. Vision Resolution & JPEG Quality Squeeze (2560x1600 16:10 source) ===")
        v_cases = [
            ("1280x800_q75", 1280, False, 75),
            ("1280x800_q65", 1280, False, 65),
            ("1280x720_force720p_q75", 1280, True, 75),
            ("1280x720_force720p_q65", 1280, True, 65),
            ("1024x640_q75", 1024, False, 75),
        ]
        # Measure text-only baseline with compact_prompt + thought schema
        r_base = await stream_raw_fast(
            hc,
            system_prompt=COMPACT_FAST_SYSTEM_PROMPT,
            user_text=f"[vs_{nonce}_base] Return click actions for SEARCH and CONFIRM buttons and read Order ID in thought.",
            img=None,
            schema=SCHEMA_ACTIONS_FIRST_WITH_THOUGHT,
        )
        base_pt = r_base["usage"].get("prompt_tokens", 0)
        for label, le, f720, q in v_cases:
            enc = encode_single_frame(
                frame_2k, long_edge=le, force_720p=f720, jpeg_quality=q, draw_cursor=False, draw_clicks=False
            )
            r = await stream_raw_fast(
                hc,
                system_prompt=COMPACT_FAST_SYSTEM_PROMPT,
                user_text=(
                    f"[vs_{nonce}_{label}] Emit 2 click actions: (1) SEARCH button (label='SEARCH'), "
                    "(2) CONFIRM button (label='CONFIRM'). Put the exact Order ID string from the screen inside 'thought'."
                ),
                img=enc,
                schema=SCHEMA_ACTIONS_FIRST_WITH_THOUGHT,
            )
            pt = r["usage"].get("prompt_tokens", 0)
            img_toks = pt - base_pt
            # Compute coordinate errors against GT
            err_search, err_confirm = None, None
            for act in r["actions"]:
                if act.get("op") != "click":
                    continue
                x, y = act.get("params", {}).get("x"), act.get("params", {}).get("y")
                lbl = (act.get("label") or "").upper()
                if x is not None and y is not None:
                    if "SEARCH" in lbl and err_search is None:
                        err_search = round(math.hypot(x - gt["search_btn_norm"][0], y - gt["search_btn_norm"][1]), 1)
                    elif "CONFIRM" in lbl and err_confirm is None:
                        err_confirm = round(math.hypot(x - gt["confirm_btn_norm"][0], y - gt["confirm_btn_norm"][1]), 1)
            ocr_ok = gt["order_id"] in (r["thought"] + " " + r["say"] + " " + r["raw"])
            row = {
                "label": label,
                "res": f"{enc.width}x{enc.height}",
                "jpeg_q": q,
                "kb": round(enc.size_kb, 1),
                "encode_ms": round(enc.encode_ms, 2),
                "prompt_tokens": pt,
                "est_image_tokens": img_toks,
                "hit_tokens": r["usage"].get("prompt_cache_hit_tokens", 0),
                "ttft_ms": r["ttft_ms"],
                "first_action_ms": r["first_action_ms"],
                "total_ms": r["total_ms"],
                "err_search_norm": err_search,
                "err_confirm_norm": err_confirm,
                "ocr_order_id_ok": ocr_ok,
            }
            results["vision_squeeze"].append(row)
            print(
                f"  {label:24s} ({enc.width}x{enc.height} q={q}) | {row['kb']:5.1f}KB | enc={row['encode_ms']:4.2f}ms | "
                f"img~{img_toks:3d}tok | hit={row['hit_tokens']:4d} | TTFT={row['ttft_ms']:5.1f}ms | "
                f"1st={row['first_action_ms']:5.1f}ms | errS={err_search} errC={err_confirm} | ocr={ocr_ok}"
            )

    # 4. Burst probe interval benchmark
    results["burst_intervals"] = await bench_burst_intervals(bgra_2k)

    out_path = OUT_DIR / "out_04_latency_squeeze.json"
    out_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved -> {out_path}")


if __name__ == "__main__":
    asyncio.run(main())
