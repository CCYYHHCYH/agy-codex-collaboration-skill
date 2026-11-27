# agy-codex-collaboration-skill

[English README](./README.md)

一个轻量、零依赖的 **Antigravity Skill**，让 Antigravity（Gemini）直接指挥并与正在运行的 **OpenAI Codex Desktop** 会话实时协作——**零轮询、无 `sleep()`、无需 MCP Server、不直接读写 SQLite**。

## 核心特性

- **直连活着的 Codex 桌面端会话**：通过 `codex queue` 把指令投递到你打开的 **Local（本地）** Codex 会话里；你可以在 Codex 桌面端实时围观每一条指令与回复，并随时手动插话接管。
- **跨平台原生内核事件监听（Windows & macOS）**：
  - **Windows**：Win32 `ReadDirectoryChangesW`（`ctypes` 重叠 I/O + `WaitForSingleObject`）
  - **macOS / BSD**：原生 `select.kqueue()`（`KQ_FILTER_VNODE`）
- **Antigravity 后台任务自动唤醒**：监听脚本以后台任务挂起，Codex 完成本轮并写入 `task_complete` 后立即输出结构化 JSON 并退出，系统自动唤醒 Antigravity 接收结果。
- **零第三方依赖**：纯 Python 3 标准库实现，无需 `pip install`。
- **自动发现新版 `codex` 可执行文件**：Windows 通过 AppModel 注册表（`winreg`）自动追踪 Microsoft Store 版 Codex 的最新安装路径（不列举受限的 `WindowsApps` 目录，升级不失效，自动避开旧版 `.sandbox-bin\codex.exe`）；macOS 自动探测 `Codex.app` 与 `PATH`（也支持环境变量 `CODEX_BIN` 覆盖）。
- **多 rollout 分片感知**：自动按修改时间定位同会话最新 `rollout-*.jsonl`，并在监听期间自动跟随同日新分片切换。

## 工作原理

```text
Antigravity (Gemini)
  │
  ├── 1. find   ──► 定位 rollout-*.jsonl 与当前末尾字节偏移
  ├── 2. watch  ──► 以后台任务阻塞等待内核文件事件
  │                  （Windows ReadDirectoryChangesW / macOS kqueue）
  ├── 3. queue  ──► `codex queue --thread <ID> --message "..."`
  │                  └─► 已打开的 Codex 桌面端会话实时执行并刷新界面
  └── 4. wakeup ◄── Codex 写入 `task_complete` 到 rollout JSONL
                     └─► 监听脚本输出 JSON 回复并退出
                     └─► Antigravity 自动唤醒并拿到结果继续下一步
```

## 环境要求

- **Antigravity**（IDE 或桌面端）
- 支持 `codex queue` 的 **OpenAI Codex Desktop** 或 **Codex CLI**
- **Python 3.10+**（仅使用标准库）
- **Windows** 或 **macOS**

## 安装方式

### 方式一：全局 Skill（推荐，所有工作区通用）

将 `skills/codex-bridge` 复制到 `~/.gemini/config/skills/`：

**Windows (PowerShell)：**
```powershell
New-Item -ItemType Directory -Force "$HOME\.gemini\config\skills" | Out-Null
Copy-Item -Recurse -Force ".\skills\codex-bridge" "$HOME\.gemini\config\skills\codex-bridge"
```

**macOS：**
```bash
mkdir -p "$HOME/.gemini/config/skills"
cp -R ./skills/codex-bridge "$HOME/.gemini/config/skills/codex-bridge"
```

### 方式二：项目级 Skill

将 `skills/codex-bridge` 复制到 `<你的项目>/.agents/skills/codex-bridge`。

## 快速上手

1. 在 **Codex 桌面端**新建或打开一个 **Local（本地）** 模式会话（注意不要选云端模式）。
2. 让 Codex 报告当前会话的 Thread ID（或者直接让 Antigravity 用 `list` 查最近的本地会话）。
3. 在 **Antigravity** 中直接下达任务，例如：
   > 连接 Codex 会话 `<THREAD_ID>`，让它审查 `src/app.py` 并把问题列表回报给我。
4. Antigravity 会自动加载 `codex-bridge`，后台挂起监听并向桌面端入队指令，等待 Codex 完成后自动唤醒汇报结果。

## 脚本子命令（`codex_bridge.py`）

```bash
# 列出最近的本地 Codex 会话
python skills/codex-bridge/scripts/codex_bridge.py list --limit 8

# 定位 rollout 日志、当前 EOF 偏移量及自动发现的 codex 路径
python skills/codex-bridge/scripts/codex_bridge.py find --thread <THREAD_ID>

# 向指定会话入队指令（多行长提示词可用 --message-file）
python skills/codex-bridge/scripts/codex_bridge.py queue --thread <THREAD_ID> --message "你的指令"

# 零轮询阻塞监听本轮完成事件并输出 JSON
python skills/codex-bridge/scripts/codex_bridge.py watch --thread <THREAD_ID> --offset <SIZE> --timeout 300
```

## 注意事项与排查

- **必须使用 Local 模式**：云端 / ChatGPT 会话不会在本地生成 `~/.codex/sessions/**/rollout-*.jsonl`。本地会话 ID 通常为 UUIDv7（如 `01a2...` 开头）。
- **终端沙箱权限**：由于 `~/.codex/sessions` 和 `codex` 程序目录位于工作区之外，Antigravity 运行该脚本时需要申请在沙箱外执行。
- **未在界面打开的会话（无头兜底）**：若目标会话当前未加载在 Codex 桌面端中，可临时启动 `codex app-server --listen ws://127.0.0.1:18765`，并在 `queue` 时传入 `--remote ws://127.0.0.1:18765 --resume`。

## 社区交流

本项目也在 [LINUX DO](https://linux.do/) 社区分享与交流，欢迎反馈与讨论。

## 开源协议

[MIT](./LICENSE)
