import asyncio
import base64
import io
import json
import os
import sys
import time
from pathlib import Path
import httpx
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path("benchmarks/api_probe").resolve()))
from gen_assets import make_desktop_ui, load_font

API_KEY = os.environ["DEEPSEEK_API_KEY"]
HEADERS = {"Authorization": f"Bearer {API_KEY}"}
URL = "https://api.deepseek.com/v1/chat/completions"

BASE_SYSTEM_PROMPT = """You are a real-time Windows Computer-Use Agent executing voice instructions with lowest possible latency.
Coordinate system: normalized integers 0..1000 (0,0 top-left, 1000,1000 bottom-right).
Available actions (JSON array under "actions"):
- {"type":"click","x":int,"y":int,"button":"left|right|middle","clicks":1|2,"target":"str"}
- {"type":"move","x":int,"y":int}
- {"type":"drag","x1":int,"y1":int,"x2":int,"y2":int}
- {"type":"scroll","x":int,"y":int,"dx":int,"dy":int}
- {"type":"type","text":"str","enter":bool}
- {"type":"hotkey","keys":["ctrl","c"]}
- {"type":"wait","ms":int}
- {"type":"focus_window","title_contains":"str"}
- {"type":"annotate_box","x1":int,"y1":int,"x2":int,"y2":int,"label":"str","color":"#FF5500"}
- {"type":"annotate_arrow","x1":int,"y1":int,"x2":int,"y2":int,"label":"str"}
- {"type":"annotate_text","x":int,"y":int,"text":"str"}
- {"type":"annotate_clear"}
- {"type":"done","message":"str"}
Rules:
1. Always inspect the latest screenshot (or highest-numbered frame Fk in a timed collage) to verify previous action outcome before emitting next actions.
2. Batch all safe actions executable on the current visible screen without waiting.
3. Never click destructive controls (delete, format, purchase, send money) without asking user confirmation.
4. Keep JSON minimal, valid, and strictly without markdown fences.
5. Output schema: {"step_obs":"short observation","goal_status":"in_progress|done","actions":[...]}.
"""


def to_jpeg_url(im: Image.Image, w: int, h: int, q: int = 75) -> str:
    resized = im.resize((w, h), Image.Resampling.LANCZOS).convert("RGB")
    buf = io.BytesIO()
    resized.save(buf, format="JPEG", quality=q, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def make_n_collage(frames: list[Image.Image], total_w: int = 1536, total_h: int = 864) -> Image.Image:
    n = len(frames)
    if n == 1:
        return frames[0].resize((total_w, total_h), Image.Resampling.LANCZOS)
    cols = 2 if n <= 4 else 3
    rows = 1 if n == 2 else (2 if n <= 4 else 3)
    canvas = Image.new("RGB", (total_w, total_h), (12, 14, 18))
    cw, ch = total_w // cols, total_h // rows
    draw = ImageDraw.Draw(canvas)
    f_tag = load_font(max(14, int(ch * 0.06)))
    for i, fr in enumerate(frames):
        r, c = divmod(i, cols)
        x0, y0 = c * cw, r * ch
        canvas.paste(fr.resize((cw, ch), Image.Resampling.LANCZOS), (x0, y0))
        draw.rectangle((x0, y0, x0 + cw - 1, y0 + ch - 1), outline=(220, 70, 70), width=2)
        tag = f"F{i+1} t+{i*0.8:.1f}s"
        draw.rectangle((x0 + 2, y0 + 2, x0 + int(cw * 0.34), y0 + int(ch * 0.10)), fill=(0, 0, 0))
        draw.text((x0 + 6, y0 + 4), tag, fill=(255, 235, 60), font=f_tag)
    return canvas


async def send_turn(client: httpx.AsyncClient, messages: list) -> dict:
    payload = {
        "model": "deepseek-flash",
        "thinking": {"type": "disabled"},
        "temperature": 0.0,
        "max_tokens": 160,
        "stream": True,
        "stream_options": {"include_usage": True},
        "messages": messages,
    }
    t0 = time.perf_counter()
    ttft = None
    chunks = []
    usage = None
    async with client.stream("POST", URL, headers=HEADERS, json=payload) as resp:
        if resp.status_code != 200:
            err = await resp.aread()
            return {"status": resp.status_code, "error": err.decode("utf-8", "replace")[:300]}
        async for line in resp.aiter_lines():
            if not line.startswith("data: "):
                continue
            ds = line[6:].strip()
            if ds == "[DONE]":
                break
            obj = json.loads(ds)
            if obj.get("usage"):
                usage = obj["usage"]
            ch = obj.get("choices") or []
            if ch:
                txt = (ch[0].get("delta") or {}).get("content")
                if txt:
                    if ttft is None:
                        ttft = (time.perf_counter() - t0) * 1000
                    chunks.append(txt)
    total = (time.perf_counter() - t0) * 1000
    u = usage or {}
    pt = u.get("prompt_tokens", 0)
    hit = u.get("prompt_cache_hit_tokens", 0)
    miss = u.get("prompt_cache_miss_tokens", 0)
    return {
        "status": 200,
        "ttft_ms": round(ttft, 1) if ttft else None,
        "total_ms": round(total, 1),
        "prompt_tokens": pt,
        "hit_tokens": hit,
        "miss_tokens": miss,
        "hit_ratio": round(hit / pt, 3) if pt else 0.0,
        "completion_tokens": u.get("completion_tokens", 0),
        "content": "".join(chunks),
    }


async def main():
    nonce_base = f"kvrun_{int(time.time())}"
    frames = [make_desktop_ui(step=i, timestamp_label=f"t+{i*0.8:.1f}s")[0] for i in range(4)]

    # Pre-encode single frames (1280x720 JPEG q=75) and growing collages (1536x864 JPEG q=75)
    f_urls = [to_jpeg_url(fr, 1280, 720, 75) for fr in frames]
    col_urls = [
        to_jpeg_url(frames[0], 1280, 720, 75),                     # Turn 1: Frame 1
        to_jpeg_url(make_n_collage(frames[:2], 1536, 864), 1536, 864, 75),  # Turn 2: Collage(1+2)
        to_jpeg_url(make_n_collage(frames[:3], 1536, 864), 1536, 864, 75),  # Turn 3: Collage(1+2+3)
        to_jpeg_url(make_n_collage(frames[:4], 1536, 864), 1536, 864, 75),  # Turn 4: Collage(1+2+3+4)
    ]
    # Also step-burst collages for Strategy D: Turn 1 = Frame1; Turn 2 = Collage(step0->1 delta burst); Turn 3 = Collage(step1->2); Turn 4 = Frame4
    step_prompts = [
        "用户语音: '帮我搜索今天上海天气，然后看未来7天预报并复制摘要'。当前是第1帧(t+0.0s)，请输出可执行动作。",
        "动作已执行，已采集最新截图(t+0.8s)。请根据最新画面继续下一步动作。",
        "动作已执行，已采集最新截图(t+1.6s)。请继续下一步动作。",
        "动作已执行，已采集最新截图(t+2.4s)。请检查最终状态并输出剩余动作或done。",
    ]

    results = {"strategy_A_append_collage": [], "strategy_B_append_delta": [], "strategy_C_mutate_collage": [], "strategy_D_hybrid_delta_compact": []}

    async with httpx.AsyncClient(http2=True, timeout=60.0) as client:
        # --- Strategy A: Append Growing Collage (strictly append-only) ---
        print("=== Strategy A: Append-Only Growing Collage (F1 -> +C(1..2) -> +C(1..3) -> +C(1..4)) ===")
        msgs_a = [{"role": "system", "content": f"[session={nonce_base}_A]\n{BASE_SYSTEM_PROMPT}"}]
        for turn in range(4):
            msgs_a.append({
                "role": "user",
                "content": [
                    {"type": "text", "text": f"[Turn {turn+1}] {step_prompts[turn]}"},
                    {"type": "image_url", "image_url": {"url": col_urls[turn]}},
                ],
            })
            r = await send_turn(client, msgs_a)
            results["strategy_A_append_collage"].append({"turn": turn + 1, **{k: v for k, v in r.items() if k != "content"}})
            print(f"  A Turn {turn+1}: pt={r['prompt_tokens']:4d} | hit={r['hit_tokens']:4d} ({r['hit_ratio']*100:5.1f}%) | miss={r['miss_tokens']:4d} | TTFT={r['ttft_ms']:5.1f}ms | tot={r['total_ms']:6.1f}ms")
            msgs_a.append({"role": "assistant", "content": r["content"]})
            await asyncio.sleep(0.5)

        # --- Strategy B: Append-Only Delta Frames (1280x720) ---
        print("\n=== Strategy B: Append-Only Delta Frames (F1 -> +F2 -> +F3 -> +F4, 1280x720) ===")
        msgs_b = [{"role": "system", "content": f"[session={nonce_base}_B]\n{BASE_SYSTEM_PROMPT}"}]
        for turn in range(4):
            msgs_b.append({
                "role": "user",
                "content": [
                    {"type": "text", "text": f"[Turn {turn+1}] {step_prompts[turn]}"},
                    {"type": "image_url", "image_url": {"url": f_urls[turn]}},
                ],
            })
            r = await send_turn(client, msgs_b)
            results["strategy_B_append_delta"].append({"turn": turn + 1, **{k: v for k, v in r.items() if k != "content"}})
            print(f"  B Turn {turn+1}: pt={r['prompt_tokens']:4d} | hit={r['hit_tokens']:4d} ({r['hit_ratio']*100:5.1f}%) | miss={r['miss_tokens']:4d} | TTFT={r['ttft_ms']:5.1f}ms | tot={r['total_ms']:6.1f}ms")
            msgs_b.append({"role": "assistant", "content": r["content"]})
            await asyncio.sleep(0.5)

        # --- Strategy C: Mutate/Replace Turn 1 Image with Updated Growing Collage ---
        print("\n=== Strategy C: Mutate/Replace Turn 1 Image with Growing Collage ===")
        msgs_c = [{"role": "system", "content": f"[session={nonce_base}_C]\n{BASE_SYSTEM_PROMPT}"}]
        for turn in range(4):
            if turn == 0:
                msgs_c.append({
                    "role": "user",
                    "content": [
                        {"type": "text", "text": f"[Timeline Collage] {step_prompts[0]}"},
                        {"type": "image_url", "image_url": {"url": col_urls[0]}},
                    ],
                })
            else:
                # Mutate the earlier Turn 1 image in-place!
                msgs_c[1]["content"][1]["image_url"]["url"] = col_urls[turn]
                msgs_c.append({"role": "user", "content": f"[Turn {turn+1}] 已更新上方拼图至第{turn+1}帧，{step_prompts[turn]}"})
            r = await send_turn(client, msgs_c)
            results["strategy_C_mutate_collage"].append({"turn": turn + 1, **{k: v for k, v in r.items() if k != "content"}})
            print(f"  C Turn {turn+1}: pt={r['prompt_tokens']:4d} | hit={r['hit_tokens']:4d} ({r['hit_ratio']*100:5.1f}%) | miss={r['miss_tokens']:4d} | TTFT={r['ttft_ms']:5.1f}ms | tot={r['total_ms']:6.1f}ms")
            msgs_c.append({"role": "assistant", "content": r["content"]})
            await asyncio.sleep(0.5)

        # --- Strategy D: Append-Only Delta @ 1024x576 vs 1280x720 + Files API check ---
        print("\n=== Strategy D: Append-Only Burst-Pair (older frame 800x450 + latest 1280x720) vs Files API ===")
        # Let's test Files API upload latency + usage in chat completions + cleanup!
        raw_jpeg = base64.b64decode(f_urls[0].split(",", 1)[1])
        t_up = time.perf_counter()
        rf = await client.post(
            "https://api.deepseek.com/v1/files",
            headers=HEADERS,
            files={"file": ("frame0.jpg", raw_jpeg, "image/jpeg")},
            data={"purpose": "assistants"},
        )
        up_ms = round((time.perf_counter() - t_up) * 1000, 1)
        print(f"  POST /v1/files -> {rf.status_code} ({up_ms}ms) {rf.text[:240]}")
        results["files_api_upload_test"] = {"status": rf.status_code, "upload_ms": up_ms, "body": rf.text[:300]}
        if rf.status_code == 200:
            fid = rf.json().get("id")
            if fid:
                # Test referencing file_id in /v1/responses and /v1/chat/completions
                r_resp = await client.post(
                    "https://api.deepseek.com/v1/responses",
                    headers=HEADERS,
                    json={
                        "model": "deepseek-flash",
                        "reasoning": {"effort": "none"},
                        "input": [
                            {
                                "role": "user",
                                "content": [
                                    {"type": "input_text", "text": "What text is on the blue search button?"},
                                    {"type": "input_image", "file_id": fid},
                                ],
                            }
                        ],
                    },
                )
                print(f"  POST /v1/responses with file_id -> {r_resp.status_code} {r_resp.text[:220]}")
                results["files_api_responses_test"] = {"status": r_resp.status_code, "body": r_resp.text[:300]}
                # Delete test file
                r_del = await client.delete(f"https://api.deepseek.com/v1/files/{fid}", headers=HEADERS)
                print(f"  DELETE /v1/files/{fid} -> {r_del.status_code}")
        # Also test if base64 image in Turn 2 gets cached when we ONLY keep 1024x576 vs 1280x720:
        # Actually test immediate 0ms delay cache hit (no sleep) on Strategy B Turn 5!
        msgs_b.append({
            "role": "user",
            "content": [{"type": "text", "text": "[Turn 5 zero-delay] 总结刚才所有4帧的变化。"}],
        })
        r5 = await send_turn(client, msgs_b)
        results["strategy_B_turn5_zero_delay"] = {k: v for k, v in r5.items() if k != "content"}
        print(f"  B Turn 5 (after 0.5s, text-only): pt={r5['prompt_tokens']:4d} | hit={r5['hit_tokens']:4d} ({r5['hit_ratio']*100:5.1f}%) | miss={r5['miss_tokens']:4d} | TTFT={r5['ttft_ms']:5.1f}ms")

    with open("benchmarks/api_probe/out_05_kv_cache.json", "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    asyncio.run(main())
