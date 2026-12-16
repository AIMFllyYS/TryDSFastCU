# iOS Light Glassmorphism & Multi-Theme Desktop UI Architecture (`TryDeepSeekFastComputerUse`)

> **Phase 4A Design & Empirical Research Report**
> **Target Environment**: Windows 11 Build 26300 (1.5× HiDPI `2560×1600`) · Python `3.14.4` · `PySide6-Essentials 6.12.1` (LGPLv3) · PyInstaller `--onedir --windowed` (`~188 MB` slim bundle)
> **Empirical Probe Artifact**: `benchmarks/ui_probe/dwm_glass_probe.py` & `benchmarks/ui_probe/dwm_glass_probe_results.json`

---

## 1. PySide6 Component Library Research & Compatibility Matrix

We surveyed mature PySide6/Qt6 component libraries in 2025/2026 and ran non-destructive `uv pip compile --python-version 3.14 --python-platform x86_64-pc-windows-msvc --no-build` dry resolves against Tencent PyPI mirror, plus inspected the exact modules shipped inside `.venv`'s `PySide6-Essentials 6.12.1`:

- **Installed `PySide6-Essentials 6.12.1` module audit**: Already ships `QtCore`, `QtGui`, `QtWidgets`, `QtSvg`, `QtSvgWidgets`, `QtNetwork`, `QtXml`, `QtOpenGL` — **zero** `PySide6-Addons` / `WebEngine` / `Pdf` bloat.

| Candidate Library | PyPI Version | Py 3.14 `--no-build` | Transitive Dependencies | License | PyInstaller & Design Fit Assessment | Verdict |
|---|---|---:|---|---|---|---|
| **`PySide6-Fluent-Widgets`** (`qfluentwidgets`) | `1.11.3` | Resolves (10 pkgs) | Pulls **full `pyside6==6.12.1`**, **`pyside6-addons`**, **`pyside6-webengine` (+200 MB!)**, **`pyside6-pdf`**, `pysidesix-frameless-window`, `pywin32`, `darkdetect` | **GPLv3** (paid commercial) | 1) Breaks our slim `PySide6-Essentials` lock & drags Chromium WebEngine into `.venv`/build. 2) GPLv3 copyleft vs LGPL `PySide6-Essentials`. 3) Opinionated WinUI 3 Fluent styling fights custom **iOS Light Glassmorphism** + 4 live themes. | **Reject as dependency** |
| **`PySideSix-Frameless-Window`** (`qframelesswindow`) | `0.8.2` | Resolves (2 pkgs) | `pysidesix-frameless-window`, `pywin32==312` | MIT | Clean Win11 Mica/Acrylic wrapper without pulling full `PySide6`, **but** adds `pywin32` native C extensions AND its `WM_NCCALCSIZE` hooks risk interfering with our `WS_EX_NOACTIVATE` + `WM_MOUSEACTIVATE -> MA_NOACTIVATE` FloatingTopBar. Native `ctypes` (`dwmapi`/`user32`) already achieves every Win11 DWM API in ~50 lines with 0 extra deps. | **Reference pattern only; use native `ctypes`** |
| **`QtFrameless`** | `0.1.4` | Resolves (7 pkgs) | Pulls full `pyside6`, `addons`, `webengine`, `pdf` | MIT | Heavy full `PySide6` dependency. | **Reject** |
| **`PyQt-SiliconUI` / `PySide6-SiliconUI`** | `0.0.1` / N/A | **FAIL** | Source-only (`--no-build` fails); `PySide6-SiliconUI` absent on PyPI | GPLv3 | Unusable on Py 3.14 `--no-build`. | **Reject** |
| **`qt-material`** | `2.17` | Resolves (3 pkgs) | `jinja2`, `markupsafe` | BSD-2 | Opaque Android Material sheets; no glassmorphism, no iOS switches, no DWM Acrylic. | **Reject** |
| **`pyqtdarktheme`** | `2.1.0` | Resolves (2 pkgs) | `darkdetect` | MIT | Unmaintained; no light glassmorphism or bespoke iOS widgets. | **Reject** |
| **Native `PySide6-Essentials 6.12.1` + Bespoke iOS Glass Component Kit (`ui/widgets.py`) + Native Win11 DWM `ctypes`** | `6.12.1` (installed) | **0 new deps** | **None** | **LGPLv3 / Project** | **100% bespoke iOS 18 / macOS Sequoia Liquid Glass fidelity**, zero `.exe` bundle growth, zero GPLv3 issues, native Win11 DWM Acrylic/Mica backdrop (`HRESULT 0x0`), exact control over `WS_EX_NOACTIVATE` / `WS_EX_TRANSPARENT` / `WDA_EXCLUDEFROMCAPTURE (0x11)`, `0.26–0.34 ms` HiDPI paint latency, and 100% `QT_QPA_PLATFORM=offscreen` CI parity. | **RECOMMENDED WINNER** |

### Recommended UI Module Architecture (Wave 4B)
Keep `ui/*` strictly dependent ONLY on `core/*`, stdlib, and `PySide6-Essentials`:
- **`src/try_ds_fast_cu/ui/theme.py`**: Central `ThemeTokens` dataclass, 4 curated theme definitions (`ios_light_glass` default, `ios_dark_glass`, `sky_mint_glass`, `warm_ivory_glass`), `ThemeManager` (live multi-window stylesheet + Win11 DWM backdrop broadcaster), and semantic helpers.
- **`src/try_ds_fast_cu/ui/widgets.py`** *(NEW — Bespoke iOS Glass Component Kit)*:
  - **`IosToggleSwitch(QAbstractButton)`**: Smooth animated pill toggle (`38×22` logical, springy `QVariantAnimation` thumb slide, iOS green/accent active track, specular white knob with hairline shadow) — replaces clunky `QCheckBox` for all primary boolean settings!
  - **`GlassCard(QFrame)`**: Rounded frosted card (`radius=16px`) with theme-aware semi-transparent surface, top specular 1px white highlight, and subtle hairline border.
  - **`SegmentedTabBar(QWidget)`**: iOS-style frosted segmented pill control for clean top/sidebar switching and compact sub-tabs.
  - **`ThemeSwatchCard(QPushButton)`**: Interactive visual theme card rendering a mini live preview of canvas, frosted card, accent pill, and text dots with instant live preview on click!
  - **`StatusPillChip(QLabel)`**: Compact high-contrast glass capsule badge (`API Key ✓`, `麦克风 ✓`, `TTS ✓`, `权限`, `模式`, Verifier verdict).
  - **`GlassVolumeBar(QWidget)`**: Smooth animated segmented/gradient RMS bar for Settings & Diagnostics.
- **`src/try_ds_fast_cu/ui/thinking_hud.py`** *(NEW — On-Screen AI Thinking Glass HUD)*:
  - Dedicated click-through (`WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WDA_EXCLUDEFROMCAPTURE`) frosted iOS glass floating thought card (dockable `top_center` directly under `FloatingTopBar`, `top_right`, or `bottom_right`) with smooth `QPropertyAnimation` fade-in/out and 0% CPU when hidden!
- **`src/try_ds_fast_cu/ui/bridge.py`**: Adds guarded Win11 DWM backdrop helper `apply_win11_glass_backdrop(hwnd, *, is_dark, enable_acrylic, border_bgr)` alongside existing `WDA_EXCLUDEFROMCAPTURE` + `QtEventBridge` signals (`thinking_updated`, `tts_state_changed`).

---

## 2. Windows 11 Build 26300 Native DWM Glass & `WDA_EXCLUDEFROMCAPTURE` Empirical Probe

Executed `benchmarks/ui_probe/dwm_glass_probe.py` on unshown native Qt HWNDs (`foreground_unchanged = true`, zero desktop disturbance):

### 2.1 Verified Win32 DWM + Privacy Affinity Results
| Window Type | API Call | Measured Result | Engineering Rule |
|---|---|---|---|
| **Top-Level Native Frame (`MainWindow`, `TraceInspectorWindow`)** | `DwmExtendFrameIntoClientArea(MARGINS(-1,-1,-1,-1))` | `HRESULT 0x0` ✅ | Enables full-client DWM backdrop bleed |
| Top-Level Native Frame | `DWMWA_USE_IMMERSIVE_DARK_MODE (20)` (`0` ↔ `1` ↔ `0`) | `HRESULT 0x0` ✅ | Instant live Light ↔ Dark title bar sync on theme switch! |
| Top-Level Native Frame | `DWMWA_WINDOW_CORNER_PREFERENCE (33)` = `DWMWCP_ROUND (2)` | `HRESULT 0x0` ✅ | Native Win11 crisp rounded corners |
| Top-Level Native Frame | `DWMWA_BORDER_COLOR (34)` | `HRESULT 0x0` ✅ | Theme-matched subtle outer border tint |
| Top-Level Native Frame | `DWMWA_SYSTEMBACKDROP_TYPE (38)` = `Mica (2)` / `Acrylic (3)` / `MicaAlt (4)` | All `HRESULT 0x0` ✅ | Use **`DWMSBT_TRANSIENTWINDOW (3)` (Acrylic)** when `enable_acrylic_blur=True`, **`DWMSBT_NONE (1)`** when disabled |
| **Frameless Pill (`FloatingTopBar`)** | `DWMWA_SYSTEMBACKDROP_TYPE (3)` + `SWCA ACCENT_ENABLE_ACRYLICBLURBEHIND (4)` + `SetWindowDisplayAffinity(0x11)` | All `OK` (`0x0`, `last_error=0`, WDA readback **`0x11`**) ✅ | **Corner Artifact Guard**: On frameless rounded capsules, raw SWCA Acrylic blurs the rectangular HWND corners. Therefore paint crisp **multi-stop frosted translucent glass + 1px specular white inner rim + soft multi-pass painted shadow** via `QPainter` on `WA_TranslucentBackground`, keeping corners pixel-perfect while preserving `WDA_EXCLUDEFROMCAPTURE = 0x11` & `WS_EX_NOACTIVATE`! |
| **Click-Through Thinking HUD** | `WS_EX_TRANSPARENT` + `WA_TranslucentBackground` + `SetWindowDisplayAffinity(0x11)` | `OK`, WDA readback **`0x11`** ✅ | 100% click-through AND 100% invisible to AI screen capture! |

### 2.2 Offscreen HiDPI `QPainter` Glass Render Latency (`1.5× DPR`)
| Surface | Logical Size | Physical Pixels | Mean (ms) | P95 (ms) | Thermal Impact |
|---|---:|---:|---:|---:|---|
| **iOS Light Glass Floating Pill** (shadow + frosted gradient + specular rim + text) | `800 × 56` | `1200 × 84` | **`0.260 ms`** | **`0.323 ms`** | Negligible (event-driven repaint) |
| **On-Screen AI Thinking Glass HUD** (shadow + glass card + headline + wrapped bullets) | `440 × 120` | `660 × 180` | **`0.343 ms`** | **`0.414 ms`** | Negligible (<0.1% CPU; **0% CPU** when faded out) |

> **Graceful Fallback Rule**: Whenever `config.ui.enable_acrylic_blur=False`, or OS is pre-Win11 22H2, or `QT_QPA_PLATFORM=offscreen`, `apply_win11_glass_backdrop()` cleanly becomes a no-op and Qt renders the theme's curated soft gradient canvas (`bg_canvas_solid`) so the UI remains equally gorgeous with zero black/transparent artifacts!

---

## 3. Four Switchable Glassmorphism Themes (`ThemeId`)

All four themes satisfy **WCAG AA (>= 4.5:1 body text, >= 12:1 primary headings)** and share an identical semantic token contract (`ThemeTokens`) so switching themes updates every widget, painted canvas, and Win11 title bar instantaneously without restart.

### 3.1 Master Token Table

| Token | 1. `ios_light_glass` (**DEFAULT** · iOS 浅色玻璃拟态) | 2. `ios_dark_glass` (iOS 深色液态玻璃) | 3. `sky_mint_glass` (晴空薄荷浅玻璃) | 4. `warm_ivory_glass` (暖阳米白浅玻璃) |
|---|---|---|---|---|
| **Display Name** | iOS 浅色玻璃 (默认) | iOS 深色液态玻璃 | 晴空薄荷浅玻璃 | 暖阳米白浅玻璃 |
| **Win11 Dark Mode (`DWMWA_20`)** | `0` (Light) | `1` (Dark) | `0` (Light) | `0` (Light) |
| **DWM Backdrop Type** | Acrylic (`3`) | Acrylic (`3`) | Acrylic (`3`) | Acrylic (`3`) |
| **DWM Border Color (`0x00BBGGRR`)** | `0x00EAE2DC` | `0x003C2E24` | `0x00E4DDD0` | `0x00D8E4EE` |
| `bg_canvas_solid` (opaque fallback) | `#EEF3FA` | `#0B1018` | `#EAF7F9` | `#FAF4EA` |
| `bg_canvas_glass` (over Acrylic) | `rgba(242, 245, 250, 0.78)` | `rgba(14, 18, 26, 0.80)` | `rgba(236, 249, 252, 0.80)` | `rgba(252, 247, 239, 0.82)` |
| `bg_sidebar` | `rgba(255, 255, 255, 0.56)` | `rgba(20, 26, 36, 0.68)` | `rgba(240, 252, 255, 0.62)` | `rgba(255, 251, 244, 0.66)` |
| `bg_header` | `rgba(255, 255, 255, 0.74)` | `rgba(20, 26, 36, 0.80)` | `rgba(244, 253, 255, 0.78)` | `rgba(255, 252, 246, 0.80)` |
| `bg_card` | `rgba(255, 255, 255, 0.78)` | `rgba(24, 31, 44, 0.76)` | `rgba(248, 254, 255, 0.82)` | `rgba(255, 253, 248, 0.84)` |
| `bg_card_hover` | `rgba(255, 255, 255, 0.90)` | `rgba(34, 43, 60, 0.86)` | `rgba(255, 255, 255, 0.92)` | `rgba(255, 255, 255, 0.94)` |
| `bg_input` | `rgba(255, 255, 255, 0.88)` | `rgba(11, 15, 22, 0.86)` | `rgba(255, 255, 255, 0.90)` | `rgba(255, 255, 255, 0.90)` |
| `pill_grad_top` / `pill_grad_bot` | `rgba(255,255,255,0.90)` / `rgba(240,245,252,0.80)` | `rgba(30,38,52,0.90)` / `rgba(16,21,30,0.84)` | `rgba(250,255,255,0.92)` / `rgba(229,247,250,0.82)` | `rgba(255,253,248,0.92)` / `rgba(248,240,226,0.84)` |
| `specular_rim` (1px inner rim) | `rgba(255, 255, 255, 0.92)` | `rgba(255, 255, 255, 0.14)` | `rgba(255, 255, 255, 0.94)` | `rgba(255, 255, 255, 0.94)` |
| `border_subtle` | `rgba(15, 23, 42, 0.09)` | `rgba(148, 163, 184, 0.18)` | `rgba(14, 116, 144, 0.14)` | `rgba(120, 53, 15, 0.12)` |
| `border_strong` | `rgba(15, 23, 42, 0.17)` | `rgba(148, 163, 184, 0.32)` | `rgba(14, 116, 144, 0.26)` | `rgba(120, 53, 15, 0.24)` |
| `shadow_rgba` | `rgba(15, 23, 42, 0.12)` | `rgba(0, 0, 0, 0.42)` | `rgba(12, 74, 110, 0.12)` | `rgba(69, 26, 3, 0.11)` |
| `text_primary` | `#0F172A` *(16.5:1)* | `#F8FAFC` *(17.0:1)* | `#0C2D3E` *(14.0:1)* | `#271C12` *(15.5:1)* |
| `text_secondary` | `#475569` *(6.8:1)* | `#94A3B8` *(6.5:1)* | `#335C6E` *(6.6:1)* | `#6B5340` *(6.2:1)* |
| `text_muted` | `#64748B` | `#64748B` | `#5C7E8E` | `#8C725D` |
| `accent_primary` | `#007AFF` (deep `#0051D5`) | `#0A84FF` (deep `#0066CC`) | `#0284C7` (deep `#0369A1`) | `#D97706` (deep `#B45309`) |
| `accent_emerald` (text / dot) | `#15803D` / `#34C759` | `#30D158` / `#30D158` | `#0F766E` / `#14B8A6` | `#047857` / `#10B981` |
| `accent_amber` (text / dot) | `#B45309` / `#FF9500` | `#FF9F0A` / `#FF9F0A` | `#B45309` / `#F59E0B` | `#C2410C` / `#EA580C` |
| `accent_rose` (text / dot) | `#DC2626` / `#FF3B30` | `#FF453A` / `#FF453A` | `#E11D48` / `#F43F5E` | `#DC2626` / `#EF4444` |
| `accent_violet` (Verifier / Thinking) | `#7C3AED` / `#AF52DE` | `#BF5AF2` / `#BF5AF2` | `#4F46E5` / `#6366F1` | `#9333EA` / `#A855F7` |

### 3.2 Typography & Corner Radius System
- **UI Font Stack**: `"Microsoft YaHei UI", "Segoe UI", sans-serif` (Title `17px Bold`, Section `14px Bold`, Body `13px Regular/Medium`, Pill/Chip `11–12px SemiBold`).
- **Telemetry / JSON Font Stack**: `"Cascadia Code", "Consolas", monospace` (`12px` JSON, `17px Bold` KPI values).
- **Consistent Apple Corner Radii**:
  - Cards: `16px`
  - Inputs / Combos / Buttons: `10px`
  - Floating Top Pill: `24px` (full capsule)
  - Thinking Glass HUD: `18px`
  - Status Chips / Toggle Pills: `11–14px`

---

## 4. Detailed UX Redesign Across All 4 Surfaces

### 4.1 Settings-First `MainWindow` (iOS Settings Cockpit)
- **Window Frame**: Native Win11 rounded window with DWM Acrylic (`enable_acrylic_blur=True`), light title bar for the 3 light themes and dark title bar for `ios_dark_glass`, programmatic vector icon (`ui/icon.py`), exact window title `"TryDeepSeekFastComputerUse"`.
- **Pinned Frosted Header Bar (`80px`)**:
  - Left: App icon (`38×38`) + title `"TryDeepSeekFastComputerUse"` + compact translucent status pills (`空闲待命`, `API Key ✓/✗`, `麦克风 ✓/✗`, `TTS ✓/✗`, `权限: 普通/管理员`, `模式: 便携/本地数据`).
  - Right: `Dry-Run` glass pill toggle, `一键体检` emerald glass button, `Trace` subtle glass button, and **iOS System Blue glowing CTA pill** `开启正式流式模式 (Ctrl+Alt+S)`.
- **Left Translucent Navigation Sidebar (`216px`)**:
  - 3 rounded frosted nav pills with active left accent indicator:
    1. `⚙  核心设置` *(Tab 0 — DEFAULT landing page)*
    2. `🩺  一键体检诊断` *(Tab 1)*
    3. `📜  历史会话复盘` *(Tab 2)*
  - Compact frosted **Safety Hotkey Card** pinned to bottom of sidebar.
- **Tab 0 (`⚙ 核心设置`) — 6 Clean iOS Grouped Frosted Cards** *(all boolean options upgraded to animated `IosToggleSwitch`!)*:
  1. **外观与玻璃主题 (Appearance & Themes)** *(top-of-page instant delight!)*:
     - 4 clickable **`ThemeSwatchCard`** visual preview tiles in a 4-column row (`iOS 浅色玻璃 [默认]`, `iOS 深色液态玻璃`, `晴空薄荷浅玻璃`, `暖阳米白浅玻璃`) — clicking ANY swatch applies the theme **live across all 4 windows** immediately!
     - `IosToggleSwitch`: **Win11 原生亚克力毛玻璃 (Acrylic Blur)** (`enable_acrylic_blur`).
  2. **DeepSeek 双轨引擎 (Engine & Credentials)**:
     - Masked API Key (`Password`) + show/hide + `.env` path indicator + emerald `保存到 .env` pill button.
     - API Base URL, Fast-Track Model (`deepseek-flash`), Verifier Effort (`low` / `medium`).
  3. **视觉与 1~9 拼图策略 (Vision & Collage)**:
     - 3 `CollageMode` options with crisp Chinese descriptions (`Hybrid Delta+Burst 推荐最快`, `Single Delta 最低Token`, `Cumulative 1..9 拼图模式`), JPEG quality (`40–95%`), Burst interval (`100–2000ms`), `force_720p` switch.
  4. **语音输入与实时麦克风 (Voice & Live Mic)**:
     - Mic device dropdown + **inline animated `GlassVolumeBar`** (live `AudioLevelEvent`), VAD vs Push-to-Talk switch, Interim ASR switch, Default Input Mode (`VOICE` / `TEXT`).
  5. **AI 思考浮窗 & 并发语音播报 (Thinking HUD & Real-Time TTS)** *(NEW Phase 4 Card!)*:
     - **AI 实时思考浮窗**: `show_thinking_hud` (`IosToggleSwitch`) + HUD position segmented picker (`顶部居中 [悬浮条下方]` / `右上角` / `右下角`).
     - **并发实时语音播报 (TTS)**: `tts.enabled` (`IosToggleSwitch`), Provider selector (`自动优选 (Auto)` / `DeepSeek TTS` / `Edge Neural TTS` / `Windows 本地零延迟`), Voice selector, Rate (`+10%`), Volume slider (`0–100%`), `播报极速动作反馈 (speak_fast_say)`, `播报后台 Verifier 核验结果 (speak_verifier_updates)`, `播报时自动屏蔽麦克风防回声 (gate_vad_while_speaking)`, plus a quiet `试听测试` button!
  6. **安全热键、窗口隔离与系统 (Safety, Isolation & System)**:
     - Hotkey reference strip + `IosToggleSwitch`es for Confirm Destructive, Double-Esc, Mouse Yield, `WDA_EXCLUDEFROMCAPTURE` (Bar / Overlay / Inspector / Thinking HUD), Minimize to Tray.
     - Action row: `打开数据目录` + `以管理员身份重启`.
- **Sticky Frosted Save Footer**: Status feedback + `恢复默认` + iOS Blue `保存设置` pill.

### 4.2 `FloatingTopBar` — iOS Dynamic-Island / Frosted Glass Top Pill
- **Visual Form**: Sleek top-center frosted capsule (`~840 × 50` px logical, horizontally draggable along top edge). Uses layered translucent glass gradient + **1px specular white inner rim** + subtle 3-pass cool shadow (0.26 ms paint cost!). Adapts instantly to all 4 themes!
- **Win32 Zero-Focus-Theft + Privacy**: Preserves `WS_EX_NOACTIVATE`, `WM_MOUSEACTIVATE -> MA_NOACTIVATE` in Voice Mode, `prev_hwnd` save/restore on Direct Text Enter/Esc, and `WDA_EXCLUDEFROMCAPTURE (0x11)`.
- **Compact Pill Layout (Left → Right)**:
  1. **Status Pulse Dot + 5-Bar Animated Audio RMS Equalizer** (emerald when speech detected, theme accent otherwise).
  2. **Voice / Text Segmented Toggle** (`语音` / `文本`) + conditional `按住说话` PTT pill.
  3. **Dynamic Center Area**:
     - Voice Mode: **Live ASR / Action / Distilled Thought Ticker** (e.g., `✦ 定位搜索框并输入查询 · 482ms · KV 84%` — smoothly reflects `ThinkingUpdateEvent`, `TranscriptEvent`, `ActionDispatchedEvent`, and `TraceRecordedEvent`).
     - Direct Text Mode: Frosted `QLineEdit` (`输入指令，回车执行 (Esc 取消)...`) + iOS Blue `发送` pill.
  4. **Verifier Status Pill**: `✓ Approve` / `⚡ Guide` / `⚠ Correct` / `⛔ Abort` / `🛡 Confirm`.
  5. **TTS Mute/Unmute & Speaking Indicator Pill (`🔊` / `🔇`)**: Pulses softly in iOS Blue/Emerald when `TtsStateEvent(speaking=True)` is active; one click toggles TTS mute (or stops current utterance immediately without stealing window focus!).
  6. **Control Pills**: Pause/Resume (`⏸`/`▶`), Emergency Stop (`急停`, rose pill, `Ctrl+Shift+F12`), `Trace` checkable toggle, and `退出` returning to `MainWindow`.
- **Expandable Frosted Confirm Drawer**: Drops smoothly beneath the pill on `ConfirmRequestEvent` with amber/rose glass rim + high-contrast `[确认执行]` / `[取消拦截]` pills.

### 4.3 `AnnotationOverlay` + **On-Screen AI Thinking Glass HUD** (`ui/thinking_hud.py`)
- **`AnnotationOverlay` (`overlay_canvas.py`)**: Retains full click-through (`WS_EX_TRANSPARENT | WA_TransparentForMouseEvents | WDA_EXCLUDEFROMCAPTURE`), 0..1000 HiDPI mapping, dirty-rect 25fps pulsing (0% CPU when empty), and theme-aware label pills (frosted pearl pill in light glass themes, smoked obsidian pill in dark glass!).
- **New `ThinkingGlassHud` (`thinking_hud.py`)**:
  - **Window Flags**: `FramelessWindowHint | WindowStaysOnTopHint | Tool | WindowTransparentForInput | WindowDoesNotAcceptFocus`, attributes `WA_TranslucentBackground | WA_TransparentForMouseEvents | WA_ShowWithoutActivating`, Win32 `WS_EX_TRANSPARENT | WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW`, and `WDA_EXCLUDEFROMCAPTURE (0x11)` (100% click-through AND 100% invisible to AI screenshots!).
  - **Positioning (`config.ui.thinking_hud_position`)**:
    - `"top_center"` *(default)*: Centered cleanly `12px` beneath `FloatingTopBar` (`y = bar_bottom + 10`, auto-shifts downward if `FloatingTopBar`'s Confirm Drawer expands!).
    - `"top_right"`: Pinned cleanly `18px` from top-right work area edge.
    - `"bottom_right"`: Pinned cleanly `18px` above taskbar bottom-right.
  - **Visual Anatomy (`440 × auto` [96–176px] frosted iOS card)**:
    - **Header Row**: Glowing `✦` status dot + track/phase badge (`极速规划` / `后台核验中` / `语音播报中` / `已纠偏`) + live streaming indicator dot + compact step tag (`E1·S2`).
    - **Headline (`13px SemiBold`, `text_primary`)**: Single crisp distilled Chinese sentence (from `ThinkingSnapshot.headline`, e.g., `"定位浏览器地址栏并准备输入天气查询"`).
    - **Distilled Bullets (1–3 lines, `12px`, `text_secondary`)**: Ultra-clean bullet points distilled from Fast-Track `say`/`actions` and Background Verifier `reasoning_content` milestones (NO raw noisy JSON dumps!).
    - **Live TTS Subtitle Strip (optional 1-line footer)**: Shows `🔊 「正在打开浏览器帮你查天气」` while `TtsStateEvent(speaking=True)`.
  - **Smart Auto-Fade & Zero Idle CPU**:
    - Smooth `QPropertyAnimation` on `windowOpacity` (`0.0 -> 1.0` in `160ms` on `ThinkingUpdateEvent`).
    - When `snapshot.is_streaming=False` and engine returns to `IDLE`, schedules a gentle auto-fade (`4.5s` timer -> fade to `0.0` in `300ms` -> `hide()`), consuming **0% CPU** while hidden!
    - Respects `config.ui.show_thinking_hud` (instantly hides/shows when toggled in Settings).

### 4.4 `TraceInspectorWindow` — iOS Frosted 3-Pane Observability Studio
- Applies the exact same **active `ThemeTokens`** + Win11 DWM Acrylic backdrop + `WDA_EXCLUDEFROMCAPTURE (0x11)` so it looks cohesive side-by-side with `MainWindow` and `FloatingTopBar`.
- **Top Frosted KPI Strip**: 6 glass KPI cards (Steps, Avg Fast TTFT, Avg 1st-Action, Avg ASR RTT, Live KV Cache Hit %, Total Tokens).
- **Left Timeline Pane**: Frosted filter pills adding **`思考/TTS`** filter alongside `全部 / ASR / Fast / 动作 / 视觉 / Verifier`, with high-contrast theme-calibrated event colors (so timeline items are crisp on BOTH light and dark glass!).
- **Center Zoomable Visual Viewer**: Soft frosted canvas behind `ZoomableImageView` with iOS segmented tab switch (`实际发送给 AI 的截图/拼图` w/ Burst toggle | `1~9 宫格时间轴拼图`).
- **Right Detail Inspector**: Frosted tabs (`执行动作与结果` | `后台 Verifier 思考链与裁决` | `原始 JSON & Token 明细`), plus clean display of `tts_speak` / `thinking_distilled` events and `[SPOKEN_TO_USER]` context markers.

---

## 5. Live Multi-Theme Switching Architecture (`ThemeManager`)

To make theme changes **instant, glitch-free, and zero-restart** across all 4 windows:

```text
User clicks ThemeSwatchCard (e.g. sky_mint_glass)
   │
   ├─► ThemeManager.set_theme(ThemeId.SKY_MINT_GLASS, enable_acrylic=...)
   │      ├─► Updates active ThemeTokens
   │      ├─► Applies regenerated QSS to QApplication
   │      └─► Emits theme_changed(ThemeTokens) Signal
   │
   ├─► MainWindow.apply_theme_tokens(tokens)
   │      ├─► Calls apply_win11_glass_backdrop(hwnd, is_dark=tokens.is_dark, enable_acrylic=...)
   │      ├─► Updates ThemeSwatchCard active ring & status badge contrasts
   │      └─► Re-paints custom widgets (IosToggleSwitch, GlassVolumeBar)
   │
   ├─► FloatingTopBar.apply_theme_tokens(tokens)
   │      └─► Repaints frosted pill gradient, specular rim, confirm drawer, local QSS
   │
   ├─► ThinkingGlassHud.apply_theme_tokens(tokens) & AnnotationOverlay.apply_theme_tokens(tokens)
   │      └─► Repaints frosted thought card & annotation label pills
   │
   └─► TraceInspectorWindow.apply_theme_tokens(tokens)
          └─► Updates DWM backdrop + timeline item contrast colors + image viewport background
```

- **Persistence**: `MainWindow` saves `config.ui.theme_id` and `config.ui.enable_acrylic_blur` to `data/config.json` on `save_settings()` (and optionally previews live immediately when clicking a swatch!).
- **Headless / Offscreen Guarantee**: Every `apply_win11_glass_backdrop()` call checks `is_offscreen_platform()` first and cleanly returns `False` under `QT_QPA_PLATFORM=offscreen`, so all 4 themes + `ThinkingGlassHud` + `IosToggleSwitch` can be rendered to offscreen `QImage` and pixel-verified in CI with ZERO visible windows!

---

## 6. Summary for Wave 4A Contract Freeze (`@architect`)

Needed in `core/{models,config,events,interfaces}.py`:
1. `ThemeId(StrEnum)`: `IOS_LIGHT_GLASS = "ios_light_glass"` *(default)*, `IOS_DARK_GLASS = "ios_dark_glass"`, `SKY_MINT_GLASS = "sky_mint_glass"`, `WARM_IVORY_GLASS = "warm_ivory_glass"`.
2. `UiConfig` additions:
   - `theme_id: ThemeId = ThemeId.IOS_LIGHT_GLASS` (keep `theme: Literal["dark", "light"]` backwards-compatible or derived cleanly)
   - `enable_acrylic_blur: bool = True`
   - `show_thinking_hud: bool = True`
   - `thinking_hud_position: Literal["top_center", "top_right", "bottom_right"] = "top_center"`
3. `TtsConfig` on `AppConfig.tts` (matching `#58`).
4. `ThinkingSnapshot`, `ThinkingUpdateEvent`, `TtsStateEvent` (matching `#58`) so `QtEventBridge` forwards both directly to `FloatingTopBar`, `ThinkingGlassHud`, `MainWindow`, and `TraceInspectorWindow`.
5. **Dependencies**: **Zero new UI dependencies required!** Keep `pyproject.toml` locked on slim LGPL `PySide6-Essentials>=6.10` so PyInstaller `.exe` bundle size remains ~188 MB with zero `WebEngine`/`pywin32`/GPLv3 bloat.
