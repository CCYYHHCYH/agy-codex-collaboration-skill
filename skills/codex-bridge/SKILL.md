---
name: codex-bridge
description: >-
  Delegate tasks to and exchange multi-turn messages with a local OpenAI Codex
  Desktop session from Antigravity without polling, sleep, or third-party
  dependencies. Use this skill when the user asks Antigravity to direct Codex,
  send instructions to a Codex Thread ID, collaborate with an open Codex
  Desktop conversation, or run asynchronous Gemini-to-Codex workflows on Windows
  or macOS.
---

# Codex Bridge (Antigravity <-> Codex Desktop)

Send instructions to an existing **Local** OpenAI Codex session via `codex queue`
and receive the final reply automatically via native OS kernel file events
(Windows `ReadDirectoryChangesW` / macOS `kqueue`) + Antigravity's
background-task wakeup.

All helper commands live in [codex_bridge.py](./scripts/codex_bridge.py) (Python
3 standard library only; automatically locates a `codex` binary that supports
`queue` on Windows Store installs, macOS `Codex.app`, or `PATH`).

> **Sandbox note**: Accessing `~/.codex/sessions` and running the bundled
> `codex` binary outside the current workspace requires `BypassSandbox: true` on
> `run_command`.

Let `BRIDGE` point to this skill's helper script (for a global install,
`"$HOME/.gemini/config/skills/codex-bridge/scripts/codex_bridge.py"` works in
both Windows PowerShell and macOS bash/zsh; for a workspace install, use
`".agents/skills/codex-bridge/scripts/codex_bridge.py"`).

## Workflow

### 1. Identify the Target Local Codex Thread

- Ask the user to open (or create) a **Local** session in Codex Desktop (not a
  Cloud/ChatGPT session) and share its Thread ID (local IDs are UUIDv7, e.g.
  `01a2...`).
- Or, if the user asks to attach to their most recent local session, list recent
  threads:

```bash
python "$HOME/.gemini/config/skills/codex-bridge/scripts/codex_bridge.py" list --limit 8
```

### 2. Locate the Rollout File and Current EOF Offset

Always capture `rollout_path` and `size` **before** queuing a message to avoid
race conditions:

```bash
python "$HOME/.gemini/config/skills/codex-bridge/scripts/codex_bridge.py" find --thread <THREAD_ID>
```

This prints JSON containing `rollout_path`, `size`, and the resolved
`codex_exe`. If `status` is `not_found`, confirm the user opened a **Local**
session rather than a Cloud session.

### 3. Start Event Watcher (Background) and Queue Instruction

Launch both in the same turn (watcher first with `WaitMsBeforeAsync: 500` so it
backgrounds immediately, plus `NotificationTimeoutSeconds` matching your task
horizon):

1. **Background watcher** (`run_command`, `BypassSandbox: true`,
   `WaitMsBeforeAsync: 500`, `NotificationTimeoutSeconds: 180`):

```bash
python "$HOME/.gemini/config/skills/codex-bridge/scripts/codex_bridge.py" watch --thread <THREAD_ID> --path "<ROLLOUT_PATH>" --offset <SIZE> --timeout 300
```

2. **Enqueue message** (`run_command`, `BypassSandbox: true`,
   `WaitMsBeforeAsync: 10000`):

```bash
python "$HOME/.gemini/config/skills/codex-bridge/scripts/codex_bridge.py" queue --thread <THREAD_ID> --message "<INSTRUCTION>"
```

For multi-line or quote-heavy prompts, write the prompt to a temporary UTF-8
file and pass `--message-file "<PROMPT_FILE>"` instead of `--message`.

### 4. Wait Reactively (No Polling, No `sleep`)

After `queue` exits with code `0`, **stop calling tools and end the turn**.
When Codex completes its turn and appends `task_complete` to the rollout JSONL:

1. `codex_bridge.py watch` wakes immediately via native kernel events
   (`ReadDirectoryChangesW` on Windows, `kqueue` on macOS).
2. It prints a single JSON object containing `reply`, `error`, `turn_id`,
   `duration_ms`, and `end_offset`, then exits with code `0`.
3. Antigravity automatically wakes the conversation with that output.

### 5. Continue Multi-Turn Exchanges

For follow-up turns on the same thread, reuse the previous `end_offset` as the
next `--offset` (or run `find` again if the user manually interacted with Codex
Desktop in between).

## Headless Fallback (Unloaded Session)

When the target thread is open in Codex Desktop, plain `queue` is consumed
automatically and updates live in the Codex UI.

If a thread is **not** currently loaded in Codex Desktop, `codex queue` only
persists the message into `queue_1.sqlite` without executing it (and Microsoft
Store builds do not support `codex app-server daemon start`). In that case:

1. Start a temporary localhost `app-server` (`run_command`,
   `BypassSandbox: true`, `IsDaemon: true`, `WaitMsBeforeAsync: 2000`):
   ```bash
   "<CODEX_EXE>" app-server --listen ws://127.0.0.1:18765
   ```
   *(In Windows PowerShell, prefix with `&`.)*
2. Pass `--remote ws://127.0.0.1:18765 --resume` to `codex_bridge.py queue`.
3. Kill the temporary `app-server` background task with `manage_task` once done.

## Troubleshooting

- **`not_found` on `find`**: Confirm the user is in **Local** mode in Codex
  Desktop (Cloud/ChatGPT UUIDs do not create `~/.codex/sessions/**/rollout-*.jsonl`).
- **Wrong `codex` version**: Never point to legacy `~/.codex/.sandbox-bin/codex.exe`
  (lacks `queue`). Let `codex_bridge.py` auto-discover the newest desktop/CLI
  binary or override via `CODEX_BIN`.
- **Watcher `timeout` with growing `end_offset`**: Codex may still be running a
  long task or waiting on a manual approval prompt in Codex Desktop. Check with
  the user or re-attach `watch` from `end_offset`.
- **Error replies**: Always inspect `error` in the JSON returned by `watch`; if
  `reply` is `null`, surface `error` directly.
