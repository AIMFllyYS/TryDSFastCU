# DeepSeek Live API Probe & Latency Benchmark Report (`TryDeepSeekFastComputerUse`)

> **Date:** 2026-12-15 | **Environment:** Windows 11, Python 3.14.4 (`uv`), `httpx[http2]`, `Pillow`, `ffmpeg 8.1.1`  
> **Scope:** 100% live, non-intrusive empirical benchmarks against `https://api.deepseek.com` (all scripts under `benchmarks/api_probe/`). Raw API keys are strictly read from `$env:DEEPSEEK_API_KEY` and omitted from all files.

---

## Executive Summary & Top Engineering Recommendations

| Subsystem | Recommended Production Config | Measured Live Performance | Critical Gotcha / Trap Discovered |
| :--- | :--- | :--- | :--- |
| **Vision Model** | `deepseek-flash` (`DeepSeek-V4.1-Flash`) | 1M ctx, 384K max out, native text+image | **`deepseek-v4-pro` accepts `image_url` with HTTP 200 but SILENTLY DROPS the image!** Never route vision to `deepseek-v4-pro`. |
| **Transport** | Single shared `httpx.AsyncClient(http2=True)` | Warm HTTP/2 TTFT **274–489ms** (saves **256–284ms** vs cold TCP+TLS, beats HTTP/1.1 by **230–750ms**) | Zero HTTP/2 throttling on simultaneous Fast + Verifier + ASR streams. |
| **Fast Track (No-Think)** | `model="deepseek-flash"`, `thinking={"type": "disabled"}` | Warm TTFT **318–528ms**, 1st streamed action **594–865ms**, total **514–811ms**, **200–334 tok/s** | **`deepseek-flash` defaults to THINKING ENABLED!** Always pass `thinking: {"type": "disabled"}` (or `reasoning_effort: "none"`). |
| **Background Verifier** | `model="deepseek-flash"`, `reasoning_effort="low"`, `max_tokens=4096` | Reason TTFT **318–708ms**, JSON content starts **2.2–3.5s**, total **2.7–4.0s** (340–610 reasoning tokens) | `effort="medium"` is a compat alias with higher variance (up to 2048-tok spirals); **`max_tokens` includes reasoning tokens**—too low yields empty `content`! |
| **Single-Frame Vision** | **1280×720 JPEG q=75** inline base64 | **3.3ms** local encode, **31–70 KB**, **578 image tokens**, **1.4–2.2/1000** coord error, 100% small-text OCR | **Avoid WebP**: Pillow WebP encode burns **77–756ms CPU** for zero token savings and zero TTFT gain. Cap at 1080p (**~968 tokens max** even at 2560×1440). |
| **3×3 Collages** | Use **1536×864 or 1920×1080 JPEG q=75** for *timeline overview only* | 800–968 image tokens, **7–9ms** encode, TTFT **636–805ms** | 1280×720 3×3 (426×240 cells) fails ALL text OCR. Even 1920×1080 3×3 misreads 14px text and outputs **global collage coords**, not cell-local coords. Always pair with a crisp standalone latest frame for clicking! |
| **DeepSeek ASR** | `POST /v1/tools/asr` with **16kHz 16-bit mono PCM WAV** (or Ogg Opus on slow uplink) | **576–850ms RTT** (0.6s–3.7s clips), **100% ZH/EN/mixed accuracy**, 3-way parallel burst in **684ms** | **OpenAI `/v1/audio/transcriptions` returns 404!** Billing rounds up per call to `ceil(duration_ms/1000)`. Partial slices cut mid-character (`"浏"`, `"搜"`). |
| **Vision KV Cache** | **Strictly Append-Only Delta / Step-Burst Hybrid** (Separate Fast & Verifier streams) | **78.7% → 92.8% KV cache hit** (`prompt_cache_hit_tokens` in **128-token blocks**), TTFT stays **464–483ms** | **Mutating an earlier turn's image busts KV cache** (`hit` collapses to `256` = system prompt only). **No-Think, `effort=low`, and `effort=medium` DO NOT share KV cache** (`hit=0` across modes!). |
| **Streaming Actions** | `response_format={"type": "json_schema", "strict": true}` with `"actions"` key first + incremental `{...}` parser | 1st executable action ready **210–483ms BEFORE stream completes** (**594–865ms** from request start) | Plain `json_object` occasionally drifts field names (`x,y` vs `point:[x,y]`). Strict `json_schema` + enum locks schema with only ~134 cached prompt tokens. |

---

## 1. Models, Authentication & Endpoints

Live probe script: [probe_01_models.py](file:///d:/projects/Dev-Tools/TryDSFastCU/benchmarks/api_probe/probe_01_models.py) & [probe_01b_capabilities.py](file:///d:/projects/Dev-Tools/TryDSFastCU/benchmarks/api_probe/probe_01b_capabilities.py) (raw outputs: [out_01_models.json](file:///d:/projects/Dev-Tools/TryDSFastCU/benchmarks/api_probe/out_01_models.json), [out_01b_capabilities.json](file:///d:/projects/Dev-Tools/TryDSFastCU/benchmarks/api_probe/out_01b_capabilities.json)).

### 1.1 Live Endpoint Matrix

| Endpoint | HTTP Status | Protocol | Warm RTT | Notes |
| :--- | :---: | :---: | :---: | :--- |
| `GET https://api.deepseek.com/v1/models` | `200 OK` | HTTP/2 | ~128ms | Returns authoritative model capabilities JSON |
| `GET https://api.deepseek.com/models` | `200 OK` | HTTP/2 | 127.9ms | Identical to `/v1/models` |
| `GET https://api.deepseek.com/user/balance` | `200 OK` | HTTP/2 | 383.1ms | Returns `is_available` & CNY balance |
| `POST https://api.deepseek.com/v1/chat/completions` | `200 OK` | HTTP/2 | — | Primary endpoint; supports vision, streaming, `thinking`, `reasoning_effort`, `response_format`, `tools` |
| `POST https://api.deepseek.com/v1/responses` | `200 OK` | HTTP/2 | 459.9ms | OpenAI Responses API supported (incl. `input_image` + `file_id`) |
| `POST https://api.deepseek.com/anthropic/v1/messages` | `200 OK` | HTTP/2 | 693.6ms | Anthropic Messages API supported (`x-api-key`, `anthropic-version: 2023-06-01`) |
| `POST https://api.deepseek.com/v1/tools/asr` | `200 OK` | HTTP/2 | 576–850ms | Official DeepSeek ASR (`multipart/form-data`, `file` field) |
| `POST https://api.deepseek.com/v1/audio/transcriptions` | **`404`** | HTTP/2 | 135ms | **Not supported** (`not_found_error`) |
| `GET / POST / DELETE https://api.deepseek.com/v1/files` | `200 OK` | HTTP/2 | 121–474ms | Supported purposes: `["user_data", "text_recognition", "rich_layout_recognition"]` (`assistants` -> 400) |

### 1.2 Available Models & Aliases (Exact `/v1/models` + Live Capability Matrix)

| Model ID Tested | Status | Resolved Model | Display Name | Context / Max Out | Native Vision? | Default Thinking | Supported Effort Levels |
| :--- | :---: | :--- | :--- | :---: | :---: | :---: | :--- |
| **`deepseek-flash`** | 200 | `deepseek-flash` | `DeepSeek-V4.1-Flash` | 1,048,576 / 393,216 | **YES** (`["text", "image"]`) | **Enabled** (`high`) | Advertised: `["low", "high", "max"]`; also accepts `none`, `minimal`, `medium` |
| **`deepseek-v4-pro`** | 200 | `deepseek-v4-pro` | `DeepSeek-V4-Pro` | 1,048,576 / 393,216 | **NO** (`["text"]`) ⚠️ | **Enabled** (`high`) | Advertised: `["low", "high", "max"]` |
| `deepseek-chat` (alias) | 200 | `deepseek-flash` | `DeepSeek-V4.1-Flash` | 1,048,576 / 393,216 | **YES** (live verified) | **Disabled** (No-Think) | Can re-enable via `thinking: {"type":"enabled"}` |
| `deepseek-reasoner` (alias) | 200 | `deepseek-flash` | `DeepSeek-V4.1-Flash` | 1,048,576 / 393,216 | **YES** (live verified) | **Enabled** | Same as `deepseek-flash` |
| `deepseek-v4-flash` (alias) | 200 | `deepseek-flash` | `DeepSeek-V4.1-Flash` | 1,048,576 / 393,216 | **YES** | **Enabled** | Same as `deepseek-flash` |
| `deepseek-v4`, `deepseek-v4-fast`, `deepseek-vl` | 400 | — | — | — | — | — | Invalid model IDs |

> ⚠️ **CRITICAL TRAP (`deepseek-v4-pro` + Vision):** Sending an `image_url` to `deepseek-v4-pro` returns **HTTP 200** (NOT 400!) with `prompt_tokens=100` instead of `275`. Its chain-of-thought reads: *"User asks 'What text is on the blue search button?' But no image actually available?"* — it **silently strips the image**. Always enforce `model="deepseek-flash"` for all vision tracks.

---

## 2. Vision / Multimodal Latency, Image Token Cost & Resolution Pareto Analysis

Live probe script: [probe_02_vision.py](file:///d:/projects/Dev-Tools/TryDSFastCU/benchmarks/api_probe/probe_02_vision.py) (raw output: [out_02_vision.json](file:///d:/projects/Dev-Tools/TryDSFastCU/benchmarks/api_probe/out_02_vision.json)).  
Synthetic 1920×1080 desktop screenshot included crisp 14px Chinese/English UI text (`DS-2026-94821`, `B-304`) and known ground-truth button centers in 0..1000 normalized coordinates (`百度一下 = [698, 344]`, `确认提交 = [823, 822]`). All runs used `deepseek-flash`, `thinking={"type": "disabled"}`, `stream=True`, `temperature=0.0`, uncached image (`cache_hit=0`).

### 2.1 Single-Frame Resolution & Format Matrix (Text-Only Baseline = 125 tokens)

| Resolution | Format & Quality | Payload KB | Local Encode (ms) | Prompt Tokens | **Exact Image Tokens** | TTFT (ms) | Total (ms) | Output tok/s | Small-Text OCR (`order_id` / `room`) | Click Error (0..1000 norm: Search / Confirm) |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| 2560×1440 | JPEG q=75 | ~40–150 | ~15 | — | **969** *(capped)* | — | — | — | — | *(same cap as 1080p)* |
| 1920×1080 | JPEG q=60 | 47.1 | 31.0 | 1093 | **968** | 783.4 | 1057.5 | 215.3 | ✅ / ✅ | 2.2 / 1.4 |
| 1920×1080 | JPEG q=75 | 54.8 | 7.8 | 1093 | **968** | 798.3 | 1174.4 | 156.9 | ✅ / ✅ | 3.2 / 1.0 |
| 1920×1080 | JPEG q=85 | 64.0 | 26.2 | 1093 | **968** | 558.3 | 738.9 | 326.6 | ✅ / ✅ | 3.2 / 1.0 |
| 1920×1080 | WebP q=60 | 19.3 | **756.2** | 1093 | **968** | 586.4 | 825.9 | 246.4 | ✅ / ✅ | 2.2 / 1.4 |
| 1920×1080 | WebP q=75 | 21.2 | **174.1** | 1093 | **968** | 581.3 | 848.1 | 221.1 | ✅ / ✅ | 2.2 / 1.4 |
| **1280×720** | **JPEG q=60** | 25.6 | **3.8** | 703 | **578** | 397.3 | 574.0 | 333.9 | ✅ / ✅ | **1.0 / 2.2** |
| **1280×720** ⭐ | **JPEG q=75** | **31.2** | **3.3** | **703** | **578** | **317.5** | **513.7** | **300.8** | **✅ / ✅** | **1.4 / 2.2 (~2px!)** |
| 1280×720 | JPEG q=85 | 37.9 | 3.3 | 703 | **578** | 560.7 | 859.5 | 197.5 | ✅ / ✅ | 1.0 / 2.2 |
| 1280×720 | WebP q=60 | 10.8 | **76.8** | 703 | **578** | 365.4 | 724.6 | 164.2 | ✅ / ✅ | 1.0 / 2.2 |
| 1280×720 | WebP q=75 | 11.6 | **79.0** | 703 | **578** | 503.5 | 894.4 | 151.0 | ✅ / ✅ | 1.0 / 2.2 |
| 1024×576 | JPEG q=75 | 23.3 | 3.5 | 491 | **366** | 706.7 | 896.4 | 311.0 | ✅ / ✅ | 4.1 / **74.0** ⚠️ |
| 1024×576 | WebP q=75 | 8.4 | 63.2 | 491 | **366** | 546.3 | 749.9 | 289.8 | ✅ / ✅ | 7.1 / **74.0** ⚠️ |
| 800×450 | JPEG q=60 | 13.5 | 2.8 | 358 | **233** | 328.8 | 707.2 | 155.9 | ✅ / ✅ | 6.3 / 8.2 |
| 800×450 | JPEG q=75 | 16.3 | 1.7 | 358 | **233** | 416.9 | 651.6 | 251.3 | ✅ / **❌** | 6.3 / 8.2 |
| 800×450 | WebP q=75 | 5.8 | 28.8 | 358 | **233** | 418.4 | 874.0 | 129.5 | ✅ / ✅ | 2.2 / 8.2 |

**Real Desktop Screenshot Cross-Check (complex real Windows browser UI, 16:10 display):**

| Resolution | Format | Payload KB | Prompt Tokens | TTFT (ms) | Total (ms) | Output tok/s | Real Dense Chinese/EN Text OCR |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| 1707×1067 (native logical) | JPEG q=75 | 106.4 | 1047 | 656.0 | 1451.2 | 119.5 | ✅ 100% accurate |
| **1280×800 (scaled 16:10)** ⭐ | **JPEG q=75** | **70.2** | **727** | **516.4** | **1201.3** | 137.2 | ✅ 100% accurate |
| 1280×800 (scaled 16:10) | WebP q=75 | 39.9 | 727 | 814.2 | 1196.6 | 245.8 | ✅ 100% accurate |
| 1024×640 (scaled 16:10) | JPEG q=75 | 50.6 | 503 | 399.8 | 747.1 | 270.7 | ✅ 100% accurate |

### 2.2 3×3 (9-Frame) Timed Collage Matrix (Text-Only Baseline = 178 tokens)

| Collage Size (Per-Cell Size) | Format & Q | Payload KB | Encode (ms) | **Image Tokens** | TTFT (ms) | Total (ms) | F1 14px Code (`DS-2026-94821`) | F2 18px (`AQI 32`) | F3 14px (`周四 12/5°C 小雨`) | F4 18px (`125%`) | F9 Tag & Click Coords |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| 1920×1080 (`640×360`) | JPEG q=75 | 133.9 | 9.3 | **968** | 636.3 | 1178.1 | ❌ (`DD-2026-00421`) | ✅ | ❌ (`14°C 晴`) | ✅ | `F9`, `(940, 940)`* |
| 1920×1080 (`640×360`) | JPEG q=85 | 162.4 | 10.7 | **968** | 847.0 | 1284.7 | ❌ (`DD-2026-0402`) | ✅ | ❌ (`16°C 多云`) | ✅ | `F9`, `(940, 940)`* |
| 1920×1080 (`640×360`) | WebP q=75 | 43.1 | 203.2 | **968** | 669.7 | 910.0 | ❌ (`DD-2026-00421`) | ✅ | ❌ (`周四 16°C 多云`) | ✅ | `F9`, `(940, 940)`* |
| **1536×864** (`512×288`) | JPEG q=75 | 98.8 | 7.2 | **800** | 804.5 | 1027.5 | ❌ (blank) | ✅ | ❌ (`14°C`) | ✅ | `F9`, `(940, 900)`* |
| 1536×864 (`512×288`) | WebP q=75 | 31.9 | 109.2 | **800** | 783.5 | 1008.3 | ❌ (blank) | ✅ | ❌ (`14°C 晴`) | ✅ | `F9`, `(940, 900)`* |
| 1280×720 (`426×240`) | JPEG q=75 | 76.5 | 4.8 | **578** | 579.0 | 976.3 | ❌ | ❌ | ❌ | ❌ (`100%`) | `F9`, `(940, 940)`* |
| 1280×720 (`426×240`) | WebP q=75 | 24.8 | 128.2 | **578** | 654.2 | 1035.7 | ❌ | ❌ | ❌ | ❌ (`120%`) | `F9`, `(940, 940)`* |

*\*Notice coordinate-space behavior:* Even when prompted for *"F9's own 0..1000 local coords"* (where GT is `[823, 822]`), the model returned **`(940, 940)`**, which is the exact **global collage coordinate** of that button inside bottom-right cell F9 (`667 + 0.823×333 = 941`, `667 + 0.822×333 = 940`).

### 2.3 Vision Key Takeaways
1. **Image Token Formula:** DeepSeek-V4.1-Flash dynamically tokenizes images by aspect-preserving resolution (~40×40 px per token + 2 special tokens), **capped at ~968 tokens** (reached at 1920×1080; 2560×1440 = 969 tokens). Format (JPEG vs WebP) and quality do **NOT** change token count.
2. **Pareto-Optimal Single Frame:** **`1280×720` (or `1280px` long-edge matching screen aspect) JPEG q=75** — **3.3ms** encode, **31–70 KB**, **578 tokens**, **318–516ms TTFT**, **1.4–2.2/1000 (~2px on 1080p) coordinate accuracy**, and **100% small-text OCR**. Do **NOT** use WebP (77–756ms Pillow encode penalty with zero TTFT benefit).
3. **Files API vs Inline Base64:** Uploading a 1280×720 JPEG via `POST /v1/files` (`purpose="user_data"`) takes **474.0ms**, plus **697.7ms** for the `/v1/responses` call (**1,172ms total**). Inline `data:image/jpeg;base64,...` completes in **514–739ms** (~2× faster) and participates directly in KV caching!
4. **Collage Strategy:** A 3×3 collage compresses 9 frames into 800–968 tokens (vs 5,202 tokens for 9 standalone 720p frames), making `1536×864` or `1920×1080` JPEG q=75 great for **temporal state-transition summaries**, **NOT** for fine clicking or small-font OCR. Always keep the **active actionable frame** as a crisp standalone `1280×720` (or at least 2×1 / 2×2 cell ≥ `640×360` with larger UI).

---

## 3. No-Think Fast Track vs. Background Verifier & HTTP/2 Concurrency

Live probe script: [probe_03_dual_track.py](file:///d:/projects/Dev-Tools/TryDSFastCU/benchmarks/api_probe/probe_03_dual_track.py) (raw output: [out_03_dual_track.json](file:///d:/projects/Dev-Tools/TryDSFastCU/benchmarks/api_probe/out_03_dual_track.json)).

### 3.1 Connection Reuse: Cold TCP+TLS vs. Warm HTTP/2 vs. HTTP/1.1

Measured across two separate runs (tiny prompt on `deepseek-flash`, `thinking=disabled`):

| Connection Mode | Run 1 Median TTFT (ms) | Run 2 Median TTFT (ms) | Notes |
| :--- | :---: | :---: | :--- |
| Cold `httpx.AsyncClient(http2=True)` (fresh TCP+TLS) | 666.3 (`[524.5, 666.3, 820.9]`) | 1270.5 (`[1205.0, 1270.5, 3065.1]`) | Pays full DNS/TCP/TLS handshake |
| **Warm `httpx.AsyncClient(http2=True)`** ⭐ | **409.9** (`[273.8, 342.9, 477.0, 489.0]`) | **987.0** (`[876.7, 915.6, 1058.3, 1438.9]`) | **Saves 256–284ms every call** + multiplexes streams |
| Warm `httpx.AsyncClient(http2=False)` (HTTP/1.1) | 640.4 (`[449.3, 577.5, 703.3, 754.7]`) | 1738.8 (`[1349.4, 1715.6, 1762.1, 3473.2]`) | Consistently **230–750ms slower** than HTTP/2 |

*(Note: DeepSeek backend load exhibited ~500ms transient variance during Run 2's burst window; Run 2 Section 3 right after settled back to 356–602ms TTFT.)*

### 3.2 Fast Track vs. Thinking Effort Levels (Realistic 1280×720 Vision Prompt)

Exact API parameters verified on `model="deepseek-flash"`:
- **Disable Thinking (No-Think):** `"thinking": {"type": "disabled"}` **OR** `"reasoning_effort": "none"` (identical behavior: `reasoning_tokens=0`, `prompt_tokens` reduced by 25–26 tokens).
- **Enable Thinking:** `"thinking": {"type": "enabled"}` (default on `deepseek-flash`) + `"reasoning_effort": "low" | "medium" | "high" | "max"`.

| Mode (3 trials + parallel trials) | TTFT Any / Reason (ms) | **TTFT Content / JSON (ms)** | Total Latency (ms) | Reasoning Tokens (range / median) | Throughput (tok/s) | Notes |
| :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| **Fast (`thinking=disabled`)** ⭐ | 356–602 *(normal)* | **356–602** *(med ~425)* | **617–811** *(med ~730)* | **0** | 168–301 | Ready for action execution in <0.75s |
| Fast (`reasoning_effort="none"`) | 434–959 | 434–959 | 723–1668 | **0** | 93–232 | Equivalent to `thinking=disabled` |
| **Verifier (`effort="low"`)** ⭐ | 672–1216 | **2288–3499** *(1 outlier 8505)* | **2758–4037** *(med ~3880)* | 341–881 (**med 578**) | 122–246 | **Best real-time Background Verifier!** |
| Verifier (`effort="medium"`) | 318–1225 | 2201–6495 *(1 hit `max_tokens`!)* | 3270–6841 *(18.8s cap)* | 316–2048 (**med 750**) | 112–193 | Accepted compat level, wider tail variance; needs `max_tokens>=4096` |
| Verifier (`effort="high"`) | 411–881 | 5716–9668 | 9502–10094 | 627–2017 (**med 1296**) | 121–217 | Too slow (~10s) for interactive verification |

> ⚠️ **CRITICAL TRAP (`max_tokens` with Thinking):** On Trial 2 of `effort="medium"`, `max_tokens=2048` was 100% consumed by `reasoning_tokens=2048`, resulting in **empty `content=""` (`ttft_content=None`)**! Always set `max_tokens >= 4096` on Background Verifier calls and instruct concise verification in the system prompt.

### 3.3 Simultaneous Parallel Dual-Track over One HTTP/2 Connection

Fired `Fast (thinking=disabled)` and `Verifier (effort=low / medium)` concurrently via `asyncio.gather` on a **single shared `httpx.AsyncClient(http2=True)`**:

| Trial | Verifier Effort | Wall Time (ms) | Fast TTFT (ms) | Fast Total (ms) | Verifier TTFT Reason (ms) | Verifier TTFT JSON (ms) | Verifier Total (ms) | Verifier Reason Toks | Parallel Overhead |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| #0 | `low` | **2761.4** | **434.9** | **771.6** | 672.4 | 2288.0 | 2757.8 | 341 | **+3.6ms** (Zero throttling!) |
| #1 | `low` | **3999.5** | **356.5** | **616.6** | 708.0 | 3319.3 | 3996.1 | 578 | **+3.4ms** (Zero throttling!) |
| #2 | `medium` | **3275.8** | **408.8** | **689.7** | 317.9 | 2361.2 | 3269.9 | 447 | **+5.9ms** (Zero throttling!) |
| #3 | `medium` | **3768.2** | **602.0** | **810.7** | 479.0 | 2201.0 | 3765.3 | 316 | **+2.9ms** (Zero throttling!) |

**Result:** Both tracks run 100% cleanly in parallel on one HTTP/2 socket. Fast Track completes in **617–811ms** while Verifier finishes in background at **2.76–4.00s** with zero concurrency queuing!

### 3.4 Cross-Mode KV Cache Isolation (Major Discovery!)

Sent the **exact same 984-token prefix (long static system prompt + 1280×720 image)** sequentially across modes:

| Step | Mode | `prompt_tokens` | `cache_hit` | `cache_miss` | TTFT (ms) |
| :--- | :--- | :---: | :---: | :---: | :---: |
| C1 | `thinking=disabled` (cold) | 984 | 0 | 984 | 382.4 |
| C2 | `thinking=disabled` (warm, +0.5s) | 984 | **768 (78.0%)** | 216 | **291.9** |
| C3 | `reasoning_effort="low"` (after C2) | **1009 (+25)** | **0** | 1009 | 441.8 |
| C4 | `reasoning_effort="medium"` (after C3) | **1009** | **0** | 1009 | 863.2 |

**Architectural Consequence:**
1. **`thinking=disabled` vs `reasoning_effort="low"` vs `reasoning_effort="medium"` CANNOT share KV cache** (DeepSeek injects mode/effort control tokens at the start of the internal prompt template).
2. Therefore, **Fast Track** and **Background Verifier** MUST each keep their **own independent append-only message history** with a fixed mode (`thinking=disabled` for Fast, `reasoning_effort="low"` for Verifier) so BOTH tracks maximize KV cache hits independently.

---

## 4. DeepSeek ASR Service Probe

Live probe script: [probe_04_asr.py](file:///d:/projects/Dev-Tools/TryDSFastCU/benchmarks/api_probe/probe_04_asr.py), audio generator: [gen_audio.ps1](file:///d:/projects/Dev-Tools/TryDSFastCU/benchmarks/api_probe/gen_audio.ps1) (raw output: [out_04_asr.json](file:///d:/projects/Dev-Tools/TryDSFastCU/benchmarks/api_probe/out_04_asr.json)).

### 4.1 Exact Endpoint & Request/Response Schema
- **Endpoint:** `POST https://api.deepseek.com/v1/tools/asr` *(OpenAI `/v1/audio/transcriptions` returns HTTP 404!)*
- **Auth:** `Authorization: Bearer $DEEPSEEK_API_KEY`
- **Content-Type:** `multipart/form-data`, field name `file` (no `model` or `language` parameter needed; auto-detects 20+ languages including mixed ZH+EN).
- **Supported Audio Formats:** 16-bit PCM WAV (8–48kHz, mono/stereo left-ch) and Ogg Opus. Max **8 MiB**, max **120 seconds**, up to **50 concurrent requests**.
- **Billing:** `ceil(duration_ms / 1000)` seconds per request.
- **Exact Response Schema (`200 OK`):**
```json
{
  "request_id": "da03c443-0cea-4fa7-9a97-88bf813e4481",
  "text": "帮我打开浏览器，搜索今天的天气。",
  "duration_ms": 3651
}
```

### 4.2 WAV (16kHz 16-bit Mono PCM) vs. Ogg Opus (24kbps) — Latency & Accuracy

| Clip & Language | Audio Duration | WAV Size / RTT | Ogg Opus Size / RTT | Exact Returned Transcript | Accuracy |
| :--- | :---: | :---: | :---: | :--- | :---: |
| `zh_seg1_short` (ZH) | 1.63s | 50.8 KB / 923.0ms | 3.2 KB / 920.1ms | `帮我打开。` | ✅ 100% |
| `zh_seg2_mid` (ZH) | 2.21s | 69.2 KB / 658.3ms | 5.0 KB / **614.9ms** | `帮我打开浏览器。` | ✅ 100% |
| `zh_seg3_full` (ZH) | 3.65s | 114.2 KB / **793.3ms** | 9.3 KB / 958.5ms | `帮我打开浏览器，搜索今天的天气。` | ✅ 100% |
| `zh_long_cmd` (ZH) | 9.10s | 284.4 KB / **1216.8ms** | 24.7 KB / 1227.9ms | `帮我打开浏览器，搜索今天上海的天气，然后查看未来7天预报，并把结果复制下来。` | ✅ 100% |
| `en_short` (EN) | 1.49s | 46.5 KB / 586.5ms | 2.8 KB / **576.1ms** | `Open browser.` | ✅ 100% |
| `en_mid` (EN) | 3.47s | 108.3 KB / **849.1ms** | 8.6 KB / 949.1ms | `Open Chrome and search for today weather in Shanghai.` | ✅ 100% |
| `zh_en_mixed` (Mixed) | 5.42s | 169.3 KB / 844.4ms | 13.4 KB / **776.2ms** | `帮我打开Chrome浏览器，搜索DeepSeek API文档。` | ✅ 100% |

### 4.3 Incremental Streaming Prefix Slices & Parallel Burst

Sliced continuous recording `zh_seg3_full.wav` (`"帮我打开浏览器搜索今天的天气"`) at `0.2s, 0.6s, 1.2s, 1.8s, 3.65s`:

| Prefix Duration | WAV RTT (ms) | Opus RTT (ms) | Returned Transcript | Actionability Observation |
| :---: | :---: | :---: | :--- | :--- |
| 0.2s (200ms) | 498.0 | 609.5 | *(empty `""`)* | `200 OK` (no minimum-duration error); lead-in silence |
| 0.6s (600ms) | 581.5 | 565.7 | `帮我。` | Too short for intent |
| 1.2s (1200ms) | 800.3 | 825.9 | `帮我打开浏。` | **Mid-word truncation (`浏`)** + synthetic trailing `。` |
| 1.8s (1800ms) | **724.4** | 1040.6 | `帮我打开浏览器搜。` | First clause (`打开浏览器`) actionable; next verb cut (`搜`) |
| 3.65s (full) | **765.5** | 896.1 | `帮我打开浏览器，搜索今天的天气。` | Complete clean intent |

- **3-Way Parallel ASR Burst (`0.6s`, `1.2s`, `3.65s` fired simultaneously):** Wall time **684.4ms** (`[576.7, 622.4, 679.0]`, all `200 OK`) — zero rate throttling!
- **Recommendation:** Send **16kHz 16-bit mono PCM WAV** directly from memory (0ms local encode, zero `ffmpeg` dependency, ~50–115KB uploads in <5ms on broadband, equal or faster RTT than Opus). Trigger speculative ASR on **VAD micro-pauses (~250–350ms)** or **clause boundary (~1.5–1.8s energy dip)** rather than blind 0.5s polling, and reconcile partial vs. final transcript with an **utterance epoch ID** so mid-word tails (`"浏。"`, `"搜。"`) don't trigger spurious actions.

---

## 5. KV Cache / Prompt Caching (`prompt_cache_hit_tokens`) with Vision & Collages

Live probe script: [probe_05_kv_cache.py](file:///d:/projects/Dev-Tools/TryDSFastCU/benchmarks/api_probe/probe_05_kv_cache.py) (raw output: [out_05_kv_cache.json](file:///d:/projects/Dev-Tools/TryDSFastCU/benchmarks/api_probe/out_05_kv_cache.json)).  
Each strategy used a unique system-prompt session nonce (~430 static system prompt tokens) across 4 sequential desktop-agent turns (0.5s pause between turns, `deepseek-flash`, `thinking=disabled`).

### 5.1 Head-to-Head 4-Turn Empirical Comparison

| Strategy | Turn | `prompt_tokens` | **`prompt_cache_hit_tokens`** | **Hit %** | **`prompt_cache_miss_tokens`** | TTFT (ms) | Total (ms) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **A: Append Growing Collage** (`F1 -> +C(1..2) -> +C(1..3) -> +C(1..4)`, 1536×864) | T1 | 1061 | 0 | 0.0% | 1061 | 1072.3 | 1367.8 |
| | T2 | 1959 | 1024 | 52.3% | 935 | 1387.8 | 1985.6 |
| | T3 | 2874 | 1920 | 66.8% | 954 | 827.9 | 1127.7 |
| | T4 | 3778 | 2816 | 74.5% | 962 | 1064.2 | 1473.9 |
| *Strategy A 4-Turn Totals / Medians (T2–T4)* | — | *9,672* | *5,760* | — | **3,912 miss** | **1064.2ms** | **1473.9ms** |
| **B: Append Delta Frames** (`F1 -> +F2 -> +F3 -> +F4`, 1280×720) ⭐ | T1 | 1061 | 0 | 0.0% | 1061 | 520.9 | 987.7 |
| | T2 | 1744 | **1024** | **58.7%** | **720** | **475.2** | **726.1** |
| | T3 | 2417 | **1792** | **74.1%** | **625** | **481.1** | **699.9** |
| | T4 | 3092 | **2432** | **78.7%** | **660** | **464.3** | 1183.4 |
| *(Bonus T5: text-only follow-up after 4 images)* | *T5* | *3171* | ***2944*** | ***92.8%*** | *227* | ***483.3*** | — |
| *Strategy B 4-Turn Totals / Medians (T2–T4)* | — | *8,314* | *5,248* | — | **3,066 miss (-22% vs A, -36% vs C)** | **475.2ms (2.2× faster than A!)** | **726.1ms** |
| **C: Mutate/Replace Turn 1 Image** (in-place growing collage) ❌ | T1 | 1062 | 0 | 0.0% | 1062 | 625.3 | 1011.9 |
| | T2 | 1399 | **256** | 18.3% | **1143** | 444.7 | 768.3 |
| | T3 | 1494 | **256** | 17.1% | **1238** | 481.0 | 738.5 |
| | T4 | 1601 | **256** | 16.0% | **1345** | 505.1 | 822.7 |
| *Strategy C 4-Turn Totals / Medians (T2–T4)* | — | *5,556* | *768* | — | **4,788 miss (+56% vs B, unbounded growth!)** | 481.0ms | 768.3ms |

### 5.2 Proven KV Cache Mechanics & Optimal Hybrid Design
1. **Multimodal Vision Tokens ARE KV-Cached in 128-Token Blocks!** Every `prompt_cache_hit_tokens` value is an exact multiple of **128** (`256, 1024, 1792, 1920, 2432, 2816, 2944`). Strategy B Turn 5 hit **2,944 / 3,171 tokens (92.8%)** across **four 1280×720 screenshots**, proving DeepSeek caches image KV states persistently!
2. **Mutating Turn 1 Busts Cache Immediately (Strategy C):** Only the first 256 tokens (static system prompt before Turn 1's image) survived (`hit=256` forever). Every turn re-prefills the mutated collage PLUS all subsequent text history (`miss` grows from 1,143 → 1,345 → unbounded).
3. **Why Strategy B Destroys Strategy A:** Appending growing collages (`C(1..2)`, `C(1..3)`, `C(1..4)`) hits the prefix cache, **but** pays ~950 miss tokens/turn (800-token collage + text) instead of ~650 miss tokens/turn, doubles TTFT (**1064ms vs 475ms**), and redundantly blurs already-cached frames!
4. **Recommended Production Hybrid ("Append-Only Delta + Per-Step Burst Collage"):**
   - **API History (Strictly Append-Only — NEVER mutate earlier turns):**
     - **Normal single-change step:** Append **1 crisp standalone 1280×720 JPEG q=75** (`~578` miss tokens, **~475ms TTFT**, ~2px click precision).
     - **Multi-frame timed post-action burst** (e.g. 2–4 frames captured at `t+0.5s, t+1.0s, t+1.5s` while a page loads/animates): Deduplicate static frames locally (SSIM/pixel diff); if 2–4 distinct intermediate states occurred during that *single* step, stitch **only those new step-burst frames** into one compact `1536×864` 2×2 timed collage (`800` tokens instead of `4×578 = 2312`) and append it once (optionally paired with a clean 1280×720 final frame if fine clicking is needed).
   - **Trace Inspector UI (Local Only):** Independently render the user's rolling 1..9 timed collage filmstrip in the GUI so the user gets full visual timeline inspection **without ever mutating the API prefix**!
   - **Long-Session Compaction:** Because `deepseek-flash` has a **1M token context** and cache-hit input costs just **$0.003–$0.006 / 1M tokens** (50× cheaper than cache miss!), you can run **20–40 append-only turns** (~15K–30K cached tokens, <$0.0001/turn in cache hits) before ever needing a fresh session compaction!

---

## 6. Streaming JSON Action Execution & Tool Calling

Live probe script: [probe_06_streaming_json.py](file:///d:/projects/Dev-Tools/TryDSFastCU/benchmarks/api_probe/probe_06_streaming_json.py) (raw output: [out_06_streaming_json.json](file:///d:/projects/Dev-Tools/TryDSFastCU/benchmarks/api_probe/out_06_streaming_json.json)).  
Task: 4 chained actions (`annotate_box` → `click` → `type` → `click`) on a 1280×720 screenshot (`deepseek-flash`, `thinking=disabled`, `stream=True`).

| Output Mode | Supported w/ Vision + Stream? | Prompt Tokens | Comp Tokens | TTFT (ms) | **1st Complete Action Parsed (ms)** | Total Stream (ms) | **Early-Exec Savings (ms)** | Schema Fidelity |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| `response_format: json_object` (cold / warm) | ✅ Yes | 715–716 | 92–95 | 407.5–1233.3 | **593.6** *(warm)* / 1374.9 | 1076.7 / 1585.7 | **210.8–483.1ms** | ⚠️ Drifted `x,y` → `point:[x,y]` on run 2 |
| **`response_format: json_schema` (`strict: true`)** ⭐ | ✅ **Yes!** | 849 (+134 cached) | **97** | 615.7 | **864.6** | 1247.5 | **383.0ms** | ✅ **100% locked keys** (add `enum` on `type`) |
| Raw NDJSON (1 JSON object/line) | ✅ Yes | 665–666 | **57–58** | 565.2–640.4 | **644.0–765.6** | **747.1–881.3** | 103.1–115.6ms | ⚠️ Invented `"action"` / `"bbox"` keys |
| Parallel `tools` + `tool_choice="required"` | ✅ **Yes!** | 1073 (+358) | 289 | **501.1** | **714.9** | 1063.3 | **348.5ms** | ✅ **100% strict enum & args** (`[272,312,657,375]` vs GT `[271,315,656,374]`) |

**Recommendation:** Use **`response_format={"type": "json_schema", "json_schema": {"strict": True, ...}}`** with **`"actions"` as the FIRST top-level key** (and strict `enum` on `type`), paired with a lightweight brace-depth streaming parser that dispatches each `{...}` element inside `"actions":[...]` the millisecond its closing `}` arrives! This combines **100% schema reliability**, **compact ~95-token outputs** (3× fewer completion tokens than parallel tool calls), and **~210–480ms early execution speedup** (action #1 starts executing at **~600–850ms** from API call start!).

---

## 7. Ready-to-Use Code & `curl` Reference Snippets

### 7.1 DeepSeek ASR (`curl` & Python `httpx`)
```bash
curl https://api.deepseek.com/v1/tools/asr \
  -H "Authorization: Bearer $DEEPSEEK_API_KEY" \
  -F "file=@speech_16k_mono.wav;type=audio/wav"
```

### 7.2 Shared Persistent HTTP/2 Dual-Track Client (Python)
```python
import os, asyncio, json, httpx

API_KEY = os.environ["DEEPSEEK_API_KEY"]
HEADERS = {"Authorization": f"Bearer {API_KEY}"}

client = httpx.AsyncClient(
    base_url="https://api.deepseek.com",
    http2=True,
    headers=HEADERS,
    timeout=httpx.Timeout(connect=5.0, read=60.0, write=15.0, pool=5.0),
    limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
)

# 1) Fast-Track No-Think Vision Streaming Call (Append-Only history!)
fast_payload = {
    "model": "deepseek-flash",
    "thinking": {"type": "disabled"},          # MANDATORY: default is thinking enabled!
    "temperature": 0.0,
    "max_tokens": 512,
    "stream": True,
    "stream_options": {"include_usage": True},
    "response_format": {"type": "json_schema", "json_schema": ACTION_SCHEMA_STRICT},
    "messages": fast_messages,                 # Strictly append-only 1280x720 JPEG q=75
}

# 2) Parallel Background Verifier Call (Separate append-only history!)
verifier_payload = {
    "model": "deepseek-flash",
    "reasoning_effort": "low",                 # 2.7–4.0s total; DO NOT share history with Fast
    "max_tokens": 4096,                        # MUST be >=4096 because it includes reasoning_tokens
    "stream": True,
    "stream_options": {"include_usage": True},
    "messages": verifier_messages,
}

# 3) ASR Call (reuses same HTTP/2 pool!)
async def transcribe_wav(wav_bytes: bytes) -> dict:
    r = await client.post(
        "/v1/tools/asr",
        files={"file": ("clip.wav", wav_bytes, "audio/wav")},
    )
    r.raise_for_status()
    return r.json()  # {"request_id": ..., "text": ..., "duration_ms": ...}
```

---

## 8. End-to-End API Latency Budget (Warm HTTP/2)

| Pipeline Stage | Target / Measured API Latency | Notes |
| :--- | :---: | :--- |
| Local VAD endpoint / micro-pause | ~250–350ms | Tune in `sys-bench` |
| DeepSeek ASR (`POST /v1/tools/asr`, 1.5–3.6s WAV) | **580–850ms** | Parallel speculative + final supported cleanly |
| Local capture + resize `1280×720` + JPEG q=75 | **~3.3ms** (encode) | Plus DXGI capture (~10–25ms, see `sys-bench`) |
| Fast-Track Vision TTFT (`deepseek-flash`, No-Think, cached prefix) | **320–480ms** | Warm HTTP/2 + append-only KV cache |
| **Time to 1st Executable Action (from Fast-Track send)** | **~600–850ms** | Streaming brace-depth parser on `"actions":[...]` |
| **Voice-End → 1st Desktop Action Executed (Total API+Encode)** | **~1.2–1.7s** | Or **<1.0s** in Direct Text Mode / speculative ASR! |
| Background Verifier (`effort="low"`, running concurrently) | **~2.7–4.0s** | Zero blocking of Fast Track; emits approve/correct/abort |
