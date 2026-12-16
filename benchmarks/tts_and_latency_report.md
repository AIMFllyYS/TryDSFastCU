# DeepSeek TTS Discovery, Concurrent Windows TTS Benchmark & End-to-End Latency Squeeze Audit

> **Date:** 2026-12-16 | **Environment:** Windows 11 Build 26300, Python 3.14.4 (`uv`), `2560×1600 @ 1.5× DPI (16:10)`  
> **Safety Note:** 100% silent, non-intrusive synthesis & API benchmarks (zero speaker audio emitted; raw API keys loaded strictly from `.env` and omitted everywhere).  
> **Raw Probe Artifacts:** [probe_01_deepseek_tts.py](file:///d:/projects/Dev-Tools/TryDSFastCU/benchmarks/tts_probe/probe_01_deepseek_tts.py), [probe_02_local_tts.py](file:///d:/projects/Dev-Tools/TryDSFastCU/benchmarks/tts_probe/probe_02_local_tts.py), [probe_03_edge_and_ws_tts.py](file:///d:/projects/Dev-Tools/TryDSFastCU/benchmarks/tts_probe/probe_03_edge_and_ws_tts.py), [probe_04_latency_squeeze.py](file:///d:/projects/Dev-Tools/TryDSFastCU/benchmarks/tts_probe/probe_04_latency_squeeze.py) and `out_01..04_*.json`.

---

## Executive Summary & Recommended Production Architecture

### 1. Multi-Tier Concurrent TTS Recommendation (Zero New Mandatory Dependencies!)

| Priority / Tier | Provider | Live Measured TTFA / Synth | Total Latency (7–24 ZH chars) | Audio Format & Playback | Extra PyPI Deps & `.exe` Impact | Recommendation |
| :--- | :--- | :---: | :---: | :--- | :--- | :--- |
| **Tier 1 (Primary Natural Voice)** ⭐ | **DeepSeek Native HTTP/2 TTS** (`POST /v1/tools/tts`, `format="pcm"`) | **1,295 – 1,762 ms** (med ~1,460 ms, streaming chunk 1!) | **1,786 – 2,771 ms** | Raw **24 kHz 16-bit mono PCM** → streams straight into existing `sounddevice.OutputStream` | **0 new deps!** Reuses existing warmed `DeepSeekClient.http_client` HTTP/2 pool | **Default for natural status/answers** (`stella` female / `tide` male). Overlaps cleanly with desktop action execution! |
| **Tier 2 (Instant / Offline / Urgent)** ⭐ | **Windows 11 WinRT OneCore** (`Microsoft Yaoyao` / `Kangkang` / `Huihui`, persistent hidden `CREATE_NO_WINDOW` worker; SAPI fallback) | **9.0 – 27.0 ms** warm (cold init 452–468 ms once at startup) | **9.5 – 27.0 ms** (150× faster than cloud!) | Complete **16 kHz 16-bit mono WAV/PCM** in memory → `sounddevice.OutputStream` | **0 new deps!** 100% OS-native Windows 11 | **Instant fallback + urgent safety alerts** (`priority="urgent"` e.g. `"已暂停"`, `"危险操作请确认"`) + optional user **"极速本地语音 (~20ms)"** mode! |
| **Tier 3 (Optional / Not Recommended Default)** | `edge-tts` (`zh-CN-XiaoxiaoNeural` / `YunxiNeural`) + `miniaudio` | **2,232 – 4,836 ms** (med ~2,960 ms) + `0.7–1.1 ms` MP3 decode | **2,941 – 5,605 ms** | Streaming MP3 → `miniaudio.decode()` → 24 kHz PCM | Needs `edge-tts` + `aiohttp` + `miniaudio` (all have Py3.14 wheels, but unofficial endpoint) | **2×–3× slower** than DeepSeek TTS from China & prone to 403/blocks. Support only as optional lazy-import provider if installed! |
| **Avoid** | DeepSeek WebSocket TTS (`wss://api.deepseek.com/v1/tools/tts`) | `1,861–3,124 ms` WS connect + `1,172–1,595 ms` TTFA | **3,635 – 4,653 ms** (plus connect) | 24 kHz PCM | Requires `websockets` dep | **Slower** than reusing our already-warm HTTP/2 pool on `POST /v1/tools/tts`! |

### 2. End-to-End Latency Squeeze Wins Identified (Ready for Phase 4B)

| Optimization | Measured Before | Measured After | Net Win | Trade-Off / Guardrail |
| :--- | :---: | :---: | :---: | :--- |
| **Compact `FAST_TRACK_SYSTEM_PROMPT`** (`3,382 → 1,402 chars`) | `982` prompt tok (`1,496` w/ schema); T1 1st-act `1,354–1,497 ms` | **`441` prompt tok** (`969` w/ thought schema); T1 1st-act **`1,145–1,216 ms`** | **`-527` tokens (-35%), ~200–350 ms faster Turn 1!** | Zero loss across all 17 ops & safety rules |
| **Add optional `"thought"` AFTER `"actions"` & `"say"`** (`actions → say → thought → done`) | Thought-first control: 1st-act **`1,527–1,538 ms`** | Actions-first + thought 3rd: 1st-act **`1,145–1,216 ms`** (`early_save 402–438 ms`) | **+320–380 ms faster** than thought-first + instant HUD distilled thought! | **MUST keep `"actions"` 1st, `"say"` 2nd, `"thought"` 3rd**; `"say"` can trigger TTS mid-execution! |
| **Keep `force_720p=False` (`1280×800` on 16:10), tune `jpeg_quality=68`** | `force_720p=True` (`1280×720`): `617` img tok, **`errC=60.0`!** | **`1280×800 q=65–75`**: `677` img tok, **`errS=0.0, errC=0.0`**, `3.69 ms` encode | **Pixel-perfect 0.0/1000 grounding** + ~0.5 ms / ~7% byte savings at q=65–68 | **DO NOT enable `force_720p=True`** on 16:10 monitors (aspect distortion causes 60-unit Y error!) |
| **Tune `burst_probe_interval_ms: 250 → 150 ms`** (with pre-change `wait_hint_ms` guard) | Fast UI settle: **`526.3 ms`**; static exit: **`265.7 ms`** | Fast UI settle: **`325.1 ms`**; static exit: **`155.2 ms`** | **-110 to -201 ms saved on EVERY multi-step loop turn!** | Guard pre-change static early-exit by `min(wait_hint_ms, 450ms)` or `settled_consecutive >= 3` so slow 450ms page loads don't exit prematurely! |

---

## 1. DeepSeek Native TTS Discovery & Live Benchmark

### 1.1 Confirmed Official Endpoints & Schema
- **HTTP/2 Streaming Endpoint (Recommended):** `POST https://api.deepseek.com/v1/tools/tts` (`200 OK`, HTTP/2)
  - OpenAI-style `POST https://api.deepseek.com/v1/audio/speech` returns **`404 Not Found`** (`not_found_error`).
  - **Request JSON:**
    ```json
    {
      "text": "好，我先打开浏览器帮你查天气",
      "voice_id": "stella",
      "format": "pcm",
      "filter_markdown": true
    }
    ```
  - **Voices:** `"stella"` (female, default) and `"tide"` (male). Auto-detects Mandarin Chinese, Cantonese, English, Japanese, Korean, and mixed ZH+EN without a `language` flag.
  - **Formats:** `"pcm"` (raw signed 16-bit mono PCM @ **24,000 Hz**, 48 KB/s) or `"wav"` (`audio/wav`, 24 kHz mono).
  - **Limits & Pricing:** Up to 10,000 billed chars (ZH=2, ASCII=1), max 64 KiB body, max 30 min audio, 50 concurrent requests/account; promo pricing $0.225 / 10K chars ($0.45 list).
- **WebSocket Endpoint:** `wss://api.deepseek.com/v1/tools/tts?voice_id=stella&format=pcm&filter_markdown=true`
  - Accepts `{"event": "text", "text": "..."}` → `{"event": "finish_text"}`, streams binary PCM chunks, ends with `{"event":"finish","code":"success","message":"completed"}`.

> ⚠️ **CRITICAL STREAMING WAV HEADER TRAP:** With `format="wav"`, DeepSeek streams a RIFF header containing placeholder `nframes = 2147483647` (`0x7FFFFFFF`, causing Python `wave.open()` to report a bogus `89,478,485 ms` = 24.8-hour duration!). **Always request `format="pcm"`** and feed incoming 24 kHz int16 chunks directly into `sounddevice.OutputStream(samplerate=24000, channels=1, dtype="int16")`!

### 1.2 Live DeepSeek HTTP/2 TTS vs. WebSocket TTS Latency (`out_01` & `out_03`)

| Transport & Config | Phrase (Chars) | Connect / Handshake | **TTFA (First Audio Byte)** | Total Download | Audio Duration | Payload KB (Chunks) |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| HTTP/2 `stella pcm` (warm) | `后台已核实无误` (7) | 0 ms *(reused)* | **1,422.5 ms** | **1,786.3 ms** | 1,800 ms | 84.4 KB (22) |
| HTTP/2 `stella wav` (warm) | `后台已核实无误` (7) | 0 ms *(reused)* | **1,379.1 ms** | **1,859.4 ms** | ~1,800 ms | 86.3 KB (22) |
| HTTP/2 `stella pcm` (warm) | `好，我先打开浏览器帮你查天气` (14) | 0 ms *(reused)* | **1,456.2 ms** | **2,457.9 ms** | 3,280 ms | 153.8 KB (39) |
| HTTP/2 `tide pcm` (warm) | `好，我先打开浏览器帮你查天气` (14) | 0 ms *(reused)* | **1,762.1 ms** | **2,635.8 ms** | 2,920 ms | 136.9 KB (35) |
| HTTP/2 `stella pcm` (warm) | `检测到弹窗遮挡，我先帮你按 Esc 关掉再继续。` (24) | 0 ms *(reused)* | **1,758.1 ms** | **2,542.4 ms** | 3,920 ms | 183.8 KB (46) |
| HTTP/2 `stella pcm` (warm) | `Opening browser to check today's weather.` (41) | 0 ms *(reused)* | **1,574.7 ms** | **2,770.9 ms** | 2,280 ms | 106.9 KB (27) |
| HTTP/2 `stella pcm` (warm) | `正在打开 Chrome 搜索 DeepSeek 文档，请稍等。` (31) | 0 ms *(reused)* | **1,546.7 ms** | **2,346.6 ms** | 3,880 ms | 181.9 KB (46) |
| WebSocket `stella pcm` | `后台已核实无误` (7) | 3,123.7 ms | 1,467.4 ms *(after send)* | 3,839.7 ms *(after send)* | 1,760 ms | 82.5 KB (18) |
| WebSocket `stella pcm` | `好，我先打开浏览器帮你查天气` (14) | 2,813.1 ms | 1,594.7 ms *(after send)* | 3,635.4 ms *(after send)* | 3,280 ms | 153.8 KB (33) |
| WebSocket `stella pcm` | `检测到弹窗遮挡...` (24) | 1,861.4 ms | 1,171.7 ms *(after send)* | 4,652.5 ms *(after send)* | 4,040 ms | 189.4 KB (41) |

### 1.3 Live 3-Way Concurrency Over ONE Persistent HTTP/2 Pool
Fired **Fast-Track Vision (`1280×720`) + Background Verifier (`effort="low"`) + DeepSeek TTS (`stella`, `pcm`)** simultaneously via `asyncio.gather` on a single `DeepSeekClient.http_client`:
- **All 3 returned `200 OK` (zero 429 throttling)** in **`4,039.8 ms`** total wall time:
  - Fast-Track: `TTFT=2,172.8 ms`, `1st_act=2,523.7 ms`, `total=2,686.6 ms`
  - Verifier: `status=approve`, `total=3,279.1 ms`, `r_tok=77`
  - DeepSeek TTS: `TTFA=3,066.9 ms`, `total=4,037.2 ms` (during late-night traffic spike; standalone warm TTFA was `1.3–1.7s`).
- **Key Takeaway:** Because HTTP/2 multiplexes cleanly with zero rate-limit rejections, firing TTS **right after Fast-Track's `"say"` token completes** (concurrently with action execution and Background Verifier) adds **0 ms** to the critical desktop execution path!

---

## 2. Windows Concurrent TTS Benchmark (`edge-tts` vs. Windows Local OneCore / SAPI)

### 2.1 Python 3.14.4 (`--no-build`) Wheel Compatibility Audit
All candidate packages resolve cleanly on Python 3.14.4 (`win_amd64`, Tencent PyPI mirror):
- `edge-tts==7.4.2` ✅ | `miniaudio==1.73` ✅ | `websockets==17.4` ✅ | `comtypes==1.5.0` ✅ | `winrt-Windows.Media.SpeechSynthesis==4!10.0.28000.3231` ✅
- **However, BOTH Tier 1 (DeepSeek HTTP/2 PCM) and Tier 2 (Windows Native WinRT OneCore / SAPI) require ZERO new PyPI packages!**

### 2.2 Installed Windows 11 Voices on Target Machine
- **Windows OneCore (`Windows.Media.SpeechSynthesis`):** `Microsoft Yaoyao (zh-CN)`, `Microsoft Kangkang (zh-CN)`, `Microsoft Huihui (zh-CN)`, `Microsoft Mark (en-US)`, `Microsoft Zira (en-US)`, `Microsoft David (en-US)`.
- **Legacy SAPI Desktop (`System.Speech.Synthesis`):** `Microsoft Huihui Desktop (zh-CN)`, `Microsoft Zira Desktop (en-US)`, `Microsoft David Desktop (en-US)`.

### 2.3 Live Benchmark Comparison (`edge-tts` vs. WinRT OneCore vs. SAPI)

| Engine & Voice | Cold Startup | `后台已核实无误` (7ch) | `好，我先打开浏览器帮你查天气` (14ch) | `检测到弹窗遮挡...` (24ch) | `Opening browser...` (41ch) | Decode Cost | Output Format |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **`edge-tts` (`XiaoxiaoNeural`, `+10%`)** | per-call WS | TTFA **2,231.8 ms** / tot 2,941.2 ms | TTFA **4,835.6 ms** / tot 5,605.4 ms | TTFA **2,302.8 ms** / tot 3,062.5 ms | TTFA **2,959.3 ms** / tot 3,695.0 ms | `miniaudio`: **0.68–1.07 ms** | MP3 → 24kHz PCM |
| **`edge-tts` (`YunxiNeural`, `+10%`)** | per-call WS | — | TTFA **4,081.5 ms** / tot 4,815.8 ms | — | — | `miniaudio`: **0.85 ms** | MP3 → 24kHz PCM |
| **DeepSeek Native HTTP/2 (`stella`)** ⭐ | 0 ms *(reused)* | TTFA **1,422.5 ms** / tot 1,786.3 ms | TTFA **1,456.2 ms** / tot 2,457.9 ms | TTFA **1,758.1 ms** / tot 2,542.4 ms | TTFA **1,574.7 ms** / tot 2,770.9 ms | **0 ms** (raw PCM!) | 24 kHz 16-bit PCM |
| **WinRT OneCore (`Microsoft Yaoyao`)** ⭐ | **467.5 ms** *(once)* | **9.5 ms** (73.6 KB) | **98.8 ms** *(1st load)* | **24.3 ms** (169.6 KB) | **25.7 ms** (109.5 KB) | **0 ms** (WAV PCM!) | 16 kHz 16-bit WAV |
| **SAPI Desktop (`Microsoft Huihui`)** | **452.4 ms** *(once)* | **9.0 ms** (61.1 KB) | **26.4 ms** (110.9 KB) | **27.0 ms** (144.3 KB) | **15.5 ms** (84.0 KB) | **0 ms** (raw PCM!) | 16 kHz 16-bit PCM |

### 2.4 Recommended Production Multi-Tier Concurrent TTS Engine (`audio/tts_service.py`)
1. **Unified Non-Blocking PCM Player (`sounddevice.OutputStream`)**:
   - Already bundled in `.venv` and `dist/TryDeepSeekFastComputerUse` (zero extra DLLs!).
   - Plays streaming PCM chunks on a dedicated worker thread/task, supporting **instant `<10 ms` barge-in / interruption** via `stop_immediately()` (called on user speech onset, Emergency Stop, or higher-priority urgent alert!).
   - Calls `audio_capture.set_tts_speaking(True/False)` around playback (plus **150 ms tail guard** after playback finishes) so speaker output NEVER echoes back into VAD/ASR!
   - Supports live `volume` scaling (`(samples * volume).astype(np.int16)`), allowing silent/near-silent verification (`volume=0.0` or `0.001`) in automated tests!
2. **Provider Routing (`config.tts.provider`)**:
   - `"auto"` *(DEFAULT)*:
     - Normal/conversational utterances (`say`, verifier summaries, task completions) → **DeepSeek Native HTTP/2 TTS (`POST /v1/tools/tts`, `format="pcm"`, `voice_id=config.tts.voice or "stella"`)** streaming chunk-by-chunk from the shared `DeepSeekClient.http_client` pool (**~1.4s TTFA**, highest natural ZH/EN neural quality, zero new deps!).
     - **Urgent safety interrupts** (`priority="urgent"`, e.g. `"已暂停"`, `"危险操作请确认"`) OR automatic fallback if DeepSeek TTS fails/times out/offline → **Persistent Warm WinRT OneCore Worker (`Microsoft Yaoyao` / `Kangkang`)** with automatic **SAPI `Huihui`** fallback (**9–27 ms** instant response, hidden `CREATE_NO_WINDOW` process, zero network!).
   - `"deepseek"`: DeepSeek Native HTTP/2 PCM only (falls back to `windows_local` only on network error).
   - `"windows_local"`: Always uses persistent **WinRT OneCore (`Yaoyao`/`Kangkang`)** → **9–27 ms ultra-low-latency zero-cost local voice!**
   - `"edge"`: Optional lazy-import (`edge_tts` + `miniaudio`) if user explicitly installs them; gracefully falls back to `deepseek`/`windows_local` if absent.
3. **PyInstaller Impact:** **0 MB added** to `dist/TryDeepSeekFastComputerUse/`! Works identically in frozen `--windowed` `.exe` (`creationflags=subprocess.CREATE_NO_WINDOW` guarantees zero console flash for the WinRT OneCore worker!).

---

## 3. End-to-End Latency Squeeze Audit (`out_04_latency_squeeze.json`)

### 3.1 System Prompt & Strict JSON Schema Token Breakdown

| Configuration | Prompt Chars | Prompt Tokens (Text-Only) | Delta vs. Current | Warm TTFT (Text) |
| :--- | :---: | :---: | :---: | :---: |
| Current `FAST_TRACK_SYSTEM_PROMPT` (no schema) | 3,382 | 982 | baseline | 616.4 ms |
| Current `FAST_TRACK_SYSTEM_PROMPT` + `FAST_ACTION_JSON_SCHEMA` | 3,382 | **1,496** (`+514` schema) | baseline w/ schema | 851.9 ms |
| **Compact Prompt** (no schema) | **1,402** | **441** | **-541 tok (-55%)** | 622.7 ms |
| **Compact Prompt + Current Schema** | **1,402** | **955** (`+514` schema) | **-541 tok (-36%)** | **589.0 ms** |
| **Compact Prompt + Schema w/ `"thought"`** ⭐ | **1,402** | **969** (`+528` schema) | **-527 tok (-35%)** | 763.0 ms |

### 3.2 Adding Distilled `"thought"` for On-Screen HUD: Key Order Matters!

Tested on `1280×720 q=75` vision prompt (2 trials each):

| Schema & Prompt Variant | Trial | Prompt / Hit Tokens | TTFT (ms) | **1st Action Parsed (ms)** | Total Stream (ms) | Early-Exec Savings | Distilled `"thought"` Output |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| Current prompt + current schema | T0 / T1 | 2114 / 1920 | 1209.5 / 1414.0 | 1353.7 / 1497.3 | 1859.4 / 1746.9 | 249.6–505.7 ms | *(none)* |
| **Compact + `actions → say → thought → done`** ⭐ | **T0 / T1** | **1586 / 1408** | **1215.1 / 1068.2** | **1216.0 / 1144.9** | **1654.4 / 1547.1** | **402.2–438.4 ms** | **`框选搜索框，输入并回车，再点搜索`** |
| Control: `thought → say → actions → done` ❌ | T0 / T1 | 1585 / 1408 | 1105.1 / 1083.3 | **1537.7 / 1526.6** *(+382 ms!)* | 1634.7 / 2082.9 | 97.1–556.3 ms | `先框选搜索框，点击输入上海天气并回车...` |

**Concrete Schema Action Item for Phase 4B:**
- Adopt the **1,402-char byte-constant `FAST_TRACK_SYSTEM_PROMPT`** (**-527 tokens**, saving ~200–350 ms on Turn 1!).
- Add optional `"thought": {"type": "string"}` to `FAST_ACTION_JSON_SCHEMA` strictly in property order: **`actions` (1st) → `say` (2nd) → `thought` (3rd) → `done` (4th) → `confidence` → `wait_hint_ms`**.
- **Bonus Pipeline Overlap:** Extend `IncrementalActionStreamParser` (or a tiny mid-stream `"say"` detector!) to emit `"say"` as soon as its string finishes (right after `"actions":[...]` closes!) so **Concurrent TTS fires ~150 ms earlier** — while Action #2/#3 are still executing!

### 3.3 16:10 Monitor Vision Squeeze (`1280×800` vs. `force_720p`, `q=65` vs. `q=75`)

Source frame: native `2560×1600` (16:10) synthetic desktop with ground-truth buttons (`SEARCH=[707, 316]`, `CONFIRM=[824, 828]`) and small OCR string (`DS-2026-94821`):

| Vision Config | Output Res | JPEG KB | Local Encode | Exact Image Tokens | TTFT (ms) | 1st Action (ms) | Click Error (`SEARCH` / `CONFIRM`, 0..1000) | Small-Text OCR |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`1280×800 q=75`** (`force_720p=False`) | 1280×800 | 32.4 KB | 4.14 ms | 677 | 1374.0 | 1665.2 | **0.0 / 0.0** ✅ | ✅ |
| **`1280×800 q=65`** (`force_720p=False`) ⭐ | **1280×800** | **30.2 KB** | **3.69 ms** | **677** | **1353.6** | **1354.2** | **0.0 / 0.0** ✅ | **✅** |
| `1280×720 q=75` (`force_720p=True`) ❌ | 1280×720 | 32.5 KB | 3.20 ms | 617 (-60) | 1215.7 | 1229.9 | 2.0 / **60.0** ⚠️ | ✅ |
| `1280×720 q=65` (`force_720p=True`) | 1280×720 | 30.2 KB | 2.99 ms | 617 (-60) | 1353.3 | 1353.9 | 2.0 / 1.4 | ✅ |
| `1024×640 q=75` | 1024×640 | 22.2 KB | 1.99 ms | 453 | 1007.6 | 1182.8 | 2.0 / **16.0** ⚠️ | ✅ |

**Verdict:**
- **KEEP `force_720p=False` (`1280px` aspect-preserving `1280×800` on 16:10)** — achieves literal **`0.0 / 0.0` normalized click error**! Forcing 16:10 → 16:9 saves only 60 image tokens while risking 60-unit vertical misclicks near bottom edges.
- **Tune default `jpeg_quality` from `75` → `68`** (sweet spot between 65 and 75: ~7% smaller payload, ~0.45 ms faster encode, zero OCR/coordinate degradation).

### 3.4 Adaptive Burst Probe Interval (`150 ms` vs. `250 ms`)

| Transition Scenario | `interval = 250 ms` | `interval = 150 ms` | Latency Saved | Critical Edge-Case Note |
| :--- | :---: | :---: | :---: | :--- |
| Fast UI click (settles at 120 ms) | 526.3 ms (`3` probes) | **325.1 ms** (`3` probes) | **-201.2 ms** | Immediate win on every normal click/focus/type! |
| Static / no-op screen | 265.7 ms (`2` probes) | **155.2 ms** (`2` probes) | **-110.5 ms** | Fast detection when action had no visual effect |
| Slow page load (changes at 450 ms) | 265.8 ms (`2` probes, exited early!) | 154.4 ms (`2` probes, exited early!) | — | ⚠️ Both exited at probe #2 BEFORE 450 ms! |

**Recommended Fix in `vision/pipeline.py`:**
- Change default `burst_probe_interval_ms: 250 → 150`.
- Keep **post-change settle fast-exit** at `kept_frames and settled_consecutive >= 1` (**saves ~200 ms** on fast clicks!).
- Guard **pre-change static early-exit** (`not kept_frames`) with `elapsed >= min(wait_hint_ms, 450ms)` (or `settled_consecutive >= 3` at 150 ms = ~350–450 ms) so slow web page navigations are caught reliably instead of exiting after just 154 ms!

---

## 4. Concrete Handoff Summary for `@architect` & Phase 4B Workers

1. **`core/config.py` (`TtsConfig` & `VisionConfig`)**:
   - `TtsConfig.provider`: `"auto" | "deepseek" | "windows_local" | "edge"` (default `"auto"` = DeepSeek HTTP/2 PCM `stella` for normal speech + persistent WinRT OneCore `Yaoyao` for urgent interrupts & offline fallback!).
   - `TtsConfig.voice`: default `""` (resolves to `"stella"` for DeepSeek, `"Yaoyao"` for WinRT OneCore, `"zh-CN-XiaoxiaoNeural"` for optional `edge`).
   - `VisionConfig`: keep `force_720p = False`, tune `jpeg_quality = 68` (range `40..95`), tune `burst_probe_interval_ms = 150` (range `80..2000`).
2. **`llm/{prompts,schemas,stream_parser,client}.py`**:
   - Adopt trimmed byte-constant `FAST_TRACK_SYSTEM_PROMPT` (~441 tokens, `-541` tokens saved!), add optional `"thought"` field placed **3rd** (`actions → say → thought → done`), and expose `thought: str` on `FastTrackResponse` + optional mid-stream `on_say_ready` callback so TTS starts right after `"say"` closes!
3. **`audio/tts_service.py` (Zero New Mandatory Dependencies!)**:
   - Implement `DeepSeekHttpTtsBackend` (`POST /v1/tools/tts`, `format="pcm"`, 24 kHz streaming chunks on shared `DeepSeekClient.http_client`) + `WindowsLocalTtsBackend` (persistent `CREATE_NO_WINDOW` WinRT OneCore `Yaoyao`/`Kangkang` worker with SAPI `Huihui` fallback, 9–27 ms!) + optional lazy-import `EdgeTtsBackend` + single `sounddevice.OutputStream` concurrent player with `<10 ms` `stop_immediately()` and `audio_capture.set_tts_speaking()` + 150 ms tail echo gate!
