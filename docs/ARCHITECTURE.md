# System Architecture — TryDeepSeekFastComputerUse

> **Status**: Finalized v1.0 — Concrete Implementation Blueprint (100% calibrated against [api_probe_report.md](file:///d:/projects/Dev-Tools/TryDSFastCU/benchmarks/api_probe_report.md), [sys_bench_report.md](file:///d:/projects/Dev-Tools/TryDSFastCU/benchmarks/sys_bench_report.md), and [DECISION_ANALYSIS.md](file:///d:/projects/Dev-Tools/TryDSFastCU/docs/DECISION_ANALYSIS.md)).
> **Workspace**: `d:\projects\Dev-Tools\TryDSFastCU`
> **Target Environment**: Windows 11 64-bit · Python `>=3.12,<3.15` (verified on `3.14.4` via `uv`) · Primary Monitor (Per-Monitor DPI Awareness v2).

---

## 1. High-Level System Architecture

```mermaid
flowchart TB
    subgraph UI["Qt Main Thread (PySide6-Essentials 6.12+) — WDA_EXCLUDEFROMCAPTURE (0x11)"]
        MW["MainWindow\n(Config · Live Diagnostics · History · Settings)"]
        FB["FloatingTopBar\n(Tencent-Meeting Pill · Voice/Text · Confirm Drawer)"]
        OV["AnnotationOverlay\n(Click-Through Canvas · 0.06ms Dirty-Rect Pulse)"]
        TI["TraceInspectorWindow\n(Timeline · Rolling 1..9 Filmstrip · KV Cache % · Raw JSON)"]
    end

    subgraph AUDIO["Audio Callback Thread (sounddevice PortAudio)"]
        MIC["Mono PCM Capture\n(16kHz MME or 48kHz WASAPI + 3:1 Decimate)"]
        VAD["Dual-Gate VAD (<0.015ms/20ms)\n(NumPy RMS + webrtcvad-wheels mode 2 + 250ms Pre-Roll)"]
    end

    subgraph ASYNC["Asyncio Orchestrator Thread — Single Persistent HTTP/2 Pool"]
        ASR["DeepSeek ASR\nPOST /v1/tools/asr (16kHz PCM WAV)"]
        ORCH["Dual-Track Orchestrator\n(Monotonic epoch_id · State Machine)"]
        FCTX["fast_ctx\n(Append-Only · No-Think)"]
        VCTX["verifier_ctx\n(Separate Append-Only · Low-Think)"]
        FAST["Fast-Track Caller\ndeepseek-flash · thinking=disabled\nstrict json_schema · stream=True"]
        PARSER["Incremental Brace-Depth\nJSON Action Parser (594–865ms 1st Action)"]
        MED["Background Verifier\ndeepseek-flash · reasoning_effort=low\nmax_tokens=4096 · stream=True"]
        TRACE["Disk-Backed TraceStore\n(trace.jsonl + Saved JPEGs + Local 1..9 Filmstrip)"]
    end

    subgraph LOCAL["Local Vision & Win32 Actuator (ThreadPoolExecutor max_workers=2)"]
        CAP["Win32 DIBSection BitBlt (21.5ms)\nFallback: mss.MSS() (25.0ms)"]
        DIFF["Contiguous BGRA 160×100\nINTER_NEAREST Diff (0.02ms)"]
        COL["Contiguous BGRA Resize → BGR → Markers\n→ JPEG q=75 (3.8ms 1×1 / 3.1–6.0ms 3×3)"]
        SAFE["Safety Guard\n(Risk Gate · Ctrl+Shift+F12 · Mouse Yield)"]
        EXEC["Win32 ActionExecutor\n(SendInput · UTF-16LE Unicode / Paste · Focus · dry_run)"]
    end

    MIC --> VAD -->|"WAV Bytes (0.01ms encode)"| ASR
    VAD -.->|"Hard Endpoint Parallel Pre-Capture (0ms added!)"| CAP
    FB -->|"Direct Text Intent (prev_hwnd saved)"| ORCH
    ASR -->|"Transcript (580–850ms)"| ORCH

    ORCH --> FCTX --> FAST
    ORCH --> VCTX --> MED
    FAST -->|"SSE Chunks"| PARSER
    PARSER -->|"Action #1 Immediately"| SAFE
    MED -->|"VerifierVerdict (2.7–4.0s)"| ORCH

    SAFE -->|"safe / approved"| EXEC
    SAFE -->|"destructive hold"| FB
    EXEC -->|"annotate_* ops"| OV
    EXEC -->|"Post-Action Burst Probe"| CAP
    CAP --> DIFF --> COL -->|"1280px Frame (+ Optional 1536×864 Burst Collage)"| ORCH

    ORCH --> TRACE
    ORCH -.->|"Thread-Safe Qt Signals"| FB
    TRACE -.->|"Live Stream + Rolling 1..9 Collage"| TI
```

---

## 2. Locked Technology Stack & `pyproject.toml`

Empirically validated via `uv pip compile --no-build` on **Python 3.14.4** (`win_amd64`, resolves in `54 ms`):

```toml
[project]
name = "try-ds-fast-cu"
version = "0.1.0"
description = "Ultra-low-latency Windows voice & desktop Computer Use powered by DeepSeek-V4.1-Flash"
requires-python = ">=3.12,<3.15"
dependencies = [
    "PySide6-Essentials>=6.10",       # Minimal Qt6 (2 pkgs, ~79MB; supports QT_QPA_PLATFORM=offscreen)
    "opencv-python-headless>=4.11",   # Contiguous BGRA resize, 0.02ms diff, 3.8ms JPEG q=75 (no Qt conflict)
    "numpy>=2.2",                     # Audio decimation, DIB buffer view, diff math
    "mss>=10.0",                      # Automatic fallback behind primary Win32 BitBlt DIBSection
    "sounddevice>=0.5",               # PortAudio mic capture (MME 16kHz / WASAPI 48kHz auto-fallback)
    "webrtcvad-wheels>=2.0.14",       # Prebuilt C-ext VAD (2.04µs/frame); NEVER source-only `webrtcvad`
    "httpx[http2]>=0.28",             # Single persistent HTTP/2 multiplexed client (saves 256-750ms)
    "pydantic>=2.10",                 # Config & strict payload validation
]

[project.optional-dependencies]
dev = [
    "pytest>=8.0",
    "pytest-asyncio>=0.24",
    "ruff>=0.8",
]

[project.scripts]
try-ds-fast-cu = "try_ds_fast_cu.main:main"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/try_ds_fast_cu"]

[tool.pytest.ini_options]
asyncio_mode = "auto"
markers = [
    "live_desktop: Opt-in interactive Windows desktop tests (moves cursor/keys/visible windows; skipped by default)",
    "live_api: Opt-in live DeepSeek network tests requiring DEEPSEEK_API_KEY",
]
addopts = "-m 'not live_desktop and not live_api'"
```

> **Windows `uv` Environment Notes (China / Multi-Drive)**:
> - Set `UV_LINK_MODE=copy` to prevent cross-volume hardlink warnings (`C:` cache → `D:` workspace).
> - Use Tencent PyPI mirror when installing: `uv sync --default-index https://mirrors.cloud.tencent.com/pypi/simple/`.
> - **Explicitly Banned Packages**: `dxcam`, `bettercam` (crash `0x887A0004` on hybrid AMD/NVIDIA laptop), `webrtcvad` (no wheel), full `PySide6`, `silero-vad`, `av`, `soundfile`, `pynput`, `keyboard`, `pyperclip`.

---

## 3. Repository Directory Layout (Zero-Conflict Parallel Split)

```text
d:\projects\Dev-Tools\TryDSFastCU\
├── pyproject.toml
├── .env.example                         # DEEPSEEK_API_KEY=sk-... (real .env is gitignored)
├── .gitignore
├── docs/
│   ├── DECISION_ANALYSIS.md
│   └── ARCHITECTURE.md
├── benchmarks/                          # Completed empirical reports & scripts (read-only reference)
├── data/                                # Gitignored runtime config & recorded session traces
│   ├── config.json
│   └── sessions/<YYYYMMDD_HHMMSS>_<id>/
│       ├── trace.jsonl                  # Append-only structured trace events (NO secrets)
│       └── frames/                      # Exact sent JPEGs (step_0001.jpg, burst_0002.jpg, filmstrip_0002.jpg)
├── src/
│   └── try_ds_fast_cu/
│       ├── __init__.py
│       ├── main.py                      # Entrypoint: DPI v2 init, QApplication, wires engine + UI
│       ├── core/                        # [Contract Layer — Frozen First]
│       │   ├── __init__.py
│       │   ├── config.py                # AppConfig, ModelConfig, VisionConfig, AudioConfig, SafetyConfig, .env loader
│       │   ├── models.py                # All dataclasses, Enums, TokenUsage, ActionSpec, VerifierVerdict, TraceEvent
│       │   └── events.py                # Thread-safe EventBus (pub/sub for Async Engine <-> UI / Tests)
│       ├── vision/                      # [Worker 1: Capture, Diff, Markers, Collage]
│       │   ├── __init__.py
│       │   ├── capture.py               # Win32 DIBSection BitBlt zero-copy capturer + mss.MSS() fallback + MonitorSpec
│       │   ├── diff.py                  # Contiguous BGRA 160×100 INTER_NEAREST diff (0.02ms) + settle heuristic
│       │   ├── markers.py               # Draws cursor crosshair & numbered click ripples onto BGR frames
│       │   └── collage.py               # Contiguous BGRA→BGR→JPEG q=75 encoder, 1..9 timed collage + tile cache
│       ├── audio/                       # [Worker 2: Mic, VAD, WAV, DeepSeek ASR]
│       │   ├── __init__.py
│       │   ├── capture.py               # sounddevice auto 16kHz/48kHz+3:1 decimation + 250ms pre-roll + no-mic fallback
│       │   ├── vad.py                   # Dual-gate RMS + webrtcvad-wheels (mode 2), soft pause + hard endpoint + PTT
│       │   └── asr_client.py            # Stdlib wave 16kHz PCM WAV + POST /v1/tools/asr over shared httpx client
│       ├── llm/                         # [Worker 3: DeepSeek Dual-Track Client, Schemas, Streaming Parser, KV Context]
│       │   ├── __init__.py
│       │   ├── schemas.py               # Exact strict FAST_ACTION_JSON_SCHEMA & Verifier schema helpers
│       │   ├── prompts.py               # Immutable byte-constant Fast-Track & Verifier system prompts
│       │   ├── stream_parser.py         # Incremental brace-depth parser extracting `{...}` from `"actions":[...]` mid-SSE
│       │   ├── context_manager.py       # Strict append-only KV-cache history (separate instances for Fast & Verifier)
│       │   └── client.py                # Shared persistent httpx.AsyncClient(http2=True), warmup, Fast & Verifier callers
│       ├── actuator/                    # [Worker 4: Win32 Input, Typing, Focus, Safety Guard]
│       │   ├── __init__.py
│       │   ├── windows.py               # DPI v2 init, WDA_EXCLUDEFROMCAPTURE(0x11), focus_window, prev_hwnd, UIPI check
│       │   ├── win32_input.py           # Exact (w-1) norm->phys->65535 math, sizeof(INPUT)==40, glide/click/drag/scroll/hotkey
│       │   ├── typing.py                # UTF-16LE KEYEVENTF_UNICODE (<=80 chars) + clipboard save/Ctrl+V/restore (>80 chars)
│       │   ├── safety.py                # Deterministic RiskClassifier, Ctrl+Shift+F12 RegisterHotKey, WH_KEYBOARD_LL/WH_MOUSE_LL
│       │   └── executor.py              # ActionExecutor dispatching ActionSpec (+ first-class `dry_run: bool` mode!)
│       ├── orchestrator/                # [Worker 5: Async Dual-Track State Machine & Trace Store]
│       │   ├── __init__.py
│       │   ├── trace_store.py           # Disk-backed trace.jsonl + JPEG writer + local rolling 1..9 filmstrip + KPI stats
│       │   └── engine.py                # OrchestratorEngine: epoch_id, parallel ASR+capture, Fast+Verifier sync, adaptive burst
│       └── ui/                          # [Worker 6: PySide6-Essentials GUI, Floating Bar, Overlay, Inspector]
│           ├── __init__.py
│           ├── theme.py                 # Modern dark glassmorphism & high-contrast accent QSS tokens
│           ├── main_window.py           # Control Hub: API Config, Live Diagnostics/Benchmark tab, History, Settings, Launch CTA
│           ├── floating_bar.py          # Tencent-Meeting pill (WDA_EXCLUDEFROMCAPTURE, Voice/Text toggle, ticker, confirm drawer)
│           ├── overlay_canvas.py        # Fullscreen click-through canvas (logical HiDPI coords, 0.06ms dirty-rect pulse)
│           └── trace_inspector.py       # Full Trace & Context Inspector (timeline, zoomable sent frame + 1..9 filmstrip, raw JSON)
└── tests/
    ├── test_models_and_config.py        # core/ unit tests
    ├── test_vision_pipeline.py          # vision/ diff, markers, 1..9 collage, contiguous BGRA perf tests
    ├── test_audio_vad_asr.py            # audio/ decimation, VAD endpointing, WAV header, mocked ASR tests
    ├── test_llm_stream_and_kv.py        # llm/ incremental parser, strict schema, append-only KV invariants, mocked SSE
    ├── test_actuator_dry_run.py         # actuator/ DPI math, INPUT struct size, scancodes, risk classifier, dry_run executor
    ├── test_orchestrator_engine.py      # orchestrator/ epoch cancel, Fast+Verifier race, destructive gate, burst loop
    ├── test_ui_offscreen.py             # ui/ headless QT_QPA_PLATFORM=offscreen widget, signal & QPainter tests
    └── test_e2e_live_desktop.py         # @pytest.mark.live_desktop opt-in interactive suite (NEVER run by default!)
```

---

## 4. DeepSeek API Contracts (Empirically Verified Live)

### 4.1 Shared HTTP/2 Transport Pool (`llm/client.py`)
- One `httpx.AsyncClient` shared by **Fast-Track**, **Background Verifier**, and **DeepSeek ASR**:
  - `base_url = "https://api.deepseek.com"`
  - `http2 = True` *(verified 230–750 ms faster than HTTP/1.1; zero multiplexing throttle)*
  - `timeout = httpx.Timeout(connect=5.0, read=60.0, write=15.0, pool=5.0)`
  - `limits = httpx.Limits(max_connections=16, max_keepalive_connections=8)`
- **Pre-Warmup on Streaming Mode Entry**: `GET /v1/models` (~128 ms) verifies API key, confirms `deepseek-flash` availability, and establishes warm TLS/HTTP2 (saving **256–284 ms** on Turn 1!).
- **Hard Guard**: Reject `deepseek-v4-pro` in config validation for any vision track (it returns HTTP 200 while silently dropping `image_url`).

### 4.2 DeepSeek ASR Endpoint (`audio/asr_client.py`)
- **URL**: `POST /v1/tools/asr` *(DO NOT call `/v1/audio/transcriptions` — returns 404!)*
- **Payload**: `multipart/form-data`, `files={"file": ("clip.wav", wav_bytes, "audio/wav")}`
- **Audio Format**: 16 kHz, 16-bit signed PCM, mono WAV built via stdlib `wave` + `io.BytesIO` (`0.005–0.014 ms`, max 8 MiB / 120 s).
- **Response (`200 OK`)**: `{"request_id": "...", "text": "...", "duration_ms": 2210}`.

### 4.3 Fast-Track Vision Request & Strict `json_schema` (`llm/schemas.py`)
- **Endpoint**: `POST /v1/chat/completions`
- **Mandatory Parameters**:
  - `"model": "deepseek-flash"`
  - `"thinking": {"type": "disabled"}` *(CRITICAL: `deepseek-flash` defaults to thinking enabled!)*
  - `"temperature": 0.0`
  - `"max_tokens": 768`
  - `"stream": True`
  - `"stream_options": {"include_usage": True}`
  - `"response_format": {"type": "json_schema", "json_schema": FAST_ACTION_JSON_SCHEMA}`

**Exact Locked `FAST_ACTION_JSON_SCHEMA`** (DeepSeek `strict: True` verified: supports optional properties without listing them in `required`, keeping completion outputs compact ~95 tokens!):

```python
ALL_ACTION_OPS = [
    # Mouse
    "click", "double_click", "move", "drag", "scroll",
    # Keyboard
    "type_text", "hotkey", "key_press",
    # Window & Flow Control
    "focus_window", "wait", "ask_user", "done",
    # Fullscreen Visual Annotations
    "annotate_box", "annotate_circle", "annotate_arrow", "annotate_callout", "annotate_clear",
]

FAST_ACTION_JSON_SCHEMA = {
    "name": "desktop_action_plan",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            # CRITICAL: "actions" MUST be FIRST for mid-stream Action #1 execution!
            "actions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "op": {"type": "string", "enum": ALL_ACTION_OPS},
                        "x": {"type": "integer"},
                        "y": {"type": "integer"},
                        "to_x": {"type": "integer"},
                        "to_y": {"type": "integer"},
                        "w": {"type": "integer"},
                        "h": {"type": "integer"},
                        "rx": {"type": "integer"},
                        "ry": {"type": "integer"},
                        "button": {"type": "string", "enum": ["left", "right", "middle"]},
                        "dx": {"type": "integer"},
                        "dy": {"type": "integer"},
                        "duration_ms": {"type": "integer"},
                        "text": {"type": "string"},
                        "clear_first": {"type": "boolean"},
                        "press_enter": {"type": "boolean"},
                        "method": {"type": "string", "enum": ["auto", "unicode", "paste"]},
                        "keys": {"type": "array", "items": {"type": "string"}},
                        "key": {"type": "string"},
                        "repeat": {"type": "integer"},
                        "title": {"type": "string"},
                        "ms": {"type": "integer"},
                        "question": {"type": "string"},
                        "summary": {"type": "string"},
                        "id": {"type": "string"},
                        "color": {"type": "string"},
                        "ttl_ms": {"type": "integer"},
                        "risk": {"type": "string", "enum": ["safe", "caution", "destructive"]},
                        "label": {"type": "string"},
                    },
                    "required": ["op"],
                    "additionalProperties": False,
                },
            },
            "say": {"type": "string"},
            "done": {"type": "boolean"},
            "confidence": {"type": "number"},
            "wait_hint_ms": {"type": "integer"},
        },
        "required": ["actions", "say", "done"],
        "additionalProperties": False,
    },
}
```

### 4.4 Background Verifier Request (`llm/client.py`)
- **Endpoint**: `POST /v1/chat/completions`
- **Mandatory Parameters**:
  - `"model": "deepseek-flash"`
  - `"thinking": {"type": "enabled"}`
  - `"reasoning_effort": config.model.verifier_effort` *(default `"low"`, 2.7–4.0 s; optional `"medium"`)*
  - `"max_tokens": 4096` *(CRITICAL: includes `reasoning_tokens`; `<4096` risks empty `content`!)*
  - `"stream": True`
  - `"stream_options": {"include_usage": True}`
  - *(Do NOT pass `temperature` on thinking calls; parse Verifier JSON with resilient fence-stripping + schema defaults.)*
- **SSE Delta Fields**:
  - `delta.get("reasoning_content")` → streamed live to Trace Inspector & recorded in `VerifierVerdict.raw_reasoning`.
  - `delta.get("content")` → parsed into `VerifierVerdict`.
  - Final `usage`: `prompt_tokens`, `completion_tokens`, `prompt_cache_hit_tokens`, `prompt_cache_miss_tokens`, `completion_tokens_details.reasoning_tokens`.

**Verifier JSON Output Structure**:
```json
{
  "status": "approve | guide | correct | abort | need_confirm",
  "target_epoch": 3,
  "target_step": 1,
  "intent_understood": "concise summary of true user goal",
  "safety_level": "safe | caution | destructive",
  "risk_reason": "",
  "plan_summary": "1..3 concise next milestones for Fast-Track",
  "correction_instruction": "concrete natural-language fix if status==correct",
  "suggest_annotation": null
}
```

### 4.5 Multimodal KV Cache Invariants (`llm/context_manager.py`)
1. **Two Isolated Histories**: `fast_ctx = ContextManager(track="fast")` and `verifier_ctx = ContextManager(track="verifier")` — NEVER mix thinking modes inside one message list (`api-probe` proved `hit=0` across modes!).
2. **Byte-Constant Prefix**: `messages[0]` (`system` prompt) never includes timestamps, dynamic counters, or session random nonces.
3. **Strictly Append-Only**: Earlier `messages[1..k]` are NEVER modified or replaced. Every turn appends:
   - `user` message: `[optional burst_collage 1536×864 JPEG q=75]`, `[mandatory crisp standalone 1280px JPEG q=75]`, `[compact text metadata: intent / T+s / exec status / optional SUPERVISOR_HINT or SUPERVISOR_CORRECTION]`.
   - `assistant` message: exact raw JSON emitted by that track.
4. **Compaction Policy**: Triggered ONLY on explicit user Reset ("新任务") or when `turn_count >= config.context.max_turns` (default `24`, well within 1M context and enjoying ~80–93% 128-token-block cache hits!).

---

## 5. Exact Local Subsystem Specifications

### 5.1 Vision & Collage Engine (`vision/`)
1. **Primary Capture (`vision/capture.py`)**:
   - Primary backend: `Win32BitBltCapturer` using persistent `CreateDIBSection` (top-down 32-bit `biHeight = -height`) + `BitBlt(mem_dc, 0, 0, w, h, screen_dc, 0, 0, SRCCOPY)` returning a **zero-copy contiguous `(H, W, 4)` `uint8` BGRA NumPy view** (**21.48 ms** mean).
   - **Mandatory 64-bit `ctypes` Hygiene**: Explicitly set `argtypes` and `restype` (`wintypes.HDC`, `wintypes.HGDIOBJ`, `wintypes.HBITMAP`, `ctypes.c_void_p`) on every `gdi32` and `user32` call to prevent Win64 handle `OverflowError`.
   - Automatic fallback: `MssCapturer` using `mss.MSS()` (never deprecated `mss.mss()`) if GDI init fails.
   - `get_monitor_spec()` queries DPI-aware primary monitor `(phys_w, phys_h, dpi_scale)` (`2560×1600 @ 1.5×` on target laptop).
2. **Frame-Diff Gate (`vision/diff.py`)**:
   - **CRITICAL RULE**: NEVER slice `raw_bgra[:, :, :3]` before `cv2.resize`!
   - Always compute `thumb = cv2.resize(raw_bgra, (160, 100), interpolation=cv2.INTER_NEAREST)` (**0.02 ms**), then `mad = float(cv2.absdiff(thumb_a, thumb_b).mean())`.
   - Thresholds (configurable): `change_threshold = 1.8` (meaningful UI change), `settle_threshold = 0.8` (animation settled → fast exit!).
3. **Markers & Contiguous Collage/JPEG Encoder (`vision/markers.py`, `vision/collage.py`)**:
   - **Single-Frame Resize**: Default `long_edge = 1280` preserving aspect (`1280×800` on 16:10, `1280×720` on 16:9; optional `force_720p=True` → `1280×720` for 578-token min latency).
   - Pipeline order (MUST be preserved for **3.83 ms** speed):
     1. `small_bgra = cv2.resize(raw_bgra, (dst_w, dst_h), interpolation=cv2.INTER_LINEAR)` *(contiguous 4-ch first!)*
     2. `bgr = cv2.cvtColor(small_bgra, cv2.COLOR_BGRA2BGR)`
     3. Draw subtle cursor crosshair + numbered red/cyan click markers `① ②` + optional `T+0.4s` badge in-place on `bgr`.
     4. `ok, buf = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, 75])` *(NEVER WebP!)*
   - **1..9 Timed Collage Builder**:
     - Grid layout table: `1 → (1,1)`, `2 → (1,2)`, `3 → (1,3)`, `4 → (2,2)`, `5..6 → (2,3)`, `7..9 → (3,3)`.
     - Target canvas: `1536×864` (800 API tokens, **5.83–6.04 ms cold / 3.10 ms cached**).
     - Maintains pre-resized tile cache for rolling Trace Inspector filmstrips (`3.10 ms` per update!).

### 5.2 Audio & VAD Engine (`audio/`)
1. **Device Selection & Auto-Resampling (`audio/capture.py`)**:
   - Selects configured device name or `sd.default.device[0]` (filtering out known silent virtual devices only via user preference/level indicator).
   - Opens `sd.InputStream(samplerate=16000, channels=1, dtype="int16", blocksize=320)`.
   - On `sd.PortAudioError` (e.g., WASAPI `-9997`), retries at `int(dev["default_samplerate"])` (e.g. `48000`, `blocksize=960`) and decimates 3:1 in `6.37 µs`: `chunk.reshape(-1, 3).mean(axis=1).astype(np.int16)` (or `np.interp` for 44.1 kHz).
   - If no microphone is available/openable, transitions gracefully to `mic_available = False` (Direct Text Mode remains 100% functional).
2. **Dual-Gate VAD Segmenter (`audio/vad.py`)**:
   - Processes `20 ms` (`320` samples @ 16 kHz) chunks.
   - Computes NumPy RMS (`5.78 µs` → UI waveform level + ambient noise floor gate) AND `webrtcvad.Vad(2).is_speech(pcm_bytes, 16000)` (`2.04 µs`).
   - Maintains a `250 ms` (`13`-frame) pre-roll deque.
   - Emits:
     - `speech_start` on `3` consecutive speech frames (`60 ms`).
     - `interim_segment` (optional, if enabled) on **280 ms micro-pause** after `>= 600 ms` active speech (updates live floating-bar subtitle only — NEVER executes mutations!).
     - `final_segment` on **hard trailing silence** (`450 ms` Fast / `700 ms` Careful) OR `max_utterance_s = 15.0` OR **Push-to-Talk release**.

### 5.3 Win32 Actuator & Safety Guard (`actuator/`)
1. **DPI & Coordinate Mapping (`actuator/windows.py`, `actuator/win32_input.py`)**:
   - `init_dpi_awareness()` calls `user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))` before `QApplication` creation.
   - `norm_to_phys(nx, ny, spec)` and `phys_to_abs(px, py, spec)` use **`(width - 1, height - 1)`** (`0 px` round-trip error).
   - `INPUT` union ctypes struct asserts `ctypes.sizeof(INPUT) == 40` on Win64.
   - Hotkey scancodes: calls `MapVirtualKeyW(vk, 0)` + sets `KEYEVENTF_EXTENDEDKEY (0x0001)` for `VK_LWIN`, `VK_RWIN`, Arrows, `Insert`, `Delete`, `Home`, `End`, `PageUp`, `PageDown`.
   - Mouse motion: 5-step cubic-eased glide (`~20 ms` for click, `~110 ms` for drag with `30 ms` press/release dwell), checking `abort_flag.is_set()` on EVERY step (`<4 ms` stop response!).
2. **Hybrid Unicode/Chinese Typing (`actuator/typing.py`)**:
   - `method == "auto"`: uses UTF-16LE `KEYEVENTF_UNICODE` for `len(text) <= 80` (`0.063 ms` build for 35 chars, emoji-safe, zero clipboard touch); uses atomic Win32 clipboard backup (`CF_UNICODETEXT`) → paste (`Ctrl+V`) → `50 ms` delay → restore for `len(text) > 80` or `method == "paste"`.
3. **Window Utilities & UIPI Check (`actuator/windows.py`)**:
   - `set_window_exclude_from_capture(hwnd: int, exclude: bool = True) -> bool` (`WDA_EXCLUDEFROMCAPTURE = 0x11`).
   - `get_foreground_hwnd()`, `restore_foreground_hwnd(hwnd)`, `focus_window_by_title(substr)`.
   - `is_foreground_window_elevated() -> bool` (compares target process elevation vs current process via `OpenProcess` + `GetTokenInformation(TokenElevation)`).
4. **Safety Guard & Global Kill-Switch (`actuator/safety.py`)**:
   - `LocalSafetyGuard.classify_risk(action) -> RiskLevel`: flags `Shift+Delete`, `Alt+F4`, `Ctrl+Alt+Del`, destructive shell patterns (`rm -rf`, `format `, `del /f`, `shutdown`), or model-tagged `"destructive"`.
   - Global Hotkeys (`RegisterHotKey` + `MOD_NOREPEAT` on dedicated Win32 message thread or Qt native event filter):
     - Emergency Stop: **`Ctrl+Shift+F12`** *(verified `err=0`; NEVER `Ctrl+Shift+Esc` or bare `F12`!)*
     - Secondary Stop: **`Alt+Shift+Esc`** *(verified `err=0`)*
     - Toggle Streaming Mode: **`Ctrl+Alt+S`** *(verified `err=0`)*
   - Optional no-admin low-level hooks (`0.015 ms` install):
     - `WH_KEYBOARD_LL`: double-tap `Esc` within `350 ms` → Emergency Stop.
     - `WH_MOUSE_LL`: checks `(flags & LLMHF_INJECTED) == 0`; physical user cursor movement `> 40 px` during active AI loop → emits `UserYieldEvent` (instant Skydive-style human takeover!).
5. **First-Class `dry_run` Mode (`actuator/executor.py`)**:
   - `ActionExecutor(monitor_spec, overlay_callback, dry_run=False)`: when `dry_run=True`, performs full coordinate translation, risk checks, timing, and returns synthetic `ActionResult(ok=True, physical_pos=(px, py))` with **zero** Win32 `SendInput` or `SetForegroundWindow` calls!

### 5.4 PySide6-Essentials UI (`ui/`)
1. **`FloatingTopBar` (`ui/floating_bar.py`)**:
   - Flags: `FramelessWindowHint | WindowStaysOnTopHint | Tool | WindowDoesNotAcceptFocus`, attributes `WA_TranslucentBackground | WA_ShowWithoutActivating`.
   - Applies `set_window_exclude_from_capture(int(self.winId()), True)` on `showEvent` / HWND creation.
   - Overrides `nativeEvent` (`WM_MOUSEACTIVATE → MA_NOACTIVATE`) while in Voice Mode so clicking Pause/Stop/Inspector NEVER steals focus.
   - **Direct Text Mode Transition**: Records `prev_hwnd = get_foreground_hwnd()`, clears `WS_EX_NOACTIVATE`, calls `activateWindow()` & focuses `QLineEdit`; upon `Enter` or `Esc`, re-applies `WS_EX_NOACTIVATE`, restores `restore_foreground_hwnd(prev_hwnd)`, and emits text intent!
   - Inline expandable **Safety Confirmation Drawer** right beneath the pill for `AWAITING_CONFIRM`.
2. **`AnnotationOverlay` (`ui/overlay_canvas.py`)**:
   - Fullscreen primary monitor, adds `WindowTransparentForInput` + `WA_TransparentForMouseEvents` + `WDA_EXCLUDEFROMCAPTURE = 0x11` (toggleable in Settings).
   - Maps normalized `(nx, ny)` directly to Qt logical screen coords `(nx * logical_w / 1000, ny * logical_h / 1000)`.
   - Uses `self.update(dirty_rect)` at 25 FPS only when active pulse animations exist (`0.059 ms`, `~0.18%` CPU; `0%` CPU when empty!).
3. **`MainWindow` (`ui/main_window.py`)** & **`TraceInspectorWindow` (`ui/trace_inspector.py`)**:
   - `MainWindow`: API Key & Model settings, **One-Click Diagnostics & Self-Test Panel** (live HTTP/2 latency, Fast/Verifier TTFT, ASR test, BitBlt capture ms, `WDA_EXCLUDEFROMCAPTURE` check, mic meter), Session History browser, and **"进入正式流式模式"** button.
   - `TraceInspectorWindow`: Also applies `WDA_EXCLUDEFROMCAPTURE` (toggleable so user can keep Inspector open alongside AI!), displays turn timeline grouped by `epoch_id`, latency waterfall bar, live KV cache hit %, zoomable **exact sent frame / burst collage** + **local rolling 1..9 timed filmstrip** with click overlays, Verifier reasoning stream, and raw JSON.

---

## 6. Core Contracts (`src/try_ds_fast_cu/core/`)

All 6 implementation modules depend **ONLY** on `core/` (and stdlib/their own library deps), never on each other:

### 6.1 Key Enums & Dataclasses (`core/models.py`)
- `EngineState`: `IDLE`, `LISTENING`, `TRANSCRIBING`, `FAST_STREAMING`, `EXECUTING`, `BURST_CAPTURING`, `AWAITING_CONFIRM`, `PAUSED_BY_USER`, `ERROR`
- `InputMode`: `VOICE`, `TEXT`
- `CollageMode`: `HYBRID_DELTA_BURST` (default), `SINGLE_DELTA_ONLY`, `CUMULATIVE_1_TO_9_APPEND`
- `MonitorSpec(width, height, dpi_scale, logical_width, logical_height, work_area)`
- `CapturedFrame(timestamp_mono, rel_time_s, bgra, width, height, cursor_norm, click_markers)`
- `EncodedImage(jpeg_bytes, width, height, frame_count, grid_shape, timestamps_s, capture_ms, encode_ms, is_collage, saved_path)`
- `VisualTurnBundle(primary_frame: EncodedImage, burst_collage: EncodedImage | None, filmstrip_path: str | None)`
- `ActionSpec(op, params, risk="safe", label="", index=0)`
- `ActionResult(action, ok, duration_ms, error="", physical_pos=None, dry_run=False)`
- `TokenUsage(prompt_tokens, completion_tokens, reasoning_tokens, prompt_cache_hit_tokens, prompt_cache_miss_tokens)` + `@property cache_hit_ratio`
- `FastTrackResponse(epoch_id, step_id, actions, say, done, confidence, wait_hint_ms, ttft_ms, first_action_ms, total_ms, usage, raw_text)`
- `VerifierVerdict(epoch_id, step_id, status, intent_understood, safety_level, risk_reason, plan_summary, correction_instruction, suggest_annotation, ttft_reason_ms, ttft_content_ms, total_ms, usage, raw_reasoning, raw_text)`
- `AsrResult(text, is_final, audio_duration_ms, rtt_ms, request_id="", error="")`
- `TraceEvent(event_id, timestamp_wall, epoch_id, step_id, kind, summary, latency_ms, ttft_ms, usage, image_path, filmstrip_path, payload)`
- `OverlayItem(id, kind, x, y, w, h, rx, ry, to_x, to_y, color, text, created_mono, ttl_ms)`

### 6.2 Config Schema (`core/config.py`)
- `AppConfig` (Pydantic `BaseModel`, persists non-secrets to `data/config.json`; loads `DEEPSEEK_API_KEY` from environment / `.env` and NEVER writes the key to `config.json` or `trace.jsonl`):
  - `model`: `fast_model="deepseek-flash"`, `verifier_model="deepseek-flash"`, `verifier_effort="low"` (`"low"|"medium"`), `fast_max_tokens=768`, `verifier_max_tokens=4096`, `base_url="https://api.deepseek.com"`
  - `vision`: `collage_mode="hybrid_delta_burst"`, `single_long_edge=1280`, `force_720p=False`, `collage_width=1536`, `collage_height=864`, `jpeg_quality=75`, `burst_probe_interval_ms=250`, `burst_max_frames=9`, `burst_max_window_ms=2000`, `diff_change_threshold=1.8`, `diff_settle_threshold=0.8`
  - `audio`: `device_name=""`, `vad_aggressiveness=2`, `rms_threshold=80.0`, `soft_pause_ms=300`, `hard_pause_ms=450`, `enable_interim_asr=True`, `push_to_talk=False`
  - `safety`: `emergency_hotkey="ctrl+shift+f12"`, `secondary_hotkey="alt+shift+esc"`, `toggle_stream_hotkey="ctrl+alt+s"`, `enable_double_esc_abort=True`, `enable_mouse_yield=True`, `mouse_yield_threshold_px=40`, `confirm_destructive=True`, `dry_run=False`
  - `ui`: `exclude_bar_from_capture=True`, `exclude_overlay_from_capture=True`, `exclude_inspector_from_capture=True`, `default_input_mode="voice"`

### 6.3 Thread-Safe Event Bus (`core/events.py`)
- Lightweight synchronous & callback-based `EventBus` (pure Python, zero Qt dependency!) emitting typed `AppEvent` notifications:
  - `StateChangedEvent(state, detail)`
  - `AudioLevelEvent(rms_norm, is_speech)`
  - `TranscriptEvent(text, is_final, epoch_id, rtt_ms)`
  - `ActionDispatchedEvent(epoch_id, step_id, action, result)`
  - `OverlayCommandEvent(action)`
  - `VerifierUpdateEvent(verdict, reasoning_chunk=None)`
  - `ConfirmRequestEvent(epoch_id, action, reason)`
  - `TraceRecordedEvent(event, session_kpis)`
  - `WarningBannerEvent(message, severity)`
- `ui/` wraps `EventBus` listeners in a tiny `QtEventBridge(QObject)` emitting Qt signals onto the Qt Main Thread cleanly!

---

## 7. Dual-Track Synchronization State Machine

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> LISTENING: VAD speech onset / PTT down
    IDLE --> DISPATCHING: Direct Text Enter (epoch++, prev_hwnd restored)
    LISTENING --> TRANSCRIBING: Hard endpoint / PTT up\n(POST /v1/tools/asr + BitBlt capture IN PARALLEL)
    TRANSCRIBING --> DISPATCHING: ASR transcript ready (epoch++)
    TRANSCRIBING --> IDLE: Empty/noise ASR or Cancelled

    DISPATCHING --> FAST_STREAMING: Launch Fast-Track (No-Think, fast_ctx)\n+ Parallel Verifier (effort=low, verifier_ctx)
    FAST_STREAMING --> EXECUTING: 1st action parsed mid-SSE (594-865ms)\n& risk==safe
    FAST_STREAMING --> AWAITING_CONFIRM: risk==destructive OR LocalSafetyGuard hit

    AWAITING_CONFIRM --> EXECUTING: User confirms / Verifier approves safe
    AWAITING_CONFIRM --> IDLE: User cancels / Verifier returns abort

    EXECUTING --> BURST_CAPTURING: Batch done & done==false
    EXECUTING --> IDLE: done==true / ask_user
    BURST_CAPTURING --> FAST_STREAMING: 0.02ms diff settled OR max burst frames (1..9)\n-> Append frame (+ burst collage) + supervisor note

    FAST_STREAMING --> PAUSED_BY_USER: Ctrl+Shift+F12 / Double-Esc / Physical Mouse Yield
    EXECUTING --> PAUSED_BY_USER: Ctrl+Shift+F12 / Double-Esc / Physical Mouse Yield
    BURST_CAPTURING --> PAUSED_BY_USER: Ctrl+Shift+F12 / Double-Esc / Physical Mouse Yield
    PAUSED_BY_USER --> IDLE: Stop / New Command
    PAUSED_BY_USER --> BURST_CAPTURING: Resume
```

---

## 8. Phase 2 Zero-Conflict Parallel Implementation Split

After **Step 0 (Contract Scaffold)** lands `pyproject.toml`, `.gitignore`, `.env.example`, and `src/try_ds_fast_cu/core/{config,models,events}.py`, **6 workers run 100% in parallel** with zero overlapping files:

| Worker | Owned Paths (Strict Disjoint Ownership) | Verification Command (100% Non-Intrusive!) |
| :--- | :--- | :--- |
| **Step 0: `core-scaffold`** | `pyproject.toml`, `.gitignore`, `.env.example`, `src/try_ds_fast_cu/__init__.py`, `src/try_ds_fast_cu/core/*`, `tests/test_models_and_config.py` | `uv sync` + `uv run pytest tests/test_models_and_config.py` |
| **Worker 1: `vision`** | `src/try_ds_fast_cu/vision/*`, `tests/test_vision_pipeline.py` | `uv run pytest tests/test_vision_pipeline.py` (read-only BitBlt + memory collage perf) |
| **Worker 2: `audio`** | `src/try_ds_fast_cu/audio/*`, `tests/test_audio_vad_asr.py` | `uv run pytest tests/test_audio_vad_asr.py` (synthetic PCM VAD + mocked ASR) |
| **Worker 3: `llm`** | `src/try_ds_fast_cu/llm/*`, `tests/test_llm_stream_and_kv.py` | `uv run pytest tests/test_llm_stream_and_kv.py` (stream parser + KV invariants + mocked SSE) |
| **Worker 4: `actuator`** | `src/try_ds_fast_cu/actuator/*`, `tests/test_actuator_dry_run.py` | `uv run pytest tests/test_actuator_dry_run.py` (DPI math + `dry_run=True`, ZERO live input!) |
| **Worker 5: `orchestrator`** | `src/try_ds_fast_cu/orchestrator/*`, `tests/test_orchestrator_engine.py` | `uv run pytest tests/test_orchestrator_engine.py` (mocked Fast/Verifier/Vision/Audio state machine) |
| **Worker 6: `ui`** | `src/try_ds_fast_cu/ui/*`, `src/try_ds_fast_cu/main.py`, `tests/test_ui_offscreen.py`, `tests/test_e2e_live_desktop.py` | `QT_QPA_PLATFORM=offscreen uv run pytest tests/test_ui_offscreen.py` (ZERO visible popups!) |
| **Step 7: `verifier`** | Full test suite run (`uv run pytest`, `uv run ruff check src tests`), optional non-intrusive live DeepSeek API dry-run integration test | Full green CI with zero desktop disturbance! |

---

## 9. Phase 4 Architecture: Distilled AI Thinking HUD, Context-Aware Concurrent TTS, Multi-Theme iOS Glassmorphism & Latency Squeeze

Calibrated directly against [tts_and_latency_report.md](file:///d:/projects/Dev-Tools/TryDSFastCU/benchmarks/tts_and_latency_report.md) and [UI_GLASS_THEME_DESIGN.md](file:///d:/projects/Dev-Tools/TryDSFastCU/docs/UI_GLASS_THEME_DESIGN.md) — adding **ZERO new mandatory PyPI dependencies** and keeping the PyInstaller `--onedir` `.exe` slim (~188 MB).

### 9.1 On-Screen Distilled AI Thinking (`ThinkingDistiller` → `ThinkingGlassHud`)

```mermaid
flowchart LR
    FAST["Fast-Track SSE\n(actions 1st -> say 2nd -> thought 3rd -> done 4th)"] --> DIST["ThinkingDistiller\n(orchestrator/thinking_distiller.py)"]
    MED["Background Verifier\n(streaming reasoning_content + verdict)"] --> DIST
    DIST -->|"ThinkingUpdateEvent(ThinkingSnapshot)"| BUS["EventBus -> QtEventBridge"]
    BUS --> HUD["ThinkingGlassHud\n(WS_EX_TRANSPARENT | WDA_EXCLUDEFROMCAPTURE\n0.34ms paint · 4.5s auto-fade -> 0% CPU)"]
    BUS --> FB["FloatingTopBar\n(1-line distilled thought ticker)"]
    BUS --> TI["TraceInspectorWindow\n(thinking_distilled timeline filter)"]
```

- **Zero-Penalty Schema Ordering**: `FAST_ACTION_JSON_SCHEMA` adds optional `"thought"` (`<= 28` Chinese chars) strictly **AFTER** `"actions"` (1st) and `"say"` (2nd) (`actions → say → thought → done`). Live probing confirmed this keeps 1st-action execution **320–380 ms faster** than thought-first while populating crisp HUD thoughts AND letting `"say"` trigger TTS mid-execution!
- **Distillation Rules (`ThinkingDistillerProtocol`)**:
  - `on_fast_start(epoch_id, step_id, intent)` → immediately renders `phase="planning"` with concise headline (`"正在规划：..."`).
  - `on_fast_response(response)` → distills `response.thought` / `response.say` + up to 3 human-readable action bullets (from `action.label` / `op`), NEVER dumping raw JSON or pixel coordinates onto the user's screen.
  - `on_verifier_reasoning_chunk(epoch_id, step_id, chunk)` → rate-limited sentence/clause accumulator extracting only clean Chinese/English milestone lines (`<= 42` chars, max 3 bullets, stripping markdown/JSON noise) as `phase="verifying"`, `is_streaming=True`.
  - `on_verifier_verdict(verdict)` → updates headline/status (`approve`/`guide`/`correct`/`abort`/`need_confirm`) with `is_streaming=False`, triggering smooth 4.5s auto-fade when the engine returns to `IDLE`.

### 9.2 Context-Aware Concurrent Real-Time TTS & VAD Echo Gating

- **Multi-Tier Zero-New-Dep Provider Architecture (`audio/tts_service.py`, `TtsServiceProtocol`)**:
  1. **Tier 1 (Default Natural Voice — DeepSeek Native HTTP/2 Streaming PCM)**:
     - Endpoint: `POST https://api.deepseek.com/v1/tools/tts` over the already-warm shared `DeepSeekClient.http_client` pool (OpenAI `/v1/audio/speech` returns 404).
     - Request: `{"text": ..., "voice_id": voice or "stella", "format": "pcm", "filter_markdown": true}` (`"stella"` female / `"tide"` male).
     - **CRITICAL TRAP**: **ALWAYS request `format="pcm"`** (raw 24 kHz 16-bit mono PCM streamed directly into `sounddevice.OutputStream`). Never use `format="wav"` — DeepSeek streams a bogus RIFF placeholder `nframes=2147483647` (24.8 hours).
     - Measured warm TTFA **1,295–1,762 ms** (med ~1,460 ms), runs cleanly in **3-way parallel** with Fast-Track + Verifier (0 throttling).
  2. **Tier 2 (Urgent Safety / Instant Local / Offline Fallback — Windows 11 WinRT OneCore)**:
     - Persistent hidden (`subprocess.CREATE_NO_WINDOW`) Windows 11 `Windows.Media.SpeechSynthesis` OneCore worker (`Microsoft Yaoyao` / `Kangkang` / `Huihui`, automatic SAPI fallback) synthesizing 16 kHz mono WAV/PCM in **`9.0–27.0 ms` warm** (**150× faster** than cloud, 0 extra deps, 0 MB `.exe` bloat).
     - Automatically selected by `provider="auto"` for `priority="urgent"` safety interrupts (Destructive Confirmation, Verifier `abort`, Emergency Stop), offline/error fallback, or when user selects `provider="windows_local"` (**极速本地语音 ~20 ms**).
  3. **Tier 3 (Optional Lazy-Import)**: `provider="edge"` loads `edge_tts` + `miniaudio` lazily ONLY if user explicitly installs them; otherwise falls back seamlessly to DeepSeek / Windows Local.
- **Instant Barge-In & VAD Echo Gate (`EchoGateCapableProtocol`)**:
  - Dedicated non-blocking `sounddevice.OutputStream` player scales samples by `config.tts.volume` (supporting silent `volume=0.0` in automated tests) and supports **`<10 ms` interruption** via `stop_immediately()` on new user command, Push-to-Talk press, or Emergency Stop.
  - Around every playback window, calls `audio.set_tts_speaking(True)` before first audio frame and `audio.set_tts_speaking(False)` after completion + **`config.tts.echo_tail_guard_ms` (default `150 ms`)** tail guard inside `AudioCaptureService` / `VadSegmenter` so speaker audio NEVER loops back into ASR!
- **KV-Cache-Safe Conversational Context Sync (`[SPOKEN_TO_USER]`)**:
  - `OrchestratorEngine` keeps a compact per-epoch `spoken_history` (last 5 spoken phrases) for **anti-spam deduplication & cooldown** (never repeating identical Fast `say` and Verifier phrases).
  - Whenever the AI speaks a meaningful user-facing message (`ask_user`, `correct` explanation, `confirm` prompt, or milestone `say`/`done`), the engine queues a compact `[SPOKEN_TO_USER: "..."]` line injected into the **next normal append-only user turn metadata** in `fast_ctx` (and `verifier_ctx` when invoked) — **never mutating prior turns and never adding extra API turns**, preserving **100% append-only 128-token-block KV Cache hits**!

### 9.3 Multi-Theme iOS Light Glassmorphism (`ThemeId` & `ThemeManager`)

- **Zero New UI Deps**: Stays on LGPL `PySide6-Essentials 6.12.1` + Win11 native DWM Acrylic (`DwmExtendFrameIntoClientArea`, `DWMWA_USE_IMMERSIVE_DARK_MODE=20`, `DWMWA_WINDOW_CORNER_PREFERENCE=33`, `DWMWA_SYSTEMBACKDROP_TYPE=38 [Acrylic=3]`, all empirically verified `HRESULT 0x0` alongside `WDA_EXCLUDEFROMCAPTURE=0x11` on Windows 11 Build 26300).
- **4 Switchable WCAG-Checked Themes (`ThemeId`)**:
  1. `ios_light_glass` (**DEFAULT** — iOS 浅色玻璃拟态, `#007AFF` / `#0F172A` on frosted pearl)
  2. `ios_dark_glass` (iOS 深色液态玻璃, `#0A84FF` / `#F8FAFC` on smoked obsidian)
  3. `sky_mint_glass` (晴空薄荷浅玻璃, `#0284C7` / `#0D9488`)
  4. `warm_ivory_glass` (暖阳米白浅玻璃, `#D97706` / `#059669`)
- **Bespoke Glass Components (`ui/widgets.py`)**: `IosToggleSwitch`, `GlassCard`, `SegmentedTabBar`, `ThemeSwatchCard`, `StatusPillChip`, `GlassVolumeBar`, plus `ThinkingGlassHud` (`ui/thinking_hud.py`, `0.343 ms` HiDPI paint).

### 9.4 End-to-End Latency Squeeze Defaults

| Parameter / Prompt | Phase 2 Baseline | Phase 4 Tuned Default | Verified Empirical Gain |
| :--- | :---: | :---: | :--- |
| `FAST_TRACK_SYSTEM_PROMPT` | 3,382 chars (`982` tok) | **~1,400 chars (`~441` tok)** | **`-541` tok (-55%), ~200–350 ms faster Turn 1** |
| Fast-Track JSON Key Order | `actions`, `say`, `done` | **`actions` → `say` → `thought` → `done`** | **+320–380 ms faster** than thought-first + HUD thought |
| `VisionConfig.force_720p` | `False` (`1280×800` on 16:10) | **Keep `False`** (`1280×800`) | **0.0 / 0.0 px error** (avoid 60-unit Y squish error!) |
| `VisionConfig.jpeg_quality` | `75` | **`68`** | Smaller payload, identical 0.0 px error & 100% OCR |
| `VisionConfig.burst_probe_interval_ms` | `250 ms` | **`150 ms`** *(w/ pre-change `wait_hint_ms` guard)* | **-110 to -201 ms saved per multi-step turn** |

### 9.5 Wave 4B Zero-Conflict Parallel Implementation Split

After Wave 4A freezes `core/{models,config,events,interfaces}.py`, **5 workers execute 100% in parallel** with strictly disjoint files:

| Worker | Owned Files (Wave 4B) | Key Deliverables |
| :--- | :--- | :--- |
| **`@api-probe` (`llm`)** | `src/try_ds_fast_cu/llm/{prompts,schemas,stream_parser,client,context_manager}.py`, `tests/test_llm_stream_and_kv.py` | Compact ~441-tok `FAST_TRACK_SYSTEM_PROMPT`, `"thought"` 3rd key in strict schema, mid-stream `"say"` extraction callback (optional), `FastTrackResponse.thought` parsing, `[SPOKEN_TO_USER]` support |
| **`@sys-bench` (`vision`)** | `src/try_ds_fast_cu/vision/pipeline.py`, `tests/test_vision_pipeline.py` | Pre-change `min(wait_hint_ms, 450ms)` / `settled_consecutive >= 3` guard for fast `150ms` burst polling (prevents premature static exit on slow page loads!) |
| **`@audio` (`audio` + TTS)** | `src/try_ds_fast_cu/audio/{tts_service,capture,vad,__init__}.py`, `tests/test_audio_vad_asr.py`, `tests/test_tts_service.py` | Multi-tier `TtsService` (`DeepSeek HTTP/2 PCM` + persistent hidden `WinRT OneCore`/SAPI + optional lazy `edge-tts`, `sounddevice.OutputStream` w/ `<10ms` interrupt & `volume=0.0` silent test mode) + `AudioCaptureService.set_tts_speaking(bool)` w/ 150ms echo tail guard |
| **`@architect` (`orchestrator`)** | `src/try_ds_fast_cu/orchestrator/{thinking_distiller,engine,trace_store,__init__}.py`, `tests/test_orchestrator_engine.py` | `ThinkingDistiller` (`ThinkingDistillerProtocol`), concurrent TTS scheduling (`say` / `ask_user` / `confirm` / Verifier `correct` & `abort`), `spoken_history` dedup + `[SPOKEN_TO_USER]` KV-safe append-only injection, `ThinkingUpdateEvent` & `TtsStateEvent` emission |
| **`@ui` (`ui` + `main.py`)** | `src/try_ds_fast_cu/ui/{theme,widgets,thinking_hud,bridge,main_window,floating_bar,overlay_canvas,trace_inspector,__init__}.py`, `src/try_ds_fast_cu/main.py`, `tests/test_ui_offscreen.py` | 4-theme `ThemeManager` (`ios_light_glass` default), Win11 DWM Acrylic `ctypes` helper, `ui/widgets.py` iOS Glass Kit, `ThinkingGlassHud`, TTS mute/speaking pill, Theme Swatch + Thinking/TTS Settings card, wire `TtsService` & `ThinkingDistiller` in `main.py` |
| **Wave 4C (`@sys-bench` + `@verifier`)** | Rebuild `dist/TryDeepSeekFastComputerUse/TryDeepSeekFastComputerUse.exe` + full offline, offscreen, live silent TTS/API & clean-PATH `.exe` audit | Green regression + updated slim `.exe` |
