import asyncio
import base64
import io
import json
import os
import re
import time
from pathlib import Path
import httpx
from PIL import Image

API_KEY = os.environ["DEEPSEEK_API_KEY"]
HEADERS = {"Authorization": f"Bearer {API_KEY}"}
URL = "https://api.deepseek.com/v1/chat/completions"
ASSETS = Path("benchmarks/api_probe/assets")

SYS_PROMPT = (
    "You are a fast Windows desktop automation agent. Coordinates use normalized 0..1000 integers. "
    "Emit actions IMMEDIATELY so the client can start executing action #1 while action #2/#3 are still streaming. "
    "Put 'actions' FIRST in JSON objects if using JSON."
)

USER_PROMPT = (
    "语音指令: '先高亮框出搜索框，然后点击搜索框，输入今天上海天气，再点击百度一下按钮'。"
    "请一次性输出所有4个动作。"
)

TOOLS_SPEC = [
    {
        "type": "function",
        "function": {
            "name": "desktop_action",
            "description": "Execute one desktop UI or annotation action immediately.",
            "parameters": {
                "type": "object",
                "properties": {
                    "type": {"type": "string", "enum": ["annotate_box", "click", "type", "hotkey", "scroll", "wait", "done"]},
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                    "x1": {"type": "integer"},
                    "y1": {"type": "integer"},
                    "x2": {"type": "integer"},
                    "y2": {"type": "integer"},
                    "text": {"type": "string"},
                    "label": {"type": "string"},
                    "target": {"type": "string"},
                },
                "required": ["type"],
            },
        },
    }
]

JSON_SCHEMA_SPEC = {
    "type": "json_schema",
    "json_schema": {
        "name": "desktop_action_plan",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "actions": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "type": {"type": "string"},
                            "x": {"type": "integer"},
                            "y": {"type": "integer"},
                            "x1": {"type": "integer"},
                            "y1": {"type": "integer"},
                            "x2": {"type": "integer"},
                            "y2": {"type": "integer"},
                            "text": {"type": "string"},
                            "label": {"type": "string"},
                        },
                        "required": ["type"],
                        "additionalProperties": False,
                    },
                },
                "summary": {"type": "string"},
            },
            "required": ["actions", "summary"],
            "additionalProperties": False,
        },
    },
}


def load_b64_img():
    im = Image.open(ASSETS / "desktop_step0_1920x1080.png").resize((1280, 720), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    im.convert("RGB").save(buf, format="JPEG", quality=75, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def extract_first_complete_action_from_json_stream(buf: str) -> dict | None:
    """Incrementally detect the 1st complete JSON object inside `"actions":[{...}, ...]`."""
    m = re.search(r'"actions"\s*:\s*\[', buf)
    if not m:
        return None
    pos = m.end()
    # Skip whitespace to first '{'
    while pos < len(buf) and buf[pos] in " \t\r\n":
        pos += 1
    if pos >= len(buf) or buf[pos] != "{":
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(pos, len(buf)):
        ch = buf[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(buf[pos : i + 1])
                    except Exception:
                        return None
    return None


def extract_first_ndjson_line(buf: str) -> dict | None:
    for line in buf.splitlines():
        s = line.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                return json.loads(s)
            except Exception:
                pass
    return None


async def run_mode(client: httpx.AsyncClient, label: str, payload: dict, parse_kind: str):
    t0 = time.perf_counter()
    ttft_ms = None
    first_action_ms = None
    first_action_obj = None
    buf = ""
    tool_args_by_idx: dict[int, str] = {}
    usage = None

    async with client.stream("POST", URL, headers=HEADERS, json=payload) as resp:
        if resp.status_code != 200:
            err = await resp.aread()
            out = {"label": label, "status": resp.status_code, "error": err.decode("utf-8", "replace")[:400]}
            print(f"  {label:32s} -> HTTP {resp.status_code}: {out['error'][:160]}")
            return out
        async for line in resp.aiter_lines():
            if not line.startswith("data: "):
                continue
            ds = line[6:].strip()
            if ds == "[DONE]":
                break
            chunk = json.loads(ds)
            if chunk.get("usage"):
                usage = chunk["usage"]
            choices = chunk.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            now = (time.perf_counter() - t0) * 1000

            if parse_kind in ("json_array", "ndjson"):
                txt = delta.get("content")
                if txt:
                    if ttft_ms is None:
                        ttft_ms = now
                    buf += txt
                    if first_action_ms is None:
                        obj = (
                            extract_first_complete_action_from_json_stream(buf)
                            if parse_kind == "json_array"
                            else extract_first_ndjson_line(buf)
                        )
                        if obj is not None:
                            first_action_ms = now
                            first_action_obj = obj
            elif parse_kind == "tool_calls":
                tcs = delta.get("tool_calls") or []
                for tc in tcs:
                    if ttft_ms is None:
                        ttft_ms = now
                    idx = tc.get("index", 0)
                    args_delta = (tc.get("function") or {}).get("arguments") or ""
                    tool_args_by_idx[idx] = tool_args_by_idx.get(idx, "") + args_delta
                    if first_action_ms is None and idx == 0:
                        s = tool_args_by_idx[0].strip()
                        if s.startswith("{") and s.endswith("}"):
                            try:
                                first_action_obj = json.loads(s)
                                first_action_ms = now
                            except Exception:
                                pass

    total_ms = (time.perf_counter() - t0) * 1000
    saved_ms = round(total_ms - first_action_ms, 1) if first_action_ms else 0.0
    out = {
        "label": label,
        "status": 200,
        "ttft_ms": round(ttft_ms, 1) if ttft_ms else None,
        "first_action_ms": round(first_action_ms, 1) if first_action_ms else None,
        "total_ms": round(total_ms, 1),
        "stream_early_exec_savings_ms": saved_ms,
        "first_action": first_action_obj,
        "usage": usage,
        "raw_or_tools": buf if parse_kind != "tool_calls" else tool_args_by_idx,
    }
    print(
        f"  {label:32s} -> 200 | TTFT={str(out['ttft_ms']):>6s}ms | 1st_act={str(out['first_action_ms']):>6s}ms | "
        f"total={out['total_ms']:6.1f}ms | early_save={saved_ms:5.1f}ms | act1={json.dumps(first_action_obj, ensure_ascii=False)[:80]}"
    )
    return out


async def main():
    img_url = load_b64_img()
    results = []
    async with httpx.AsyncClient(http2=True, timeout=60.0) as client:
        # 1. response_format = json_object (actions-first JSON array)
        p1 = {
            "model": "deepseek-flash",
            "thinking": {"type": "disabled"},
            "temperature": 0.0,
            "max_tokens": 300,
            "stream": True,
            "stream_options": {"include_usage": True},
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYS_PROMPT + ' Return JSON: {"actions":[...],"summary":"..."}.'},
                {"role": "user", "content": [{"type": "text", "text": "[m1] " + USER_PROMPT}, {"type": "image_url", "image_url": {"url": img_url}}]},
            ],
        }
        results.append(await run_mode(client, "1_json_object_streaming", p1, "json_array"))

        # 2. response_format = json_schema (strict)
        p2 = {
            "model": "deepseek-flash",
            "thinking": {"type": "disabled"},
            "temperature": 0.0,
            "max_tokens": 300,
            "stream": True,
            "stream_options": {"include_usage": True},
            "response_format": JSON_SCHEMA_SPEC,
            "messages": [
                {"role": "system", "content": SYS_PROMPT},
                {"role": "user", "content": [{"type": "text", "text": "[m2] " + USER_PROMPT}, {"type": "image_url", "image_url": {"url": img_url}}]},
            ],
        }
        results.append(await run_mode(client, "2_json_schema_strict", p2, "json_array"))

        # 3. NDJSON (one action JSON object per line, no wrapper!)
        p3 = {
            "model": "deepseek-flash",
            "thinking": {"type": "disabled"},
            "temperature": 0.0,
            "max_tokens": 300,
            "stream": True,
            "stream_options": {"include_usage": True},
            "messages": [
                {
                    "role": "system",
                    "content": "You are a fast Windows desktop automation agent. Normalized coords 0..1000. "
                    "Output strictly NDJSON (one compact JSON action object per line, NO array wrapper, NO markdown fences).",
                },
                {"role": "user", "content": [{"type": "text", "text": "[m3] " + USER_PROMPT}, {"type": "image_url", "image_url": {"url": img_url}}]},
            ],
        }
        results.append(await run_mode(client, "3_ndjson_line_streaming", p3, "ndjson"))

        # 4. Parallel Tool Calling + Vision + Streaming
        p4 = {
            "model": "deepseek-flash",
            "thinking": {"type": "disabled"},
            "temperature": 0.0,
            "max_tokens": 400,
            "stream": True,
            "stream_options": {"include_usage": True},
            "tools": TOOLS_SPEC,
            "tool_choice": "required",
            "messages": [
                {"role": "system", "content": SYS_PROMPT + " Call desktop_action multiple times in parallel for all 4 steps."},
                {"role": "user", "content": [{"type": "text", "text": "[m4] " + USER_PROMPT}, {"type": "image_url", "image_url": {"url": img_url}}]},
            ],
        }
        results.append(await run_mode(client, "4_tool_calls_streaming", p4, "tool_calls"))

        # 5. Repeat #1 and #3 (warm 2nd run) to confirm consistency
        p1b = json.loads(json.dumps(p1))
        p1b["messages"][1]["content"][0]["text"] = "[m1b] " + USER_PROMPT
        results.append(await run_mode(client, "1b_json_object_warm", p1b, "json_array"))

        p3b = json.loads(json.dumps(p3))
        p3b["messages"][1]["content"][0]["text"] = "[m3b] " + USER_PROMPT
        results.append(await run_mode(client, "3b_ndjson_warm", p3b, "ndjson"))

    with open("benchmarks/api_probe/out_06_streaming_json.json", "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    asyncio.run(main())
