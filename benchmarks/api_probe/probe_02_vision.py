import asyncio
import base64
import io
import json
import math
import os
import time
from pathlib import Path
import httpx
from PIL import Image

API_KEY = os.environ["DEEPSEEK_API_KEY"]
HEADERS = {"Authorization": f"Bearer {API_KEY}"}
URL = "https://api.deepseek.com/v1/chat/completions"
ASSETS = Path("benchmarks/api_probe/assets")

SYS_PROMPT = (
    "You are a fast Windows desktop automation agent. Coordinates use normalized 0..1000 integers "
    "(0,0 = top-left, 1000,1000 = bottom-right). Output ONLY compact valid JSON with no markdown fences."
)

SINGLE_USER_TASK = (
    "Inspect the desktop screenshot and return JSON with keys: "
    "order_id (exact code like DS-xxxx-xxxxx), meeting_room (e.g. B-xxx), "
    "actions (array of 2 click objects {type:'click', target, x, y} for '百度一下' button and '确认提交' button)."
)

COLLAGE_USER_TASK = (
    "This is a 3x3 timed collage (F1 top-left to F9 bottom-right). Read each frame carefully and return JSON with keys: "
    "f1_order_id (order code in F1), f2_aqi (AQI number in F2), f3_thu_weather (Thursday weather in F3), "
    "f4_scale (zoom percent in F4), latest_frame_tag (tag of F9), "
    "actions (array of 1 action {type:'click', target:'确认提交', x, y} using F9's own 0..1000 local coords)."
)


def encode_image(im: Image.Image, fmt: str, quality: int) -> tuple[bytes, str]:
    buf = io.BytesIO()
    if fmt == "JPEG":
        im.convert("RGB").save(buf, format="JPEG", quality=quality, optimize=True)
        mime = "image/jpeg"
    elif fmt == "WEBP":
        im.convert("RGB").save(buf, format="WEBP", quality=quality, method=4)
        mime = "image/webp"
    else:
        raise ValueError(fmt)
    raw = buf.getvalue()
    b64 = base64.b64encode(raw).decode("ascii")
    return raw, f"data:{mime};base64,{b64}"


async def stream_vision_call(client: httpx.AsyncClient, messages: list, max_tokens: int = 256):
    payload = {
        "model": "deepseek-flash",
        "messages": messages,
        "thinking": {"type": "disabled"},
        "stream": True,
        "stream_options": {"include_usage": True},
        "temperature": 0.0,
        "max_tokens": max_tokens,
    }
    t0 = time.perf_counter()
    ttft_ms = None
    content_parts = []
    usage = None
    http_ver = None
    status = None
    async with client.stream("POST", URL, headers=HEADERS, json=payload) as resp:
        status = resp.status_code
        http_ver = resp.http_version
        if status != 200:
            err = await resp.aread()
            return {"status": status, "error": err.decode("utf-8", "replace")[:400]}
        async for line in resp.aiter_lines():
            if not line.startswith("data: "):
                continue
            data_str = line[6:].strip()
            if data_str == "[DONE]":
                break
            chunk = json.loads(data_str)
            if chunk.get("usage"):
                usage = chunk["usage"]
            choices = chunk.get("choices") or []
            if choices:
                delta = choices[0].get("delta") or {}
                txt = delta.get("content")
                if txt:
                    if ttft_ms is None:
                        ttft_ms = (time.perf_counter() - t0) * 1000
                    content_parts.append(txt)
    total_ms = (time.perf_counter() - t0) * 1000
    full_text = "".join(content_parts)
    comp_toks = (usage or {}).get("completion_tokens", 0)
    gen_s = max(0.001, (total_ms - (ttft_ms or total_ms)) / 1000.0)
    tps = round(comp_toks / gen_s, 1) if comp_toks > 1 else 0.0
    return {
        "status": status,
        "http_version": http_ver,
        "ttft_ms": round(ttft_ms, 1) if ttft_ms is not None else None,
        "total_ms": round(total_ms, 1),
        "tokens_per_sec": tps,
        "usage": usage,
        "content": full_text,
    }


def eval_single_accuracy(text: str) -> dict:
    # GT: order_id='DS-2026-94821', meeting_room='B-304', 百度一下=[698, 344], 确认提交=[823, 822]
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = "\n".join(l for l in cleaned.splitlines() if not l.strip().startswith("```"))
    try:
        obj = json.loads(cleaned)
    except Exception:
        return {"json_ok": False, "raw": text[:160]}
    oid_ok = "DS-2026-94821" in str(obj.get("order_id", ""))
    room_ok = "B-304" in str(obj.get("meeting_room", ""))
    errs = {}
    for act in obj.get("actions") or []:
        tgt = str(act.get("target", ""))
        x, y = act.get("x"), act.get("y")
        if isinstance(x, (int, float)) and isinstance(y, (int, float)):
            if "百度" in tgt or "search" in tgt.lower():
                errs["search_btn_err_norm"] = round(math.hypot(x - 698, y - 344), 1)
                errs["search_btn_xy"] = [x, y]
            elif "确认" in tgt or "confirm" in tgt.lower() or "提交" in tgt:
                errs["confirm_btn_err_norm"] = round(math.hypot(x - 823, y - 822), 1)
                errs["confirm_btn_xy"] = [x, y]
    return {"json_ok": True, "order_id_ok": oid_ok, "room_ok": room_ok, **errs}


def eval_collage_accuracy(text: str) -> dict:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = "\n".join(l for l in cleaned.splitlines() if not l.strip().startswith("```"))
    try:
        obj = json.loads(cleaned)
    except Exception:
        return {"json_ok": False, "raw": text[:160]}
    return {
        "json_ok": True,
        "f1_order_ok": "DS-2026-94821" in str(obj.get("f1_order_id", "")),
        "f2_aqi_ok": "32" in str(obj.get("f2_aqi", "")),
        "f3_thu_ok": ("小雨" in str(obj.get("f3_thu_weather", "")) or "12/5" in str(obj.get("f3_thu_weather", ""))),
        "f4_scale_ok": "125" in str(obj.get("f4_scale", "")),
        "f9_tag": obj.get("latest_frame_tag"),
        "parsed": obj,
    }


async def main():
    base_img = Image.open(ASSETS / "desktop_step0_1920x1080.png")
    real_img = Image.open(ASSETS / "real_desktop.png")

    results = {"text_baseline": None, "single_frame": [], "collage_3x3": [], "real_desktop": []}

    async with httpx.AsyncClient(http2=True, timeout=60.0) as client:
        # 0. Warm connection + measure exact text-only prompt_tokens baseline
        base_msgs = [
            {"role": "system", "content": SYS_PROMPT},
            {"role": "user", "content": f"[id=base0] {SINGLE_USER_TASK}"},
        ]
        tb = await stream_vision_call(client, base_msgs, max_tokens=64)
        text_baseline_tokens = tb["usage"]["prompt_tokens"]
        results["text_baseline"] = tb
        print(f"Text-only baseline prompt_tokens = {text_baseline_tokens} (TTFT={tb['ttft_ms']}ms)")

        # 1. Single-frame matrix: resolutions x (JPEG q60/75/85, WebP q60/75)
        print("\n=== 1. Single-Frame Vision Matrix ===")
        configs = [
            (1920, 1080, "JPEG", 60),
            (1920, 1080, "JPEG", 75),
            (1920, 1080, "JPEG", 85),
            (1920, 1080, "WEBP", 60),
            (1920, 1080, "WEBP", 75),
            (1280, 720, "JPEG", 60),
            (1280, 720, "JPEG", 75),
            (1280, 720, "JPEG", 85),
            (1280, 720, "WEBP", 60),
            (1280, 720, "WEBP", 75),
            (1024, 576, "JPEG", 75),
            (1024, 576, "WEBP", 75),
            (800, 450, "JPEG", 60),
            (800, 450, "JPEG", 75),
            (800, 450, "WEBP", 75),
        ]
        for idx, (w, h, fmt, q) in enumerate(configs):
            im = base_img.resize((w, h), Image.Resampling.LANCZOS)
            t_enc = time.perf_counter()
            raw, data_url = encode_image(im, fmt, q)
            enc_ms = (time.perf_counter() - t_enc) * 1000
            msgs = [
                {"role": "system", "content": SYS_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": f"[id=sf{idx:02d}] {SINGLE_USER_TASK}"},
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ],
                },
            ]
            res = await stream_vision_call(client, msgs, max_tokens=200)
            pt = res["usage"]["prompt_tokens"]
            img_toks = pt - text_baseline_tokens
            acc = eval_single_accuracy(res["content"])
            row = {
                "res": f"{w}x{h}",
                "fmt": fmt,
                "q": q,
                "kb": round(len(raw) / 1024, 1),
                "encode_ms": round(enc_ms, 1),
                "prompt_tokens": pt,
                "est_image_tokens": img_toks,
                "cache_hit": res["usage"].get("prompt_cache_hit_tokens", 0),
                "ttft_ms": res["ttft_ms"],
                "total_ms": res["total_ms"],
                "comp_tokens": res["usage"]["completion_tokens"],
                "tps": res["tokens_per_sec"],
                "acc": acc,
            }
            results["single_frame"].append(row)
            print(
                f"  {w:4d}x{h:<4d} {fmt:4s} q={q:2d} | {row['kb']:6.1f}KB | enc={enc_ms:4.1f}ms | "
                f"pt={pt:4d} (img~{img_toks:4d}) | hit={row['cache_hit']:3d} | "
                f"TTFT={row['ttft_ms']:6.1f}ms | tot={row['total_ms']:6.1f}ms | {row['tps']:5.1f} tok/s | "
                f"oid={acc.get('order_id_ok')} rm={acc.get('room_ok')} errS={acc.get('search_btn_err_norm')} errC={acc.get('confirm_btn_err_norm')}"
            )

        # 2. 3x3 Collage Matrix
        print("\n=== 2. 3x3 (9-frame) Collage Matrix ===")
        # Text baseline for collage prompt
        cb_msgs = [
            {"role": "system", "content": SYS_PROMPT},
            {"role": "user", "content": f"[id=cb0] {COLLAGE_USER_TASK}"},
        ]
        cb = await stream_vision_call(client, cb_msgs, max_tokens=32)
        cb_toks = cb["usage"]["prompt_tokens"]
        print(f"Collage text-only baseline prompt_tokens = {cb_toks}")

        # Build 9 frames cleanly from gen_assets
        import sys
        sys.path.insert(0, str(Path("benchmarks/api_probe").resolve()))
        from gen_assets import make_desktop_ui, make_collage_3x3
        frames9 = [make_desktop_ui(step=s, timestamp_label=f"t+{s*0.8:.1f}s")[0] for s in range(9)]

        collage_cfgs = [
            (1920, 1080, "JPEG", 75),
            (1920, 1080, "JPEG", 85),
            (1920, 1080, "WEBP", 75),
            (1536, 864, "JPEG", 75),
            (1536, 864, "WEBP", 75),
            (1280, 720, "JPEG", 75),
            (1280, 720, "WEBP", 75),
        ]
        for idx, (cw, ch, fmt, q) in enumerate(collage_cfgs):
            col_im = make_collage_3x3(frames9, cw, ch)
            t_enc = time.perf_counter()
            raw, data_url = encode_image(col_im, fmt, q)
            enc_ms = (time.perf_counter() - t_enc) * 1000
            msgs = [
                {"role": "system", "content": SYS_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": f"[id=col{idx:02d}] {COLLAGE_USER_TASK}"},
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ],
                },
            ]
            res = await stream_vision_call(client, msgs, max_tokens=256)
            pt = res["usage"]["prompt_tokens"]
            img_toks = pt - cb_toks
            acc = eval_collage_accuracy(res["content"])
            row = {
                "res": f"{cw}x{ch}",
                "cell_res": f"{cw//3}x{ch//3}",
                "fmt": fmt,
                "q": q,
                "kb": round(len(raw) / 1024, 1),
                "encode_ms": round(enc_ms, 1),
                "prompt_tokens": pt,
                "est_image_tokens": img_toks,
                "cache_hit": res["usage"].get("prompt_cache_hit_tokens", 0),
                "ttft_ms": res["ttft_ms"],
                "total_ms": res["total_ms"],
                "comp_tokens": res["usage"]["completion_tokens"],
                "tps": res["tokens_per_sec"],
                "acc": {k: v for k, v in acc.items() if k != "parsed"},
                "parsed": acc.get("parsed"),
            }
            results["collage_3x3"].append(row)
            print(
                f"  3x3 {cw:4d}x{ch:<4d} ({cw//3}x{ch//3}) {fmt:4s} q={q} | {row['kb']:6.1f}KB | "
                f"pt={pt:4d} (img~{img_toks:4d}) | TTFT={row['ttft_ms']:6.1f}ms | tot={row['total_ms']:6.1f}ms | "
                f"f1={acc.get('f1_order_ok')} f2={acc.get('f2_aqi_ok')} f3={acc.get('f3_thu_ok')} f4={acc.get('f4_scale_ok')} f9={acc.get('f9_tag')}"
            )

        # 3. Real Desktop Screenshot Check (JPEG q=75 & WebP q=75 at native vs 1280x800 vs 1024x640)
        print("\n=== 3. Real Desktop Screenshot Check ===")
        real_cfgs = [
            (real_img.width, real_img.height, "JPEG", 75),
            (1280, 800, "JPEG", 75),
            (1280, 800, "WEBP", 75),
            (1024, 640, "JPEG", 75),
        ]
        for idx, (w, h, fmt, q) in enumerate(real_cfgs):
            im = real_img.resize((w, h), Image.Resampling.LANCZOS)
            raw, data_url = encode_image(im, fmt, q)
            msgs = [
                {"role": "system", "content": SYS_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": f"[id=real{idx}] Return JSON with active_window, visible_text_sample (3 items), and 1 action {{type:'click', target, x, y}}."},
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ],
                },
            ]
            res = await stream_vision_call(client, msgs, max_tokens=180)
            row = {
                "res": f"{w}x{h}",
                "fmt": fmt,
                "q": q,
                "kb": round(len(raw) / 1024, 1),
                "prompt_tokens": res["usage"]["prompt_tokens"],
                "cache_hit": res["usage"].get("prompt_cache_hit_tokens", 0),
                "ttft_ms": res["ttft_ms"],
                "total_ms": res["total_ms"],
                "tps": res["tokens_per_sec"],
                "content_preview": res["content"][:180],
            }
            results["real_desktop"].append(row)
            print(
                f"  REAL {w:4d}x{h:<4d} {fmt:4s} q={q} | {row['kb']:6.1f}KB | pt={row['prompt_tokens']:4d} | "
                f"TTFT={row['ttft_ms']:6.1f}ms | tot={row['total_ms']:6.1f}ms | {row['tps']:5.1f} tok/s"
            )

    with open("benchmarks/api_probe/out_02_vision.json", "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    asyncio.run(main())
