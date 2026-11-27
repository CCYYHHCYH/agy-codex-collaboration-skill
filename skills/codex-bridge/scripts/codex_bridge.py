"""Cross-platform bridge helper for Antigravity <-> local OpenAI Codex Desktop.

Subcommands:
  list   List recent local Codex threads from ~/.codex/sessions.
  find   Resolve rollout JSONL path, current EOF byte offset, and codex binary.
  queue  Send a message to a Codex thread via `codex queue`.
  watch  Zero-polling, zero-sleep watcher for Codex turn completion:
         - Windows: Win32 ReadDirectoryChangesW (overlapped I/O + WaitForSingleObject)
         - macOS/BSD: native select.kqueue() (KQ_FILTER_VNODE)
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
from pathlib import Path
import select
import shutil
import struct
import subprocess
import sys
import time


if sys.platform == "win32":
    from ctypes import wintypes

    # Win32 constants for ReadDirectoryChangesW
    FILE_LIST_DIRECTORY = 0x0001
    FILE_SHARE_READ = 0x00000001
    FILE_SHARE_WRITE = 0x00000002
    FILE_SHARE_DELETE = 0x00000004
    OPEN_EXISTING = 3
    FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    FILE_FLAG_OVERLAPPED = 0x40000000

    FILE_NOTIFY_CHANGE_FILE_NAME = 0x00000001
    FILE_NOTIFY_CHANGE_SIZE = 0x00000008
    FILE_NOTIFY_CHANGE_LAST_WRITE = 0x00000010

    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    ERROR_IO_PENDING = 997
    WAIT_OBJECT_0 = 0x00000000
    WAIT_TIMEOUT = 0x00000102
    INFINITE = 0xFFFFFFFF

    class OVERLAPPED(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_void_p),
            ("InternalHigh", ctypes.c_void_p),
            ("Offset", wintypes.DWORD),
            ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        ]


def _load_kernel32():
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    k32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    k32.CreateFileW.restype = wintypes.HANDLE

    k32.CreateEventW.argtypes = [
        ctypes.c_void_p,
        wintypes.BOOL,
        wintypes.BOOL,
        wintypes.LPCWSTR,
    ]
    k32.CreateEventW.restype = wintypes.HANDLE

    k32.ResetEvent.argtypes = [wintypes.HANDLE]
    k32.ResetEvent.restype = wintypes.BOOL

    k32.ReadDirectoryChangesW.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(OVERLAPPED),
        ctypes.c_void_p,
    ]
    k32.ReadDirectoryChangesW.restype = wintypes.BOOL

    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.WaitForSingleObject.restype = wintypes.DWORD

    k32.GetOverlappedResult.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(OVERLAPPED),
        ctypes.POINTER(wintypes.DWORD),
        wintypes.BOOL,
    ]
    k32.GetOverlappedResult.restype = wintypes.BOOL

    k32.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.POINTER(OVERLAPPED)]
    k32.CancelIoEx.restype = wintypes.BOOL

    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    return k32


def default_sessions_dir() -> Path:
    codex_home = os.environ.get("CODEX_HOME")
    if codex_home:
        return Path(codex_home) / "sessions"
    return Path.home() / ".codex" / "sessions"


def _supports_queue(exe: Path) -> bool:
    try:
        proc = subprocess.run(
            [str(exe), "queue", "--help"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
        return proc.returncode == 0
    except Exception:
        return False


def _find_store_codex_exes() -> list[Path]:
    found: list[Path] = []
    if sys.platform != "win32":
        return found

    # Fast path: Windows AppModel package registry (avoids listing restricted WindowsApps dir)
    try:
        import winreg

        reg_path = (
            r"Software\Classes\Local Settings\Software\Microsoft\Windows"
            r"\CurrentVersion\AppModel\Repository\Packages"
        )
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, reg_path) as key:
            idx = 0
            while True:
                try:
                    sub_name = winreg.EnumKey(key, idx)
                    idx += 1
                except OSError:
                    break
                if not sub_name.lower().startswith("openai.codex_"):
                    continue
                try:
                    with winreg.OpenKey(key, sub_name) as sub_key:
                        root, _ = winreg.QueryValueEx(sub_key, "PackageRootFolder")
                    exe = Path(root) / "app" / "resources" / "codex.exe"
                    if exe.is_file():
                        found.append(exe)
                except OSError:
                    continue
    except Exception:
        pass

    # Fallback: Get-AppxPackage
    if not found:
        try:
            proc = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "(Get-AppxPackage -Name 'OpenAI.Codex' | Select-Object -ExpandProperty InstallLocation)",
                ],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    loc = line.strip()
                    if loc:
                        exe = Path(loc) / "app" / "resources" / "codex.exe"
                        if exe.is_file():
                            found.append(exe)
        except Exception:
            pass

    found.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return found


def _find_macos_codex_bins() -> list[Path]:
    if sys.platform != "darwin":
        return []
    candidates = [
        Path("/Applications/Codex.app/Contents/Resources/codex"),
        Path("/Applications/Codex.app/Contents/Resources/bin/codex"),
        Path.home() / "Applications/Codex.app/Contents/Resources/codex",
        Path.home() / "Applications/Codex.app/Contents/Resources/bin/codex",
    ]
    return [p for p in candidates if p.is_file()]


def find_codex_exe(explicit: str | None = None, verify_queue: bool = False) -> Path | None:
    candidates: list[Path] = []

    if explicit:
        candidates.append(Path(explicit))

    env_bin = os.environ.get("CODEX_BIN")
    if env_bin:
        candidates.append(Path(env_bin))

    if sys.platform == "win32":
        candidates.extend(_find_store_codex_exes())
    elif sys.platform == "darwin":
        candidates.extend(_find_macos_codex_bins())

    which_bin = shutil.which("codex")
    if which_bin:
        candidates.append(Path(which_bin))

    seen: set[str] = set()
    unique: list[Path] = []
    for cand in candidates:
        key = str(cand).lower() if sys.platform == "win32" else str(cand)
        if key not in seen and cand.is_file():
            seen.add(key)
            unique.append(cand)

    if not unique:
        return None

    if not verify_queue:
        return unique[0]

    for cand in unique:
        if _supports_queue(cand):
            return cand
    return None


def read_session_meta(path: Path) -> dict | None:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            first_line = f.readline()
        if not first_line:
            return None
        obj = json.loads(first_line)
        if obj.get("type") == "session_meta" and isinstance(obj.get("payload"), dict):
            return obj["payload"]
    except Exception:
        return None
    return None


def find_rollout_for_thread(sessions_dir: Path, thread_id: str) -> Path | None:
    if not sessions_dir.exists():
        return None

    # Fast path: filename includes thread UUID; newest mtime wins when rotated
    fast_candidates = list(sessions_dir.rglob(f"rollout-*{thread_id}*.jsonl"))
    fast_candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    for cand in fast_candidates:
        meta = read_session_meta(cand)
        if meta and (meta.get("id") == thread_id or meta.get("session_id") == thread_id):
            return cand

    # Fallback: scan all rollout files newest-first
    all_files = list(sessions_dir.rglob("rollout-*.jsonl"))
    all_files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    for cand in all_files:
        meta = read_session_meta(cand)
        if meta and (meta.get("id") == thread_id or meta.get("session_id") == thread_id):
            return cand
    return None


def list_recent_threads(sessions_dir: Path, limit: int) -> list[dict]:
    if not sessions_dir.exists():
        return []
    files = list(sessions_dir.rglob("rollout-*.jsonl"))
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)

    seen_ids: set[str] = set()
    items: list[dict] = []
    for path in files:
        meta = read_session_meta(path)
        if not meta:
            continue
        tid = meta.get("id") or meta.get("session_id")
        if not tid or tid in seen_ids:
            continue
        seen_ids.add(tid)
        st = path.stat()
        items.append(
            {
                "thread_id": tid,
                "originator": meta.get("originator"),
                "source": meta.get("source"),
                "cwd": meta.get("cwd"),
                "rollout_path": str(path),
                "size": st.st_size,
                "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
            }
        )
        if len(items) >= limit:
            break
    return items


def extract_message_text(payload: dict) -> str | None:
    content = payload.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                text = item.get("text") or item.get("output_text")
                if isinstance(text, str):
                    parts.append(text)
        if parts:
            return "\n".join(parts)
    return None


class IncrementalParser:
    def __init__(self, thread_id: str, path: Path, offset: int) -> None:
        self.thread_id = thread_id
        self.path = path
        self.offset = offset
        self.buffer = b""
        self.last_final_answer: str | None = None

    def switch_path(self, new_path: Path) -> None:
        self.path = new_path
        self.offset = 0
        self.buffer = b""

    def consume_available(self) -> dict | None:
        try:
            size = self.path.stat().st_size
        except FileNotFoundError:
            return None

        if size <= self.offset:
            return None

        with self.path.open("rb") as f:
            f.seek(self.offset)
            chunk = f.read(size - self.offset)
            self.offset += len(chunk)

        if not chunk:
            return None

        self.buffer += chunk
        while b"\n" in self.buffer:
            raw_line, self.buffer = self.buffer.split(b"\n", 1)
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue

            ev_type = event.get("type")
            payload = event.get("payload")
            if not isinstance(payload, dict):
                continue

            if (
                ev_type == "response_item"
                and payload.get("type") == "message"
                and payload.get("role") == "assistant"
                and payload.get("phase") == "final_answer"
            ):
                text = extract_message_text(payload)
                if text is not None:
                    self.last_final_answer = text

            if ev_type == "event_msg" and payload.get("type") in (
                "task_complete",
                "turn_complete",
                "turn/completed",
            ):
                reply = payload.get("last_agent_message")
                if reply is None:
                    reply = self.last_final_answer
                return {
                    "status": "completed",
                    "thread_id": self.thread_id,
                    "rollout_path": str(self.path),
                    "event": payload.get("type"),
                    "turn_id": payload.get("turn_id"),
                    "reply": reply,
                    "error": payload.get("error"),
                    "duration_ms": payload.get("duration_ms"),
                    "timestamp": event.get("timestamp"),
                    "end_offset": self.offset,
                }

        return None


def _find_rotated_shard(watch_dir: Path, thread_id: str, current_path: Path) -> Path | None:
    candidates = [
        p
        for p in watch_dir.glob(f"rollout-*{thread_id}*.jsonl")
        if p.resolve() != current_path.resolve() and p.is_file()
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    current_mtime = current_path.stat().st_mtime if current_path.exists() else 0.0
    for cand in candidates:
        if cand.stat().st_mtime >= current_mtime:
            meta = read_session_meta(cand)
            if meta and (meta.get("id") == thread_id or meta.get("session_id") == thread_id):
                return cand
    return None


def parse_notify_filenames(buf: bytes, num_bytes: int) -> list[str]:
    names: list[str] = []
    pos = 0
    while pos + 12 <= num_bytes:
        next_offset, _action, name_len = struct.unpack_from("<III", buf, pos)
        name_start = pos + 12
        name_end = name_start + name_len
        if name_end <= num_bytes:
            names.append(buf[name_start:name_end].decode("utf-16-le", errors="replace"))
        if next_offset == 0:
            break
        pos += next_offset
    return names


def watch_rollout_windows(
    thread_id: str,
    path: Path,
    offset: int,
    timeout_sec: float,
) -> dict:
    kernel32 = _load_kernel32()
    parser = IncrementalParser(thread_id=thread_id, path=path, offset=offset)

    already = parser.consume_available()
    if already is not None:
        return already

    watch_dir = path.parent
    dir_handle = kernel32.CreateFileW(
        str(watch_dir),
        FILE_LIST_DIRECTORY,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        None,
        OPEN_EXISTING,
        FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OVERLAPPED,
        None,
    )
    if dir_handle == INVALID_HANDLE_VALUE or not dir_handle:
        raise OSError(
            f"CreateFileW failed for {watch_dir}: WinError {ctypes.get_last_error()}"
        )

    event_handle = kernel32.CreateEventW(None, True, False, None)
    if not event_handle:
        kernel32.CloseHandle(dir_handle)
        raise OSError(f"CreateEventW failed: WinError {ctypes.get_last_error()}")

    buf_size = 65536
    buf = ctypes.create_string_buffer(buf_size)
    notify_filter = (
        FILE_NOTIFY_CHANGE_SIZE
        | FILE_NOTIFY_CHANGE_LAST_WRITE
        | FILE_NOTIFY_CHANGE_FILE_NAME
    )

    deadline = time.monotonic() + timeout_sec if timeout_sec > 0 else None
    tid_lower = thread_id.lower()

    try:
        while True:
            kernel32.ResetEvent(event_handle)
            overlapped = OVERLAPPED()
            overlapped.hEvent = event_handle
            bytes_returned = wintypes.DWORD(0)

            ok = kernel32.ReadDirectoryChangesW(
                dir_handle,
                ctypes.byref(buf),
                buf_size,
                False,
                notify_filter,
                ctypes.byref(bytes_returned),
                ctypes.byref(overlapped),
                None,
            )
            if not ok:
                err = ctypes.get_last_error()
                if err != ERROR_IO_PENDING:
                    raise OSError(f"ReadDirectoryChangesW failed: WinError {err}")

            # Close any gap between previous read and arming the kernel watch
            res = parser.consume_available()
            if res is not None:
                kernel32.CancelIoEx(dir_handle, ctypes.byref(overlapped))
                return res

            if deadline is None:
                wait_ms = INFINITE
            else:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    kernel32.CancelIoEx(dir_handle, ctypes.byref(overlapped))
                    return {
                        "status": "timeout",
                        "thread_id": thread_id,
                        "rollout_path": str(parser.path),
                        "end_offset": parser.offset,
                    }
                wait_ms = max(1, int(remaining * 1000))

            wait_res = kernel32.WaitForSingleObject(event_handle, wait_ms)
            if wait_res == WAIT_TIMEOUT:
                kernel32.CancelIoEx(dir_handle, ctypes.byref(overlapped))
                return {
                    "status": "timeout",
                    "thread_id": thread_id,
                    "rollout_path": str(parser.path),
                    "end_offset": parser.offset,
                }
            if wait_res != WAIT_OBJECT_0:
                kernel32.CancelIoEx(dir_handle, ctypes.byref(overlapped))
                raise OSError(
                    f"WaitForSingleObject returned {wait_res}: WinError {ctypes.get_last_error()}"
                )

            transferred = wintypes.DWORD(0)
            if not kernel32.GetOverlappedResult(
                dir_handle, ctypes.byref(overlapped), ctypes.byref(transferred), False
            ):
                err = ctypes.get_last_error()
                raise OSError(f"GetOverlappedResult failed: WinError {err}")

            changed_files = parse_notify_filenames(buf.raw, transferred.value)
            target_lower = parser.path.name.lower()

            # Follow rollout rotation within the same day folder if a new shard appears
            for name in changed_files:
                nl = name.lower()
                if nl != target_lower and tid_lower in nl and nl.endswith(".jsonl"):
                    rotated = watch_dir / name
                    if rotated.is_file():
                        meta = read_session_meta(rotated)
                        if meta and (
                            meta.get("id") == thread_id
                            or meta.get("session_id") == thread_id
                        ):
                            parser.switch_path(rotated)
                            target_lower = parser.path.name.lower()
                            break

            if any(name.lower() == target_lower for name in changed_files) or not changed_files:
                res = parser.consume_available()
                if res is not None:
                    return res
    finally:
        kernel32.CloseHandle(event_handle)
        kernel32.CloseHandle(dir_handle)


def watch_rollout_kqueue(
    thread_id: str,
    path: Path,
    offset: int,
    timeout_sec: float,
) -> dict:
    parser = IncrementalParser(thread_id=thread_id, path=path, offset=offset)

    already = parser.consume_available()
    if already is not None:
        return already

    watch_dir = path.parent
    open_flags = os.O_RDONLY | getattr(os, "O_EVTONLY", 0)
    file_fd = os.open(str(path), open_flags)
    dir_fd = os.open(str(watch_dir), open_flags)
    kq = select.kqueue()

    file_fflags = (
        select.KQ_NOTE_WRITE
        | select.KQ_NOTE_EXTEND
        | select.KQ_NOTE_RENAME
        | select.KQ_NOTE_DELETE
    )
    ev_flags = select.KQ_EV_ADD | select.KQ_EV_CLEAR

    def register_watches() -> None:
        kq.control(
            [
                select.kevent(
                    file_fd,
                    filter=select.KQ_FILTER_VNODE,
                    flags=ev_flags,
                    fflags=file_fflags,
                ),
                select.kevent(
                    dir_fd,
                    filter=select.KQ_FILTER_VNODE,
                    flags=ev_flags,
                    fflags=select.KQ_NOTE_WRITE,
                ),
            ],
            0,
        )

    deadline = time.monotonic() + timeout_sec if timeout_sec > 0 else None

    try:
        register_watches()

        # Re-check immediately after registering kqueue to close startup gap
        res = parser.consume_available()
        if res is not None:
            return res

        while True:
            if deadline is None:
                wait_sec = None
            else:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return {
                        "status": "timeout",
                        "thread_id": thread_id,
                        "rollout_path": str(parser.path),
                        "end_offset": parser.offset,
                    }
                wait_sec = remaining

            events = kq.control(None, 8, wait_sec)
            if not events:
                return {
                    "status": "timeout",
                    "thread_id": thread_id,
                    "rollout_path": str(parser.path),
                    "end_offset": parser.offset,
                }

            dir_changed = any(ev.ident == dir_fd for ev in events)
            if dir_changed:
                rotated = _find_rotated_shard(watch_dir, thread_id, parser.path)
                if rotated is not None:
                    os.close(file_fd)
                    parser.switch_path(rotated)
                    file_fd = os.open(str(rotated), open_flags)
                    kq.control(
                        [
                            select.kevent(
                                file_fd,
                                filter=select.KQ_FILTER_VNODE,
                                flags=ev_flags,
                                fflags=file_fflags,
                            )
                        ],
                        0,
                    )

            res = parser.consume_available()
            if res is not None:
                return res
    finally:
        kq.close()
        os.close(file_fd)
        os.close(dir_fd)


def cmd_list(args: argparse.Namespace) -> int:
    sessions_dir = Path(args.sessions_dir)
    items = list_recent_threads(sessions_dir, args.limit)
    print(
        json.dumps(
            {
                "status": "ok",
                "sessions_dir": str(sessions_dir),
                "codex_exe": str(find_codex_exe(args.codex_bin) or ""),
                "threads": items,
            },
            ensure_ascii=False,
        )
    )
    return 0


def cmd_find(args: argparse.Namespace) -> int:
    sessions_dir = Path(args.sessions_dir)
    rollout_path = find_rollout_for_thread(sessions_dir, args.thread)
    codex_exe = find_codex_exe(args.codex_bin)
    if rollout_path is None or not rollout_path.exists():
        hint = (
            "No local rollout JSONL found. Ensure the Codex session was created "
            "in Local mode (not Cloud/ChatGPT mode)."
        )
        print(
            json.dumps(
                {
                    "status": "not_found",
                    "thread_id": args.thread,
                    "sessions_dir": str(sessions_dir),
                    "codex_exe": str(codex_exe) if codex_exe else None,
                    "hint": hint,
                },
                ensure_ascii=False,
            )
        )
        return 2

    print(
        json.dumps(
            {
                "status": "found",
                "thread_id": args.thread,
                "rollout_path": str(rollout_path),
                "size": rollout_path.stat().st_size,
                "codex_exe": str(codex_exe) if codex_exe else None,
            },
            ensure_ascii=False,
        )
    )
    return 0


def cmd_queue(args: argparse.Namespace) -> int:
    codex_exe = find_codex_exe(args.codex_bin, verify_queue=True)
    if codex_exe is None:
        print(
            json.dumps(
                {
                    "status": "error",
                    "error": "No codex executable supporting `queue` was found. Set CODEX_BIN or install Codex Desktop.",
                },
                ensure_ascii=False,
            )
        )
        return 2

    if args.message_file:
        message = Path(args.message_file).read_text(encoding="utf-8")
    elif args.message is not None:
        message = args.message
    else:
        print(
            json.dumps(
                {"status": "error", "error": "Provide --message or --message-file."},
                ensure_ascii=False,
            )
        )
        return 2

    cmd = [str(codex_exe), "queue", "--thread", args.thread, "--message", message]
    if args.remote:
        cmd.extend(["--remote", args.remote])
    if args.resume:
        cmd.append("--resume")

    proc = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    out = {
        "status": "queued" if proc.returncode == 0 else "error",
        "returncode": proc.returncode,
        "codex_exe": str(codex_exe),
        "thread_id": args.thread,
        "stdout": proc.stdout.strip(),
        "stderr": proc.stderr.strip(),
    }
    print(json.dumps(out, ensure_ascii=False))
    return proc.returncode


def cmd_watch(args: argparse.Namespace) -> int:
    sessions_dir = Path(args.sessions_dir)
    rollout_path = (
        Path(args.path)
        if args.path
        else find_rollout_for_thread(sessions_dir, args.thread)
    )
    if rollout_path is None or not rollout_path.exists():
        print(
            json.dumps(
                {
                    "status": "not_found",
                    "thread_id": args.thread,
                    "sessions_dir": str(sessions_dir),
                },
                ensure_ascii=False,
            )
        )
        return 2

    start_offset = rollout_path.stat().st_size if args.offset < 0 else args.offset

    if sys.platform == "win32":
        result = watch_rollout_windows(
            thread_id=args.thread,
            path=rollout_path,
            offset=start_offset,
            timeout_sec=args.timeout,
        )
    elif hasattr(select, "kqueue"):
        result = watch_rollout_kqueue(
            thread_id=args.thread,
            path=rollout_path,
            offset=start_offset,
            timeout_sec=args.timeout,
        )
    else:
        print(
            json.dumps(
                {
                    "status": "error",
                    "error": (
                        f"Unsupported OS event backend on {sys.platform}. "
                        "Supported: Windows (ReadDirectoryChangesW) and macOS/BSD (kqueue)."
                    ),
                },
                ensure_ascii=False,
            )
        )
        return 2

    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("status") == "completed" else 1


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Antigravity <-> Codex Desktop bridge helper (Windows & macOS native)."
    )
    sub = ap.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="List recent local Codex threads")
    p_list.add_argument("--sessions-dir", default=str(default_sessions_dir()))
    p_list.add_argument("--codex-bin", default=None)
    p_list.add_argument("--limit", type=int, default=8)
    p_list.set_defaults(func=cmd_list)

    p_find = sub.add_parser("find", help="Find rollout JSONL and current EOF offset")
    p_find.add_argument("--thread", required=True)
    p_find.add_argument("--sessions-dir", default=str(default_sessions_dir()))
    p_find.add_argument("--codex-bin", default=None)
    p_find.set_defaults(func=cmd_find)

    p_queue = sub.add_parser("queue", help="Enqueue a message to a Codex thread")
    p_queue.add_argument("--thread", required=True)
    p_queue.add_argument("--message", default=None)
    p_queue.add_argument("--message-file", default=None)
    p_queue.add_argument("--remote", default=None)
    p_queue.add_argument("--resume", action="store_true")
    p_queue.add_argument("--codex-bin", default=None)
    p_queue.set_defaults(func=cmd_queue)

    p_watch = sub.add_parser("watch", help="Watch rollout JSONL for turn completion")
    p_watch.add_argument("--thread", required=True)
    p_watch.add_argument("--sessions-dir", default=str(default_sessions_dir()))
    p_watch.add_argument("--path", default=None)
    p_watch.add_argument("--offset", type=int, default=-1)
    p_watch.add_argument("--timeout", type=float, default=300.0)
    p_watch.set_defaults(func=cmd_watch)

    return ap


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
