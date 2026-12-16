import asyncio
import base64
import json
import os
import time
import httpx
from pathlib import Path

API_KEY = os.environ["DEEPSEEK_API_KEY"]
HEADERS = {"Authorization": f"Bearer {API_KEY}"}
URL = "https://api.deepseek.com/v1/chat/completions"


async def test_call(client: httpx.AsyncClient, label: str, payload: dict):
    t0 = time.perf_counter()
    r = await client.post(URL, headers=HEADERS, json=payload)
    dt = (time.perf_counter() - t0) * 1000
    try:
        body = r.json()
    except Exception:
        body = r.text[:400]
    if r.status_code == 200:
        msg = body["choices"][0]["message"]
        usage = body.get("usage", {})
        res = {
            "status": 200,
            "latency_ms": round(dt, 1),
            "resolved_model": body.get("model"),
            "has_reasoning": bool(msg.get("reasoning_content")),
            "reasoning_chars": len(msg.get("reasoning_content") or ""),
            "reasoning_preview": (msg.get("reasoning_content") or "")[:120],
            "content": msg.get("content"),
            "usage": usage,
        }
    else:
        res = {"status": r.status_code, "latency_ms": round(dt, 1), "error": body}
    print(f"{label:48s} -> {r.status_code} ({dt:6.0f}ms) {json.dumps({k: v for k, v in res.items() if k != 'reasoning_preview'}, ensure_ascii=False)[:260]}")
    return res


async def main():
    # Load small synthetic screenshot
    img_path = Path("benchmarks/api_probe/assets/desktop_step0_1920x1080.png")
    from PIL import Image
    import io
    im = Image.open(img_path).resize((800, 450))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=75)
    b64 = base64.b64encode(buf.getvalue()).decode()
    img_msg = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "What text is on the blue search button? Reply briefly."},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
            ],
        }
    ]
    hard_text_msg = [
        {
            "role": "user",
            "content": "A desktop agent clicked (890, 372) to focus a search box, typed 'today weather', and pressed Enter, but the page didn't navigate because a modal popup intercepted focus. In 2 short bullet points, diagnose why and state the next recovery action.",
        }
    ]

    results = {}
    async with httpx.AsyncClient(http2=True, timeout=60.0) as client:
        # A. Vision support per model ID
        print("=== A. Vision support by model ID ===")
        for mid in ["deepseek-flash", "deepseek-chat", "deepseek-reasoner", "deepseek-v4-pro"]:
            results[f"vision_{mid}"] = await test_call(
                client,
                f"vision:{mid}",
                {"model": mid, "messages": img_msg, "max_tokens": 128},
            )

        # B. Thinking & reasoning_effort parameter matrix on deepseek-flash
        print("\n=== B. Thinking & reasoning_effort matrix (deepseek-flash, text) ===")
        matrix = [
            ("default (no params)", {"model": "deepseek-flash", "messages": hard_text_msg, "max_tokens": 512}),
            ("thinking=disabled", {"model": "deepseek-flash", "messages": hard_text_msg, "thinking": {"type": "disabled"}, "max_tokens": 512}),
            ("reasoning_effort=none", {"model": "deepseek-flash", "messages": hard_text_msg, "reasoning_effort": "none", "max_tokens": 512}),
            ("reasoning_effort=minimal", {"model": "deepseek-flash", "messages": hard_text_msg, "reasoning_effort": "minimal", "max_tokens": 512}),
            ("reasoning_effort=low", {"model": "deepseek-flash", "messages": hard_text_msg, "reasoning_effort": "low", "max_tokens": 512}),
            ("thinking=enabled + effort=low", {"model": "deepseek-flash", "messages": hard_text_msg, "thinking": {"type": "enabled"}, "reasoning_effort": "low", "max_tokens": 512}),
            ("reasoning_effort=medium", {"model": "deepseek-flash", "messages": hard_text_msg, "reasoning_effort": "medium", "max_tokens": 512}),
            ("thinking=enabled + effort=medium", {"model": "deepseek-flash", "messages": hard_text_msg, "thinking": {"type": "enabled"}, "reasoning_effort": "medium", "max_tokens": 512}),
            ("reasoning_effort=high", {"model": "deepseek-flash", "messages": hard_text_msg, "reasoning_effort": "high", "max_tokens": 512}),
            ("deepseek-chat (alias)", {"model": "deepseek-chat", "messages": hard_text_msg, "max_tokens": 512}),
            ("deepseek-chat + thinking=enabled", {"model": "deepseek-chat", "messages": hard_text_msg, "thinking": {"type": "enabled"}, "max_tokens": 512}),
        ]
        for label, payload in matrix:
            results[f"think_{label}"] = await test_call(client, label, payload)

        # C. Vision + thinking=disabled vs reasoning_effort=low/medium/high
        print("\n=== C. Vision + thinking modes (deepseek-flash) ===")
        v_matrix = [
            ("vision + thinking=disabled", {"model": "deepseek-flash", "messages": img_msg, "thinking": {"type": "disabled"}, "max_tokens": 256}),
            ("vision + effort=none", {"model": "deepseek-flash", "messages": img_msg, "reasoning_effort": "none", "max_tokens": 256}),
            ("vision + effort=low", {"model": "deepseek-flash", "messages": img_msg, "reasoning_effort": "low", "max_tokens": 256}),
            ("vision + effort=medium", {"model": "deepseek-flash", "messages": img_msg, "reasoning_effort": "medium", "max_tokens": 256}),
            ("vision + effort=high", {"model": "deepseek-flash", "messages": img_msg, "reasoning_effort": "high", "max_tokens": 256}),
        ]
        for label, payload in v_matrix:
            results[f"vthink_{label}"] = await test_call(client, label, payload)

        # D. Check Files API availability
        print("\n=== D. Files API check ===")
        t0 = time.perf_counter()
        rf = await client.get("https://api.deepseek.com/v1/files", headers=HEADERS)
        print(f"GET /v1/files -> {rf.status_code} ({(time.perf_counter()-t0)*1000:.0f}ms) {rf.text[:250]}")
        results["files_api_list"] = {"status": rf.status_code, "body": rf.text[:400]}

    with open("benchmarks/api_probe/out_01b_capabilities.json", "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    asyncio.run(main())
