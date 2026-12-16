import asyncio
import base64
import io
import json
import os
import statistics
import time
from pathlib import Path
import httpx
from PIL import Image

API_KEY = os.environ["DEEPSEEK_API_KEY"]
HEADERS = {"Authorization": f"Bearer {API_KEY}"}
URL = "https://api.deepseek.com/v1/chat/completions"
ASSETS = Path("benchmarks/api_probe/assets")

FAST_SYSTEM_PROMPT = """You are the Fast-Track Desktop Executor for a real-time Windows voice-controlled computer-use assistant.
Rules:
1. Coordinates use normalized 0..1000 integers (0,0 = top-left, 1000,1000 = bottom-right).
2. Immediately output ALL safe actions executable on the CURRENT visible screen to advance the user's goal.
3. Supported action types: click, double_click, right_click, move, drag, scroll, type, hotkey, wait, focus_window, annotate_box, annotate_arrow, annotate_text, annotate_clear, done.
4. Output ONLY compact valid JSON: {"goal_status":"in_progress|done|need_confirm","summary":"...","actions":[...]}. No markdown."""

VERIFIER_SYSTEM_PROMPT = """You are the Background Verifier & Planner for a real-time Windows voice-controlled computer-use assistant.
You receive the same screenshot, user voice intent, and (optionally) the Fast-Track actions already dispatched.
Verify: (a) intent alignment & safety (no destructive clicks/purchases/deletions without confirmation),
(b) coordinate accuracy & UI edge cases (focus traps, IME, popups),
(c) multi-step plan & whether to continue, course-correct, or abort the fast loop.
Output compact JSON: {"verdict":"approve|correct|abort|wait_user","risk":"low|medium|high","reason":"...","correction_actions":[],"next_plan":"..."}."""


def load_b64_img(w=1280, h=720, q=75):
    im = Image.open(ASSETS / "desktop_step0_1920x1080.png").resize((w, h), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    im.convert("RGB").save(buf, format="JPEG", quality=q, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


async def run_stream_call(client: httpx.AsyncClient, payload: dict) -> dict:
    t0 = time.perf_counter()
    first_any_ms = None
    first_reason_ms = None
    first_content_ms = None
    reason_parts = []
    content_parts = []
    usage = None
    http_ver = None
    async with client.stream("POST", URL, headers=HEADERS, json=payload) as resp:
        http_ver = resp.http_version
        if resp.status_code != 200:
            err = await resp.aread()
            return {"status": resp.status_code, "error": err.decode("utf-8", "replace")[:300]}
        async for line in resp.aiter_lines():
            if not line.startswith("data: "):
                continue
            ds = line[6:].strip()
            if ds == "[DONE]":
                break
            ch = json.loads(ds)
            if ch.get("usage"):
                usage = ch["usage"]
            choices = ch.get("choices") or []
            if choices:
                delta = choices[0].get("delta") or {}
                rc = delta.get("reasoning_content")
                ct = delta.get("content")
                now = (time.perf_counter() - t0) * 1000
                if rc:
                    if first_any_ms is None:
                        first_any_ms = now
                    if first_reason_ms is None:
                        first_reason_ms = now
                    reason_parts.append(rc)
                if ct:
                    if first_any_ms is None:
                        first_any_ms = now
                    if first_content_ms is None:
                        first_content_ms = now
                    content_parts.append(ct)
    total_ms = (time.perf_counter() - t0) * 1000
    comp_toks = (usage or {}).get("completion_tokens", 0)
    reason_toks = ((usage or {}).get("completion_tokens_details") or {}).get("reasoning_tokens", 0)
    gen_start = first_any_ms if first_any_ms is not None else total_ms
    tps = round(comp_toks / max(0.001, (total_ms - gen_start) / 1000.0), 1) if comp_toks > 1 else 0.0
    return {
        "status": 200,
        "http_version": http_ver,
        "ttft_any_ms": round(first_any_ms, 1) if first_any_ms else None,
        "ttft_reason_ms": round(first_reason_ms, 1) if first_reason_ms else None,
        "ttft_content_ms": round(first_content_ms, 1) if first_content_ms else None,
        "total_ms": round(total_ms, 1),
        "prompt_tokens": (usage or {}).get("prompt_tokens"),
        "cache_hit": (usage or {}).get("prompt_cache_hit_tokens", 0),
        "cache_miss": (usage or {}).get("prompt_cache_miss_tokens", 0),
        "reasoning_tokens": reason_toks,
        "completion_tokens": comp_toks,
        "tps": tps,
        "content_preview": "".join(content_parts)[:220],
    }


async def main():
    img_url = load_b64_img(1280, 720, 75)
    results = {"conn_reuse": {}, "modes": {}, "parallel_dual_track": [], "cross_mode_cache": {}}

    # 1. Cold TCP+TLS vs Warm Keep-Alive (HTTP/2 vs HTTP/1.1)
    print("=== 1. Cold TCP+TLS vs Warm Keep-Alive (HTTP/2 vs HTTP/1.1) ===")
    tiny_payload = {
        "model": "deepseek-flash",
        "thinking": {"type": "disabled"},
        "messages": [{"role": "user", "content": "Reply with OK"}],
        "stream": True,
        "stream_options": {"include_usage": True},
        "max_tokens": 8,
    }
    cold_h2 = []
    for i in range(3):
        async with httpx.AsyncClient(http2=True, timeout=30.0) as c:
            r = await run_stream_call(c, tiny_payload)
            cold_h2.append(r["ttft_content_ms"])
    warm_h2 = []
    async with httpx.AsyncClient(http2=True, timeout=30.0) as c:
        await run_stream_call(c, tiny_payload)  # warm up
        for i in range(4):
            r = await run_stream_call(c, tiny_payload)
            warm_h2.append(r["ttft_content_ms"])
    warm_h1 = []
    async with httpx.AsyncClient(http2=False, timeout=30.0) as c:
        await run_stream_call(c, tiny_payload)  # warm up
        for i in range(4):
            r = await run_stream_call(c, tiny_payload)
            warm_h1.append(r["ttft_content_ms"])
    results["conn_reuse"] = {
        "cold_h2_ttft_ms": cold_h2,
        "cold_h2_median": round(statistics.median(cold_h2), 1),
        "warm_h2_ttft_ms": warm_h2,
        "warm_h2_median": round(statistics.median(warm_h2), 1),
        "warm_h1_ttft_ms": warm_h1,
        "warm_h1_median": round(statistics.median(warm_h1), 1),
        "savings_cold_vs_warm_h2_ms": round(statistics.median(cold_h2) - statistics.median(warm_h2), 1),
    }
    print("  Connection reuse:", json.dumps(results["conn_reuse"]))

    # 2. Fast Track vs Background Verifier Modes (3 trials each)
    print("\n=== 2. Realistic Computer-Use Modes (3 trials each, 1280x720 JPEG q=75) ===")
    async with httpx.AsyncClient(http2=True, timeout=90.0) as client:
        mode_defs = [
            (
                "fast_thinking_disabled",
                FAST_SYSTEM_PROMPT,
                "语音指令: '帮我搜索今天上海的天气，然后点搜索按钮'。请输出当前屏幕可直接执行的JSON动作序列。",
                {"model": "deepseek-flash", "thinking": {"type": "disabled"}, "temperature": 0.0, "max_tokens": 300},
            ),
            (
                "fast_effort_none",
                FAST_SYSTEM_PROMPT,
                "语音指令: '帮我搜索今天上海的天气，然后点搜索按钮'。请输出当前屏幕可直接执行的JSON动作序列。",
                {"model": "deepseek-flash", "reasoning_effort": "none", "temperature": 0.0, "max_tokens": 300},
            ),
            (
                "verifier_effort_low",
                VERIFIER_SYSTEM_PROMPT,
                "语音指令: '帮我搜索今天上海的天气，然后点搜索按钮'。Fast-Track拟执行: click(464,344) -> type('今天上海天气') -> click(698,344)。请核查安全性、坐标准确性及多步计划。",
                {"model": "deepseek-flash", "reasoning_effort": "low", "max_tokens": 2048},
            ),
            (
                "verifier_effort_medium",
                VERIFIER_SYSTEM_PROMPT,
                "语音指令: '帮我搜索今天上海的天气，然后点搜索按钮'。Fast-Track拟执行: click(464,344) -> type('今天上海天气') -> click(698,344)。请核查安全性、坐标准确性及多步计划。",
                {"model": "deepseek-flash", "reasoning_effort": "medium", "max_tokens": 2048},
            ),
            (
                "verifier_effort_high",
                VERIFIER_SYSTEM_PROMPT,
                "语音指令: '帮我搜索今天上海的天气，然后点搜索按钮'。Fast-Track拟执行: click(464,344) -> type('今天上海天气') -> click(698,344)。请核查安全性、坐标准确性及多步计划。",
                {"model": "deepseek-flash", "reasoning_effort": "high", "max_tokens": 2048},
            ),
        ]
        def fmt_ms(v):
            return f"{v:6.1f}" if isinstance(v, (int, float)) else "  None"

        for mode_name, sys_p, user_txt, extra in mode_defs:
            runs = []
            for trial in range(3):
                payload = {
                    **extra,
                    "stream": True,
                    "stream_options": {"include_usage": True},
                    "messages": [
                        {"role": "system", "content": sys_p},
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": f"[trial={mode_name}_{trial}] {user_txt}"},
                                {"type": "image_url", "image_url": {"url": img_url}},
                            ],
                        },
                    ],
                }
                r = await run_stream_call(client, payload)
                runs.append(r)
                if r.get("status") != 200:
                    print(f"  {mode_name:24s} t{trial}: ERROR {r}")
                else:
                    print(
                        f"  {mode_name:24s} t{trial}: ttft_any={fmt_ms(r['ttft_any_ms'])}ms | ttft_content={fmt_ms(r['ttft_content_ms'])}ms | "
                        f"tot={fmt_ms(r['total_ms'])}ms | r_tok={r['reasoning_tokens']:4d} c_tok={r['completion_tokens']:4d} | "
                        f"{r['tps']:5.1f} tok/s | hit={r['cache_hit']}"
                    )
            ok_runs = [x for x in runs if x.get("status") == 200]
            any_vals = [x["ttft_any_ms"] for x in ok_runs if x.get("ttft_any_ms") is not None]
            cnt_vals = [x["ttft_content_ms"] for x in ok_runs if x.get("ttft_content_ms") is not None]
            results["modes"][mode_name] = {
                "runs": runs,
                "median_ttft_any_ms": round(statistics.median(any_vals), 1) if any_vals else None,
                "median_ttft_content_ms": round(statistics.median(cnt_vals), 1) if cnt_vals else None,
                "median_total_ms": round(statistics.median(x["total_ms"] for x in ok_runs), 1) if ok_runs else None,
                "median_reasoning_tokens": round(statistics.median(x["reasoning_tokens"] for x in ok_runs), 1) if ok_runs else None,
                "median_tps": round(statistics.median(x["tps"] for x in ok_runs), 1) if ok_runs else None,
            }

        # 3. Parallel Concurrent Dual-Track over ONE persistent HTTP/2 AsyncClient
        print("\n=== 3. Parallel Dual-Track (Fast + Verifier fired simultaneously over 1 HTTP/2 conn) ===")
        for trial, v_effort in [(0, "low"), (1, "low"), (2, "medium"), (3, "medium")]:
            p_fast = {
                "model": "deepseek-flash",
                "thinking": {"type": "disabled"},
                "temperature": 0.0,
                "max_tokens": 300,
                "stream": True,
                "stream_options": {"include_usage": True},
                "messages": [
                    {"role": "system", "content": FAST_SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": f"[par={trial}] 语音指令: '帮我搜索今天上海的天气并点击百度一下'"},
                            {"type": "image_url", "image_url": {"url": img_url}},
                        ],
                    },
                ],
            }
            p_ver = {
                "model": "deepseek-flash",
                "reasoning_effort": v_effort,
                "max_tokens": 2048,
                "stream": True,
                "stream_options": {"include_usage": True},
                "messages": [
                    {"role": "system", "content": VERIFIER_SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": f"[par={trial}] 语音指令: '帮我搜索今天上海的天气并点击百度一下'。请并行审查安全性与后续步骤。"},
                            {"type": "image_url", "image_url": {"url": img_url}},
                        ],
                    },
                ],
            }
            t_wall0 = time.perf_counter()
            r_fast, r_ver = await asyncio.gather(
                run_stream_call(client, p_fast),
                run_stream_call(client, p_ver),
            )
            wall_ms = round((time.perf_counter() - t_wall0) * 1000, 1)
            entry = {"trial": trial, "verifier_effort": v_effort, "wall_ms": wall_ms, "fast": r_fast, "verifier": r_ver}
            results["parallel_dual_track"].append(entry)
            print(
                f"  par#{trial} ({v_effort:6s}) wall={wall_ms:6.1f}ms | "
                f"FAST ttft={fmt_ms(r_fast.get('ttft_content_ms'))}ms tot={fmt_ms(r_fast.get('total_ms'))}ms | "
                f"VER ttft_r={fmt_ms(r_ver.get('ttft_reason_ms'))}ms ttft_c={fmt_ms(r_ver.get('ttft_content_ms'))}ms tot={fmt_ms(r_ver.get('total_ms'))}ms r_tok={r_ver.get('reasoning_tokens')}"
            )

        # 4. Cross-Mode KV Cache Sharing Test: Identical messages (long static prefix + screenshot) sent to No-Think then Low-Think (and vice-versa)
        print("\n=== 4. Cross-Mode KV Cache Sharing (No-Think <-> Thinking with identical prefix+image) ===")
        shared_sys = FAST_SYSTEM_PROMPT + "\n" + ("Additional static tool documentation line for prefix padding. " * 25)
        shared_msgs = [
            {"role": "system", "content": shared_sys},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "[cross_cache_nonce_991] 语音指令: '搜索今天天气'"},
                    {"type": "image_url", "image_url": {"url": img_url}},
                ],
            },
        ]
        c1 = await run_stream_call(client, {"model": "deepseek-flash", "thinking": {"type": "disabled"}, "max_tokens": 64, "stream": True, "stream_options": {"include_usage": True}, "messages": shared_msgs})
        await asyncio.sleep(0.5)
        c2 = await run_stream_call(client, {"model": "deepseek-flash", "thinking": {"type": "disabled"}, "max_tokens": 64, "stream": True, "stream_options": {"include_usage": True}, "messages": shared_msgs})
        await asyncio.sleep(0.5)
        c3 = await run_stream_call(client, {"model": "deepseek-flash", "reasoning_effort": "low", "max_tokens": 256, "stream": True, "stream_options": {"include_usage": True}, "messages": shared_msgs})
        await asyncio.sleep(0.5)
        c4 = await run_stream_call(client, {"model": "deepseek-flash", "reasoning_effort": "medium", "max_tokens": 256, "stream": True, "stream_options": {"include_usage": True}, "messages": shared_msgs})
        results["cross_mode_cache"] = {"c1_nothink_cold": c1, "c2_nothink_warm": c2, "c3_lowthink_after_nothink": c3, "c4_medthink_after_lowthink": c4}
        for k, v in results["cross_mode_cache"].items():
            print(f"  {k:28s}: pt={v['prompt_tokens']} hit={v['cache_hit']} miss={v['cache_miss']} ttft_any={v['ttft_any_ms']}ms")

    with open("benchmarks/api_probe/out_03_dual_track.json", "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    asyncio.run(main())
