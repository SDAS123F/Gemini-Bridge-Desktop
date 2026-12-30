# Gemini Bridge Desktop

[English Overview](#english-overview) | [中文说明](#中文说明)

> **Standalone Windows Dynamic Island companion** for the official **Google Gemini Desktop App (`Gemini.exe`)** — currently at **`v0.1.5`** (MIT License).
>
> Derived from our web enhanced edition [SDAS123F/Gemini-Bridge](https://github.com/SDAS123F/Gemini-Bridge), whose underlying local MCP bridge architecture was originally created by [Sword-New-New/Gemini-Bridge](https://github.com/Sword-New-New/Gemini-Bridge) (`v0.1.6`, MIT). Maintained and updated independently from the browser extension while sharing the exact same local MCP service and memory vault.

<a id="english-overview"></a>
## English Overview

**Gemini Bridge Desktop** adds a lightweight, zero-injection floating "Dynamic Island" companion to the official **Google Gemini Windows Desktop App (`Gemini.exe`)**. It connects directly to your local **Gemini Bridge** MCP control plane so you can activate `@Gemini Bridge`, track context usage, manage local persistent memories and checkpoints, handle approval cards with native Windows chimes, and switch local permission policies without ever modifying `Gemini.exe`.

*Disclaimer: Independent personal open-source project; not affiliated with Google or Gemini. Zero DLL/JS injection, zero `app.asar` patching, zero remote debugging ports, and zero automated message sending.*

### Key Features
- **Zero-Injection Window-Docked Dynamic Island**: Automatically attaches to the bottom or top edge of `Gemini.exe` with smooth 144Hz Win32 dragging, double-click recenter, auto-hide when unfocused, native system tray icon, and light/dark theme switching.
- **Zero-Clipboard Direct `@` Typing & Auto-Reattach**: Clicking **`⚡ 贴 @`** or pressing **`Alt + Shift + G`** focuses the prompt box (`Shift+Esc`) and types `@Gemini Bridge ` directly via Win32 `SendInput(KEYEVENTF_UNICODE)` **without overwriting your system clipboard**; plus an optional read-only Windows UI Automation watcher (**`自动@`**) that automatically re-adds `@Gemini Bridge ` when returning to an activated chat's empty prompt box (with anti-overwrite backoff if you manually delete it, and never auto-presses Enter).
- **Context Meter & Interactive Memory Pickers**: Real-time MCP context meter (`128K / 256K / 1M` limits), one-click `/compact` checkpoint saving, and interactive pickers to choose which project/memory to save into, recall from, or resume in a new chat.
- **Visual Memory Drawer & Dual-Pane Memory Studio**: Search memories, checkpoints, and project packs right from the island, or open the standalone dual-pane Memory Studio (`MemoryStudioWindow`) for editing, deleting, and multi-select batch injection. Fully shares `~/.gemini/bridge_memory` with the web edition.
- **Always-On-Top Approval Cards, Task-Done Chime & Self-Updater**: Pops up native approval cards with adjustable Windows audio chimes (`0–100%`) and plays a gentle chime when background tool tasks finish; includes an optional **Local Full Auto-Approve** switch (100% local MCP approval, never clicks Google's own UI dialogs) plus automatic update checks pinned to `SDAS123F/Gemini-Bridge-Desktop` with a live top-bar `⬆ 新版` alert pill and one-click in-place update with rollback.

### Quick Start & Tests (Windows)
- **Requirements**: Windows 10 / 11, official Google Gemini Desktop App (`Gemini.exe`), Python 3.11 or 3.12, and a running local **Gemini Bridge** MCP backend (over Tailscale Funnel or `cloudflared`).
- **Launch**: Double-click `启动桌面灵动岛.bat` or run `python -m bridge_desktop`.
- **Run unit tests**:
  ```powershell
  python -m unittest discover -s tests -p "test_*.py" -v
  ```
- See the [Releases page](https://github.com/SDAS123F/Gemini-Bridge-Desktop/releases/latest) for packaged downloads, or read the full beginner-friendly Chinese guide below.

---

<a id="中文说明"></a>
## 中文说明

面向 **Google Gemini 官方 Windows 桌面端（`Gemini.exe`）** 的独立随动「桌面灵动岛」伴侣，当前版本 `v0.1.5`。

### 开源继承与致谢
- **最底层开源项目**：[Sword-New-New/Gemini-Bridge](https://github.com/Sword-New-New/Gemini-Bridge)（`v0.1.6`，MIT License）——非常感谢原作者搭好的本地 MCP 桥接架构与本机审批控制协议。
- **继承来源**：本仓库衍生并独立拆分自网页端增强版 [SDAS123F/Gemini-Bridge](https://github.com/SDAS123F/Gemini-Bridge)（Gemini Bridge Plus，MIT License）。
- **独立维护**：桌面端与浏览器扩展版分开更新，**共用同一套本机 Gemini Bridge MCP 后端服务和本地记忆库**，两端数据完全互通。

本项目为个人开源工具，与 Google、Gemini 官方没有任何隶属或合作关系。使用前建议先看一眼文末的 [安全边界与使用须知](#安全边界与使用须知)。

---

## 更新记录

### `v0.1.5`
- **Visual Attach 原生图片回传与 18 项全面加固**：通过 Windows `CF_HDROP`（20 字节 `_DROPFILES`）与系统剪贴板零注入回传本地原图 / 截图，绕过官方客户端丢弃 MCP `ImageContent` 限制（严禁自动发送 Enter）；双端共享 `visual_contract.py` 核验图片身份与 SHA-256，修正剪贴板有效 `owner_hwnd` 所有权契约、全局输入互斥与 `GetClipboardSequenceNumber()` 校验、线程局部 UIA 焦点与对话核验、诚实贴入状态机（`pending → attaching → paste_requested → attached | failed | partial`）、16 项分页抽屉与「记录 → 视觉历史」常驻入口、零主线程文件 IO 及独立轮询异常边界。
- **多对话独立记录窗口与多连接权限提示**：新增 `bridge_desktop/ui/records_window.py`，支持为同时进行的多个对话各开独立工具记录监控窗口（各自置顶 / 筛选 / 停止）；权限面板配合后端 Issue #5 修复，展示批量修改涉及的连接数及「各连接不同」混合状态提示，并排除已吊销连接的历史策略。
- **安全加固、模块化拆分与更新回滚增强**：修复自动审批覆盖网页端主动收紧策略的问题；Win32 输入前复核前台窗口句柄与编辑器焦点，失焦立即中止；统一 `state_io.py` 跨进程锁与原子替换；`island_ui.py` 按职责拆分为 `bridge_desktop/ui/*.py` 并通过 AST 边界守卫强制主线程 `Dispatcher.post()` 通信；`self_updater.py` 强化嵌套目录事务日志回滚与 `.bat` CRLF 预检。

### `v0.1.4`
- **内置浏览器 AI 鼠标轨迹实时开关**：`browser_helper.py` 新增 `cursor_settings.json` 读写，`⚙ 设置 → 内置浏览器（网页操作）` 新增 **`🖱 轨迹开 / 🖱 轨迹关`** 按钮，实时控制共享后端内置浏览器的 Antigravity 风格发光鼠标箭头、蓝色拖尾与点击波纹（无需重启，与网页端实时互通）。
- **半自动双窗子代理队列（Neon ↔ Helium）**：新增 `bridge_desktop/subagent_helper.py` 与顶栏 **`子代理`** 按钮（有待接单时橙色高亮 `子代理 N`，待验收时绿色高亮）；抽屉支持 **`⚡ 填入 HELIUM`**、**`🚀 新对话派发`**、**`✅ 交回 NEON 验收`**、**`＋ 手动派单`**、**`🧹 清理已完成`**，共享 `<state_dir>/subagent_queue.json`，全程零自动发送、由你按 Enter 确认。
- **主代理编排模式开关**：子代理抽屉顶部新增 **`🧭 主代理模式：开 / 关`**、**`🌐 浏览器派 Helium`** 与 **`⚙ 重活派 Helium`**（共享 `subagent_settings.json`）；开启后顶栏显示 `子代理·主`，Neon 调工具时自动收到路由提示自觉派单。
- **仅子代理派单自动切 `Task` 模式**：`auto_mention.py` 新增独立线程局部 UIA 探针 `ensure_gemini_task_mode(hwnd)`；仅在手动点击子代理派单按钮且当前停在空白新对话首页、同时存在 `Chat / 对话` 与 `Task / 任务` 按钮时安全切换至 `Task` 模式（绝不后台静默点击、不影响验收与其他按钮）。

### `v0.1.3`
- **Antigravity 风格「工作区」选择器（优先当前工作区 · 保留全机可见）**：灵动岛顶栏新增 **`工作区`** 按钮（与网页端共用同一份 `projects.json`），展开抽屉可按目录名查看全部工作区，支持一键 **`设为优先`**、**`⚡ 填入当前`**、**`🚀 新对话`**（自动 `Ctrl+Shift+O` 新开对话并填入工作区优先说明，绝不自动按回车）及 **`📂` 打开目录**。
- **内置「＋ 添加工作区」原生浏览表单**：支持直接在桌面灵动岛内填写或点击「浏览…」选择本地文件夹添加工作区并自动设为优先（兼容老后端无缝降级；开启「⚡ 完全自动审批模式」时自动放行新工作区权限）。

### `v0.1.2`
- **修复双击 `启动桌面灵动岛.bat` 闪退（Exit code 255）**：将 `启动桌面灵动岛.bat` 转为标准 Windows `CRLF`（UTF-8 无 BOM），并新增 `.gitattributes` 锁定 `*.bat` / `*.cmd` 换行符及单测守卫，彻底解决 `chcp 65001` 搭配 `LF` 换行符导致 `cmd.exe` 解析截断报错的问题。
- **修复运行一段时间后「Python 未响应」卡死死锁**：将 `island_ui.py` 跨线程调度重构为线程安全无阻塞的 `queue.SimpleQueue` + Tk 主线程定时消费 `_drain_ui_queue()`（并顺带修复 6 处 `except` 异步闭包变量绑定），同时将 `auto_mention.py` 中所有 `_on_state_change` 回调移出 `_lock` 锁外触发，彻底根除后台守望线程与 Tk 主线程之间的 AB-BA 死锁。

### `v0.1.1`
- **点「⚡ 贴 @」不再覆盖剪贴板**：点击顶栏 **`⚡ 贴 @`**、抽屉 **`⚡ 唤醒 @`**、全局热键 `Alt + Shift + G` 或托盘菜单时，改由 Win32 `SendInput(KEYEVENTF_UNICODE)` 直接写入 Gemini 输入框，**完全保留你原本复制的文本/图片/文件**，也不会污染 `Win + V` 剪贴板历史，且不受中文输入法状态干扰。
- **继承网页端「自动添加 `@Gemini Bridge`」能力**：新增零注入、纯只读 Windows UI Automation 守望器与顶栏 **`自动@` / `✓ 自动@`** 快捷开关——点击一次 `⚡ 贴 @` 激活当前对话（或开启「所有对话自动添加 `@`」），之后发完消息或切回空输入框时自动无剪贴板补上 `@Gemini Bridge `；严格避开回答生成中与审批中，若你手动退格删掉刚补上的 `@` 会立即静默退避，绝不反复强塞，也绝不自动按回车。
- **补充桌面端不开 TUN 卡登录授权的避坑指引**：在文档中整理了官方客户端底层 `sys_preferences.json` 启用 `EnableProxyResolver` 的解决方法。
- **修复新添加工作区权限显示错绑与全自动审批遗漏**：修复新工作区尚无策略行时权限面板错误回退显示旧工作区权限、以及批量放行遗漏未初始化工作区与 `machine` / `power` 权限键的问题；开启「⚡ 完全自动审批模式」后，新增或切换默认工作区也会自动为全部连接器与已加载插件同步放行。

### `v0.1.0`（桌面端独立版首发）
- **随动吸附桌面灵动岛**：自动识别官方 `Gemini.exe` 主窗口，支持 144Hz 原生 Win32 丝滑拖动、双击手柄居中归位、`贴底 ↔ 贴顶` 瞬切、失焦自动隐藏、系统托盘常驻与深浅主题切换。
- **零侵入快捷键联动**：点击顶栏 **`⚡ 贴 @`** 或按全局快捷键 **`Alt + Shift + G`**，调用官方原生快捷键（`Shift+Esc` 聚焦输入框、`Ctrl+Shift+O` 新开对话）+ `Ctrl+V` 自动贴入 `@Gemini Bridge `，只粘贴绝不自动按回车。
- **上下文水位与三大交互式记忆选择器**：顶栏实时显示本轮上下文估算占用（支持 `128K / 256K / 1M` 三档警戒线与一键归零），展开后支持一键 `/compact` 存档，以及按项目/条目自由选择「存入目标记忆库」「拉取项目记忆」「新对话续接快照或项目包」。
- **可视化记忆库与独立双栏管理台**：顶栏点「记忆 N」展开快速搜索与三视图分栏（记忆 / 快照 / 项目包），点击「管理台」打开独立双栏大窗，支持全文编辑、新建删除、多选勾选合并注入与一键新开对话注入。
- **不漏审的本机审批卡、任务完成提醒与全自动开关**：有高权限本机操作待确认时，自动置顶弹出审批卡并播放 Windows 原生提示音（`0–100%` 音量可调），后台长任务跑完回到空闲时也会响起柔和完成提醒音；支持按需开启「⚡ 完全自动审批模式」（纯本机 MCP 放行，不触碰谷歌官方弹窗），并支持 1 秒切回「恢复询问」。
- **实时更新提醒与一键原地升级**：启动与后台定时静默检查 `SDAS123F/Gemini-Bridge-Desktop` 最新发布（仅绑定本仓库白名单，遇到 `api.github.com` 限流自动降级走官方 Releases 网页跳转），有新版本时顶栏实时亮起 **`⬆ 新版`** 提醒胶囊，点击可一键下载并安全原地覆盖更新（失败自动回滚，绝不碰用户配置与记忆库）后自动重启灵动岛。
- **完整控制面与内置浏览器快捷管理**：支持查看近期工具调用记录、实时中止运行中任务、一键刷新 Tailscale 隧道、一键打开独立内置浏览器（自带本地导航页，方便提前手动登录常用网站）、一键导入常用网站 Cookies（支持 JSON / `cookies.txt` 文件与剪贴板，自动剔除 Google 域名）、一键清理内置浏览器登录态、自定义记忆库存放目录与开关自动防失忆引擎。

---

## 核心功能一览

1. **窗口随动吸附，不改客户端**
   - 不解包 `app.asar`、不注入 DLL、不开启远程调试口，完全作为独立外部悬浮伴侣紧贴 `Gemini.exe` 底部或顶部。
   - 切去别的软件时自动隐藏不挡视野；遇到待审批任务自动置顶亮起并响铃提醒。
2. **官方快捷键联动，只贴不乱发**
   - 深度对接官方 Gemini 桌面端快捷键（`Shift+Esc` 聚焦输入框、`Ctrl+Shift+O` 新开对话），点一下 `⚡ 贴 @` 或按 `Alt + Shift + G` 就能稳稳贴好工具前缀，永远把按回车发送的决定权留给你。
3. **可视化记忆库与双端互通**
   - 与网页端 Gemini Bridge Plus 共用同一份本地 SQLite 记忆库（默认 `%USERPROFILE%\.gemini\bridge_memory`）与检查点目录。
   - 支持快速搜索、按项目包打包注入、独立双栏大窗编辑与多选合并注入，长对话不怕失忆。
4. **纯本机权限策略与调用记录**
   - 逐项控制项目的读 / 写 / 删 / 命令 / 全机操控 / 内置浏览器权限；在受信任且有备份的工作区里也可一键切入「完全自动审批」，遇到外部陌生文件 1 秒切回逐次询问。

---

## 零基础从零安装与使用指南（Windows）

> **说明**：即使你**从来没用过网页版 Gemini Bridge**，跟着下面 5 步也能从零跑通。
> 如果你**已经装过网页端 Gemini Bridge Plus 并且正常在用**，请直接跳到 [老用户 10 秒快速接入](#已有网页端老用户-10-秒快速接入)。

### 准备工作（环境要求）
1. **Windows 10 / 11** 电脑一台，已安装并登录 **Google Gemini 官方 Windows 桌面端**。
2. **Python 3.11 或 3.12**：去 [python.org/downloads](https://www.python.org/downloads/windows/) 下载安装，**安装界面务必勾选底部的 `Add python.exe to PATH`**。
3. **公网隧道工具（二选一，强烈推荐 Tailscale Funnel）**：
   - Gemini 官方桌面端调用本机工具需要走标准远程 MCP 协议（HTTPS 地址），因此需要把本机的 `47645` 端口通过你自己的加密隧道映射到固定 HTTPS 域名。
   - **Tailscale Funnel（推荐）**：免费、域名永久固定，配对一次之后重启电脑也不用重新绑定。
   - **cloudflared（备选）**：`winget install Cloudflare.cloudflared`，不用注册账号，但每次重启域名都会变，需要重新改连接器地址。

---

### 第一步：安装并配置 Tailscale Funnel（固定 HTTPS 域名）

如果你已经配置好 Tailscale Funnel，跳过这一步即可。

1. **安装并登录 Tailscale**：
   - 前往 [tailscale.com/download/windows](https://tailscale.com/download/windows) 下载安装（或在 PowerShell 运行 `winget install Tailscale.Tailscale`）。
   - 安装后点击右下角托盘里的 Tailscale 图标登录账号（支持 Google / GitHub / 微软账号）。
   - 打开 PowerShell 运行 `tailscale status`，只要能看到你的电脑名和 `100.x.x.x` 地址，就说明连上了。
2. **开启 MagicDNS 和 HTTPS**：
   - 浏览器打开 [Tailscale DNS 设置页](https://login.tailscale.com/admin/dns)。
   - 确认页面里的 **MagicDNS** 是开启状态，然后往下翻点击 **Enable HTTPS**。
3. **开启 Funnel 转发**：
   - 在 PowerShell 中执行：
     ```powershell
     tailscale funnel --bg 47645
     ```
   - 第一次运行会输出一条 `https://login.tailscale.com/f/funnel?node=...` 的授权确认链接，复制到浏览器打开点 **Enable Funnel**，然后再把上面那条命令执行一遍。
4. **确认生效**：
   - 运行 `tailscale funnel status`，看到类似下面带 `(Funnel on)` 的输出就全部配好了：
     ```text
     https://<你的机器名>.<你的tailnet>.ts.net (Funnel on)
     |-- / proxy http://127.0.0.1:47645
     ```

<details>
<summary>Tailscale 日常常用命令与排错（点开查看）</summary>

- 查看当前隧道状态：`tailscale funnel status`
- 长期不用时关闭公网转发：`tailscale funnel off`
- 电脑休眠唤醒后偶发断连：在桌面灵动岛「记录」抽屉里点一键刷新隧道，或重新运行 `tailscale funnel --bg 47645`。
- 如果提示 ACL 权限不足：去 [Tailscale ACL 页面](https://login.tailscale.com/admin/acls) 检查 `nodeAttrs` 是否包含 Funnel 权限（通过上面第 3 步官方链接点开启的一般会自动写好）。

</details>

---

### 第二步：安装并启动本机 Gemini Bridge MCP 后端服务

桌面灵动岛本身是轻量的桌面界面与控制伴侣，本机文件读写、终端命令和记忆库引擎由统一的 **Gemini Bridge 后端服务** 提供：

1. 前往 [SDAS123F/Gemini-Bridge Releases](https://github.com/SDAS123F/Gemini-Bridge/releases/latest) 下载最新的 Windows 整合包 `Gemini-Bridge-Antigravity-*.zip` 并解压。
2. 双击解压目录里的 **`一键安装（首次运行）.bat`**。
   - 提示选择安装目录时直接回车使用默认 `%LOCALAPPDATA%\GeminiBridge`（或输入你喜欢的路径，如 `D:\GeminiBridge`）。
   - **注意**：安装到最后一步提示「加载浏览器扩展并粘贴 32 位扩展 ID」时，如果你**只用 Gemini 桌面端、不用网页版**，直接按回车跳过或关闭窗口即可，不影响桌面端使用。
3. 双击桌面生成的 **`启动 Gemini Bridge.bat`**。
   - 保持这个黑色后端服务窗口运行（最小化即可）。
   - 启动成功后，你的固定 MCP 地址 `https://<机器名>.<tailnet>.ts.net/mcp` 会自动复制到剪贴板。

---

### 第三步：在 Gemini 中接入自定义连接器并完成首次配对

官方 Gemini 桌面端与网页端共享同一账号下的 MCP 连接器配置，**只需绑定配对一次，两端立即生效**：

1. 打开 [Gemini Apps / Connectors 设置页](https://gemini.google.com/apps)（登录与你 Gemini 桌面端相同的 Google 账号）。
2. 点击 **`+ Custom`** 添加自定义连接器：
   - **名称（Name）**：填 `Gemini Bridge`（如果你改成别的名称，记得稍后在桌面灵动岛的 `⚙` 设置里把连接器名称改成一样的）。
   - **地址（URL）**：直接粘贴第二步自动复制的 `https://.../mcp`。
3. 保存后会跳转到本机 OAuth 授权确认页，页面上会显示一个 **48 位配对码**：
   - 双击 Gemini Bridge 安装目录（或整合包目录）里的 **`配对与修复.bat`**，选择配对确认，把 48 位配对码粘贴进去回车，即可完成本机授权。
4. 回到 **Google Gemini 桌面端**，在输入框里输入 `@Gemini Bridge` 能看到工具出现，即表示 MCP 服务已彻底打通。

---

### 第四步：下载并启动桌面灵动岛

1. 前往本仓库 [Releases 页面](https://github.com/SDAS123F/Gemini-Bridge-Desktop/releases/latest) 下载最新的 `Gemini-Bridge-Desktop-*.zip` 并解压到任意英文或中文目录（也可以直接 `git clone https://github.com/SDAS123F/Gemini-Bridge-Desktop.git`）。
2. 双击目录里的 **`启动桌面灵动岛.bat`**（无黑框后台静默运行，零额外依赖，自动复用第二步安装好的 Python 环境）。
3. 切回官方 **Gemini 桌面端窗口**，灵动岛会自动贴合在窗口底部正中，右下角系统托盘也会出现常驻图标。

> **小提示**：日常使用只需保证两件事开启即可——① `启动 Gemini Bridge.bat` 后端窗口在运行，② `启动桌面灵动岛.bat` 已启动。

---

### 已有网页端老用户 10 秒快速接入

如果你之前已经装过并正在使用网页端 [Gemini Bridge Plus](https://github.com/SDAS123F/Gemini-Bridge)：

1. **无需重新配置 Tailscale、无需重新安装后端、无需重新配对连接器**。
2. 直接下载解压本仓库（或 `git clone`），双击 **`启动桌面灵动岛.bat`** 即可直接贴合 `Gemini.exe` 使用。
3. 你原本在网页端保存的所有记忆库与检查点会自动同步显示在桌面灵动岛里。

---

## 日常操作与快捷键

| 操作 / 快捷键 | 作用 |
| :--- | :--- |
| 点击 **`⚡ 贴 @`** 或全局按下 **`Alt + Shift + G`** | 自动聚焦 `Gemini.exe` 输入框并直接写入 `@Gemini Bridge `（**不改动系统剪贴板**，绝不自动回车） |
| 点击 **`自动@`** / **`✓ 自动@`** | 切换当前对话的自动续挂 `@Gemini Bridge`（发完消息或聚焦空输入框自动补上，可在 `⚙` 设置里切为所有对话生效） |
| 按住左侧圆点 / 状态名拖动 | 自由微调灵动岛在 Gemini 窗口内的相对位置 |
| 双击左侧圆点 / 状态名 | 一键居中归位到窗口默认停靠点 |
| 点击 **`贴底` / `贴顶`** | 在窗口底部与顶部之间瞬间切换停靠 |
| 点击 **`● 12K · 5%`** | 展开上下文窗口与压缩中心（切换 `128K / 256K / 1M`、`/compact` 存档、三大记忆选择器） |
| 点击 **`🧠 记忆 N`** | 展开快速可视化记忆抽屉（搜索 / 记忆 / 快照 / 项目包 / 点「管理台」打开双栏大窗） |
| 点击 **`权限`** / **`⚡全自动`** | 调整项目细粒度权限，或一键开关本机完全自动审批模式 |
| 点击 **`—`** 或右键托盘图标 | 最小化到 Windows 系统托盘 / 重新显示 / 退出 |

可选命令行参数（进阶用法）：
```powershell
python -m bridge_desktop                  # 默认随动贴合模式
python -m bridge_desktop --floating       # 以全局置顶悬浮模式启动
python -m bridge_desktop --state-dir D:\GeminiBridge  # 指定自定义后端状态目录
```

---

## 目录与数据位置

- **桌面灵动岛独立配置**：`%LOCALAPPDATA%\GeminiBridgeDesktop\config.json`（与网页端扩展完全隔离，互不污染）
- **共用本机记忆库**：默认 `%USERPROFILE%\.gemini\bridge_memory`（支持在抽屉里可视化自定义目录）
- **共用检查点目录**：默认 `%USERPROFILE%\.gemini\bridge_checkpoints`
- **共用后端状态与审批队列**：默认 `%LOCALAPPDATA%\GeminiBridge\control.sqlite3`

---

## 安全边界与使用须知

1. **为什么对 Google 账号与桌面端客户端几乎零风控**：
   - **零篡改、零注入**：绝不修改 `Gemini.exe` 安装目录里的任何文件，不解包 `app.asar`，不使用 DLL 注入、`WriteProcessMemory` 或 `--remote-debugging-port`。
   - **只读进程名识别**：程序调用 `OpenProcess` 仅申请最低只读权限 `PROCESS_QUERY_LIMITED_INFORMATION`，只用来识别前台窗口是否为 `Gemini.exe` 以决定灵动岛贴靠位置。
   - **只写入、不自动发送**：短前缀 `⚡ 贴 @` 与自动续挂直接走标准 `SendInput(KEYEVENTF_UNICODE)` 不碰剪贴板，长记忆包走官方内置快捷键（`Shift+Esc` / `Ctrl+Shift+O` / `Ctrl+V`）；状态感知仅通过 Windows 标准只读 UI Automation 接口读取空框与生成状态，绝不自动点官方权限按钮，代码里**绝不发送回车键**，完全由你确认后手动发送。
   - **纯本地优先、极简联网**：桌面灵动岛不上传任何聊天内容、剪贴板或记忆数据；除在用户开启「自动检查更新」时仅向 GitHub Releases 查询 `SDAS123F/Gemini-Bridge-Desktop` 的最新版本号（可在设置里随时关闭）外，不发起其他外网请求。
2. **开启「⚡ 完全自动审批模式」的本机风险提示**：
   - 「完全自动审批」只发生在你本机的 Gemini Bridge 审批队列中，不会触碰谷歌官方弹窗，对账号无影响。
   - 但开启后 AI 读写文件或执行终端命令将不再弹窗询问。建议**仅在自己熟悉、有 Git 版本控制或备份的工作区开启**；处理外部陌生文档或大范围删文件前，点击顶栏 `⚡全自动` 即可 1 秒切回「恢复询问」。
3. **免责声明**：本工具按 [MIT License](LICENSE) 按现状（AS-IS）提供。因违反目标平台服务条款、误授权、暴露个人端点或模型输出错误导致的账号限制、数据丢失或其他损失，需由使用者自行承担。

---

## 常见问题

- **官方 Gemini 桌面端不开代理软件 TUN 模式时，卡在登录授权界面怎么办？**
  - 官方 `Gemini.exe` 底层负责 OAuth 鉴权的原生网络模块默认忽略系统代理。在 `%LOCALAPPDATA%\Google\Gemini\Config\sys_preferences.json` 中写入：
    ```json
    {
      "EnableProxyResolver": true
    }
    ```
    然后把后台所有 `Gemini.exe` 和 `GeminiAppLauncher.exe` 进程彻底退出后重新启动，即可正常走系统代理完成登录。

---

## 本地测试

在仓库根目录执行：

```powershell
python -m unittest discover -s tests -p "test_*.py" -v
```

---

## License 与致谢

[MIT License](LICENSE)

- 原始底层 MCP 桥接架构与控制协议版权归 [Sword-New-New/Gemini-Bridge](https://github.com/Sword-New-New/Gemini-Bridge) 所有，特此感谢原作者的开源贡献。
- 网页端增强版 [SDAS123F/Gemini-Bridge](https://github.com/SDAS123F/Gemini-Bridge) 与本独立桌面端伴侣 `SDAS123F/Gemini-Bridge-Desktop` 版权归 SDAS123F 所有。
