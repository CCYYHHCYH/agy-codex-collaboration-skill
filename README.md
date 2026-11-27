# agy-codex-collaboration-skill

[中文文档](./README_ZH.md)

A lightweight, zero-dependency **Antigravity Skill** that lets Antigravity (Gemini) directly delegate tasks to and collaborate with a live **OpenAI Codex Desktop** session — with **zero polling**, **zero `sleep()`**, **no MCP server**, and **no direct SQLite writes**.

## Highlights

- **Live Codex Desktop collaboration**: Messages are sent via `codex queue` straight into your open **Local** Codex Desktop thread. You can watch every instruction and reply live in the Codex UI and step in manually at any time.
- **Native OS event watching (Windows & macOS)**:
  - **Windows**: Win32 `ReadDirectoryChangesW` (overlapped I/O + `WaitForSingleObject` via `ctypes`)
  - **macOS / BSD**: Native `select.kqueue()` (`KQ_FILTER_VNODE`)
- **Reactive wakeup in Antigravity**: Runs the watcher as an Antigravity background task; once Codex writes `task_complete` to its `rollout-*.jsonl` log, the watcher outputs clean JSON and exits, automatically waking Antigravity.
- **Zero external dependencies**: Pure Python 3 standard library.
- **Smart binary discovery**: Automatically finds the newest `codex` binary supporting `queue` — including Microsoft Store Codex Desktop installs (via Windows AppModel registry, surviving app updates without listing restricted `WindowsApps`), macOS `Codex.app`, or `PATH` (or override via `CODEX_BIN`).
- **Rollout shard-aware**: Automatically resolves the latest `rollout-*.jsonl` file for multi-shard threads and tracks in-session rotations.

## How It Works

```text
Antigravity (Gemini)
  │
  ├── 1. find   ──► Locate rollout-*.jsonl & current EOF byte offset
  ├── 2. watch  ──► Background task blocked on OS kernel event
  │                  (Win32 ReadDirectoryChangesW / macOS kqueue)
  ├── 3. queue  ──► `codex queue --thread <ID> --message "..."`
  │                  └─► Open Codex Desktop session runs & shows live UI
  └── 4. wakeup ◄── Codex writes `task_complete` to rollout JSONL
                     └─► Watcher prints JSON reply & exits
                     └─► Antigravity wakes automatically with the reply
```

## Requirements

- **Antigravity** (IDE or Desktop)
- **OpenAI Codex Desktop** or **Codex CLI** with `codex queue` support
- **Python 3.10+** (standard library only; no `pip install` needed)
- **Windows** or **macOS**

## Installation

### Option A: Global Skill (recommended — works across all workspaces)

Copy `skills/codex-bridge` into `~/.gemini/config/skills/`:

**Windows (PowerShell):**
```powershell
New-Item -ItemType Directory -Force "$HOME\.gemini\config\skills" | Out-Null
Copy-Item -Recurse -Force ".\skills\codex-bridge" "$HOME\.gemini\config\skills\codex-bridge"
```

**macOS:**
```bash
mkdir -p "$HOME/.gemini/config/skills"
cp -R ./skills/codex-bridge "$HOME/.gemini/config/skills/codex-bridge"
```

### Option B: Workspace-Local Skill

Copy `skills/codex-bridge` into `<your-project>/.agents/skills/codex-bridge`.

## Quick Start

1. Open **Codex Desktop** and create (or open) a **Local** session (not Cloud mode).
2. Ask Codex for its current Thread ID (or let Antigravity discover your latest local thread via `list`).
3. In **Antigravity**, tell the agent something like:
   > Connect to Codex thread `<THREAD_ID>` and ask it to review `src/app.py` and report any bugs.
4. Antigravity will automatically load `codex-bridge`, attach the event watcher, queue your instruction into the live Codex session, and resume with Codex's final reply once finished.

## CLI Reference (`codex_bridge.py`)

```bash
# List recent local Codex threads
python skills/codex-bridge/scripts/codex_bridge.py list --limit 8

# Locate rollout JSONL, current EOF offset, and resolved codex binary
python skills/codex-bridge/scripts/codex_bridge.py find --thread <THREAD_ID>

# Queue a message (supports --message-file for multi-line prompts)
python skills/codex-bridge/scripts/codex_bridge.py queue --thread <THREAD_ID> --message "Your prompt"

# Watch for the next turn completion (blocks via kernel events, prints JSON)
python skills/codex-bridge/scripts/codex_bridge.py watch --thread <THREAD_ID> --offset <SIZE> --timeout 300
```

## Notes & Troubleshooting

- **Local mode only**: Cloud/ChatGPT sessions do not write local `~/.codex/sessions/**/rollout-*.jsonl` files. Make sure the target thread in Codex Desktop is in **Local** mode (UUIDv7, e.g., `01a2...`).
- **Sandbox permissions**: Because `~/.codex/sessions` and the bundled `codex` binary live outside your project workspace, Antigravity will ask to run `codex_bridge.py` outside the sandbox.
- **Unloaded threads (headless fallback)**: If the target thread is not currently open in Codex Desktop, start a temporary local `codex app-server --listen ws://127.0.0.1:18765` and pass `--remote ws://127.0.0.1:18765 --resume` to `queue`.

## Community

Discussion, feedback, and updates are also shared on [LINUX DO](https://linux.do/).

## License

[MIT](./LICENSE)
