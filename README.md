# TryDeepSeekFastComputerUse

[![Release](https://img.shields.io/github/v/release/AIMFllyYS/TryDSFastCU?label=Latest%20Demo&color=007AFF)](https://github.com/AIMFllyYS/TryDSFastCU/releases/latest)
[![License: MIT](https://img.shields.io/badge/License-MIT-emerald.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Windows%2011%20(x64)-0078D6.svg)](#3-windows-原生安装包-setupexe-与快速体验)
[![PRs Welcome](https://img.shields.io/badge/PRs%20%26%20Forks-Welcome-brightgreen.svg)](#8-开源共建与许可证)

> **我用嘴说话，AI 干活** —— 面向 Windows 11 的超低延迟实时语音 + 视觉桌面智能体开源 Demo，基于 **DeepSeek-V4.1-Flash**、**DeepSeek ASR** 与 **DeepSeek 原生流式 TTS** 打造，采用 **iOS 浅色玻璃拟态 + 4 套实时切换主题**、**屏幕实时 AI 思考提炼浮窗**与**实时调试小面板**。

---

## 0. 项目状态、开发故事与真实成本实测

### 当前定位：核心功能可用的开源 Demo（`v0.5.0`）
- **实测可用**：经过 30 分钟真实 Windows 桌面深度录屏端测，语音/文字双模控制、视觉定位校准、双轨并行执行、并发精准裁判、实时调试面板、原声流式 TTS 与原生 Windows 安装包等**核心能力均已跑通可用**，交互效果很有意思。
- **坦诚边界**：本项目当前定位为**可用的阶段性开源 Demo**。如果要真正打磨成一个可长期投入生产、高鲁棒性的日常桌面自动化产品，仍需要投入大量时间进行底层音频隔离、原生控件接口融合与长程规划优化。目前先将这一可用版本整理归档开源，后续有机会再继续深入迭代。

### 约 2 小时“许愿式”开发故事 & 极低运行成本
- **构建方式与耗时**：本项目最初由作者使用 **Antigravity** 搭配 **Gemini 4** 构建——从提出想法（“许愿”）到多轮实机日志排障、视觉标尺校准、182 项自动化回归测试与打包发布，**总计仅花费约 2 小时**。
- **真实 API 成本实测**：作者连续深度端测 **30 分钟**，实际 API 总花费**仅几元人民币**（得益于 DeepSeek 极低的 Token 单价 + Append-Only 多模态 KV Cache 复用，日常尝鲜和二次开发成本极低）。
- **欢迎 Fork 与 PR**：项目已按 **MIT 协议完全开源**！如果你对 Windows 语音桌面智能体 / Computer Use 感兴趣，**非常欢迎 Fork 折腾，也非常欢迎直接提交 PR 或认领下方的 Issues！**

---

## 1. 深度端测总结：当前已知问题与未来路线图（Roadmap）

在 30 分钟真实深度端测后，我们整理出以下 **4 个最关键的现存短板与后续优化方向**，并已在 GitHub 建档为公开 Issues，欢迎社区共同推进：

| 优先级 / 方向 | 核心问题描述（端测实录） | 未来演进思路 | 追踪 Issue |
| :--- | :--- | :--- | :--- |
| **1. 经验沉淀与记忆** | 每次任务几乎从零探索软件界面，缺乏跨会话的操作经验积累，高频应用重复试错。 | 建立结构化**操作经验库 / Skill Memory**（记录常见软件按钮区域、快捷键与避坑策略），按当前前台应用按需注入。 | [#1 经验沉淀与跨任务操作记忆](https://github.com/AIMFllyYS/TryDSFastCU/issues/1) |
| **2. 快捷入口 + 原生接口融合** | 目前主要依赖纯视觉截屏 + 模拟键鼠，步数偏多且易受动态布局/缩放干扰。 | 补充 **Windows 快捷启动入口**（`Win+R` / URI Scheme / `ms-settings:` / CLI），并将 **Windows UI Automation (UIA) 等原生接口与视觉截屏结合**，提升稳定性与速度。 | [#2 Windows 快捷入口与原生接口 + 视觉混合控制](https://github.com/AIMFllyYS/TryDSFastCU/issues/2) |
| **3. TTS 输出绝对不被 ASR 误收** | 开启外放扬声器时，虽已有 1.25× RMS 与文本回声过滤，但仍可能偶发 **TTS 播报声被麦克风录回变成下一轮输入**，干扰当前任务。 | 在音频底层引入 **WASAPI Loopback 参考流 + 声学回声消除（AEC，如 WebRTC APM）**，或区分耳机全双工模式 / 外放严格隔离模式，确保 TTS 输出**绝对不进入 ASR**。 | [#3 彻底隔绝 TTS 播报内容被 ASR 误识别为输入](https://github.com/AIMFllyYS/TryDSFastCU/issues/3) |
| **4. 长口述防截断与目标持续校准** | 布置复杂长任务（例如连续口述 **1 分钟**）时，当前 VAD 静音阈值与短窗合并策略容易中途提前截断，导致 AI 只拿到半截目标就开干。 | 支持**长指令防提前截断**（语义完整性判断 / 显式结束触发词 / 长口述收集模式），并在整个执行周期内**持续校准主目标、子步骤与新增约束**。 | [#4 长口述任务防提前截断与执行期目标持续校准](https://github.com/AIMFllyYS/TryDSFastCU/issues/4) |

---

## 2. 已实现的核心特性与架构亮点

- **模块化上下文裁剪 + 并发精准裁判 + 实时光标标尺校准（`v0.5.0`）**：
  - **原生真实光标遥测 + `[0..1000]` 边缘标尺 + 按需高清校准放大图**：每帧直接采集 Win32 真实鼠标坐标与形态（`GetCursorPos` + `GetCursorInfo`，`ARROW/HAND/IBEAM/WAIT`），去除易被误认为聊天未读红点的实心红圆，改用空心青色 `CUR(x,y)` + 空心洋红菱形 `CLK(x,y)` + 四周 `[0..1000]` 刻度标尺；点击未引起画面变化或连续脱靶时，按需裁剪生成围绕真实光标的 `768×480` 带坐标网格局部高清放大校准图。
  - **模块化上下文工程（保缓存与精准裁剪动态平衡）**：正常路径保持 Append-Only 多模态 KV Cache 高命中；一旦检测到点击脱靶/原地连点，主动打破缓存并外科手术式裁剪中毒失败轮次（`prune_failed_turns`），向模型注入 `[REAL_CURSOR]`、`[AVOID_FAILED_COORDS]` 与 `[JUDGE_CALIBRATED_TARGET]`，缓解无思考模型自我锚定。
  - **并发无思考精准裁判（`PrecisionJudge`）**：在检测到点击偏差时并发启动无状态 `thinking=disabled` + 严格 JSON Schema 极速裁判，基于全屏标尺与局部放大校准图快速输出校准坐标 `(calibrated_x, calibrated_y)` 与裁剪建议；同步强化 `ask_user` 状态保护，防止后台迟到 Verifier `correct` 覆写提问状态。
  - **实时悬浮调试模式小面板（`DebugMiniPanel`，`Alt+B` 开关）**：独立可拖拽毛玻璃浮窗（`WS_EX_NOACTIVATE` 不抢焦点 + `WDA_EXCLUDEFROMCAPTURE` 对截屏隐身），实时展示每次工具调用、归一化与物理像素落点、真实光标形态、触发机制、上下文状态（`KV保缓存` / `已裁剪`）、精准裁判裁决、语音打断事件与实时落点/标尺缩略图。
  - **时刻在线语音打断（Full-Duplex Barge-In）与短窗续说合并**：TTS 播报与 Agent 执行期间支持 `1.25×` RMS 穿透打断 + TTS 播报文本自回声过滤 + 执行中 `600 ms` 实时打断探针（口令「停/别点了/暂停」直停）及短窗续说合并（默认 `2400 ms`）。
- **iOS 浅色玻璃拟态 + 4 套实时切换主题 + 原生无滚轮误触菜单**：
  - 默认采用 **iOS 浅色玻璃拟态（`ios_light_glass`）**，支持设置页一键无重启热切换 **4 套 WCAG 校验主题**（`iOS 浅色玻璃` / `iOS 深色液态玻璃` / `晴空薄荷浅玻璃` / `暖阳米白浅玻璃`）。
  - 基于 `PySide6-Essentials` + 内联 2× HiDPI SVG 图标库（`ui/icons.py`，彻底替换全部 Emoji，自动随主题重染）+ Windows 11 原生 DWM Acrylic 毛玻璃，5 大设置分类零滚动一键直达。
- **硬件屏幕自动检测与统一 0px 坐标换算校准（`DisplayGeometry` & `CoordinateMapper`）**：
  - 动态探测物理分辨率、屏幕比例（`16:10` / `16:9` / `3:2` 等）、Per-Monitor DPI v2 缩放、刷新率与任务栏占用，Win32 `SendInput` 落点实测 `0 px` 误差。
- **屏幕实时 AI 思考提炼浮窗（`ThinkingGlassHud`）**：
  - 全屏鼠标穿透（`WS_EX_TRANSPARENT | WS_EX_NOACTIVATE`）且对 AI 截屏完全隐身（`WDA_EXCLUDEFROMCAPTURE = 0x11`，实测 BitBlt 帧差 `MAD = 0.00`），将思考流提炼为简洁中文要点，空闲时 `0%` CPU。
- **双轨并行执行 + 并发多级 TTS**：
  - **Fast-Track 极速执行轨**：`deepseek-flash` + `thinking={"type":"disabled"}` + 严格 `json_schema`（`actions → say → thought → done`）+ SSE 流式增量解析，首动作提前 `210–540 ms` 执行。
  - **Background Verifier 后台校验轨**：复用同一条 HTTP/2 连接并行审计意图、安全风控与策略纠偏，永不与 Fast-Track 抢鼠标。
  - **并发多级 TTS**：优先直连 DeepSeek 原生流式 TTS（`POST /v1/tools/tts`，`pcm` 24kHz），高危拦截或离线兜底路由至本机 WinRT OneCore（热态 `9–27 ms`）。
- **多层安全刹车与人类即时接管**：
  - 全局紧急停止热键 **`Ctrl+Shift+F12`**（备用 **`Alt+Shift+Esc`**、双击 `Esc`）+ **物理鼠标接管（Physical Mouse Yield）**；支持配置单任务最大步数（`0~500`，默认 `50`）与显式高危权限开关；内置目标账本 `[GOAL_CHECK]`、键鼠防粘滞 `release_active_inputs()` 与可见窗口上下文直达。

---

## 3. Windows 原生安装包 `Setup.exe` 与快速体验

普通用户无需配置 Python 环境，直接前往 [**GitHub Releases**](https://github.com/AIMFllyYS/TryDSFastCU/releases/latest) 下载即可体验：

- **推荐安装版**：`TryDeepSeekFastComputerUse-Setup-0.5.0-win64.exe`
  - 标准中文安装向导，默认免管理员安装到 `%LOCALAPPDATA%\Programs\TryDeepSeekFastComputerUse`，自动创建桌面/开始菜单快捷方式与标准卸载项。
  - `.env`（API Key）、`data\config.json`、`data\app.log` 与 `data\sessions\` 统一保存在 `%LOCALAPPDATA%\TryDeepSeekFastComputerUse\`，日后覆盖升级不丢配置与历史。
  - 首次打开若遇 Windows Defender SmartScreen 提示（开源未签名二进制），点击 **「更多信息」→「仍要运行」** 即可。
- **绿色便携版**：`TryDeepSeekFastComputerUse-Portable-win64.zip`，解压后直接双击 `TryDeepSeekFastComputerUse.exe`，在默认打开的「核心设置」页填入你的 DeepSeek API Key 即可零重启启用。
- **校验码**：见 Release 附带的 `SHA256SUMS.txt`。

### 本地自行构建安装包与便携包
仓库根目录（Windows PowerShell 5.1）：

```powershell
# 1. 一键生成原生中文安装包 dist\TryDeepSeekFastComputerUse-Setup-0.5.0-win64.exe + SHA256SUMS.txt
#    （需要本机 Inno Setup 6；未安装可执行 winget install JRSoftware.InnoSetup）
.\scripts\build_installer.ps1

# （可选）依赖已同步时加速重打
.\scripts\build_installer.ps1 -SkipSync

# 2. 仅构建绿色便携目录 + ZIP
.\scripts\build_exe.ps1 -SkipSync
```

仓库亦内置 [.github/workflows/release-windows.yml](.github/workflows/release-windows.yml)，推送 `v*` 标签或手动触发 workflow 即可在 `windows-latest` 上全自动跑测试、编译 `Setup.exe`、静默安装冒烟并发布 Release。

---

## 4. 源码开发快速开始

### 4.1 环境要求
- **操作系统**：Windows 11（64-bit，主屏单屏优先）
- **Python**：`>=3.12,<3.15`（已验证 Python 3.13 / 3.14.4）
- **包管理器**：[`uv`](https://docs.astral.sh/uv/)

### 4.2 安装依赖与配置密钥
```powershell
$env:UV_LINK_MODE = "copy"
# 国内网络可选腾讯云 PyPI 镜像；海外直接去掉 --default-index 即可
uv sync --extra dev --default-index https://mirrors.cloud.tencent.com/pypi/simple/

Copy-Item .env.example .env
# 编辑 .env 填入 DEEPSEEK_API_KEY=sk-xxxxxxxxxxxxxxxxxxxxxxxx
# （也可以启动 GUI 后在「核心设置」页直接粘贴保存，.env 已被 .gitignore 严格忽略）
```

### 4.3 启动命令
```powershell
# 1. 启动完整桌面控制中心（默认打开「核心设置」驾驶舱）
uv run try-ds-fast-cu

# 2. 安全模拟模式（Dry-Run：截屏、推理、悬浮条与 Trace 正常运转，不发送真实键鼠输入）
uv run try-ds-fast-cu --dry-run

# 3. 直接进入「正式流式模式」（顶栏悬浮条 + 穿透批注层）
uv run try-ds-fast-cu --streaming

# 4. 无界面一键体检
uv run try-ds-fast-cu --diagnostics-only --dry-run
```

---

## 5. 快捷键与安全接管一览

> **注意**：Windows 11 系统保留了 `Ctrl+Shift+Esc` 与裸 `F12`，因此本程序默认避开上述保留键位。

| 快捷键 / 动作 | 功能 |
| :--- | :--- |
| **`Ctrl+Shift+F12`** | 全局紧急停止（主热键，立即中断键鼠输入与当前轮次） |
| **`Alt+Shift+Esc`** | 全局紧急停止（备用热键） |
| **快速双击 `Esc`** | 低级键盘钩子紧急停止（无需管理员权限，350ms 窗口） |
| **手动挪动物理鼠标** | **Physical Mouse Yield**：AI 执行期间挪动真实鼠标超过 `40px` 即刻暂停交还控制权 |
| **`Ctrl+Alt+S`** | 快捷切换「正式流式模式」 |
| **`Alt+B`** | 悬浮条一键开关**实时调试小面板（`DebugMiniPanel`）** |
| **`Alt+M / T / H / P / I`** | 悬浮条内切换：语音/文字模式、TTS 静音、思考浮窗、暂停、Trace 透视器 |

---

## 6. 实测基准成绩单与深度文档索引

以下指标来自本机（Windows 11 Build 26300 · 2560×1600 @ 150% DPI · Python 3.14.4）与 `api.deepseek.com` 的实测记录：

| 指标 / 环节 | 选定方案 | 实测数据 | 关键优化收益 |
| :--- | :--- | :--- | :--- |
| **本地 16:10 截屏 + 编码** | Win32 DIBSection `BitBlt` → `1280×800` JPEG `q=68` | **`26.1–28.5 ms`**（70.7 KB，`0 px` 误差） | 保持原生 16:10 消除纵轴挤压误差 |
| **保护性突发连拍** | `150ms` 间隔 + 帧差自适应收敛 | **`325–347.7 ms`**（3 次采样） | 快点击秒退，慢页面不提前截断 |
| **HTTP/2 连接复用** | 全局共享 `httpx.AsyncClient(http2=True)` | 暖连接省 **256–284 ms** | Fast / Judge / Verifier / ASR / TTS 并行零限流 |
| **DeepSeek ASR** | `POST /v1/tools/asr` + 16kHz PCM WAV | **576–850 ms**（中英混合高准确） | 内存 WAV 编码仅 `0.01 ms`，无需 FFmpeg |
| **Fast-Track（无思考）** | `deepseek-flash`, `thinking=disabled`, `actions→say→thought→done` | 基准 TTFT **318–528 ms** / 首动作 **594–865 ms** | `actions` 置顶比 `thought` 置顶快 **320–380 ms** |
| **多模态 KV Cache** | `fast_ctx` / `verifier_ctx` 分离 + 正常保缓存 / 漂移按需裁剪 | 正常双轮实操命中 **`69.5%`**，多轮可达 **`92.8%`** | 兼顾低成本与脱靶纠偏精度 |
| **全量自动化验证** | 离线单元测试 + 无头 UI + 安装包纯净 PATH 冒烟 | **`182` 离线通过 + `4` Live API + `5` Live Desktop**（`ruff` 0 错、`0` 密钥泄漏） | CI (`windows-latest`) 全链路自动构建验证 |

**详细架构与实测报告**：
- 设计权衡与逐点批判分析：[docs/DECISION_ANALYSIS.md](docs/DECISION_ANALYSIS.md)
- 系统架构与模块契约：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- iOS 浅色玻璃拟态与 4 主题 UI 设计报告：[docs/UI_GLASS_THEME_DESIGN.md](docs/UI_GLASS_THEME_DESIGN.md)
- GUI SVG 图标、低密度布局与快捷键说明：[docs/GUI_REFRESH_HANDOFF.md](docs/GUI_REFRESH_HANDOFF.md)
- DeepSeek API / TTS / Windows 系统基准报告：[benchmarks/api_probe_report.md](benchmarks/api_probe_report.md) · [benchmarks/tts_and_latency_report.md](benchmarks/tts_and_latency_report.md) · [benchmarks/sys_bench_report.md](benchmarks/sys_bench_report.md)

---

## 7. 测试与非侵入校验指南

默认 `pytest` 已排除 `live_desktop` 与 `live_api`，运行离线测试 **100% 非侵入**（不碰真实键鼠、不弹窗、不发网络请求）：

```powershell
# 1. 全量离线单元测试 + 无头 UI 测试（182 项）
$env:QT_QPA_PLATFORM = "offscreen"
uv run pytest -v

# 2. 代码规范检查
uv run ruff check src tests packaging

# 3. 真实 DeepSeek API + Dry-Run 端到端联调（需 .env，仍不碰键鼠）
$env:QT_QPA_PLATFORM = "offscreen"
uv run pytest -m live_api -v -s
```

---

## 8. 开源共建与许可证

- **欢迎 Fork & PR**：无论你是想攻克 [#1 经验沉淀](https://github.com/AIMFllyYS/TryDSFastCU/issues/1)、[#2 UIA/快捷入口融合](https://github.com/AIMFllyYS/TryDSFastCU/issues/2)、[#3 硬件级 AEC 消回声](https://github.com/AIMFllyYS/TryDSFastCU/issues/3)、[#4 长口述防截断与目标校准](https://github.com/AIMFllyYS/TryDSFastCU/issues/4)，还是扩展多屏支持、适配更多模型，都非常欢迎直接 **Fork** 本仓库并提交 **Pull Request**！
- **开源协议**：本项目源代码采用 [**MIT License**](LICENSE) 开源。运行时动态链接的第三方依赖（如 `PySide6-Essentials` 为 LGPLv3、`opencv-python-headless` 为 Apache-2.0 等）各自遵循其原开源许可证。
