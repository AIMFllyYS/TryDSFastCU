# GUI 重构交接说明（前端部分）

范围：仅前端（`src/try_ds_fast_cu/ui/*`）。未触碰引擎、事件协议、配置模型。打包 / 端测 / 部署未做。

## 1. 现状分析（改动前的问题）

| 问题 | 位置 |
|---|---|
| Emoji 当图标（🔊🔇🧠⏸▶⚡⛔🛡🖐🎙🎨🩺📜👋🖼 等），跨字体/DPI 渲染不一致、观感廉价 | 悬浮条、HUD、主窗口、Trace、主题卡 |
| 悬浮条 10 个控件全是文字/emoji 按钮，横向拥挤 | `floating_bar.py` |
| 主窗口头部：标题 + 状态 + 6 枚 chip + 4 个按钮，三种强调色同时出现 | `main_window.py` |
| 设置页每张卡都是「长标题 + 长副标题 + 带括号长句开关」，且低频选项（Base URL、JPEG、防截屏等）常驻 | `main_window.py` |
| 快捷键只有一段文字；悬浮条无任何键盘操作 | 侧栏 / 悬浮条 |

## 2. 改动内容

### 2.1 图标：全部换成内联 SVG
- 新增 [icons.py](file:///d:/projects/Dev-Tools/TryDSFastCU/src/try_ds_fast_cu/ui/icons.py)：51 个 24×24 描边图标（字符串常量，零资源文件），经 `QSvgRenderer` 以 2× DPR 渲染并缓存，颜色取自主题 token，换主题自动重染。
- API：`svg_icon / state_icon / icon_pixmap / paint_icon / set_button_icon`。`state_icon` 让可勾选按钮的 Off/On 自动切换图标与颜色。
- 已替换处：悬浮条全部按钮 / ticker / Verifier 徽章 / 确认抽屉 / 警告条；HUD 阶段徽章、TTS 胶囊、要点圆点；主窗口导航、分类分段菜单、卡片标题、状态 chip、按钮；主题色卡对勾；下拉菜单对勾；Trace 缩放按钮。
- `theme.verdict_visual` 不再返回 emoji（文本变为 `Approve/Guide/…`），新增 `verdict_icon_name()`。
- 现仅剩无害的排版字符（`·`、`×`、`→`），已无 emoji / 象形符号。

### 2.2 信息密度
- **悬浮条**：次级控件（TTS / HUD / 暂停 / Trace / 退出）改为纯图标 30px 按钮，文字只保留「语音/文本」「急停」；中间加两条发丝分隔线把「遥测」和「控制」分组；ticker 前加状态图标，截断阈值 54→60。
- **主窗口头部**：只保留就绪三联（API Key / 麦克风 / TTS）+ 风险放行；`权限`、`存储模式` 两个 chip 移到侧栏底部。三个次级按钮改为无强调色的中性按钮，页面唯一填充色 = 主 CTA；CTA 文案去掉括号快捷键（进 tooltip）。头部 84→76px。
- **设置页**：卡片标题精简并加图标；括号长句移入 tooltip；表单标签去冒号；新增 `CollapsibleSection` 折叠低频项：高级引擎参数、播报细节、坐标换算公式、编码与连拍、防截屏隐身（共 5 处，默认折叠）。风险提示文案仅在「允许全部风险操作」开启时显示。
- 侧栏热键卡：项目符号长文本 → 键帽（`KeyCombo`）速查。

### 2.3 细节与快捷键
悬浮条
- 淡入显示（160ms，离屏测试环境跳过）；双击胶囊回中；确认抽屉/警告条各带图标，警告条点击可关闭；停止按钮 tooltip 读取配置里的急停热键。
- 文本模式：`↑ / ↓` 浏览最近 30 条历史指令；占位符提示操作。
- 暂停 / TTS 说话中 / 选中态的颜色与图标联动；停止按钮 hover 改为淡红底（原来红底 + 图标同色会糊）。

应用内快捷键（均写入 tooltip）

| 范围 | 键 | 作用 |
|---|---|---|
| 悬浮条 | `Alt+M` / `Alt+T` / `Alt+H` / `Alt+P` / `Alt+I` | 语音↔文本 / TTS / 思考浮窗 / 暂停 / Trace |
| 悬浮条（确认抽屉） | `Ctrl+Enter` / `Esc` | 确认执行 / 取消拦截 |
| 主窗口 | `Ctrl+1/2/3` | 切换标签页 |
| 主窗口 | `Alt+1..5` | 切换设置分类 |
| 主窗口 | `Ctrl+S` | 保存设置（仅设置页） |
| 主窗口 | `Ctrl+D` / `Ctrl+T` / `Ctrl+Shift+D` | 体检 / Trace 检查器 / Dry-Run |
| 主窗口 | `F5`、`Enter` | 刷新（会话页重载、体检页重跑）/ 打开选中会话 |
| 设置页 | API Key 框内 `Enter` | 保存到 .env |

## 3. 需要你后续留意的点

1. **打包（必须）**：图标依赖 `PySide6.QtSvg`，而 `packaging/TryDeepSeekFastComputerUse.spec` 原本把它和 `qt6svg` DLL 都排除了——已改：移除两处排除并加入 `hiddenimports`（约 +0.3 MB）。打包后请确认 exe 启动无 `ImportError: QtSvg`。
2. **悬浮条键盘快捷键的限制**：语音模式下胶囊故意 `WS_EX_NOACTIVATE`（不抢焦点），所以 `Alt+M/T/H/P/I`、`Ctrl+Enter/Esc` 只在本应用任一窗口处于前台时生效（文本模式、主窗口、Trace 检查器）。要在**任意前台应用**里按键生效，需后端在 `actuator/safety.py` 里增加全局 `RegisterHotKey`（目前只有急停×2 和流式开关）。建议下一步加：全局「暂停/继续」「语音↔文本」。
3. **测试**：`tests/test_ui_offscreen.py` 有 6 处断言随 UI 改动更新，并新增 `test_v030_svg_icons_density_shortcuts_and_cp1252_stdout` 覆盖 SVG、折叠组件、快捷键守卫、指令历史与 `cp1252` 安全输出。全量离线测试 **171/171 全部通过**。
4. **公共 API 变化**：`StatusPillChip.set_status(text, key, icon=None)`、`GlassCard(..., icon=, tokens=)`、`IosSegmentedMenu.add_item(..., icon=)` 均向后兼容；`FloatingTopBar.verifier_badge` 由 `QLabel` 变为 `_IconBadge`（保留 `.text()` / `.setToolTip()`）。
5. 离屏（offscreen）环境没有 CJK 字体，截图会出现方块字；本次视觉验收用了 `QT_QPA_FONTDIR=C:\Windows\Fonts`，浅色/深色两套主题均核对过。真机 125%/150% DPI 下建议再肉眼过一遍悬浮条和设置页。
6. 刻意没做：色彩体系、字体、窗口尺寸、信息架构（3 个标签页 + 5 个设置分类）保持不变，只做减法与精修。

## 4. 文件清单

新增：`ui/icons.py`
修改：`ui/floating_bar.py`、`ui/main_window.py`、`ui/widgets.py`（+`KeyCombo`、`CollapsibleSection`）、`ui/thinking_hud.py`、`ui/trace_inspector.py`、`ui/theme.py`、`packaging/…spec`、`tests/test_ui_offscreen.py`

## 5. 发版前深度审计补充修复（v0.3.0）

- **悬浮条快捷键隐身保护**：`FloatingTopBar` 的 `ApplicationShortcut`（`Alt+M/T/H/P/I`）增加 `isVisible()` 守卫，避免在主窗口非流式状态下误触发隐藏悬浮条；同时在 `showEvent` / `hideEvent` 中妥善停止并复位淡入动画不透明度。
- **高危提示文案启动同步**：修复 `MainWindow.load_config_into_form()` 在 `blockSignals` 恢复 `allow_all_risky_actions=True` 时未同步显示 `allow_all_risky_hint_lbl` 的边界问题。
- **Trace 图像缩放图标随主题重染**：`ZoomableImageView.apply_theme_tokens()` 同步重染 `+` / `−` SVG 图标以适配浅色/深色主题。
- **修复 GitHub Actions (`windows-latest` / `cp1252`) 离屏冒烟编码崩溃**：`main.py` `_safe_stdout_write()` 捕获 `UnicodeEncodeError` 并安全回落至 UTF-8 底层 buffer，同时在 `--smoke-offscreen` 报告中新增 `svg_icons_ok` / `svg_icons_count` 校验项。
- **依赖与发版配置同步**：`pyproject.toml` / `uv.lock` 升级至 `0.3.0`，`scripts/build_exe.ps1` `使用说明.txt` 与 `README.md` 同步新界面按钮与快捷键，`.github/workflows/release-windows.yml` 增加已存在 Release 防覆盖保护。
