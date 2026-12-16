# TryDeepSeekFastComputerUse

> **我用嘴说话，AI 干活** —— 面向 Windows 11 的超低延迟实时语音 + 视觉桌面智能体，基于 **DeepSeek-V4.1-Flash**、**DeepSeek ASR** 与 **DeepSeek 原生流式 TTS** 打造，采用 **iOS 浅色玻璃拟态 + 4 套实时切换主题** 与**屏幕实时 AI 思考提炼浮窗**，提供比 macOS 独占的 OpenAI Skydive 更快、更透明、原生适配中文桌面环境的 Windows 桌面控制体验。

---

## 1. 核心特性与架构亮点

- **iOS 浅色玻璃拟态 + 4 套实时切换主题 + 原生无滚轮误触菜单（零臃肿 UI 依赖）**：
  - 默认采用 **iOS 浅色玻璃拟态（`ios_light_glass`）**，支持在设置页一键无重启热切换 **4 套 WCAG 校验主题**：`iOS 浅色玻璃（默认）` / `iOS 深色液态玻璃` / `晴空薄荷浅玻璃` / `暖阳米白浅玻璃`。
  - 基于轻量 LGPL `PySide6-Essentials` + 内联 2× HiDPI SVG 图标库（`ui/icons.py`，彻底替换全部 Emoji，自动随主题重染）+ Windows 11 原生 DWM Acrylic 毛玻璃（`DWMWA_SYSTEMBACKDROP_TYPE=3`、无缝标题栏着色 `DWMWA_CAPTION_COLOR` / `DWMWA_TEXT_COLOR`、原生圆角）+ 自研 iOS 玻璃组件套件（`IosToggleSwitch`、`IosGlassSelect` 原生弹出菜单、`IosSegmentedMenu` 5 分区点击导航栏、`CollapsibleSection` 渐进式折叠高级项、`KeyCombo` 键帽速查、`NoWheelSlider`、`GlassCard`、`ThemeSwatchCard`、`GlassSpinBox`、`GlassVolumeBar`），所有菜单与数值控件均屏蔽鼠标滚轮误切换，5 大设置分类零滚动一键直达。
- **硬件屏幕自动检测与统一 0px 坐标换算校准（`DisplayGeometry` & `CoordinateMapper`）**：
  - 动态探测本机物理分辨率、屏幕比例（`16:10` / `16:9` / `3:2` 等）、Per-Monitor DPI v2 缩放、逻辑尺寸、刷新率、任务栏占用与多屏虚拟桌面布局，并统一同步至 Vision、Actuator 与 Overlay。
  - Win32 `SendInput` 在多屏或非零原点桌面自动启用 `MOUSEEVENTF_VIRTUALDESK`，并在每次平滑移动后执行物理坐标校验与微米级 0px 校准，本机 `2560×1600 (16:10, 150% DPI)` 5 点实测落点误差 **`0 px`**。
  - 设置页「视觉与屏幕」内置实时硬件检测卡片与「重新检测硬件」按钮，外接显示器或调整系统缩放后可零重启热同步。
- **屏幕实时 AI 思考提炼浮窗（`ThinkingGlassHud`）**：
  - 全屏鼠标穿透（`WS_EX_TRANSPARENT | WS_EX_NOACTIVATE`）且对 AI 截屏完全隐身（`WDA_EXCLUDEFROMCAPTURE = 0x11`，实测 BitBlt 帧差 **`MAD = 0.00`**）。
  - 内置零延迟流式提炼器 `ThinkingDistiller`，将 Fast-Track 动作意图（`actions` 置顶 → `say` 第 2 → `thought` 第 3，保持首动作快 `320–380 ms`）与后台 Verifier 实时思考链提炼为简洁的中文标题 + 1–3 条里程碑要点（杜绝原始 JSON 刷屏），空闲后平滑淡出实现 **`0%` 闲置 CPU**，支持停靠 `顶部居中` / `右上角` / `右下角`。
- **并发实时语音同步（TTS）与上下文一致性**：
  - **多级零新依赖并发 TTS**：正常进度反馈与回复优先直连 **DeepSeek 原生流式 TTS**（`POST /v1/tools/tts`，`format="pcm"` 24 kHz 单声道 PCM 复用已有 HTTP/2 池，与 Fast-Track + Verifier 3 路并行零限流）；高危安全拦截（`priority="urgent"`）、离线兜底或极速本地模式自动路由至持久隐藏（`CREATE_NO_WINDOW`）的 **Windows 11 WinRT OneCore（`Microsoft Yaoyao` / `Huihui`）**，热态合成仅 **`9–27 ms`**（实测 `11.2 ms`）。
  - **VAD 回声门控 + 说话即打断（Barge-In）**：TTS 播报期间自动启用 `VAD Echo Gate` + **`150 ms` 尾音防回声保护**，彻底防止扬声器声音回灌触发误识别；用户随时开口说话、按住说话（PTT）或按紧急停止均在 **`<15 ms`** 内立刻打断播报。
  - **KV-Cache 无损语音上下文同步（`[SPOKEN_TO_USER]`）**：维护最近 5 条同轮防复读 `spoken_history`，并在真正播报提问/纠偏/高危提示后，仅在下一轮常规 Append-Only 用户消息内追加紧凑 `[SPOKEN_TO_USER: "..."]`，保持多模态 **KV Cache 前缀命中率不击穿**，同时让模型精准记住“刚才对用户说过什么”。
- **语音 / 直接文字双模极速入口**：
  - **智能双门限 VAD + DeepSeek ASR**：本地 `NumPy RMS + webrtcvad-wheels (mode 2)` 仅耗时 `<0.015 ms / 20 ms 帧`，配合 `250 ms` 预录防吞字与 `0.01 ms` 内存 16kHz PCM WAV 打包，直连 `POST /v1/tools/asr`（支持中英混合，无需 FFmpeg）。
  - **并行预截屏隐藏延迟**：语音断句发出 ASR 请求的同时，后台同步完成 Win32 截屏与 JPEG 编码（`~26–28.5 ms`），ASR 返回时截图已在内存就绪（Turn 1 截屏关键路径增加 **`0 ms`**）。
  - **直接文字输入模式**：悬浮条内一键切换文字输入框，自动保存并恢复目标窗口焦点（`prev_hwnd`），跳过 VAD 与 ASR，极速直达桌面操作。
- **双轨并行执行（No-Think 极速执行 + Background 后台校验）**：
  - **Fast-Track 极速执行轨**：精简版 `FAST_TRACK_SYSTEM_PROMPT`（`-55%` / `-541` tokens）+ `deepseek-flash` + `thinking={"type":"disabled"}` + 严格 `json_schema`（`actions → say → thought → done`）+ **SSE 流式增量解析**，Action #1 提前 `210–540 ms` 开始执行，且 `say` 解析完成瞬间即并发触发 TTS。
  - **Background Verifier 后台校验轨**：同一条持久 HTTP/2 连接上并行触发 `deepseek-flash`（`reasoning_effort="low"`，可在设置切换 `"medium"`，`max_tokens>=4096`），零并发限流，负责核查意图、安全风控、策略引导（`guide`）、实时纠偏（`correct`）与高危拦截（`abort` / `need_confirm`），**永不与 Fast-Track 抢夺鼠标**。
  - **双独立 Append-Only KV Cache 上下文**：`fast_ctx` 与 `verifier_ctx` 严格分离且只追加不篡改前序图片，实测多模态视觉 Token 按 **128-token 块**命中 KV Cache（实测双轮实操命中 **`69.5%`**，多轮可达 **`76.9% → 92.8%`**）。
- **拟人化桌面控制 + 全屏 AI 视觉批注画布**：
  - 全套拟人化 Win32 `SendInput` 动作（点击、双击、右键/中键、悬停、缓动拖拽、横纵滚轮、针对 Win11 WinUI3/TSF 优化的节奏化 `KEYEVENTF_UNICODE` + 分阶段 15ms 修饰键保持 `Ctrl+V` 剪贴板无损恢复粘贴、快捷键、窗口聚焦、UIPI 管理员窗口检测），全链路采用与 DPI 解耦的 **`0..1000` 归一化坐标**（Per-Monitor DPI v2，0 像素往返误差）。
  - 全屏透明鼠标穿透批注层（`annotate_box` / `annotate_circle` / `annotate_arrow` / `annotate_callout` / `annotate_clear`），局部脏矩形脉动刷新仅耗时 **`0.059 ms`**（30 FPS 下 `<0.2%` CPU）。
- **腾讯会议式顶栏悬浮条 + 全链路 Trace & 截图上下文透视器**：
  - 悬浮条、批注层、思考浮窗与 Trace Inspector 全部支持 **`WDA_EXCLUDEFROMCAPTURE (0x11)`**，对 AI 截屏完全隐身；悬浮条内置 SVG 图标化语音播报静音、思考浮窗、暂停与 Trace 切换开关，支持平滑淡入、双击回中、文本指令 `↑ / ↓` 历史翻阅与全套应用内快捷键（`Alt+M/T/H/P/I`、`Ctrl+Enter` / `Esc`）。
  - Trace Inspector 实时展示每次调用耗时、TTFT、首个动作耗时、实时 **KV Cache 命中率 %**、思考提炼与 TTS 事件、后台 Verifier 思考链、原始 JSON，以及自适应缩放的**实际发送给 AI 的截图/拼图**与本地实时合成的 **1~9 宫格时间轴拼图**。
- **模块化上下文裁剪 + 并发精准裁判 + 实时光标标尺校准（v0.5.0 新增）**：
  - **原生真实光标遥测 + `[0..1000]` 边缘标尺 + 按需高清校准放大图**：每帧直接采集 Win32 真实鼠标坐标与形态（`GetCursorPos` + `GetCursorInfo`，`ARROW/HAND/IBEAM/WAIT`），去除旧版易被误认为聊天未读红点的实心红圆 `①`，改用空心青色 `CUR(x,y)` + 空心洋红菱形 `CLK(x,y)` + 四周 `[0..1000]` 精准标尺；当点击后画面未变化或连点失败时，按需生成围绕真实光标的 `768×480` 带坐标网格局部高清放大校准图。
  - **模块化上下文工程（保缓存与精准裁剪动态平衡）**：正常路径保持 Append-Only 多模态 KV Cache 高命中；一旦检测到点击脱靶/原地连点，主动打破缓存并外科手术式裁剪中毒失败轮次（`prune_failed_turns`），向模型注入 `[REAL_CURSOR]`、`[AVOID_FAILED_COORDS]` 与 `[JUDGE_CALIBRATED_TARGET]`，根治无思考模型自我锚定。
  - **并发无思考精准裁判子智能体（`PrecisionJudge`）**：在检测到点击偏差时并发启动无状态 `thinking=disabled` + 严格 JSON Schema 极速裁判，基于全屏标尺与局部放大校准图快速输出校准坐标 `(calibrated_x, calibrated_y)` 与裁剪建议；同步修复后台迟到 Verifier `correct` 覆写 `ask_user` 提问状态的问题。
  - **实时悬浮调试模式小面板（`DebugMiniPanel`，`Alt+B` 开关）**：独立可拖拽毛玻璃浮窗（`WS_EX_NOACTIVATE` 不抢焦点 + `WDA_EXCLUDEFROMCAPTURE` 对截屏隐身），实时展示每次工具调用、归一化与物理像素落点、真实光标形态、触发机制、上下文状态（`KV保缓存` / `已裁剪`）、精准裁判裁决、语音打断事件与实时落点/标尺缩略图。
  - **时刻在线语音打断（Full-Duplex Barge-In）与停顿续说合并**：TTS 播报与 Agent 执行期间不再哑音，通过 `1.25×` RMS 打断阈值 + TTS 自声回声文本过滤 + 执行中 `600 ms` 实时打断探针（口令「停/别点了/暂停」直停）实现随时开口打断，并支持短窗续说自动合并避免半句切分。
- **多层即时人类接管、可控风险策略与安全刹车**：
  - **显式「允许全部风险操作」开关（`allow_all_risky_actions`）**：可在「安全与权限」页显式开启，跳过所有高危确认抽屉与 Verifier `need_confirm` 弹窗直达执行（顶栏同步亮起「全权限放行」琥珀标识）；关闭时默认在高危操作前弹出内联确认抽屉，支持点击或自然口语（如「确认执行」「取消吧」）确认。
  - **目标账本与防跑偏护栏（v0.4.0 新增）**：每轮自动注入 `[GOAL_CHECK]` / `[PREV_GOAL]` 明确核对当前目标与已完成旧目标（滚动上下文压缩时不丢失），区分纯问候/确认与真实桌面操作；正式接通 `verifier_every_k_steps` 周期巡检与同轮过期裁决过滤，内置 3 步死循环检测、`Ctrl+A + clear_first` 重复去重与空轮熔断；**单任务最大步数**可在「核心设置 → DeepSeek 引擎」自由配置（`0~500 步`，默认 `50` 步，`0` 表示不限制）并支持热更新。
  - **已打开窗口上下文直达与键鼠防粘滞**：每步自动清洗零宽空格（如 Edge 标题 `"Microsoft\u200b Edge"`）并向模型注入可见窗口清单 `[Windows: fg="..." | open: ...]`，支持中英文别名切窗；Win32 执行器新增全局键鼠按键追踪与 `release_active_inputs()`，在急停/暂停/接管/移动前强制释放残留按键，彻底避免全屏误选与右键菜单闪关。
  - 全局紧急停止热键 **`Ctrl+Shift+F12`**（备用 **`Alt+Shift+Esc`**、双击 `Esc`）+ **物理鼠标接管（Physical Mouse Yield）**始终有效（AI 操作期间用户一旦挪动真实鼠标，立即暂停并交还控制权）。

---

## 2. 最新全量实测成绩单与深度文档索引

所有性能数据与架构决策均来自本机（Windows 11 Build 26300 · 2560×1600 @ 150% DPI · AMD Radeon 610M + RTX 5060 双显卡笔记本 · Python 3.14.4）与 `api.deepseek.com` 的**真实基准测试 + 真实 Win11 记事本双轮闭环实操端测**：

| 指标 / 环节 | 选定方案 | 实测数据（基准 / 真实 Win11 闭环 E2E） | 关键避坑与优化收益 |
| :--- | :--- | :--- | :--- |
| **本地 16:10 截屏 + 编码** | Win32 复用 DIBSection `BitBlt` + 连续 BGRA → `1280×800` JPEG `q=68` | **`26.1–28.5 ms`**（70.7 KB，`0.0 / 0.0 px` 点击误差） | 保持 16:10 (`force_720p=False`) 消除 60 单位 Y 轴挤压误差；`dxcam` 在双显卡本必崩 (`0x887A0004`) |
| **保护性突发连拍 (150ms)** | `burst_probe_interval_ms=150` + 变化前 `min(wait_hint, 450ms)` 保护 | **`325–347.7 ms`**（3 次采样收敛，单步省 `110–201 ms`） | 快点击秒退，慢页面加载不提前截断 |
| **HTTP/2 连接复用** | 全局共享 `httpx.AsyncClient(http2=True)` | 暖连接省 **256–284 ms**，比 HTTP/1.1 快 **230–750 ms** | Fast + Verifier + ASR + TTS 4 路复用零限流 |
| **DeepSeek ASR** | `POST /v1/tools/asr` + 16kHz 单声道 PCM WAV | **576–850 ms**（夜间峰值 `1,441.6 ms`），中英混合 100% 准确 | `/v1/audio/transcriptions` 返回 404；WAV 编码仅 `0.01 ms` |
| **Fast-Track（精简 Prompt）** | `deepseek-flash`, `thinking=disabled`, `actions→say→thought→done` | 基准 TTFT **318–528 ms** / 首动作 **594–865 ms**；真实双轮 E2E 热态 Turn 2 TTFT **`1,086 ms`** / 首动作 **`1,385 ms`** | Prompt 精简 `-541` tok (-55%)；`actions` 置顶比 `thought` 置顶快 **320–380 ms** |
| **多模态 KV Cache + 语音同步** | `fast_ctx` / `verifier_ctx` 分离 + Append-Only + `[SPOKEN_TO_USER]` | 真实 Win11 记事本双轮 E2E 命中 **`69.5%` (`1,792/2,580`)**；多轮可达 **`76.9% → 92.8%`** | 携带 `[SPOKEN_TO_USER]` 不击穿 128-token 缓存块 |
| **并发多级 TTS** | Tier 1 DeepSeek `POST /v1/tools/tts` (`pcm` 24kHz) + Tier 2 WinRT OneCore | DeepSeek 暖 TTFA **`~1.46 s`**；本地 WinRT OneCore 热态 **`11.2 ms`**（`speak_ttfa = 6.7 ms`） | 避开 `format="wav"` 24.8 小时假帧头坑；零新依赖、不阻塞桌面点击 |
| **真实 Win11 中文输入 & WDA** | 分阶段 15ms 修饰键 `Ctrl+V` 无损粘贴 + `WDA_EXCLUDEFROMCAPTURE` | Win11 WinUI3 记事本双轮中英输入 **100% 逐字准确**；BitBlt 捕获自身 UI 帧差 **`MAD = 0.00`** | 修复 Win11 WinUI3 `KEYEVENTF_UNICODE` 批量乱码与 `GetAsyncKeyState` 吐 `v` 竞态 |
| **全量自动化验证成绩** | 离线单元测试 + Live DeepSeek API + Live Win11 桌面闭环 E2E | **`182` 离线通过 + `4` Live API 通过 + `5` Live Desktop 通过**（`0 px` 5 点硬件校准误差、`0` 密钥泄漏、`ruff` 0 错） | 真机 DWM 截屏与 5 分类零滚动设置页逐张核验通过 |

**详细架构与实测报告**：
- 设计权衡与逐点批判分析：[docs/DECISION_ANALYSIS.md](docs/DECISION_ANALYSIS.md)
- 系统架构、JSON Schema 与 Phase 4 模块契约：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- iOS 浅色玻璃拟态与 4 主题 UI 设计报告：[docs/UI_GLASS_THEME_DESIGN.md](docs/UI_GLASS_THEME_DESIGN.md)
- GUI SVG 图标、低密度布局与快捷键重构说明：[docs/GUI_REFRESH_HANDOFF.md](docs/GUI_REFRESH_HANDOFF.md)
- DeepSeek API 实测报告（Vision / Dual-Track / ASR / KV Cache / Streaming JSON）：[benchmarks/api_probe_report.md](benchmarks/api_probe_report.md)
- DeepSeek TTS 发现、并发语音对比与延迟压榨报告：[benchmarks/tts_and_latency_report.md](benchmarks/tts_and_latency_report.md)
- Windows 本地系统基准报告（BitBlt / 拼图 / SendInput / PySide6 / 音频 VAD）：[benchmarks/sys_bench_report.md](benchmarks/sys_bench_report.md)

---

## 3. Windows 原生安装包 `Setup.exe` & GitHub Actions 自动发版（推荐）

面向所有普通用户，本项目提供**单文件原生中文安装程序**（Inno Setup 6 + LZMA2 压缩，无需解压 ZIP、无需安装 Python、无需管理员 UAC 弹窗）：

### 3.1 直接发给任何人安装使用（推荐）
将构建生成的单个文件 **`dist\TryDeepSeekFastComputerUse-Setup-<version>-win64.exe`** 发给任何人即可：
- **标准中文安装向导**：双击「下一步 → 安装 → 完成并立即运行」，默认免管理员安装到 `%LOCALAPPDATA%\Programs\TryDeepSeekFastComputerUse`，自动创建**桌面图标 + 开始菜单快捷方式 + Windows「应用与功能」标准卸载项**。
- **安装版数据解耦（升级不丢 Key 与历史）**：安装程序会在安装目录写入 `.installed` 标记，[runtime_paths.py](src/try_ds_fast_cu/core/runtime_paths.py) 自动将 `.env`（API Key）、`data\config.json`、`data\app.log` 与 `data\sessions\` 统一存放在 `%LOCALAPPDATA%\TryDeepSeekFastComputerUse\`；日后覆盖升级新版 `Setup.exe` 时个人配置与历史记录 100% 保留，卸载时再询问是否一并清理。
- **自动关闭托盘旧进程**：安装脚本绑定 `AppMutex=Local\TryDeepSeekFastComputerUse_SingleInstance_v1`，覆盖升级或卸载时会自动关闭常驻托盘的旧版进程，避免文件占用报错。
- **首次下载 SmartScreen 提示**：未购买商业代码签名证书的 `.exe` 首次打开时，Windows Defender SmartScreen 可能会提示“Windows 已保护你的电脑”，点击 **「更多信息」→「仍要运行」** 即可正常安装。

### 3.2 GitHub Actions 一键自动构建与发布 Release
仓库内置 [.github/workflows/release-windows.yml](.github/workflows/release-windows.yml)，支持两种触发方式：
1. **推送版本标签自动发版**：`git tag v0.1.0; git push origin v0.1.0` — 在 `windows-latest` Runner 上自动执行 `ruff` + 离屏 `pytest` → PyInstaller → Inno Setup 6 编译 `Setup.exe` → **静默安装 + 无 Python 环境离屏冒烟 + 静默卸载验收** → 自动创建 GitHub Release 并挂出 `Setup.exe`、`Portable.zip` 与 `SHA256SUMS.txt`。
2. **手动触发**：在 GitHub 仓库 `Actions → Release Windows Installer → Run workflow` 手动指定版本号并选择是否发布 Release。

### 3.3 本地一键构建 `Setup.exe` 与便携版
在仓库根目录的 Windows PowerShell 5.1 中执行：

```powershell
# 1. 一键生成原生中文安装包 dist\TryDeepSeekFastComputerUse-Setup-0.5.0-win64.exe + SHA256SUMS.txt
#    （自动先调用 build_exe.ps1，再调用本机 Inno Setup 6 ISCC.exe；若未安装 Inno Setup 可执行 winget install JRSoftware.InnoSetup）
.\scripts\build_installer.ps1

# （可选）依赖已同步时加速重打
.\scripts\build_installer.ps1 -SkipSync

# 2. 仅构建绿色便携目录 + ZIP（dist\TryDeepSeekFastComputerUse\ & dist\TryDeepSeekFastComputerUse-Portable-win64.zip）
.\scripts\build_exe.ps1 -SkipSync

# （可选）仅限本机自用：把根目录 .env 复制到便携目录 dist\TryDeepSeekFastComputerUse\.env（绝不影响安装包与 ZIP）
.\scripts\build_exe.ps1 -SkipSync -CopyLocalEnv
```

### 3.4 桌面体验特性（安装版 & 便携版一致）
- **Settings-First 驾驶舱**：打开即默认停留在 **核心设置**（Tab 0），未配置 Key 时顶部显示首次使用引导条，填入 DeepSeek API Key 点击「保存到 `.env`」**零重启即时激活 LLM + ASR + TTS**；内置实时麦克风音量条与全套主窗口快捷键（`Ctrl+1/2/3`、`Alt+1..5`、`Ctrl+S`、`Ctrl+D`、`Ctrl+T`、`Ctrl+Shift+D`、`F5`）。
- **系统托盘常驻 & 单实例互斥锁**：关闭主窗口默认缩至右下角托盘保持 `Ctrl+Alt+S` 随时可用；重复双击自动唤醒已有窗口。
- **按需管理员重启（UIPI 提权）**：常规以普通权限（`asInvoker`）运行；需操控管理员窗口时可在设置页点击 **「以管理员身份重启」**。
- **无控制台滚动日志**：日志自动写入 `data\app.log`（崩溃堆栈 `data\app_crash.log`），未捕获异常弹友好提示框，绝不静默闪退。

---

## 4. 源码开发快速开始与环境配置

### 4.1 环境要求
- **操作系统**：Windows 11（64-bit，当前阶段聚焦主显示器单屏）
- **Python**：`>=3.12,<3.15`（已验证 **Python 3.14.4** 全量预编译 wheel 零编译安装）
- **包管理器**：[`uv`](https://docs.astral.sh/uv/)

### 4.2 安装依赖
国内网络建议使用腾讯云 PyPI 镜像并设置 `UV_LINK_MODE=copy`（避免跨盘符硬链接警告）：

```powershell
$env:UV_LINK_MODE = "copy"
uv sync --extra dev --default-index https://mirrors.cloud.tencent.com/pypi/simple/
```

### 4.3 配置 DeepSeek API Key
复制 `.env.example` 为 `.env`（`.env` 已被 `.gitignore` 严格忽略，绝不会写入 `data/config.json` 或 `trace.jsonl`）：

```powershell
Copy-Item .env.example .env
# 编辑 .env，填入你的密钥：
# DEEPSEEK_API_KEY=sk-xxxxxxxxxxxxxxxxxxxxxxxx
```

也可以在启动桌面 GUI / `.exe` 后，直接在默认打开的「⚙ 核心设置」页输入并一键保存至本地 `.env`。

### 4.4 启动与命令行参数（源码 & `.exe` 通用）

```powershell
# 1. 启动完整桌面控制中心（默认打开「⚙ 核心设置」驾驶舱）
uv run try-ds-fast-cu

# 2. 安全模拟模式启动（Dry-Run：所有推理、截屏、悬浮条与 Trace 正常运转，绝不发送真实键鼠输入）
uv run try-ds-fast-cu --dry-run

# 3. 直接进入「正式流式模式」（腾讯会议式顶栏悬浮条 + 全屏穿透批注层）
uv run try-ds-fast-cu --streaming

# 4. 无界面非侵入一键体检（支持 --diagnostics-out 导出 JSON，适配无控制台 .exe）
uv run try-ds-fast-cu --diagnostics-only --dry-run
```

---

## 5. 使用指南

### 5.1 Settings-First 玻璃驾驶舱 → 正式流式模式
1. **默认核心设置页（Tab 0）**：采用 iOS 浅色玻璃卡片与动画开关（`IosToggleSwitch`），一站式覆盖 **🎨 外观主题（4 套实时预览主题色卡 + Acrylic 毛玻璃）**、**DeepSeek 引擎**、**视觉与 1~9 拼图策略（16:10 0px 精度 / `q=68` / `150ms` 突发连拍）**、**语音输入与实时麦克风（含内联音量条）**、**🧠 AI 思考浮窗 & 🔊 并发语音同步（TTS 引擎/音色/音量/防回声门控）**、以及 **安全热键/窗口隔离/系统托盘/管理员提权**，修改后实时热生效。
2. **一键体检诊断（Tab 1）**：点击顶栏「一键体检」即可非侵入检测 DeepSeek HTTP/2 连通性、主屏 BitBlt 截屏延迟、可用麦克风、并发 TTS 就绪状态及安全热键配置。
3. **历史会话复盘（Tab 2）**：浏览 `data\sessions\*` 历史记录并一键在 Trace Inspector 中完整复盘。
4. **开启正式流式模式（`Ctrl+Alt+S`）**：主窗口自动收起，屏幕顶部中央出现 iOS 毛玻璃风格的**顶栏悬浮条**与**AI 思考提炼浮窗**，同时激活全屏透明点击穿透批注层与全局安全守护（悬浮条内置 `🔊/🔇` 语音静音开关与 `🧠` 思考浮窗开关）。
5. **语音 vs 直接文字切换**：
   - **语音模式**：悬浮条保持 `WS_EX_NOACTIVATE`（点击暂停/停止/静音/Trace 不抢夺当前目标软件焦点）；支持免提 VAD 自动断句（含 TTS 播报防回声门控与说话即打断）或按住说话（Push-to-Talk）。
   - **直接文字模式**：点击切换文字输入框（输入后按 `Enter` 发送、`Esc` 取消），自动记忆并恢复发送前的目标窗口句柄（`prev_hwnd`）。

### 5.2 三种视觉 / 拼图上下文策略（设置页可随时切换）
- **`Hybrid Delta + Burst`（默认推荐）**：静态单次变化仅追加 1 张高清 `1280px` 截图（最高 KV Cache 命中率、最低 TTFT、~2px 点击精度）；遇到加载/动画/多动作动态过程时，本地 `0.02 ms` 帧差采样 2~9 帧合成 `1536×864` 带时间戳拼图并搭配最新高清单帧一同追加。
- **`Single Delta Only`（极速最低 Token）**：每轮仅追加 1 张最新稳定高清截图，极限压缩 Token 与延迟。
- **`Cumulative 1..9 Append`（显式 1~9 累进拼图）**：严格只追加（不破坏 KV Cache）滚动 1→1+2→…→3×3 时间轴拼图 + 最新高清单帧。
- 无论选择哪种 API 策略，**Trace Inspector 均会在本地持续合成并展示 1~9 宫格时间轴拼图**，供随时回溯排查。

### 5.3 安全快捷键与接管机制
> **重要**：Windows 11 系统保留了 `Ctrl+Shift+Esc`（任务管理器）与裸 `F12`（调试器），注册全局热键必报 Error 1409，因此本程序默认避开上述保留键位。

| 快捷键 / 动作 | 功能 |
| :--- | :--- |
| **`Ctrl+Shift+F12`** | 全局紧急停止（主热键，立即中断 `SendInput` 与当前轮次） |
| **`Alt+Shift+Esc`** | 全局紧急停止（备用热键） |
| **快速双击 `Esc`** | 低级键盘钩子紧急停止（无需管理员权限，350ms 窗口） |
| **手动挪动物理鼠标** | **Physical Mouse Yield**：AI 执行期间挪动真实鼠标超过 `40px` 即刻暂停并交还控制权 |
| **`Ctrl+Alt+S`** | 快捷切换「正式流式模式」 |

---

## 6. 测试与独立 `.exe` 非侵入校验指南

默认 `pytest` 已配置 `-m "not live_desktop and not live_api"`，确保在用户正常使用电脑时运行测试 **100% 非侵入**（不移动鼠标、不输入键盘、不弹出可见窗口）：

```powershell
# 1. 全量离线单元测试 + 无头 UI 测试（100% 非侵入，零网络、零桌面干扰）
$env:QT_QPA_PLATFORM = "offscreen"
uv run pytest -v

# 2. 代码规范静态检查
uv run ruff check src tests packaging

# 3. 真实 DeepSeek API + 本地只读截屏 + Dry-Run 端到端联调测试（需 .env，仍 100% 不碰键鼠与窗口）
$env:QT_QPA_PLATFORM = "offscreen"
uv run pytest -m live_api -v -s

# 4. 独立 .exe 无界面冒烟验证（零弹窗、零键鼠，验证 frozen GUI/托盘/图标/日志全链路）
$env:QT_QPA_PLATFORM = "offscreen"
.\dist\TryDeepSeekFastComputerUse\TryDeepSeekFastComputerUse.exe --smoke-offscreen --smoke-out "$env:TEMP\ds_smoke.json"
Get-Content "$env:TEMP\ds_smoke.json"

# 5. 独立 .exe 非侵入一键体检（验证打包后的 HTTP/2、certifi、BitBlt 与 PortAudio）
.\dist\TryDeepSeekFastComputerUse\TryDeepSeekFastComputerUse.exe --diagnostics-only --dry-run --diagnostics-out "$env:TEMP\ds_diag.json"
Get-Content "$env:TEMP\ds_diag.json"

# 6. 真实桌面交互 E2E 测试（含 Win11 记事本双轮闭环输入、WDA 验证与 4 主题截屏；将操作真实鼠标/键盘，请仅在双手离开键鼠时手动运行！）
uv run pytest -m live_desktop -v -s
```

---

## 7. 当前阶段范围说明
- **单主屏优先**：当前版本聚焦主显示器（通过 `MonitorSpec` 封装几何信息，便于后续无痛扩展多屏分屏）。
- **专注实时运行与可观测性**：`data/sessions/<session_id>/` 仅用于 Trace Inspector 实时透视、延迟分析与历史回放，不包含离线数据清洗/训练数据集导出管线。
