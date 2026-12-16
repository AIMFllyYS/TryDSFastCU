import asyncio
import json
import os
import time
import httpx

API_KEY = os.environ["DEEPSEEK_API_KEY"]
HEADERS = {"Authorization": f"Bearer {API_KEY}"}


async def main():
    async with httpx.AsyncClient(http2=True, timeout=30.0) as client:
        # 1. GET endpoints
        get_urls = [
            "https://api.deepseek.com/v1/models",
            "https://api.deepseek.com/models",
            "https://api.deepseek.com/user/balance",
        ]
        results = {"get_endpoints": {}, "model_probes": {}, "compat_endpoints": {}}
        for url in get_urls:
            t0 = time.perf_counter()
            r = await client.get(url, headers=HEADERS)
            dt = (time.perf_counter() - t0) * 1000
            try:
                body = r.json()
            except Exception:
                body = r.text[:500]
            results["get_endpoints"][url] = {
                "status": r.status_code,
                "http_version": r.http_version,
                "latency_ms": round(dt, 1),
                "body": body,
            }
            print(f"GET {url} -> {r.status_code} ({r.http_version}, {dt:.1f}ms)")
            print(json.dumps(body, ensure_ascii=False, indent=2)[:2000])

        # Collect listed models
        models_body = results["get_endpoints"]["https://api.deepseek.com/v1/models"]["body"]
        model_ids = []
        if isinstance(models_body, dict) and "data" in models_body:
            model_ids = [m["id"] for m in models_body["data"]]
        print("\nDiscovered models:", model_ids)

        # Also test candidate model IDs mentioned in 2026 docs just in case any are aliases
        extra_candidates = [
            "deepseek-chat",
            "deepseek-reasoner",
            "deepseek-v4-pro",
            "deepseek-flash",
            "deepseek-v4",
            "deepseek-v4-flash",
            "deepseek-v4-fast",
            "deepseek-vl",
        ]
        all_candidates = list(dict.fromkeys(model_ids + extra_candidates))

        # 2. Test /v1/responses and Anthropic-compat endpoint
        compat_tests = [
            (
                "POST /v1/responses",
                "https://api.deepseek.com/v1/responses",
                HEADERS,
                {"model": model_ids[0] if model_ids else "deepseek-chat", "input": "Say hi in 2 words."},
            ),
            (
                "POST /anthropic/v1/messages",
                "https://api.deepseek.com/anthropic/v1/messages",
                {"x-api-key": API_KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                {
                    "model": model_ids[0] if model_ids else "deepseek-chat",
                    "max_tokens": 16,
                    "messages": [{"role": "user", "content": "Say hi in 2 words."}],
                },
            ),
        ]
        for label, url, hdrs, payload in compat_tests:
            t0 = time.perf_counter()
            try:
                r = await client.post(url, headers=hdrs, json=payload)
                dt = (time.perf_counter() - t0) * 1000
                try:
                    body = r.json()
                except Exception:
                    body = r.text[:500]
                results["compat_endpoints"][label] = {
                    "status": r.status_code,
                    "http_version": r.http_version,
                    "latency_ms": round(dt, 1),
                    "body": body,
                }
                print(f"\n{label} -> {r.status_code} ({r.http_version}, {dt:.1f}ms)")
                print(json.dumps(body, ensure_ascii=False)[:600])
            except Exception as e:
                results["compat_endpoints"][label] = {"error": str(e)}
                print(f"\n{label} -> ERROR: {e}")

        # 3. Probe every candidate model with a tiny text chat completion
        print("\n--- Probing candidate models (text) ---")
        for mid in all_candidates:
            t0 = time.perf_counter()
            r = await client.post(
                "https://api.deepseek.com/v1/chat/completions",
                headers=HEADERS,
                json={
                    "model": mid,
                    "messages": [{"role": "user", "content": "Reply with just OK."}],
                    "max_tokens": 16,
                },
            )
            dt = (time.perf_counter() - t0) * 1000
            try:
                body = r.json()
            except Exception:
                body = r.text[:300]
            msg = None
            resolved_model = None
            usage = None
            if r.status_code == 200 and isinstance(body, dict):
                resolved_model = body.get("model")
                usage = body.get("usage")
                choice = body["choices"][0]["message"]
                msg = {
                    "content": choice.get("content"),
                    "has_reasoning_content": bool(choice.get("reasoning_content")),
                    "reasoning_preview": (choice.get("reasoning_content") or "")[:100],
                }
            results["model_probes"][mid] = {
                "status": r.status_code,
                "latency_ms": round(dt, 1),
                "resolved_model": resolved_model,
                "message": msg,
                "usage": usage,
                "error": None if r.status_code == 200 else body,
            }
            print(f"  {mid:22s} -> {r.status_code} ({dt:.0f}ms) resolved={resolved_model} msg={msg}")

        with open("benchmarks/api_probe/out_01_models.json", "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    asyncio.run(main())
