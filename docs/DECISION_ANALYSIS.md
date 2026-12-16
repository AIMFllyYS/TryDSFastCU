# Design Decision Analysis — TryDeepSeekFastComputerUse

> **Status**: Finalized v1.0 — 100% grounded in live empirical data from [api_probe_report.md](file:///d:/projects/Dev-Tools/TryDSFastCU/benchmarks/api_probe_report.md) and [sys_bench_report.md](file:///d:/projects/Dev-Tools/TryDSFastCU/benchmarks/sys_bench_report.md).
> **Target Machine Verified**: Windows 11 Build 26300 · Ryzen 9 7945HX · Hybrid AMD Radeon 610M (drives primary **2560×1600 @ 240Hz, 16:10, 150% DPI**) + RTX 5060 Laptop GPU · Python 3.14.4 (`uv`).
> **Goal**: Deliver a faster, transparent, Windows-native alternative to OpenAI Skydive ("我用嘴说话，AI干活") powered by the DeepSeek ecosystem (`DeepSeek-V4.1-Flash` + `/v1/tools/asr`).

---

## 1. Executive Summary: Why Our Architecture Beats OpenAI Skydive on Windows

OpenAI's **Skydive** (macOS-only, ChatGPT Pro/Business hourly caps) achieves real-time desktop interactivity via live video/audio streaming, on-screen annotations, physical-mouse yield, and destructive safety pauses. On Windows in mainland China, cross-border RTT and macOS lock-in make Skydive unusable.

**TryDeepSeekFastComputerUse** matches or surpasses Skydive's UX on Windows while staying 100% transparent, domestically low-latency, and free of hourly caps:

| Dimension | OpenAI Skydive (macOS) | TryDeepSeekFastComputerUse (Windows) | Verified Empirical Advantage |
| :--- | :--- | :--- | :--- |
| **Platform & Hardware** | macOS only | Windows 11 Native (`BitBlt` DIBSection, `SendInput`, `WDA_EXCLUDEFROMCAPTURE`, Per-Monitor DPI v2) | Immune to hybrid-GPU DXGI crashes (`0x887A0004`); **26.1 ms** full local frame pipeline |
| **Network Transport (CN)** | Overseas RTT + proxy jitter | Single persistent domestic `httpx.AsyncClient(http2=True)` pool to `api.deepseek.com` | Warm HTTP/2 saves **256–284 ms** vs cold TLS and beats HTTP/1.1 by **230–750 ms** |
| **Voice & Text Entry** | Voice + Text | Smart VAD (`2.04 µs`/frame) + DeepSeek `/v1/tools/asr` (`576–850 ms`) **AND** zero-ASR Direct Text bar | Direct Text hits 1st desktop click in **~0.65–0.90 s** from Enter! |
| **Action Speed** | Live video model | **No-Think Fast Actor** (`deepseek-flash`, `thinking=disabled`, strict `json_schema`, `stream=True`) | 1st executable action parsed mid-stream at **594–865 ms** (**210–483 ms** early-exec gain), **~2 px** accuracy |
| **Safety & Multi-Step Planning** | Single opaque model | **Parallel Background Verifier** (`reasoning_effort="low"`, **+3–6 ms** parallel overhead, zero throttling) + Risk Gate | Async verification in **2.7–4.0 s** without blocking safe clicks; pauses before destructive ops |
| **Context & Visual Loop** | Opaque video stream | **Strict Append-Only KV Cache** (`78.7% → 92.8%` multimodal hit, **464–483 ms** warm TTFT) + Per-Step Timed Burst Collage + `0.02 ms` diff gate | Video-like temporal visibility + 50× cheaper cached vision tokens |
| **Human Override** | Physical mouse yield | **`Ctrl+Shift+F12`** global `RegisterHotKey` + optional double-tap `Esc` + **Physical Mouse Yield** (`LLMHF_INJECTED == 0`) | `<1 ms` emergency abort even under full-screen apps |
| **Observability** | Black box | **Full Trace & Screenshot Context Inspector** (live rolling 1..9 filmstrip, exact sent frames, TTFT, KV cache hit %, raw JSON) | 100% debuggable & tunable |

---

## 2. Ten Critical Empirical Traps Discovered (Saved Before Implementation)

Live probing uncovered **10 severe traps** where naive textbook designs would have silently failed or crashed on this exact Windows machine + DeepSeek API:

1. **`deepseek-v4-pro` Silently Drops Images (HTTP 200!)**: Sending `image_url` to `deepseek-v4-pro` returns HTTP 200 (not 400) while stripping the image silently (`prompt_tokens=100` vs `275`). **Decision**: Hard-lock all vision tracks to `model="deepseek-flash"` (`DeepSeek-V4.1-Flash`, 1M ctx, native `["text", "image"]`).
2. **`deepseek-flash` Defaults to Thinking ENABLED**: Calling `deepseek-flash` without explicit disable runs `high` thinking (~10 s)! **Decision**: Always pass `"thinking": {"type": "disabled"}` on Fast-Track.
3. **Background Verifier `effort="medium"` Tail Spirals & `max_tokens` Starvation**: `effort="medium"` is a compatibility alias with wider variance (hitting `2048` reasoning tokens and returning empty `content=""` when `max_tokens=2048`!). **Decision**: Default Verifier to `"reasoning_effort": "low"` (**2.7–4.0 s**, median 578 reasoning tokens; `"medium"` optional in Settings) and ALWAYS set **`max_tokens >= 4096`**.
4. **Cross-Mode KV Cache Isolation (`hit = 0`)**: `thinking=disabled`, `effort="low"`, and `effort="medium"` **DO NOT share KV cache prefixes** (`prompt_cache_hit_tokens = 0` across mode switches). **Decision**: Maintain **two strictly separate append-only histories** (`fast_ctx` and `verifier_ctx`).
5. **Mutating Collages Bust KV Cache & 3×3 Collages Degrade Coords/OCR**:
   - Replacing Turn 1's image with a growing collage collapses `prompt_cache_hit_tokens` to `256` (system prompt only).
   - Appending growing cumulative collages doubles TTFT (**1,064 ms vs 475 ms**) and increases miss tokens by **+28%**.
   - In 3×3 collages, `1280×720` fails ALL OCR; even at `1920×1080`, 14px text misreads and DeepSeek emits **global collage coordinates** `(940, 940)` rather than cell-local coordinates!
   - **Decision**: Use **Append-Only Delta + Optional Per-Step Burst Collage** (detailed in §3.4), always keeping the actionable latest frame as a crisp standalone `1280px` JPEG q=75 while rendering the rolling 1..9 filmstrip locally in Trace Inspector!
6. **DeepSeek ASR Endpoint Is `/v1/tools/asr` (Not OpenAI `/v1/audio/transcriptions`)**: `/v1/audio/transcriptions` returns **HTTP 404**. Furthermore, stdlib **16 kHz mono PCM WAV** (`0.005–0.014 ms` encode, 0 codec deps) equals or beats Ogg Opus RTT (`576–850 ms`) with **100% ZH/EN/mixed accuracy**.
7. **Hybrid-GPU Laptop Crashes `dxcam` & `bettercam` (`0x887A0004`)**: On this AMD Radeon 610M (panel owner) + RTX 5060 Optimus laptop (+ `OrayIddDriver`), BOTH `dxcam 0.3.0` and `bettercam 1.0.0` hard-crash with `DXGI_ERROR_UNSUPPORTED`, and `PrintWindow(Desktop)` returns black. **Decision**: Primary capture = **Win32 `ctypes` reusable DIBSection `BitBlt(SRCCOPY)` zero-copy view** (**21.48 ms** mean, `<0.6%` CPU @ 1 FPS), with **`mss.MSS()`** (24.95 ms) fallback.
8. **Non-Contiguous BGRA Slicing Causes 21×–867× OpenCV Slowdown**: Passing `frame[:, :, :3]` to `cv2.resize` creates a non-contiguous view (`20.3 ms` resize / `148 ms` 3×3 / `17.3 ms` diff). **Decision**: Resize **contiguous 4-channel BGRA FIRST**, then `cv2.cvtColor(BGRA2BGR)` → `cv2.imencode('.jpg', q=75)` → drops diff to **0.02 ms**, 1×1 720p to **3.83 ms**, and 3×3 `1536×864` to **6.04 ms cold / 3.10 ms cached**! Also **NEVER use WebP** (72–278 ms CPU burn, 0 token/TTFT benefit).
9. **Windows 11 Reserves BOTH `Ctrl+Shift+Esc` AND Bare `F12` (`Error 1409`)**: Both fail `RegisterHotKey`! **Decision**: Default global Emergency Stop = **`Ctrl+Shift+F12`** (`err=0`), secondary = **`Alt+Shift+Esc`**, Toggle Streaming Mode = **`Ctrl+Alt+S`**, plus optional no-admin `WH_KEYBOARD_LL` (0.015 ms) for **double-tap `Esc`**.
10. **WASAPI Rejects 16 kHz (`PaErrorCode -9997`) & Upstream `webrtcvad` Fails Build**: **Decision**: Use **`webrtcvad-wheels`** (`2.04 µs`/frame, prebuilt wheel on Python 3.14), select `sd.default.device[0]` (avoiding dead virtual `BYOM-Media` `rms=0`), try 16 kHz direct (MME works at 20.00 ms / 0 overflows), and auto-fallback on `PortAudioError` to native 48 kHz + **6.37 µs** 3:1 NumPy decimation.

---

## 3. Point-by-Point Critical Design Analysis

---

### Point 1: Ultra-Low-Latency Voice → DeepSeek ASR → Intent (+ Direct Text Input)

#### Pitfalls Analyzed
- **Mid-Word Truncation on Blind Time Slicing**: `api-probe` empirically showed slicing continuous Mandarin speech at fixed `1.2 s` / `1.8 s` cuts mid-character (`"帮我打开浏。"`, `"帮我打开浏览器搜。"`) with synthetic trailing periods.
- **Negation / Self-Correction Risk**: Acting destructively on an interim partial transcript (*"不要删除那个文件..."*) before utterance completion is unsafe.
- **Billing Granularity**: DeepSeek `/v1/tools/asr` bills `ceil(duration_ms / 1000)` seconds per call — polling every 300 ms wastes money on duplicate audio seconds.
- **Serial Capture Penalty**: Waiting for ASR (`~650 ms`) before capturing the screen wastes `~26 ms` unnecessarily on Turn 1.

#### Final Engineering Decision
1. **Dual-Gate Audio Capture & Smart VAD (`20 ms` frames, `<0.01 ms` CPU/frame)**:
   - Capture `int16` mono audio via `sounddevice` (auto 16 kHz MME or 48 kHz WASAPI + `6.37 µs` 3:1 decimation) with a **250 ms pre-roll ring buffer** so initial consonants are never clipped.
   - Pair **NumPy RMS energy gate** (`5.78 µs` — drives floating bar waveform & rejects quiet background hum) with **`webrtcvad-wheels` (mode 2)** (`2.04 µs`).
2. **Pause-Aware Speculative & Final Endpointing**:
   - **Soft Micro-Pause (`250–350 ms` trailing silence after `>= 600 ms` speech)**: Optionally fires ONE non-blocking interim `POST /v1/tools/asr` (`16 kHz mono PCM WAV`, `0.01 ms` encode, `~580–800 ms` RTT, zero throttling even under 3-way parallel bursts) to populate the floating-bar live subtitle ticker and warm HTTP/2 — **never** executing mutations on truncated partial tails.
   - **Hard Endpoint (`450 ms` Fast mode / `700 ms` Careful mode, OR Push-to-Talk release)**: Encodes full utterance via stdlib `wave` (`0.005–0.014 ms`), increments monotonic `epoch_id`, and fires **`POST /v1/tools/asr` IN PARALLEL with local desktop capture+encode (`26.1 ms`)**. Because `26.1 ms << 650 ms`, the screenshot payload is **100% ready in RAM before ASR returns (0 ms critical-path capture overhead!)**.
3. **Barge-In / Voice Interruption**:
   - Any new finalized utterance (or Direct Text submission) increments `epoch_id`, instantly aborting any in-flight SSE stream and flushing unexecuted queued actions from `old_epoch`.
4. **Direct Text Input Fast-Path**:
   - One-click or hotkey toggle inside the Floating Top Bar switches to an inline `QLineEdit`.
   - Saves `prev_hwnd = GetForegroundWindow()`, temporarily clears `WS_EX_NOACTIVATE` for typing, then on `Enter` immediately restores `WS_EX_NOACTIVATE` + `SetForegroundWindow(prev_hwnd)` and dispatches `IntentEvent(source="text")` — **skipping VAD + ASR entirely (saving ~1.0–1.3 s!)**.

---

### Point 2: Dual-Track Parallel — No-Think Fast Actor + Background Verifier

#### Pitfalls Analyzed
- **Stale-Screen Verifier Collision**: Fast-Track executes Action #1 at `~0.65–0.85 s` and finishes its batch at `~0.8–1.2 s`, changing the desktop UI before Background Verifier finishes at `~2.7–4.0 s` while viewing the *previous* screenshot.
- **Cross-Mode Cache Miss**: Mixing `thinking=disabled` and `reasoning_effort="low"` in the same history yields `prompt_cache_hit_tokens = 0`.
- **Waiting for Full Stream End**: Waiting for the complete 4-action JSON response loses **210–483 ms** compared to executing Action #1 as soon as its `{...}` closes in the SSE stream.
- **Unprotected Destructive Actions**: Fast-Track could click "Delete" at `0.8 s` before Verifier flags a warning at `3.0 s`.

#### Final Engineering Decision
1. **Single Persistent HTTP/2 Socket, Zero Throttling**:
   - Both tracks share one `httpx.AsyncClient(base_url="https://api.deepseek.com", http2=True)` warmed on Streaming Mode entry via `GET /v1/models` (~128 ms). `api-probe` proved concurrent Fast + Verifier calls add only **+2.9 to +5.9 ms** overhead!
2. **Fast-Track Actor (`deepseek-flash`, `thinking={"type": "disabled"}`, `strict json_schema`, `stream=True`)**:
   - Sole direct owner of `SendInput`.
   - Uses `response_format={"type": "json_schema", "json_schema": {"name": "desktop_action_plan", "strict": True, ...}}` with **`"actions"` as the FIRST key** and strict `enum` on `"op"`, `"risk"`, `"button"`, `"method"`.
   - Paired with an incremental brace-depth SSE parser (`IncrementalActionStreamParser`) that yields Action #1 at **594–865 ms** (**210–483 ms** ahead of full stream completion!).
3. **Parallel Background Verifier (`deepseek-flash`, `reasoning_effort="low"`, `max_tokens=4096`, `stream=True`)**:
   - Maintains its **own independent append-only history** (`verifier_ctx`) so its vision prefix caches cleanly without colliding with `fast_ctx`.
   - Defaults to `reasoning_effort="low"` (**2.7–4.0 s** total, median `578` reasoning tokens; `"medium"` selectable in Settings for deep review).
   - **Never touches `SendInput` directly.** Emits a structured `VerifierVerdict(status="approve"|"guide"|"correct"|"abort"|"need_confirm", ...)`:
     - `approve` / `guide`: Queues concise `plan_summary` into `pending_supervisor_note` appended to Fast-Track's *next* turn (preserving 100% append-only KV cache!).
     - `correct`: If `epoch_id` is still active, flushes unexecuted queued actions, captures a **fresh live screenshot** (never relying on stale coordinates!), and appends `[SUPERVISOR_CORRECTION: ...]` to Fast-Track's immediate next turn.
     - `abort` / `need_confirm`: Immediately halts the loop and displays the reason / inline confirmation drawer on the Floating Top Bar.
   - **Smart Trigger Cadence**: Always fires in parallel on **Step 1** of every new user intent, and on subsequent steps whenever `step_id % 3 == 0`, `confidence < 0.75`, `risk != "safe"`, or visual diff detects a stuck no-op click.
4. **Risk-Gated Safety Barrier**:
   - Every action passes a fast deterministic `LocalSafetyGuard` + Fast-Track's `risk` tag.
   - `"safe"` actions execute immediately mid-stream (`0 ms` wait).
   - `"destructive"` actions pause at `AWAITING_CONFIRM`: await in-flight Verifier verdict or inline Floating Bar confirmation (`Enter` / voice `"确认"` vs `Esc` / `"取消"`).

---

### Point 3: Complete Human-Like Action JSON Spec & Visual Annotations

#### Pitfalls Analyzed
- **DPI Virtualization Bug**: Without Per-Monitor DPI v2, Windows reports `1707×1067` instead of physical `2560×1600`, causing 33% click drift!
- **`width` vs `width - 1` Off-by-One**: Using `screen_w` instead of `screen_w - 1` introduces systematic rounding errors on `MOUSEEVENTF_ABSOLUTE`.
- **Extended Key Scancodes**: Sending `VK_LWIN` / Arrow / `Delete` without `KEYEVENTF_EXTENDEDKEY` and `MapVirtualKeyW` scancodes breaks `Win+R` and text navigation in many Windows apps.
- **Chinese IME Corruption**: Raw ASCII virtual keys get hijacked by active Chinese IMEs.

#### Final Engineering Decision
1. **Normalized `[0..1000]` Integer Coordinates + Per-Monitor DPI v2**:
   - Startup calls `SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))`.
   - Exact `norm → phys → 0..65535` mapping using `(screen_w - 1, screen_h - 1)` achieves **0 px round-trip error** in **0.57 µs** (`2.56 × 1.60 px` grid step on `2560×1600`, aligning with `api-probe`'s **1.4–2.2/1000 (~2 px)** VLM click precision!).
   - For the Qt Fullscreen Overlay, `(nx, ny)` maps directly to Qt logical coords `(nx * logical_w / 1000, ny * logical_h / 1000)` for razor-sharp 1.5× antialiased rendering.
2. **Baked Visual Grounding Markers (Model Frame Only)**:
   - Draw subtle current-cursor crosshair + numbered last-click ripples (`① ②`) onto the captured BGR buffer (`~0.8 ms` in OpenCV) before JPEG encoding so DeepSeek instantly sees exact landing accuracy on the next turn.
3. **Micro-Smooth Human Motion (~18–30 ms glide, ~110 ms drag)**:
   - 5-step cubic-eased `SendInput` trajectory (`sizeof(INPUT) == 40` verified) triggers CSS `:hover` dropdowns and drag thresholds reliably while keeping latency negligible.
4. **Hybrid Chinese/Unicode Typing Engine**:
   - `<= 80` chars (`method="auto"`): UTF-16LE `KEYEVENTF_UNICODE` (**0.063 ms** buffer build for 35-char ZH+EN, handles surrogate-pair emoji, zero IME interference, zero clipboard pollution!).
   - `> 80` chars or `method="paste"`: Win32 atomic clipboard backup → `CF_UNICODETEXT` → `Ctrl+V` → `50 ms` settle → restore previous clipboard.
   - Atomic `clear_first` (`Ctrl+A` + `Backspace`) and `press_enter` flags cut redundant action steps.
5. **UIPI Elevated-Window Detection + `focus_window`**:
   - Win32 `EnumWindows` + `SetForegroundWindow` enables direct window switching; token-elevation check detects Admin foreground windows and warns the user clearly in the Floating Bar instead of silently looping.
6. **Fullscreen Click-Through Annotation Canvas (`PySide6-Essentials`)**:
   - Supports `annotate_box`, `annotate_circle`, `annotate_arrow`, `annotate_callout`, `annotate_clear` with auto-fade `ttl_ms`.
   - Fullscreen 5-shape repaint takes **0.461 ms**; dirty-rect pulse takes **0.059 ms** (**0.18% CPU @ 30 FPS** — ultra-cool on laptop thermals!).

---

### Point 4: Immediate Timed Screenshots + 1..9 Timed Collage Loop + KV Cache Preservation

#### Empirical Proof from `api-probe` (4-Turn Multimodal KV Cache Benchmark)

| Strategy | 4-Turn Total Miss Tokens | Turn 4 Cache Hit % | Median Warm TTFT (T2–T4) | Click / Small-Text Precision | Decision |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **Strategy C: Mutate Turn 1 Image** (in-place growing collage) | **4,788** (+56%, unbounded) | **16.0%** (`hit=256` forever!) | 481 ms *(degrades rapidly)* | Poor (3×3 cell blur + global coord bias) | **REJECTED** |
| **Strategy A: Append Growing Collage** (`F1 → +C(1..2) → +C(1..3) → +C(1..4)`, 1536×864) | 3,912 (+28%) | 74.5% | **1,064 ms** *(2.2× slower!)* | Poor on 3×3 cells | **Optional Experiment Mode Only** |
| **Strategy B: Append-Only Delta Frames** (`F1 → +F2 → +F3 → +F4`, 1280×720) | **3,066 (Best!)** | **78.7%** *(T5: **92.8%** = 2944/3171!)* | **475 ms (Fastest!)** | **100% small OCR, ~2 px click error** | **Core Foundation** |

#### Final Engineering Decision: "Append-Only Delta + Per-Step Timed Burst Collage + Local 1..9 Filmstrip"

This hybrid preserves **100% of the user's timed-collage temporal intelligence** while achieving **maximum KV cache hits (78–93%)**, **lowest TTFT (~475 ms)**, and **~2 px click precision**:

1. **Adaptive Post-Action Burst Sampler (Zero-Waste Waiting)**:
   - Immediately upon executing a Fast-Track action batch, probe the screen at tuned intervals (default `250 ms` probe cadence, configurable `200–1000 ms`, max burst window `2.0 s` or up to `9` distinct frames for `wait` ops).
   - Each probe runs `BitBlt` (`21.5 ms`) + contiguous BGRA `160×100 INTER_NEAREST` diff (`0.02 ms`!).
   - **Fast-Exit Settle Rule**: Static duplicate frames (`MAD < 1.5`) are discarded immediately. Once at least one real visual change occurs (`MAD >= 2.0`) AND the next probe settles (`MAD < 1.0`), sampling **exits early** (saving `500–1200 ms` per fast click!).
2. **Intelligent Payload Packaging (Strictly Append-Only — NEVER Mutates Earlier Turns)**:
   - **Case 1 — Single Settled Change (Fast Native UI, ~75% of turns)**:
     - Resize contiguous BGRA → `1280×800` (exact 2:1 native 16:10 downscale, `727` tok, zero font distortion — or `1280×720` Fast mode, `578` tok) → `cv2.cvtColor(BGRA2BGR)` → `JPEG q=75` (**3.83 ms**, **~64–70 KB**).
     - Append this single crisp frame to `fast_ctx`. Result: **~475 ms warm TTFT**, **~2 px click accuracy**, **100% 14px Chinese OCR**!
   - **Case 2 — Dynamic Multi-Frame Burst (`2..9` Distinct Intermediate States within One Step — e.g. animation, dropdown, page load, multi-action sequence)**:
     - Stitch the captured intermediate frames (with crisp high-contrast `T+0.3s`, `T+0.8s` badges) into a **`1536×864` JPEG q=75** timed burst collage (**5.83–6.04 ms cold / 3.10 ms cached**, `800` tokens) **AND** append the **standalone crisp `1280px` latest frame** right after it in the same turn (prompted: *"拼接图展示动作执行过程，所有点击坐标严格基于最后一张高清实时截图 [0..1000]"*).
     - Why this wins: DeepSeek gets full temporal video-like context of the transition **without** suffering the 3×3 global-coordinate or 14px-OCR bug!
   - **Configurable Modes in Settings**:
     - `hybrid_delta_burst` (**Default / Recommended**)
     - `single_delta_only` (Lowest possible tokens & TTFT)
     - `cumulative_1_to_9_append` (Appends rolling `1..9` `1536×864` collage + latest crisp frame — strictly append-only so KV cache still hits)
3. **Trace Inspector Rolling 1..9 Filmstrip (Always On, Zero API Cost)**:
   - Independently in local RAM/disk (`3.10 ms` cached OpenCV stitch!), the Trace Store continuously maintains and displays the visual **`1 → 1+2 → ... → 3×3` timed collage filmstrip** across the task so the user always sees the exact chronological story in the Trace Inspector without ever polluting or busting the DeepSeek KV cache!
4. **Long-Session Compaction**:
   - Because `deepseek-flash` has a **1M token context** and KV cache-hit tokens cost **50× less**, an append-only session comfortably runs **20–30 turns** (~15K–25K cached tokens, `~475 ms` TTFT) before an optional clean context reset/compaction into a single `3×3` summary collage.

---

### Point 5: Desktop GUI + Tencent-Meeting Floating Top Bar + Full Trace Inspector

#### Final Engineering Decision (`PySide6-Essentials 6.12.1`)
- **Minimal Fast Install**: `PySide6-Essentials` (2 packages, ~79 MB vs full `PySide6` 6 packages; downloads in **6.4 s** via Tencent PyPI mirror, `uv --no-build` resolves in **54 ms** on Python 3.14.4).
- **Capture Exclusion Verified**: `SetWindowDisplayAffinity(hwnd, 0x11)` (`WDA_EXCLUDEFROMCAPTURE`) verified `True (err=0)` with readback `0x11` on BOTH `FloatingTopBar` (`WS_EX_NOACTIVATE | WS_EX_TOPMOST | WS_EX_TOOLWINDOW`) and `AnnotationOverlay` (`WS_EX_TRANSPARENT | WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_NOACTIVATE`), and optionally on `TraceInspectorWindow`.
- **4 Cohesive UI Surfaces**:
  1. **`MainWindow` (Startup Hub)**: API key & model settings, **Live Diagnostics & Self-Test Panel** (tests Warm HTTP/2 `/v1/models`, Fast No-Think TTFT, Verifier Low-Think TTFT, ASR roundtrip, BitBlt capture ms, `WDA_EXCLUDEFROMCAPTURE` readback, mic RMS meter), Session History browser, and **"进入正式流式模式"** CTA.
  2. **`FloatingTopBar` (Tencent-Meeting Style Pill)**: Compact top-center translucent pill (`~460×48` logical, `0.12 ms` paint), live status dot + mic level meter, **Voice / Direct Text toggle** (expands compact `QLineEdit` with automatic `prev_hwnd` focus restore), live ASR + Fast/Verifier ticker, inline **Safety Confirmation Drawer**, `[Pause]`, `[Stop Ctrl+Shift+F12]`, `[Inspector]`, `[Exit]`.
  3. **`AnnotationOverlay` (Fullscreen Click-Through Canvas)**: Anti-aliased boxes, pulsing circles, arrows, Chinese YaHei callouts with `dirty_rect` updates (`0.059 ms`, `<0.2%` CPU).
  4. **`TraceInspectorWindow` (Full Trace & Context Inspector)**: Live event timeline grouped by `epoch_id`, latency waterfall bar, live KV cache hit % (`prompt_cache_hit_tokens / prompt_tokens`), zoomable viewer of **exact sent screenshot/burst collage + local rolling 1..9 filmstrip** with click coordinate pins, Verifier reasoning stream & verdict, and raw API JSON inspector backed by disk `data/sessions/<id>/trace.jsonl` + saved JPEGs (zero RAM bloat!).
- **Non-Intrusive Development & CI Testing**:
  - Supports `QT_QPA_PLATFORM=offscreen` (verified `358 ms` init) + `dry_run=True` mode in `ActionExecutor`, ensuring unit/integration tests NEVER move the user's cursor, inject keystrokes, or steal focus while the user is working!

---

### Point 6: Scope Boundaries (Phase 1)
- **Single Primary Monitor Only ("暂不考虑分屏")**: Locked to primary monitor (`2560×1600` on this laptop), encapsulated cleanly in `MonitorSpec` so multi-monitor can be added later in `vision/capture.py` + `actuator/win32_input.py` with zero schema changes.
- **No Data Cleaning Pipeline ("暂不考虑数据清洗")**: Session traces exist solely for real-time observability, debugging, and replay in Trace Inspector.

---

## 4. Verified End-to-End Latency Budget (Real Measured Numbers!)

Every number below is measured on this exact Windows 11 laptop + live `api.deepseek.com`:

### 4.1 Local Subsystem Measured Budget

| Stage | Chosen Implementation | Measured Mean / P95 | CPU / Notes |
| :--- | :--- | :---: | :--- |
| Primary Screen Capture (`2560×1600`) | Win32 `BitBlt(SRCCOPY)` reusable DIBSection zero-copy | **21.48 ms / 26.29 ms** | `<0.6%` of 1 core @ 1 FPS |
| Frame-Diff Change/Settle Check | Contiguous BGRA `cv2.resize(160×100, INTER_NEAREST)` | **0.02 ms / 0.04 ms** | 867× faster than non-contig slice |
| 1×1 Frame Resize + JPEG q=75 | Contiguous BGRA `cv2.resize` → `BGRA2BGR` → `cv2.imencode` | **3.83 ms / 4.40 ms** | 64 KB (`1280×720`) / ~70 KB (`1280×800`) |
| 2×2 / 3×3 Collage (`1536×864` q=75) | Contiguous BGRA / Cached Tiles → JPEG q=75 | **5.83–6.04 ms** (cold) / **3.10 ms** (cached) | 114–139 KB |
| Cursor & Click Markers Overlay | OpenCV in-place draw on resized BGR | **~0.8 ms** | Crisp `① ②` landing feedback |
| **Total Local Frame Overhead** | **BitBlt + Diff + Markers + Resize + JPEG** | **~26.1 ms** | Only ~3.5% of API turn time |
| Mic + 48k→16k + `webrtcvad` + RMS | `sounddevice` + NumPy + `webrtcvad-wheels` (mode 2) | **<0.015 ms** / 20 ms chunk | `<0.1%` CPU |
| WAV Audio Encoding (0.6–4.0 s) | Stdlib `wave` 16 kHz mono PCM | **0.005–0.014 ms** | 18.8–125 KB, zero codec deps |
| Win32 Coords + `KEYEVENTF_UNICODE` | `ctypes` `SendInput` (`PerMonitorAwareV2`) | **0.57 µs** coords / **0.063 ms** 35-char build | `0 px` round-trip error |
| Overlay Repaint (Fullscreen / Pulse) | `PySide6-Essentials` `QPainter` (2560×1600 @ 1.5×) | **0.46 ms** full / **0.059 ms** dirty rect | **0.18% CPU @ 30 FPS** |

### 4.2 DeepSeek API Measured Budget (Warm HTTP/2)

| API Call | Exact Model & Mode | Measured TTFT | 1st Action / Total | Token / Cache Profile |
| :--- | :--- | :---: | :---: | :--- |
| **HTTP/2 Pool Warmup** | `GET /v1/models` | — | **128 ms** (once on mode start) | Saves **256–284 ms** on first real turn |
| **DeepSeek ASR** | `POST /v1/tools/asr` (16 kHz WAV, 1.5–3.6 s) | — | **586–849 ms** RTT | 100% ZH/EN/mixed accuracy, 0 throttle |
| **Fast-Track Turn 1 (Cold Prefix)** | `deepseek-flash`, `thinking=disabled`, strict `json_schema` | **356–602 ms** | **594–865 ms** (1st action!) / **617–1077 ms** (full) | 578–727 img tok, ~95 comp tok, 200–334 tok/s |
| **Fast-Track Turn 2..N (Warm KV Cache)** | Same, strictly append-only `fast_ctx` | **464–483 ms** | **~600–750 ms** (1st action!) | **78.7% → 92.8% KV cache hit** (128-tok blocks!) |
| **Background Verifier (Parallel)** | `deepseek-flash`, `reasoning_effort="low"`, `max_tokens=4096` | **318–708 ms** (reason) | **2.2–3.5 s** JSON / **2.7–4.0 s** total | +3–6 ms parallel overhead; separate `verifier_ctx` |

### 4.3 Total End-to-End User-Perceived Critical Path

1. **Direct Text Mode (`Enter` → 1st Desktop Action Executed)**:
   - Focus restore + Local Capture/Encode (`26 ms`) + Fast-Track 1st Streamed Action (`594–865 ms`) + Mouse Glide (`20 ms`) = **~0.64–0.91 seconds!**
2. **Voice Mode — Push-to-Talk Release → 1st Desktop Action Executed**:
   - Local WAV (`0.01 ms`) + DeepSeek ASR (`580–850 ms`, *capture `26 ms` runs in parallel = `0 ms` added!*) + Fast-Track 1st Streamed Action (`594–865 ms`) + Mouse Glide (`20 ms`) = **~1.20–1.73 seconds!**
3. **Voice Mode — Hands-Free VAD (Speech End → 1st Desktop Action Executed)**:
   - Trailing VAD hard pause (`450 ms`, configurable down to `300 ms`) + PTT path (`1.20–1.73 s`) = **~1.65–2.18 seconds!**
4. **Autonomous Multi-Step Loop (Action Executed → Next Step's 1st Action, Warm KV Cache)**:
   - Adaptive settle capture (`~250–450 ms` for fast UI, `0.02 ms` diff exit) + Warm KV-Cache Fast-Track 1st Action (`~600–750 ms`) + Glide (`20 ms`) = **~0.87–1.22 seconds per step!**

---

## 5. Safety, Reliability & Thermal Guardrails

| Failure Mode | Built-In Engineering Mitigation |
| :--- | :--- |
| **Runaway clicking / wrong target** | (1) Global **`Ctrl+Shift+F12`** `RegisterHotKey` (`err=0`) + optional **`Alt+Shift+Esc`** / double-tap `Esc` (`WH_KEYBOARD_LL`); (2) **Physical Mouse Yield** (`WH_MOUSE_LL` checking `LLMHF_INJECTED == 0`, >40px physical move auto-pauses immediately). |
| **Destructive action before Verifier finishes** | Risk-gated Pre-Execution Barrier holds `"destructive"` actions (`Shift+Delete`, `rm`, payment/send confirmations) until Verifier approves or user confirms in Floating Bar. |
| **Verifier stale-screen race** | Verifier never calls `SendInput`; `correct` verdict flushes pending batch, grabs a **fresh** frame, and guides Fast-Track to re-ground coordinates live. |
| **AI clicks its own Floating Bar / Overlay** | `WDA_EXCLUDEFROMCAPTURE (0x11)` verified on both windows — 100% invisible to `BitBlt` and `mss`. |
| **Elevated/Admin window (UIPI)** | Token-elevation check detects Admin foreground apps and alerts user immediately instead of burning tokens on silent failed clicks. |
| **Hybrid-GPU / Laptop Thermal Load** | Zero dGPU capture overhead (uses GDI DIBSection on iGPU `<1%` CPU @ 1 FPS, `0.059 ms` dirty-rect Qt overlay `<0.2%` CPU); respects MACHENIKE L16 thermal limits. |
| **Active User Desktop During Dev/CI** | `dry_run=True` executor mode + `QT_QPA_PLATFORM=offscreen` + opt-in `@pytest.mark.live_desktop` E2E suite guarantee zero desktop interference during testing. |
