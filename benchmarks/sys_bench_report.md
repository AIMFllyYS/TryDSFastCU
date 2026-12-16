# Windows Local Systems & Latency Benchmark Report (`TryDeepSeekFastComputerUse`)

> **Date**: 2026-12-15 | **Mode**: 100% Non-Intrusive (read-only screen capture, pure-memory image/audio/VAD benchmarks, hidden/unshown HWND Win32 API checks, offscreen Qt `QPainter` rendering — zero cursor/keyboard/clipboard/focus disruption).
> **Raw Scripts & Data**: `benchmarks/sys_bench/01_env_and_wheels.py` .. `06_audio_vad_bench.py` and corresponding `*_results.json` files. (Live visible/interactive E2E hooks remain opt-in via `--live-interactive` for when the desktop is unattended.)

---

## Executive Summary & Recommended Local Stack

| Subsystem | Recommended Stack | Measured Latency (Mean / P95) | Critical Hardware/OS Finding |
|---|---|---|---|
| **Python Runtime** | **Python 3.14** (`>=3.12,<3.15`, `uv` managed) | Wheel resolve: **54 ms** (`--no-build`) | All core packages have prebuilt `win_amd64` wheels on 3.12/3.13/3.14. Use **`webrtcvad-wheels`** (never source-only `webrtcvad`). |
| **GUI / Overlay** | **`PySide6-Essentials` 6.12.1** (Qt6) | Fullscreen repaint: **0.46 ms**; Dirty-rect pulse: **0.06 ms** | Only 2 packages (~79 MB) vs full `PySide6` (6 packages incl. WebEngine/PDF). Supports `QT_QPA_PLATFORM=offscreen` for CI. |
| **Screen Capture** | **Win32 `ctypes` Reusable DIBSection `BitBlt(SRCCOPY)`** (fallback: `mss.MSS()`) | **21.48 ms / 26.29 ms** (full 2560×1600 BGRA, 27.3% of 1 core @ 46.5 FPS eq; `<2.2%` @ 1 FPS) | **BOTH `dxcam` & `bettercam` CRASH** (`0x887A0004 DXGI_ERROR_UNSUPPORTED`) on this AMD iGPU + NVIDIA RTX 5060 Optimus laptop! `PrintWindow(Desktop)` fails (all black). |
| **Capture Exclusion** | `SetWindowDisplayAffinity(hwnd, 0x11)` (`WDA_EXCLUDEFROMCAPTURE`) | API verified `True` (`err=0`), readback `0x11` | Verified on both solid top-level (`FloatingTopBar`) and `WS_EX_LAYERED \| WS_EX_TRANSPARENT` (`FullscreenOverlay`) HWNDs. |
| **Frame-Diff Gate** | Contiguous BGRA `cv2.resize(..., (160,100), INTER_NEAREST)` or `frame[::16,::16,:3]` MAD | **0.02 ms / 0.04 ms** (OpenCV) or **0.13 ms / 0.15 ms** (NumPy) | Must NEVER slice `frame[:, :, :3]` before `cv2.resize` (non-contiguous view causes **21×–867× slowdown**!). |
| **Collage & Encode** | **Contiguous BGRA `cv2.resize(INTER_LINEAR)` → `cv2.cvtColor(BGRA2BGR)` → `cv2` draw → `cv2.imencode('.jpg', q=75)`** | 1×1 720p: **3.83 ms** (64 KB); 2×2 1536×864: **5.83 ms** (114 KB); 3×3 1536×864 cold: **6.04 ms** / cached: **3.10 ms** | **Never use WebP** on hot path (72–278 ms CPU encode vs 3.6 ms JPEG, 20×–77× slower). |
| **Input Injection** | Pure Win32 `ctypes` **`SendInput`** + `PerMonitorAwareV2` | `norm→phys→abs`: **0.57 µs** (0 px round-trip error); 35-char ZH+EN `KEYEVENTF_UNICODE` build: **0.063 ms** | `sizeof(INPUT) == 40` on x64 verified. Use `KEYEVENTF_UNICODE` (UTF-16LE) for short/medium text + Win32 Clipboard Save/Paste/Restore for long blocks (`>80` chars). |
| **Emergency Stop** | `RegisterHotKey` on **`Ctrl+Shift+F12`** (alt: `Alt+Shift+Esc` / `Ctrl+Shift+Pause`) + optional `WH_KEYBOARD_LL` | `WH_KEYBOARD_LL` install (no admin): **0.015 ms** | **TRAP**: Both **`Ctrl+Shift+Esc`** (Task Manager) and bare **`F12`** (Windows debugger) **FAIL `RegisterHotKey`** with Error `1409`! |
| **Mic + VAD + Audio** | `sounddevice` (auto 16 kHz / WASAPI native 48 kHz + 3:1 downsample) + **`webrtcvad-wheels`** + stdlib **`wave` PCM WAV** | VAD: **2.04 µs** / 20ms frame; 48k→16k downsample: **6.37 µs**; WAV encode (0.6–4.0s): **0.005–0.014 ms** | **WASAPI rejects 16 kHz** (`PaErrorCode -9997`); must open at native 48 kHz & decimate 3:1. Stdlib WAV saves 6–38 ms + zero FFmpeg/PyAV deps (matches `api-probe` ASR finding). |

**Total Local End-to-End Frame Overhead (2560×1600 → API-ready JPEG bytes)**:
`21.48 ms` (BitBlt zero-copy) + `0.02 ms` (diff check) + `3.83 ms` (contiguous BGRA resize→BGR→JPEG q=75) + `~0.8 ms` (cursor/click/timestamp overlay) = **~26.1 ms total local latency** (~3.5% of a ~750 ms Fast-Track API round-trip!).

---

## 1. Machine & Runtime Audit

### 1.1 Hardware, Display, DPI & Audio Profile
- **OS**: Microsoft Windows 11 家庭版 中文版 (`10.0.26300`, Build `26300`, 64-bit)
- **CPU**: AMD Ryzen 9 7945HX with Radeon Graphics (16 physical cores / 32 logical threads)
- **RAM**: 32 GB total (~10.3 GB free at audit time)
- **GPUs (Hybrid Optimus + Virtual Display Adapter)**:
  1. **AMD Radeon(TM) 610M** (iGPU, driver `32.0.13034.7001`) — **actively drives primary laptop panel** `DISPLAY#BOE0D55` at **2560 × 1600 @ 240 Hz (16:10 aspect ratio)**.
  2. **NVIDIA GeForce RTX 5060 Laptop GPU** (dGPU, 8 GB VRAM, driver `596.36`, idle 44°C / 13.8 W) — hybrid MUX / Optimus, does NOT directly own the built-in panel output.
  3. **OrayIddDriver Device** (`17.50.19.949`) — virtual display driver (Sunlogin/向日葵) present in adapter list.
- **DPI & Geometry (CRITICAL TRAP)**:
  - DPI-unaware (`GetSystemMetrics` / `WinForms`): reports **`1707 × 1067`** (broken 1.5× downscaled virtual coords!).
  - `SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4)`: returns `True`, exposes true physical resolution **`2560 × 1600`**, DPI **`144 × 144` (150% scale)**, work area **`(0, 0, 2560, 1528)`** (72 px physical taskbar).
  - **16:10 Aspect Ratio Note**: Monitor is `2560×1600` (`16:10`), not `16:9`. Using normalized `0..1000` coordinates per axis works transparently with either `1280×720` (578 image tokens per `api-probe`) or native-aspect `1280×800` (check whether preserving 16:10 avoids tiny horizontal stretching of text).
- **Audio Input Devices**:
  - Active physical mic: **`麦克风阵列 (Senary Audio)`** (MME idx 1 @ 44.1 kHz default / supports 16 kHz via OS mixer; WASAPI idx 15 @ native **48,000 Hz**, 3.0 ms low-latency).
  - Inactive/virtual mic: `麦克风 (BYOM-Media)` (WASAPI idx 14 @ 44.1 kHz — returned `rms=0.0`, silence).
  - Bluetooth HFP profiles (WDM-KS @ 8 kHz): DJI Mic Mini, Lenovo thinkplus, 1MORE HQ51.

### 1.2 Python Version & Binary Wheel Matrix (`uv pip compile --no-build`)

Tested with `uv 0.13.13` (`--python-platform x86_64-pc-windows-msvc --no-build --no-python-downloads`):

| Package | Py 3.12 | Py 3.13 | Py 3.14 | Resolved Version | Deps | Recommendation / Note |
|---|---|---|---|---|---|---|
| **`PySide6-Essentials`** | OK | OK | **OK** | `6.12.1` | **2** | **Recommended** (`QtCore/Gui/Widgets/Network`, ~79 MB) |
| `PySide6` (full) | OK | OK | OK | `6.12.1` | 6 | Avoid: drags in `pyside6-webengine` + `pyside6-pdf` (~350+ MB) |
| `PyQt6` | OK | OK | OK | `6.12.1` | 3 | Works, GPL/commercial license; prefer LGPL `PySide6-Essentials` |
| `mss` | OK | OK | **OK** | `10.2.0` | 1 | Fallback screen capture (use `mss.MSS()`, `mss.mss()` deprecated) |
| `dxcam` / `bettercam` | OK | OK | OK | `0.3.0` / `1.0.0` | 3 | **DO NOT USE** — crashes on hybrid GPU (see §2) |
| `Pillow` | OK | OK | **OK** | `13.0.0` | 1 | Optional (OpenCV faster for hot path; useful only if custom TTF drawing needed) |
| `numpy` | OK | OK | **OK** | `2.5.5` | 1 | Core array & audio/diff buffer engine |
| `opencv-python-headless` | OK | OK | **OK** | `5.1.0.95` | 2 | **Recommended** for resize, overlays, JPEG encode (no Qt conflict!) |
| `sounddevice` | OK | OK | **OK** | `0.5.6` | 3 | **Recommended** mic capture (bundles PortAudio DLL) |
| **`webrtcvad-wheels`** | OK | OK | **OK** | `2.0.14.post1` | 1 | **Recommended** — prebuilt C-ext wheel, 2.04 µs/frame, works on 3.14! |
| `webrtcvad` (upstream) | **FAIL** | **FAIL** | **FAIL** | — | — | **NEVER USE** — source-only, fails `--no-build` without MSVC C++ SDK |
| `silero-vad` | OK | OK | OK | `6.3` | 12 | Heavy: pulls `torch` + `torchaudio` (multi-GB); unnecessary vs WebRTC VAD |
| `onnxruntime` | OK | OK | OK | `1.32.0` | 5 | Optional lightweight alternative if neural VAD ever desired later |
| `httpx[http2]` | OK | OK | **OK** | `0.29.0` | 10 | **Recommended** (HTTP/2 persistent client for DeepSeek API + ASR) |
| `pydantic` | OK | OK | **OK** | `2.14.4` | 5 | **Recommended** for strict Action/Annotation/Trace schemas |
| `av` / `soundfile` | OK | OK | OK | `19.1.0` / `0.14.0` | 1 / 5 | Optional — NOT needed when sending 16 kHz PCM WAV |
| `pyperclip`/`pynput`/`keyboard` | OK | OK | OK | `1.11`/`1.8.2`/`0.13.5` | 1–2 | NOT needed — pure Win32 `ctypes` is faster, zero deps, & DPI-exact |

- **Recommended Python Version**: **`requires-python = ">=3.12,<3.15"`**, targeting system-installed **Python 3.14.4** (`C:\Python314\python.exe`) via `uv`. Every core wheel resolved in **54 ms** with `--no-build` and passed live runtime tests on Python 3.14.4.
- **China / Multi-Drive `uv` Setup Tip**:
  - Set `UV_LINK_MODE=copy` (avoids cross-volume `C:` cache → `D:` workspace hardlink warning).
  - Use Tencent PyPI mirror (`--default-index https://mirrors.cloud.tencent.com/pypi/simple/`) — downloaded `PySide6-Essentials` (78.1 MiB) in **6.37 s** (total install 20.88 s), whereas default overseas `files.pythonhosted.org` stalled for >3 minutes.

---

## 2. Ultra-Fast Screen Capture & `WDA_EXCLUDEFROMCAPTURE`

### 2.1 Per-Frame Capture Latency (Native 2560 × 1600 BGRA, Read-Only, N = 40 frames)

| Method | Mean (ms) | P50 (ms) | P95 (ms) | Min (ms) | Equiv FPS | CPU % (1 core @ max FPS) | CPU % @ 1 FPS | Status / Verdict |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| **Win32 `BitBlt` (`SRCCOPY`, reusable DIBSection, zero-copy view)** | **21.48** | **21.16** | **26.29** | **19.59** | **46.5** | **27.3%** | **~0.6%** | **WINNER — Fastest & lowest CPU** |
| `mss.MSS()` (`10.2.0`, GDI BitBlt) | 24.95 | 24.38 | 27.75 | 23.44 | 40.1 | 40.8% | ~1.0% | Solid fallback (use `mss.MSS`, not `mss.mss`) |
| Win32 `BitBlt` (`SRCCOPY \| CAPTUREBLT`, `.copy()`) | 26.10 | 25.57 | 30.42 | 23.68 | 38.3 | 37.4% | ~1.0% | Captures non-excluded layered windows too |
| Win32 `BitBlt` (`SRCCOPY`, `.copy()`) | 28.07 | 28.35 | 32.46 | 23.90 | 35.6 | 41.7% | ~1.2% | Extra ~6.5 ms memcpy for 16.4 MB frame |
| `PrintWindow(GetDesktopWindow(), PW_RENDERFULLCONTENT)` | 0.01 | 0.01 | 0.03 | 0.002 | — | 0% | — | **FAILS** (`ok_count=0`, all black on Win11 26300) |
| **`dxcam` 0.3.0 (DXGI Desktop Duplication)** | **CRASH** | — | — | — | — | — | — | **FAILS** `COMError -2005270524` (`0x887A0004`) |
| **`bettercam` 1.0.0 (DXGI Desktop Duplication)** | **CRASH** | — | — | — | — | — | — | **FAILS** `COMError -2005270524` + `__del__` bug |

### 2.2 Why DXGI (`dxcam` / `bettercam`) Crashed on This Hybrid-GPU Laptop
- `dxcam.device_info()` and `bettercam.device_info()` both reported only:
  - `Device[0]: NVIDIA GeForce RTX 5060 Laptop GPU (7899 Mb)`
  - `Device[0] Output[0]: Res:(2560, 1600) Rot:0 Primary:True`
- Yet `Win32_VideoController` shows the internal 240 Hz panel is physically attached to **AMD Radeon 610M** (plus `OrayIddDriver` virtual display driver). When `dxcam`/`bettercam` creates a D3D11 device on the NVIDIA dGPU and invokes `IDXGIOutput1::DuplicateOutput`, Windows DWM rejects it with **`DXGI_ERROR_UNSUPPORTED` (`0x887A0004`)** ("指定的设备接口或功能级别在此系统上不受支持").
- **Architecture Rule**: Do **NOT** use `dxcam` or `bettercam` as primary capture. Use **Win32 Reusable `CreateDIBSection` + `BitBlt(SRCCOPY)`** (zero-copy NumPy view into the persistent DIB buffer, immediately consumed by `cv2.resize` before the next `BitBlt` overwrites it — saving the 6.5 ms 16.4 MB `.copy()`!).
- **64-bit `ctypes` Caveat**: On 64-bit Windows, `gdi32.SelectObject`, `BitBlt`, `CreateCompatibleDC`, `DeleteObject`, `DeleteDC`, `user32.GetDC`, `ReleaseDC` **MUST** declare explicit `argtypes` / `restype` (`wt.HDC`, `wt.HGDIOBJ`, `wt.HBITMAP`); omitting them throws `OverflowError: int too long to convert` when handle addresses exceed 32 bits!

### 2.3 Capture Exclusion (`SetWindowDisplayAffinity` with `WDA_EXCLUDEFROMCAPTURE = 0x11`)
Verified non-intrusively on unshown HWNDs (Windows 11 Build 26300, both raw Win32 `CreateWindowExW` and PySide6 `QWidget.winId()`):
- **Solid Top-Level (`FloatingTopBar`)**: `SetWindowDisplayAffinity(hwnd, 0x11) == True` (`err=0`), `GetWindowDisplayAffinity` readback **`0x11`**, reset to `0x0` OK.
- **Layered Click-Through (`WS_EX_LAYERED | WS_EX_TRANSPARENT`, `FullscreenOverlay`)**: `SetWindowDisplayAffinity(hwnd, 0x11) == True` (`err=0`), readback **`0x11`**, reset to `0x0` OK.
- **Windows 11 DWM Behavior**: Since Windows 10 2004+, `WDA_EXCLUDEFROMCAPTURE (0x11)` causes DWM to completely omit the window (transparently showing underlying desktop pixels, NOT a black box like legacy `WDA_MONITOR = 0x01`) for `BitBlt(SRCCOPY)`, `BitBlt(CAPTUREBLT)`, and WGC/DXGI captures. (An opt-in pixel-level visual verification remains available in `02_screen_capture_bench.py --live-interactive`.)

---

## 3. Timed 1..9 Collage, Frame-Diff, & Encoding Pipeline

### 3.1 Critical Optimization Discovered: Contiguous BGRA Resize (21×–24.5× Speedup!)

In initial benchmarking (`03_collage_encode_bench.py`), passing a 3-channel slice `frame[:, :, :3]` of a 2560×1600×4 BGRA capture to `cv2.resize` created a **non-contiguous stride-4 view**, forcing OpenCV to repack 16.4 MB on CPU before resizing!

**Fix**: Pass the **contiguous 4-channel `BGRA` frame directly** to `cv2.resize(...)`, then convert only the small output (`cv2.cvtColor(..., cv2.COLOR_BGRA2BGR)`) before drawing & `cv2.imencode('.jpg')`:

| Operation (from raw 2560×1600 BGRA) | Naive Non-Contiguous `f[:, :, :3]` (Mean) | **Optimized Contiguous `BGRA` First (Mean / P95)** | Speedup | Payload Size |
|---|---:|---:|---:|---:|
| **Diff Thumbnail `160×100` (`INTER_NEAREST`)** | 17.35 ms | **0.02 ms / 0.04 ms** | **867×** | — |
| **Resize only `2560×1600 → 1280×720`** | 20.33 ms | **0.97 ms / 1.14 ms** | **21.0×** | — |
| **Resize only `2560×1600 → 512×288` (3×3 tile)** | ~16 ms | **0.14 ms / 0.19 ms** | **~114×** | — |
| **1×1 `1280×720` → JPEG q=75** | ~20.5 ms | **3.83 ms / 4.40 ms** | **5.4×** | **64.1 KB** |
| **1×1 `1280×720` → JPEG q=80** | 19.52 ms | **4.10 ms / 5.59 ms** | **4.8×** | **70.7 KB** |
| **1×1 `1536×864` → JPEG q=75** | ~38 ms | **6.97 ms / 12.44 ms** | **5.5×** | **83.4 KB** |
| **1×1 `1536×864` → JPEG q=80** | 32.26 ms | **8.07 ms / 11.79 ms** | **4.0×** | **90.7 KB** |
| **1×1 `1920×1080` → JPEG q=75** | ~26 ms | **8.43 ms / 13.85 ms** | **3.1×** | **116.2 KB** |
| **2×2 (4-frame) `1536×864` COLD → JPEG q=75** | ~110 ms | **5.83 ms / 7.19 ms** | **18.9×** | **113.6 KB** |
| **3×3 (9-frame) `1536×864` COLD → JPEG q=75** | 148.15 ms | **6.04 ms / 6.43 ms** | **24.5×** | **139.3 KB** |
| **3×3 (9-frame) `1536×864` CACHED tiles → JPEG q=80** | — | **3.10 ms / 3.56 ms** | **47.8×** | **136.3 KB** |

### 3.2 Full Library Comparison (`1536×864`, JPEG q=80, Cold from Raw 2560×1600 BGRA, Incl. Crosshair + Click Marker + Timestamp Badge)

| Grid | Pure Pillow (`frombuffer BGRX`) | NumPy + Pillow | OpenCV (non-contig slice) | **OpenCV Contiguous BGRA (Cold)** | **OpenCV Cached Tiles (Stitch+JPG)** | JPEG Size (q=80) |
|---|---:|---:|---:|---:|---:|---:|
| **1×1** | 35.89 ms | 49.22 ms | 20.98 ms | **~8.1 ms** (3.8 ms @ 720p) | **2.71 ms** | 88–93 KB |
| **1×2** | 56.06 ms | 76.92 ms | 42.41 ms | ~6–7 ms | **2.77 ms** | 95–103 KB |
| **1×3** | 60.74 ms | 112.48 ms | 56.72 ms | ~6–7 ms | **2.96 ms** | 102–113 KB |
| **2×2** | 86.64 ms | 164.66 ms | 75.04 ms | **5.83 ms** (q=75) | **3.09 ms** | 115–129 KB |
| **2×3** | 105.24 ms | 189.08 ms | 103.79 ms | ~6.0 ms | **3.05 ms** | 121–140 KB |
| **3×3** | 147.13 ms | 272.15 ms | 148.15 ms | **6.04 ms** (q=75) | **3.10 ms** | 136–164 KB |

### 3.3 Encoding Format Comparison: JPEG vs WebP (Single 1536×864 Frame Breakdown)

| Encoder | Encode Only (Mean) | Full Pipeline 1×1 `1536×864` (Mean) | Full Pipeline 3×3 `1536×864` (Mean) | File Size (1×1 / 3×3) |
|---|---:|---:|---:|---|
| **OpenCV JPEG q=75/80** | **3.58 ms** | **6.97–8.07 ms** (contig) | **6.04 ms** (contig) / **3.10 ms** (cached) | 83–91 KB / 136–164 KB |
| OpenCV WebP q=80 | **72.32 ms** | 85.64 ms | 217.82 ms | 43–44 KB / 90.8 KB |
| Pillow WebP q=80 (`method=0`) | ~55 ms | 73.03 ms | 182.05 ms | 51.5 KB / 83.6 KB |
| Pillow WebP q=80 (`method=4`, default) | ~210 ms | **245.53 ms** | **278.17 ms** | 40.2 KB / 67.4 KB |

- **Verdict (100% consistent with `api-probe`)**: **Use JPEG q=75** via `cv2.imencode('.jpg', bgr, [cv2.IMWRITE_JPEG_QUALITY, 75])`. WebP adds **70–270 ms** of CPU encoding latency for zero DeepSeek vision token savings and zero TTFT improvement.
- **Frame-Diff Static Skip (`<1 ms`)**:
  - `cv2.resize(raw_bgra, (160, 100), interpolation=cv2.INTER_NEAREST)` + `cv2.absdiff`: **0.02 ms** mean (`0.04 ms` p95).
  - Pure NumPy strided `raw_bgra[::16, ::16, :3]` (160×100, cached prev thumbnail): **0.127 ms** mean (`0.150 ms` p95), `mad_identical = 0.0`, reliably detects small UI changes.

---

## 4. Windows Human-Like Input Simulation & Global Emergency Stop

### 4.1 DPI-Aware Coordinate Mapping & Precision
- Calling `user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))` (`DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2`) at module entry fixes Windows scaling (`1707×1067` → `2560×1600`, 144 DPI / 150%).
- Exact Win32 `MOUSEEVENTF_ABSOLUTE` conversion formula (**use `width - 1`, NOT `width`**):
  ```python
  px = int(round(max(0.0, min(1000.0, nx)) * (screen_w - 1) / 1000.0))
  py = int(round(max(0.0, min(1000.0, ny)) * (screen_h - 1) / 1000.0))
  ax = int(round(px * 65535.0 / (screen_w - 1)))
  ay = int(round(py * 65535.0 / (screen_h - 1)))
  ```
- **Verified Precision**:
  - `phys → abs(0..65535) → phys` round-trip max error across 2560×1600: **`0 px`**.
  - `0..1000` integer grid quantization step on 2560×1600: **`2.56 px (X) × 1.60 px (Y)`** (±1.28 px max rounding error).
  - Mean conversion time: **`0.573 µs`**.

### 4.2 Win32 `SendInput` ABI, Unicode/Chinese Typing, & Hotkeys
- **Win64 Struct ABI Verified**: `ctypes.sizeof(INPUT) == 40` bytes (`ULONG_PTR = c_uint64`), zero-event `SendInput(0, ...)` binding verified cleanly.
- **Chinese & Unicode Typing Strategy**:
  1. **Primary (`<= 80` chars) — `KEYEVENTF_UNICODE` (UTF-16LE code units)**:
     - Encodes text via `.encode("utf-16-le")` so BOTH Chinese BMP characters AND non-BMP emoji surrogate pairs emit exact UTF-16 code units (`wVk=0, wScan=code_unit, dwFlags=KEYEVENTF_UNICODE`).
     - Measured buffer build time for 35-char ZH+EN string (`"帮我打开浏览器搜索今天的天气 DeepSeek-V3.2! 12345"` → 70 `INPUT` events): **`0.0626 ms` mean / `0.0603 ms` p95**. Zero clipboard pollution!
  2. **Fallback (`> 80` chars or Electron/IME apps that drop rapid `KEYEVENTF_UNICODE`) — Win32 Clipboard Save → `CF_UNICODETEXT` → `Ctrl+V` → Restore**:
     - Read-only `OpenClipboard(None)` verified OK (`8` active clipboard formats detected, untouched).
     - **Important**: Wait ~40–60 ms after `Ctrl+V` before restoring the previous clipboard text so slow target apps finish reading `CF_UNICODETEXT`!
- **Hotkeys (`Ctrl+C`, `Win+R`, `Alt+Tab`, etc.)**:
  - Populate hardware scan code via `MapVirtualKeyW(vk, 0)` AND set `KEYEVENTF_EXTENDEDKEY (0x0001)` for `VK_LWIN (0x5B)`, `VK_RWIN (0x5C)`, Arrow/Insert/Delete/Home/End/PageUp/PageDown keys! (Verified scancodes: `Ctrl=29`, `Win=91 [EXT]`, `Alt=56`, `Tab=15`, `C=46`, `V=47`, `R=19`).

### 4.3 Global Emergency-Stop Hotkey Verification (CRITICAL WINDOWS 11 TRAP!)

Tested live via `RegisterHotKey` on a hidden `HWND_MESSAGE` window (zero visible UI, zero focus change):

| Hotkey Candidate | `RegisterHotKey` Result | Win32 Error | Verdict |
|---|---|---|---|
| **`Ctrl+Shift+Esc`** | **FAILED** | `1409` (`ERROR_HOTKEY_ALREADY_REGISTERED`) | **RESERVED BY WINDOWS TASK MANAGER — DO NOT USE!** |
| **Bare `F12`** | **FAILED** | `1409` (`ERROR_HOTKEY_ALREADY_REGISTERED`) | **RESERVED BY WINDOWS DEBUGGER — DO NOT USE!** |
| **`Ctrl+Shift+F12`** | **REGISTERED** | `0` | **RECOMMENDED PRIMARY EMERGENCY STOP** |
| **`Alt+Shift+Esc`** | **REGISTERED** | `0` | **Great secondary/ergonomic option** |
| **`Ctrl+Shift+Pause`** | **REGISTERED** | `0` | Available |
| **`Ctrl+Shift+X`** | **REGISTERED** | `0` | Available |
| **`Ctrl+Alt+S`** | **REGISTERED** | `0` | Available (good for Toggle Streaming Mode) |
| **`WH_KEYBOARD_LL` (Low-Level Hook, No Admin)** | **INSTALLED** (`0.015 ms`) | `0` | **Works without UAC admin!** Use as backup kill-switch (e.g., double-tap `Esc` within 350 ms) |

> **Design Rule**: Default global emergency-stop hotkey MUST be **`Ctrl+Shift+F12`** (via `RegisterHotKey` + `MOD_NOREPEAT` handled in Qt `QAbstractNativeEventFilter` for `WM_HOTKEY`), optionally backed by a lightweight non-blocking `WH_KEYBOARD_LL` listener for double-tap `Esc` abort. Never default to `Ctrl+Shift+Esc` or bare `F12`.

---

## 5. PySide6 Floating Top Bar & Fullscreen Click-Through Annotation Canvas

Verified with **`PySide6-Essentials 6.12.1`** (`shiboken6 6.12.1`) on Python 3.14.4:
- **Qt Startup**: `113.07 ms` native Win32 QApplication init (`357.8 ms` under `QT_QPA_PLATFORM=offscreen` — confirmed headless CI test compatible!).
- **Qt HiDPI Mapping**: `primaryScreen().geometry() == 1707 × 1067` logical, `devicePixelRatio() == 1.5` (`1707 × 1.5 ≈ 2560`, `1067 × 1.5 ≈ 1600`).
  - **Coordinate Rule for Overlay**: Convert normalized AI coords `(nx, ny) ∈ [0..1000]` directly to Qt logical overlay coords `(nx * logical_w / 1000, ny * logical_h / 1000)` — Qt automatically renders crisp antialiased vectors at physical 1.5× DPI!

### 5.1 Win32 Window Flags & Capture Exclusion Verification (Unshown HWNDs, `foreground_window_unchanged = True`)

| Window | Qt Flags & Attributes | Verified Win32 `GWL_EXSTYLE` Bits | `WDA_EXCLUDEFROMCAPTURE (0x11)` |
|---|---|---|---|
| **Floating Top Bar** (Tencent-Meeting Pill) | `FramelessWindowHint \| WindowStaysOnTopHint \| Tool \| WindowDoesNotAcceptFocus`, `WA_TranslucentBackground`, `WA_ShowWithoutActivating` | `WS_EX_NOACTIVATE` ✅, `WS_EX_TOPMOST` ✅, `WS_EX_TOOLWINDOW` ✅ | `Set=True`, readback **`0x11`** ✅ |
| **Fullscreen Annotation Canvas** | Above + `WindowTransparentForInput`, `WA_TransparentForMouseEvents` | `WS_EX_TRANSPARENT` ✅, `WS_EX_LAYERED` ✅, `WS_EX_TOPMOST` ✅, `WS_EX_NOACTIVATE` ✅ | `Set=True`, readback **`0x11`** ✅ (toggleable!) |

- **Direct Text Mode Focus Tip**: In **Voice Streaming Mode**, keep `WS_EX_NOACTIVATE` + override `nativeEvent` (`WM_MOUSEACTIVATE → MA_NOACTIVATE`) so clicking Pause/Stop/Trace on the floating pill NEVER steals focus from the user's target app. When the user clicks the **Direct Text (`QLineEdit`)** toggle, temporarily clear `WS_EX_NOACTIVATE`, call `activateWindow()`, capture text, then re-apply `WS_EX_NOACTIVATE` and restore previous `SetForegroundWindow(prev_hwnd)` before executing AI actions!

### 5.2 Offscreen `QPainter` Rendering Performance (Native 2560 × 1600 @ 1.5× HiDPI, Antialiased + Microsoft YaHei UI Chinese)

| Render Target | Physical Pixels | Mean (ms) | P95 (ms) | Implied CPU @ 30 FPS (1 core) |
|---|---:|---:|---:|---:|
| **Floating Top Pill Bar** (`460×48` logical) | `690 × 72` | **0.121 ms** | **0.173 ms** | ~0.36% |
| **Fullscreen Overlay — Full 2560×1600 Repaint** (highlight box + pulse ring + arrow + Chinese callout + 2nd box) | `2560 × 1600` | **0.461 ms** | **0.708 ms** | **~1.4%** |
| **Fullscreen Overlay — Dirty-Rect Pulse Repaint** (`240×240` logical around target) | `360 × 360` | **0.059 ms** | **0.068 ms** | **~0.18%** |

> **Thermal Note (MACHENIKE L16)**: Using Qt `widget.update(dirty_rect)` at 20–30 FPS for pulse animations consumes **<0.2% of 1 CPU core** and zero dGPU load, respecting laptop power/thermal limits.

---

## 6. Microphone Capture, VAD Segmentation, & Audio Encoding

### 6.1 Live Microphone Stream Benchmarks (`sounddevice 0.5.6`)

| Stream Configuration | Device | Open (ms) | Reported Latency | Callback Interval (Mean / P95) | Overflows | Live Signal RMS | Status |
|---|---|---:|---:|---|---:|---:|---|
| **MME Default, 16 kHz mono int16, 20ms** | `[1] 麦克风阵列 (Senary Audio)` | **69.73 ms** | **20.0 ms** | **20.00 ms / 20.19 ms** | 0 | `177.3` (active) | **OK (direct 16 kHz!)** |
| **WASAPI Default, 48 kHz mono int16, 20ms** | `[15] 麦克风阵列 (Senary Audio)` | **80.57 ms** | 40.0 ms (hw min 3.0 ms) | **20.01 ms / 21.63 ms** | 0 | `51.3` (active) | **OK (requires 3:1 downsample)** |
| WASAPI Direct, **16 kHz** mono int16 | `[14] 麦克风 (BYOM-Media)` | — | — | — | — | — | **FAILS** `PaErrorCode -9997` (Invalid sample rate) |
| WASAPI Non-Default, 44.1 kHz | `[14] 麦克风 (BYOM-Media)` | 20.93 ms | 40.0 ms | 19.73 ms / 32.09 ms | 0 | `0.0` (silent virtual) | **TRAP**: Virtual device is silent! |

- **Audio Device Selection & Resampling Rule**:
  1. Default to `sd.default.device[0]` (or WASAPI `hostapi['default_input_device']` — NEVER pick index 0 blindly or virtual `BYOM-Media`).
  2. Attempt `sd.InputStream(samplerate=16000, channels=1, dtype='int16', blocksize=320)`.
  3. On `PortAudioError` (`PaErrorCode -9997`), automatically open at `int(dev['default_samplerate'])` (e.g., `48000 Hz`, `blocksize=960`) and decimate 3:1 via `chunk.reshape(-1, 3).mean(axis=1).astype(np.int16)` (**`6.37 µs` mean / `6.3 µs` p95** per 20 ms chunk — zero `scipy` needed!).

### 6.2 VAD Segmentation Latency (4.0s Speech Signal @ 16 kHz)

| VAD Method | Frame Size | Mean (µs / frame) | P95 (µs / frame) | Verdict |
|---|---|---:|---:|---|
| **`webrtcvad-wheels` (mode 2)** | **20 ms** (320 samples) | **2.04 µs** (`0.002 ms`) | **3.20 µs** | **WINNER — 2.8× faster than NumPy RMS, C-speed!** |
| `webrtcvad-wheels` (mode 2) | 30 ms (480 samples) | 2.35 µs (`0.002 ms`) | 2.50 µs | Also excellent |
| NumPy RMS Energy Gate | 20 ms | 5.78 µs (`0.006 ms`) | 7.20 µs | Good paired pre-gate (noise floor + UI mic-level meter!) |
| NumPy RMS Energy Gate | 30 ms | 5.89 µs (`0.006 ms`) | 6.50 µs | — |

- **Recommended Dual Gate**: Compute RMS (for the floating bar's live audio waveform/level indicator + ambient noise-floor rejection) + `webrtcvad.Vad(2)` on 20 ms frames = **< 0.01 ms per 20 ms chunk** (<0.05% CPU). Trigger ASR segment emission on **250–350 ms trailing silence** (per `api-probe` finding that mid-word cuts produce truncated single characters).

### 6.3 In-Memory Audio Encoding Latency: Stdlib PCM WAV vs Ogg Opus

| Clip Duration | **Stdlib `wave` (16kHz 16-bit Mono PCM WAV)** | PyAV Ogg Opus (24 kbps) | `soundfile` Ogg Opus |
|---|---|---|---|
| **0.6 s** | **0.005 ms** (p95 `0.016 ms`) / **18.8 KB** | 8.43 ms / 2.1 KB | 6.01 ms / 3.2 KB |
| **1.2 s** | **0.005 ms** (p95 `0.007 ms`) / **37.5 KB** | 12.41 ms / 3.9 KB | 13.51 ms / 5.2 KB |
| **2.5 s** | **0.008 ms** (p95 `0.015 ms`) / **78.2 KB** | 24.43 ms / 7.7 KB | 27.60 ms / 9.8 KB |
| **4.0 s** | **0.014 ms** (p95 `0.047 ms`) / **125.0 KB** | 35.94 ms / 12.3 KB | 37.92 ms / 14.9 KB |

- **Verdict**: Use **stdlib `wave` + `io.BytesIO` (16 kHz, 16-bit, mono PCM WAV)**. Encode time is effectively **0 ms (5–14 µs)**, requires **zero native codec dependencies** (drops `av` 29 MB and `soundfile`), and `api-probe` empirically confirmed DeepSeek `/v1/tools/asr` achieves equal or better RTT on WAV than Ogg Opus.

---

## 7. Concrete `pyproject.toml` Dependency Recommendation

Minimal, fast-installing, zero-build dependency set verified live on **Windows 11 + Python 3.14.4**:

```toml
[project]
requires-python = ">=3.12,<3.15"
dependencies = [
    "PySide6-Essentials>=6.10",
    "opencv-python-headless>=4.11",
    "numpy>=2.2",
    "mss>=10.0",                 # fallback capturer behind primary Win32 BitBlt
    "sounddevice>=0.5",
    "webrtcvad-wheels>=2.0.14",
    "httpx[http2]>=0.28",
    "pydantic>=2.10",
]
```

**Explicitly Excluded** (empirically rejected):
- `dxcam` / `bettercam` (hard-crashes `0x887A0004` on hybrid AMD/NVIDIA laptops)
- `webrtcvad` (no binary wheels, breaks `--no-build`)
- Full `PySide6` (bloated WebEngine/PDF deps)
- `silero-vad` (pulls multi-GB PyTorch)
- `av` / `soundfile` (unneeded with 0.01 ms stdlib WAV)
- `pynput` / `keyboard` / `pyperclip` (replaced by zero-dep DPI-exact Win32 `ctypes`)

---

## 8. Deferred Interactive Desktop E2E Verification Checklist

Because the user is actively using this desktop, live mouse/keyboard/visible-window tests were intentionally skipped during this benchmark run. Once the desktop is idle, run:
1. Visible `WDA_EXCLUDEFROMCAPTURE` pixel check (`02_screen_capture_bench.py --live-interactive`): confirm floating pill & overlay pixels are 0% visible in `BitBlt` / `mss` captures.
2. Live `SendInput` scratch-window test (`04_win32_input_bench.py --live-interactive`): verify physical click accuracy (`<= 1 px`), drag, V/H wheel scroll, Chinese `KEYEVENTF_UNICODE` + emoji, clipboard paste+restore, and unfocused `Ctrl+Shift+F12` `WM_HOTKEY` firing.
3. Live floating pill + fullscreen overlay click-through test (`05_pyside6_overlay_bench.py --live-interactive`): verify clicking the floating pill does not steal focus and clicking painted overlay boxes passes straight through to the underlying button.
