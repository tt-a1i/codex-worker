#!/usr/bin/env python3
"""Unified worker runner: stream clean progress for codex/claude/qoder/kimi/devin/dsh and save reports to out.md."""
from __future__ import annotations

import argparse
import contextlib
import datetime
import html
import json
import math
import os
import pathlib
import queue
import re
import selectors
import shutil
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.request
import uuid

try:
    import tomllib
except ImportError:  # Python 3.9–3.10
    tomllib = None

IS_WIN = os.name == "nt"

TEST_BUILD_RE = re.compile(
    r"\b(vitest|jest|pytest|unittest|ctest|cargo\s+(?:test|check|clippy|build)|go\s+test|"
    r"(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?(?:test|build|check|lint|typecheck)|"
    r"swift\s+(?:build|test)|xcodebuild|tsc\b|run-tests|just\s+(?:t|l|test|check)|make\s+(?:test|check|build))\b"
)
PROGRESS_HINT = "工具调用之间的过渡进度说明必须使用一句简短中文（不带 Markdown 标题或列表）；最终报告语言按用户任务要求。"
CARD_WIDTH = 54
RULE_LINE = "─" * CARD_WIDTH
TOKEN_RE = re.compile(r"[A-Za-z0-9_./:@+-]+| +|[^A-Za-z0-9_./:@+-]")

BACKENDS = ("codex", "claude", "qoder", "kimi", "devin", "dsh")
HOSTS = ("kimi", "zcode", "dsh", "codex", "claude", "gemini", "qwen", "antigravity", "cursor")
SELF_BACKENDS = ("kimi", "dsh", "codex", "claude")
ISOLATED_BACKENDS = ("codex", "claude", "qoder")
AUTH_CONNECTION_RE = re.compile(
    r"\b(?:401|403)\b|unauthorized|authentication|api key|not logged in|reconnecting|"
    r"connection|timed out|timeout|econnrefused|proxy|provider|base_url",
    re.IGNORECASE,
)
CODEX_PROVIDER_KEYS = ("model_provider", "openai_base_url")
TOML_SINGLE_LINE_STRING = r'"(?:[^"\\\n]|\\[^\n])*"' r"|'[^'\n]*'"
TOML_VALUE_TOKEN_RE = re.compile(
    r'"""(?:[^"\\]|\\[\s\S]|"(?!""))*"{3,5}'
    r"|'''[\s\S]*?'{3,5}"
    rf"|{TOML_SINGLE_LINE_STRING}|#[^\n]*|[\[\]{{}}\n\"']"
)
TOML_STRING_VALUE_RE = re.compile(rf"({TOML_SINGLE_LINE_STRING})[ \t]*(?:#.*)?")
TITLES = {
    "codex": "Codex", "claude": "Claude", "qoder": "Qoder",
    "kimi": "Kimi", "devin": "Devin", "dsh": "DeepSeek Harness",
}
BIN_NAMES = {
    "codex": "codex", "claude": "claude", "qoder": "qodercli",
    "kimi": "kimi", "devin": "devin", "dsh": "dsh",
}
FALLBACK_BINS = {
    "codex": [],
    "claude": ["~/.npm-global/bin/claude", "~/.local/bin/claude"],
    "qoder": ["~/.qoder/entry/qodercli", "~/.local/bin/qodercli"],
    "kimi": ["~/.kimi-code/bin/kimi", "~/.local/bin/kimi"],
    "devin": [
        "/Applications/Devin.app/Contents/Resources/app/extensions/windsurf/devin/bin/devin",
        "~/.local/bin/devin",
    ],
    "dsh": [],
}

DSH_CLI_REL = pathlib.Path(
    "resources/app.asar/dsh/node_modules/@deepseek-ai/dsh-desktop-host/lib/cli.js"
)
DSH_PROVIDER_RE = re.compile(r"^[A-Za-z0-9._-]+$")
DSH_MODEL_RE = re.compile(r"^[A-Za-z0-9._:-]+$")
DOCUMENTED_MODELS = {
    "claude": ["sonnet", "opus"],
    "qoder": [
        "DeepSeek-Flash", "Ultimate", "DeepSeek-V4-Pro", "Qwen4-Max",
        "Kimi-K3.1-Pro", "GLM-5.3", "Sonus",
    ],
    "devin": ["sonnet", "opus", "codex"],
}

EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit", "StrReplaceFile", "WriteFile")
BASH_TOOLS = ("Bash", "Shell")
TASK_TOOLS = ("Task", "Agent", "Subagent")

CANCEL_GRACE = 5.0
DRAIN_DEADLINE = 0.5
KIMI_FORK_TIMEOUT = 30.0
# Swarm mode can only be entered through the local server API, so a --swarm run starts that server
# first and shuts it down once the session is prepared.
KIMI_SWARM_TIMEOUT = 120.0
KIMI_SERVER_URL_RE = re.compile(r"http://127\.0\.0\.1:(\d+)/#token=([A-Za-z0-9._~-]{8,})")
KIMI_TOKEN_REDACT_RE = re.compile(r"(token=)[^\s&#]+", re.IGNORECASE)
KIMI_SESSION_RE = re.compile(r"session_[A-Za-z0-9_-]+")
DEVIN_POLL_INTERVAL = 1.0
# CreateProcess caps the command line at 32767 chars; keep a wide safety margin on Windows and
# route the prompt through a file well before that.
KIMI_PROMPT_FILE_THRESHOLD = 24_000 if IS_WIN else 96_000

if IS_WIN:
    # npm installs these CLIs as .cmd wrappers; the real entry usually sits next to the wrapper.
    _NPM_DIR = os.path.join(os.environ.get("APPDATA") or "~/AppData/Roaming", "npm")
    FALLBACK_BINS["codex"] = FALLBACK_BINS["codex"] + ["~/.local/bin/codex.exe", os.path.join(_NPM_DIR, "codex.cmd")]
    FALLBACK_BINS["claude"] = FALLBACK_BINS["claude"] + ["~/.local/bin/claude.exe", os.path.join(_NPM_DIR, "claude.cmd")]
    FALLBACK_BINS["kimi"] = FALLBACK_BINS["kimi"] + ["~/.local/bin/kimi.exe", os.path.join(_NPM_DIR, "kimi.cmd")]
    DEFAULT_CONFIG_PATH = (
        os.path.join(os.environ["APPDATA"], "codex-worker", "config.json")
        if os.environ.get("APPDATA")
        else "~/.config/codex-worker/config.json"
    )
    LEGACY_CONFIG_PATH = (
        os.path.join(os.environ["APPDATA"], "agent-worker", "config.json")
        if os.environ.get("APPDATA")
        else "~/.config/agent-worker/config.json"
    )
else:
    DEFAULT_CONFIG_PATH = "~/.config/codex-worker/config.json"
    LEGACY_CONFIG_PATH = "~/.config/agent-worker/config.json"


# --------------------------------------------------------------------------- platform layer
#
# execute() keeps a single main loop (cancel grace, timeout, drain after leader exit, heartbeat)
# and delegates the OS-specific bits to the primitives below. Code under `if IS_WIN` runs only on
# Windows; the POSIX path must stay equivalent to the historical behavior.


def _reconfigure_stdio() -> None:
    """Force UTF-8 on our own stdout/stderr: the Windows console default is often gbk/cp1252."""
    for stream in (sys.stdout, sys.stderr):
        if stream is None:
            continue
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass


if IS_WIN:
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _K32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _K32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    _K32.CreateJobObjectW.restype = wintypes.HANDLE
    _K32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    _K32.SetInformationJobObject.restype = wintypes.BOOL
    _K32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _K32.AssignProcessToJobObject.restype = wintypes.BOOL
    _K32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _K32.TerminateJobObject.restype = wintypes.BOOL
    _K32.CloseHandle.argtypes = [wintypes.HANDLE]
    _K32.CloseHandle.restype = wintypes.BOOL
    _K32.GetConsoleWindow.argtypes = []
    _K32.GetConsoleWindow.restype = wintypes.HWND
    _K32.GetConsoleCP.argtypes = []
    _K32.GetConsoleCP.restype = wintypes.UINT
    _K32.GetFileType.argtypes = [wintypes.HANDLE]
    _K32.GetFileType.restype = wintypes.DWORD
    _K32.PeekNamedPipe.argtypes = [
        wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
    ]
    _K32.PeekNamedPipe.restype = wintypes.BOOL

    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _FILE_TYPE_PIPE = 3

    class _IO_COUNTERS(ctypes.Structure):
        # Exactly six ULONGLONGs (48 bytes); a missing field makes SetInformationJobObject fail
        # with ERROR_BAD_LENGTH.
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        # 64 bytes on 64-bit Windows.
        _fields_ = [
            ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
            ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        # 144 bytes on 64-bit Windows.
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class _FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    _TH32CS_SNAPPROCESS = 0x00000002
    _PROCESS_TERMINATE = 0x0001
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    # HANDLE restype returns the pointer as an unsigned int, so INVALID_HANDLE_VALUE is not -1.
    _INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    _K32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _K32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _K32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    _K32.Process32FirstW.restype = wintypes.BOOL
    _K32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    _K32.Process32NextW.restype = wintypes.BOOL
    _K32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _K32.OpenProcess.restype = wintypes.HANDLE
    _K32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _K32.GetExitCodeProcess.restype = wintypes.BOOL
    _K32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _K32.TerminateProcess.restype = wintypes.BOOL
    _K32.GetProcessTimes.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(_FILETIME), ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME), ctypes.POINTER(_FILETIME),
    ]
    _K32.GetProcessTimes.restype = wintypes.BOOL

_console_state = {"checked": False, "has": False}


def _reset_console_cache() -> None:
    _console_state["checked"] = False
    _console_state["has"] = False


def _has_console() -> bool:
    """True when we are attached to a console, so the child shares it and CTRL_BREAK can reach it.

    GetConsoleWindow() can be null for a hidden/ConPTY console while GetConsoleCP() is still
    nonzero; either signal means a console is attached. A null HWND comes back from ctypes as None
    (not 0), so both must be treated as "no window". When neither holds (a background task with no
    console) we must pass CREATE_NO_WINDOW, or a black console window pops up.
    """
    if not IS_WIN:
        return False
    if not _console_state["checked"]:
        try:
            window = _K32.GetConsoleWindow()
            has = (window is not None and window != 0) or _K32.GetConsoleCP() != 0
        except Exception:
            has = False
        _console_state["checked"] = True
        _console_state["has"] = has
    return _console_state["has"]


def _creation_flags() -> int:
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    if not _has_console():
        flags |= getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return flags


def _create_job(proc):
    """Put proc (and every descendant, via automatic job inheritance) into a kill-on-close Job Object.

    Returns (job_handle, error_text); error_text is "" on success and job_handle is None on failure.
    Known and accepted race: the child is created before the assignment, so it runs briefly
    unassigned.
    """
    job = None
    try:
        job = _K32.CreateJobObjectW(None, None)
        if not job or job == _INVALID_HANDLE_VALUE:
            raise OSError(ctypes.get_last_error(), "CreateJobObjectW failed")
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not _K32.SetInformationJobObject(
            job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)
        ):
            raise OSError(ctypes.get_last_error(), "SetInformationJobObject failed")
        if not _K32.AssignProcessToJobObject(job, wintypes.HANDLE(proc._handle)):
            raise OSError(ctypes.get_last_error(), "AssignProcessToJobObject failed")
        return job, ""
    except Exception as exc:
        if job and job != _INVALID_HANDLE_VALUE:
            _K32.CloseHandle(job)
        return None, f"{type(exc).__name__}: {exc}"


def _close_job(job) -> None:
    if job:
        try:
            _K32.CloseHandle(job)
        except Exception:
            pass


def _snapshot_processes():
    """Snapshot the process list as {pid: (ppid, creation_filetime)}; {} on any failure.

    A filetime of 0 means the creation time could not be read (the process is gone or we lack
    rights); callers must then skip that pid when filtering by time.
    """
    result = {}
    snap = None
    try:
        snap = _K32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
        if not snap or snap == _INVALID_HANDLE_VALUE:
            return {}
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        ok = _K32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            pid = int(entry.th32ProcessID)
            result[pid] = (int(entry.th32ParentProcessID), _process_creation_ft(pid))
            ok = _K32.Process32NextW(snap, ctypes.byref(entry))
    except Exception:
        return {}
    finally:
        if snap and snap != _INVALID_HANDLE_VALUE:
            _K32.CloseHandle(snap)
    return result


def _creation_ft(handle) -> int:
    created = _FILETIME()
    exited = _FILETIME()
    kernel = _FILETIME()
    user = _FILETIME()
    try:
        if not _K32.GetProcessTimes(
            handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)
        ):
            return 0
    except Exception:
        return 0
    return (created.dwHighDateTime << 32) | created.dwLowDateTime


def _process_creation_ft(pid: int) -> int:
    handle = None
    try:
        handle = _K32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle or handle == _INVALID_HANDLE_VALUE:
            return 0
        return _creation_ft(handle)
    except Exception:
        return 0
    finally:
        if handle and handle != _INVALID_HANDLE_VALUE:
            _K32.CloseHandle(handle)


def pid_is_alive(pid) -> bool:
    if isinstance(pid, bool):
        return False
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if IS_WIN:
        handle = _K32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            return bool(_K32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
        finally:
            _K32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _proc_exit_ft(proc):
    """Exit time of a launched child via its own handle; None while it is still running."""
    try:
        created = _FILETIME()
        exited = _FILETIME()
        kernel = _FILETIME()
        user = _FILETIME()
        if not _K32.GetProcessTimes(
            wintypes.HANDLE(proc._handle), ctypes.byref(created), ctypes.byref(exited),
            ctypes.byref(kernel), ctypes.byref(user),
        ):
            return None
        ft = (exited.dwHighDateTime << 32) | exited.dwLowDateTime
        return ft or None
    except Exception:
        return None


def _terminate_pid(pid: int, created_ft=None) -> None:
    """Terminate pid, skipping it when created_ft shows the pid now belongs to another process."""
    handle = None
    try:
        access = _PROCESS_TERMINATE if created_ft is None else (_PROCESS_TERMINATE | _PROCESS_QUERY_LIMITED_INFORMATION)
        handle = _K32.OpenProcess(access, False, int(pid))
        if not handle or handle == _INVALID_HANDLE_VALUE:
            return
        if created_ft is not None and _creation_ft(handle) != created_ft:
            return
        _K32.TerminateProcess(handle, 1)
    except Exception:
        pass
    finally:
        if handle and handle != _INVALID_HANDLE_VALUE:
            _K32.CloseHandle(handle)


def _kill_tree_by_pid(root_pid: int, root_exit_ft=None) -> None:
    """Terminate root_pid and its descendants by parent-child links (no taskkill.exe needed).

    The Toolhelp snapshot still reports the original parent PID after a parent exits, so a
    grandchild is reachable even when root is already gone. When root_exit_ft is given, only
    descendants created at or before it are killed: anything newer cannot be a real descendant and
    is a PID that got reused.
    """
    snapshot = _snapshot_processes()
    if not snapshot:
        if root_exit_ft is None:
            _terminate_pid(root_pid)
        return
    children = {}
    for pid, (ppid, _ct) in snapshot.items():
        children.setdefault(ppid, []).append(pid)
    targets = []
    seen = set()
    stack = list(children.get(root_pid, []))
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        targets.append(pid)
        stack.extend(children.get(pid, []))
    for pid in targets:
        ct = snapshot.get(pid, (0, 0))[1]
        if root_exit_ft is not None and not (ct != 0 and ct <= root_exit_ft):
            continue
        _terminate_pid(pid, ct)
    if root_exit_ft is None:
        _terminate_pid(root_pid, snapshot.get(root_pid, (0, 0))[1])


def _terminate_tree(proc, job) -> None:
    """Ask the whole tree to stop gracefully. POSIX: SIGTERM to the process group."""
    if IS_WIN:
        # Only a console-attached child can receive a console control event; without a console the
        # caller kills the tree immediately instead of waiting out the grace period.
        if _has_console():
            try:
                proc.send_signal(signal.CTRL_BREAK_EVENT)
            except (OSError, ValueError):
                pass
    else:
        _killpg(proc.pid, signal.SIGTERM)


def _hard_kill_tree(proc, job) -> None:
    if IS_WIN:
        if job:
            if not _K32.TerminateJobObject(job, 1):
                _kill_tree_by_pid(proc.pid, _proc_exit_ft(proc))
        else:
            _kill_tree_by_pid(proc.pid, _proc_exit_ft(proc))
    else:
        _killpg(proc.pid, signal.SIGKILL)


def _start_stdout_reader(proc) -> "queue.Queue":
    """Windows selectors cannot watch pipes, so drain stdout from a daemon thread.

    read1() returns as soon as any bytes arrive, unlike read(n) which blocks until n bytes or EOF
    and would stall streaming. EOF (or a read error) is signalled with a b"" sentinel.
    """
    q: "queue.Queue[bytes]" = queue.Queue()

    def reader() -> None:
        stdout = proc.stdout
        try:
            while True:
                chunk = stdout.read1(65536) if hasattr(stdout, "read1") else stdout.read(65536)
                if not chunk:
                    break
                q.put(chunk)
        except (OSError, ValueError):
            pass
        finally:
            q.put(b"")
            try:
                stdout.close()
            except (OSError, ValueError):
                pass

    threading.Thread(target=reader, daemon=True).start()
    return q


def _drain_stdout_q(stdout_q, sink, eof) -> None:
    """Feed what the reader thread already queued, without waiting; EOF sets eof as usual."""
    while True:
        try:
            chunk = stdout_q.get_nowait()
        except queue.Empty:
            return
        if not chunk:
            eof["done"] = True
            return
        sink.feed(chunk)


_DP0_RE = re.compile(r"%(?:~)?dp0%?", re.IGNORECASE)
# Matches a quoted token containing the wrapper directory: covers both `%~dp0` (SET form) and
# `%dp0%` (the expanded variable).
_QUOTED_DP0_RE = re.compile(r'"([^"]*%(?:~)?dp0%?[^"]*)"', re.IGNORECASE)


def _read_text(path):
    try:
        return pathlib.Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _wrapper_entry(text: str, base_dir: str):
    """Return the last quoted %dp0% path in a .cmd/.bat wrapper, with the directory substituted."""
    entry = None
    # %~dp0 expands to the wrapper's directory *including* a trailing separator.
    repl = (lambda m: base_dir + os.sep)
    for line in text.splitlines():
        for token in _QUOTED_DP0_RE.findall(line):
            entry = _DP0_RE.sub(repl, token).strip() or entry
    if entry is None:
        return None
    return os.path.normpath(entry)


def _node_from_wrapper(text: str, base_dir: str):
    node = None
    repl = (lambda m: base_dir + os.sep)
    for line in text.splitlines():
        m = re.search(r'"([^"]*node[.]exe[^"]*)"', line, re.IGNORECASE)
        if m:
            # A quoted SET value starts with NAME=, which is not part of the path.
            node = _DP0_RE.sub(repl, re.sub(r"^[^=%\\/]*=", "", m.group(1))).strip() or node
    if node is None:
        return None
    return os.path.normpath(node)


def _shebang_argv(bin_path: str):
    try:
        with open(bin_path, "rb") as fh:
            first = fh.readline(256)
    except OSError:
        return None
    if not first.startswith(b"#!"):
        return None
    parts = first[2:].decode("utf-8", errors="replace").strip().split()
    if not parts:
        return None
    interp = parts[0]
    if os.path.basename(interp).lower() == "env" and len(parts) > 1:
        interp = parts[1]
    name = os.path.basename(interp).lower()
    base = name[:-4] if name.endswith(".exe") else name
    if base in ("python", "python3") or re.fullmatch(r"python[0-9]+(?:[.][0-9]+)?", base):
        return [sys.executable, bin_path]
    found = shutil.which(interp) or shutil.which(name)
    if found:
        return [found, bin_path]
    return None


def launch_argv(bin_path, wrapper_text=None, wrapper_dir=None) -> list:
    """Resolve how to start bin_path. On POSIX this is a no-op: the binary is launched as given."""
    if not IS_WIN:
        return [bin_path]
    path = str(bin_path)
    ext = os.path.splitext(path)[1].lower()
    if ext in (".cmd", ".bat"):
        text = _read_text(path)
        if text is None:
            return [path]
        entry = _wrapper_entry(text, os.path.dirname(os.path.abspath(path)))
        if entry and os.path.normcase(entry) != os.path.normcase(os.path.abspath(path)):
            # %dp0% in the wrapper text refers to the wrapper's directory, not the entry's.
            return launch_argv(entry, text, os.path.dirname(os.path.abspath(path)))
        return [path]
    if ext in (".exe", ".com"):
        return [path]
    if ext in (".js", ".mjs", ".cjs"):
        # A standard npm wrapper prefers the node.exe next to itself over the one on PATH.
        node = None
        if wrapper_text:
            for base in (wrapper_dir, os.path.dirname(os.path.abspath(path))):
                found = _node_from_wrapper(wrapper_text, base) if base else None
                if found and os.path.isfile(found):
                    node = found
                    break
        if not node:
            node = shutil.which("node")
        if node:
            return [node, path]
        return [path]
    if ext == ".py":
        return [sys.executable, path]
    shebang = _shebang_argv(path)
    if shebang:
        return shebang
    return [path]


def _resolve_spawn(cmd, cwd, have_stdin, stderr, backend: str, *, extra_env=None):
    """Start the worker process and return (proc, job, job_error).

    POSIX gets its own session/process group and never builds a job. A stubbed _create_job may
    return a bare handle or None instead of a (job, error) tuple, so accept that too.
    """
    # The worker inherits the launching host's identity variables; pin its own host name so a
    # nested run of this runner inside the worker detects the worker, not the host.
    env = {**os.environ, **(extra_env or {}), "AGENT_WORKER_HOST": backend}
    if IS_WIN:
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            stdin=subprocess.PIPE if have_stdin else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=stderr,
            env=env,
            creationflags=_creation_flags(),
        )
        created = _create_job(proc)
        if isinstance(created, tuple):
            job, job_err = created
        else:
            job, job_err = created, "unknown Job Object failure"
        return proc, job, job_err
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        stdin=subprocess.PIPE if have_stdin else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=stderr,
        env=env,
        start_new_session=True,
    )
    return proc, None, ""


def _signal_names():
    """Cancellation signals that exist on this platform: POSIX has SIGHUP, Windows has SIGBREAK."""
    sigs = []
    for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is not None and sig not in sigs:
            sigs.append(sig)
    return sigs


def _win_read_stdin_nonblocking() -> str:
    try:
        fd = sys.stdin.fileno()
    except (ValueError, OSError, AttributeError):
        return ""
    try:
        handle = wintypes.HANDLE(msvcrt.get_osfhandle(fd))
        if _K32.GetFileType(handle) != _FILE_TYPE_PIPE:
            return ""
        avail = wintypes.DWORD(0)
        if not _K32.PeekNamedPipe(handle, None, 0, None, ctypes.byref(avail), None):
            return ""
        if avail.value == 0:
            return ""
        return os.read(fd, min(int(avail.value), 4096)).decode("utf-8", errors="replace")
    except OSError:
        return ""


def fmt_elapsed(t0: float) -> str:
    sec = max(0, int(time.monotonic() - t0))
    m, s = divmod(sec, 60)
    return f"{m:02d}:{s:02d}"


def safe_print(text: str = "") -> float:
    try:
        print(text, flush=True)
    except BrokenPipeError:
        pass
    return time.monotonic()


def short_path(p: str, root: str) -> str:
    try:
        real_p = os.path.realpath(p)
        real_r = os.path.realpath(root)
        rp = os.path.relpath(real_p, real_r)
        if not rp.startswith(".."):
            parts = pathlib.Path(rp).parts
            return str(pathlib.Path(*parts[-3:])) if len(parts) > 4 else rp
    except Exception:
        pass
    parts = pathlib.Path(p).parts
    if IS_WIN:
        # Mirror the /tmp shortening for paths under the system temp directory.
        try:
            if os.path.commonpath([os.path.realpath(p), os.path.realpath(tempfile.gettempdir())]) == \
                    os.path.realpath(tempfile.gettempdir()) and len(parts) > 3:
                return str(pathlib.Path(*parts[-3:]))
        except (ValueError, OSError):
            pass
    if len(parts) <= 3:
        return p
    if parts[:2] == ("/", "tmp") or (len(parts) >= 3 and parts[1] == "tmp"):
        return "/tmp/" + "/".join(parts[-2:]) if len(parts) > 3 else p
    return "/".join(parts[-3:])


def char_width(ch: str) -> int:
    if unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    cp = ord(ch)
    if cp >= 0x1F300 or (0x2600 <= cp <= 0x27BF) or (0x2300 <= cp <= 0x23FF):
        return 2
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


def disp_width(text: str) -> int:
    return sum(char_width(c) for c in text)


def _split_long_token(tok: str, max_w: int) -> list[str]:
    out: list[str] = []
    cur: list[str] = []
    w = 0
    for ch in tok:
        cw = char_width(ch)
        if cur and w + cw > max_w:
            out.append("".join(cur))
            cur = [ch]
            w = cw
        else:
            cur.append(ch)
            w += cw
    if cur:
        out.append("".join(cur))
    return out


def wrap_display_lines(text: str, max_w: int) -> list[str]:
    out: list[str] = []
    for para in text.splitlines():
        para = para.strip()
        if not para:
            continue
        cur = ""
        cur_w = 0
        for tok in TOKEN_RE.findall(para):
            if tok.isspace():
                if cur and cur_w + 1 <= max_w:
                    cur += " "
                    cur_w += 1
                continue
            tw = disp_width(tok)
            if tw > max_w:
                if cur.rstrip():
                    out.append(cur.rstrip())
                    cur, cur_w = "", 0
                pieces = _split_long_token(tok, max_w)
                out.extend(pieces[:-1])
                cur = pieces[-1]
                cur_w = disp_width(cur)
            elif cur and cur_w + tw > max_w:
                out.append(cur.rstrip())
                cur = tok
                cur_w = tw
            else:
                cur += tok
                cur_w += tw
        if cur.rstrip():
            out.append(cur.rstrip())
    return out


def clean_progress_text(text: str) -> str:
    cleaned = text.strip()
    if not cleaned:
        return ""
    cleaned = cleaned.replace("…", "...")
    cleaned = re.sub(r"`([^`\n]+)`", r"\1", cleaned)
    cleaned = re.sub(r"\*\*([^*\n]+)\*\*", r"\1", cleaned)
    lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
    return "\n".join(lines)


def format_block_with_time(icon: str, text: str, ts: str, width: int = CARD_WIDTH) -> str:
    prefix_first = f"{icon} "
    prefix_w = disp_width(prefix_first)
    indent = " " * prefix_w
    body_w = max(20, width - prefix_w)
    ts_slot = disp_width(ts) + 2  # at least 2 spaces before right-aligned timestamp
    last_max = max(12, body_w - ts_slot)

    lines = wrap_display_lines(text, body_w)
    if not lines:
        lines = [""]
    if len(lines) > 4:
        lines = lines[:3] + [lines[3][: max(1, len(lines[3]) - 3)].rstrip() + "..."]

    # If the final line is too wide to fit the timestamp on the same line, split it cleanly so
    # the tail words land on the next line with the timestamp at the bottom-right corner.
    if disp_width(lines[-1]) > last_max:
        tail_split = wrap_display_lines(lines[-1], last_max)
        lines = lines[:-1] + tail_split

    rendered: list[str] = []
    for idx, ln in enumerate(lines):
        pfx = prefix_first if idx == 0 else indent
        if idx == len(lines) - 1:
            pad = max(2, body_w - disp_width(ln) - disp_width(ts))
            rendered.append(f"{pfx}{ln}{' ' * pad}{ts}")
        else:
            rendered.append(f"{pfx}{ln}")
    return "\n".join(rendered)


def content_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text", ""))
            elif isinstance(block, str):
                parts.append(block)
        return "".join(parts)
    return ""


def parse_tool_args(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            val = json.loads(raw)
            return val if isinstance(val, dict) else {}
        except (json.JSONDecodeError, ValueError):
            return {}
    return {}


def detect_host(cli_host: str = "") -> tuple[str, str]:
    env_host = os.environ.get("AGENT_WORKER_HOST", "")
    if env_host:
        return env_host, "AGENT_WORKER_HOST"
    if cli_host:
        return cli_host, "--host"
    checks = (
        ("kimi", ("KIMI_CODE_SESSION_ID", "KIMI_CODE_WORKSPACE_ID"), ()),
        ("zcode", ("ZCODE_SESSION_ID", "ZCODE_PROJECT_DIR"), ()),
        ("dsh", ("DSH_SESSION_ID",), ("DSH_SHELL",)),
        ("codex", ("CODEX_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SHELL"), ("CODEX_CI",)),
        ("claude", ("CLAUDE_CODE_SESSION_ID", "CLAUDE_PROJECT_DIR"), ("CLAUDECODE",)),
        ("gemini", ("GEMINI_CLI",), ()),
        ("qwen", ("QWEN_CODE_SESSION_ID",), ("QWEN_CODE",)),
        ("antigravity", ("ANTIGRAVITY_AGENT", "ANTIGRAVITY_CLI_ALIAS"), ()),
        ("cursor", ("CURSOR_TRACE_ID",), ("CURSOR_AGENT",)),
    )
    for host, present_vars, one_vars in checks:
        for name in present_vars:
            if os.environ.get(name, ""):
                return host, name
        for name in one_vars:
            if os.environ.get(name) == "1":
                return host, name
    return "unknown", ""


def resolve_host(ap: argparse.ArgumentParser, cli_host: str = "") -> tuple[str, str]:
    allowed = HOSTS + ("none",)
    for value in (os.environ.get("AGENT_WORKER_HOST", ""), cli_host):
        if value and value not in allowed:
            ap.error(f"invalid host '{value}'; choose from: {', '.join(allowed)}")
    host, evidence = detect_host(cli_host)
    return host, evidence


def _raw_config_env():
    if "CODEX_WORKER_CONFIG" in os.environ:
        return os.environ["CODEX_WORKER_CONFIG"]
    if "AGENT_WORKER_CONFIG" in os.environ:
        return os.environ["AGENT_WORKER_CONFIG"]
    return None


def config_location() -> pathlib.Path:
    raw = _raw_config_env()
    if raw:
        return pathlib.Path(raw).expanduser()
    primary = pathlib.Path(DEFAULT_CONFIG_PATH).expanduser()
    if primary.exists():
        return primary
    legacy = pathlib.Path(LEGACY_CONFIG_PATH).expanduser()
    if legacy.exists():
        return legacy
    return primary


def load_config(ap: argparse.ArgumentParser) -> tuple[dict, pathlib.Path]:
    raw = _raw_config_env()
    cfg_path = config_location()
    if raw == "" or not cfg_path.exists():
        return {}, cfg_path
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("config must be a JSON object")
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        if os.environ.get("AGENT_WORKER_ALLOWED", "").strip():
            return {}, cfg_path
        if isinstance(exc, ValueError) and str(exc) == "config must be a JSON object":
            ap.error(f"config {cfg_path} must be a JSON object")
        ap.error(f"failed to read config {cfg_path}: {exc}")
        return {}, cfg_path

    def string_map(key: str) -> None:
        value = data.get(key, {})
        if (
            not isinstance(value, dict)
            or any(k not in BACKENDS or not isinstance(v, str) for k, v in value.items())
        ):
            ap.error(f"{key} in {cfg_path} must be an object of backend names and string values")

    string_map("models")
    string_map("bins")
    max_parallel = data.get("max_parallel", 0)
    valid_limit = (
        isinstance(max_parallel, int)
        and not isinstance(max_parallel, bool)
        and max_parallel >= 0
    )
    valid_limits = isinstance(max_parallel, dict) and all(
        (key == "default" or key in BACKENDS)
        and isinstance(value, int)
        and not isinstance(value, bool)
        and value >= 0
        for key, value in max_parallel.items()
    )
    if not (valid_limit or valid_limits):
        ap.error(
            f"max_parallel in {cfg_path} must be a non-negative integer or "
            "an object of backend names to non-negative integers"
        )
    checkpoint_minutes = data.get("checkpoint_minutes", 60)
    if (
        isinstance(checkpoint_minutes, bool)
        or not isinstance(checkpoint_minutes, (int, float))
        or checkpoint_minutes <= 0
        or (isinstance(checkpoint_minutes, float) and not math.isfinite(checkpoint_minutes))
    ):
        ap.error(f"checkpoint_minutes in {cfg_path} must be a positive number")
    ledger = data.get("ledger", "")
    if not isinstance(ledger, str):
        ap.error(f"ledger in {cfg_path} must be a string")
    if ledger:
        data["ledger"] = os.path.expanduser(ledger)
    board = data.get("board", "")
    if not isinstance(board, str):
        ap.error(f"board in {cfg_path} must be a string")
    if board:
        data["board"] = os.path.expanduser(board)
    env = data.get("env", {})
    if (
        not isinstance(env, dict)
        or any(
            backend not in BACKENDS
            or not isinstance(values, dict)
            or any(not isinstance(key, str) or not isinstance(value, str) for key, value in values.items())
            for backend, values in env.items()
        )
    ):
        ap.error(f"env in {cfg_path} must be an object of backend names to objects of string values")
    patches = data.get("dsh_patch", [])
    if not isinstance(patches, list) or not all(isinstance(x, str) for x in patches):
        ap.error(f"dsh_patch in {cfg_path} must be a list of strings")
    kimi_swarm = data.get("kimi_swarm", False)
    if not isinstance(kimi_swarm, bool):
        ap.error("config key kimi_swarm must be true or false")
    self_dispatch = data.get("self_dispatch", "deny")
    if self_dispatch not in ("deny", "warn", "allow"):
        ap.error(f"self_dispatch in {cfg_path} must be deny, warn, or allow")
    if "include_user_config" in data:
        inc = data["include_user_config"]
        if not isinstance(inc, bool) and (
            not isinstance(inc, list) or any(not isinstance(x, str) or x not in BACKENDS for x in inc)
        ):
            ap.error(f"include_user_config in {cfg_path} must be a boolean or list of backend names")
    return data, cfg_path


def _try_slot_lock(path):
    fh = open(path, "a+b")
    try:
        if IS_WIN:
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def parallel_limit(config: dict, backend: str) -> int:
    value = config.get("max_parallel", 0)
    return value.get(backend, value.get("default", 0)) if isinstance(value, dict) else value


def acquire_slot(backend, limit, ui, ctx=None):
    if limit == 0:
        return None
    slot_dir = os.path.join(tempfile.gettempdir(), "agent-worker-slots")
    os.makedirs(slot_dir, exist_ok=True)
    waiting = False
    while True:
        if ctx is not None:
            progress_tick(ctx)
            if ctx.stopped:
                return None
        for index in range(limit):
            fh = _try_slot_lock(os.path.join(slot_dir, f"{backend}.{index}.lock"))
            if fh is not None:
                return fh
        if not waiting:
            ui.status("⏳", f"{backend} 已有 {limit} 个会话在运行，等待空闲…", activity=False)
            waiting = True
        retry_at = time.monotonic() + 2
        while time.monotonic() < retry_at:
            if ctx is not None:
                progress_tick(ctx)
                if ctx.stopped:
                    return None
            time.sleep(min(0.2, max(0, retry_at - time.monotonic())))


def count_busy(backend, limit):
    if limit == 0:
        return 0
    slot_dir = os.path.join(tempfile.gettempdir(), "agent-worker-slots")
    os.makedirs(slot_dir, exist_ok=True)
    busy = 0
    for index in range(limit):
        fh = _try_slot_lock(os.path.join(slot_dir, f"{backend}.{index}.lock"))
        if fh is None:
            busy += 1
        else:
            fh.close()
    return busy


def resolve_bin(backend: str, config=None) -> str:
    env = (
        os.environ.get(f"AGENT_WORKER_{backend.upper()}_BIN")
        or os.environ.get(f"CLI_WORKER_{backend.upper()}_BIN")
    )
    if env:
        return os.path.expanduser(env)
    configured = (config or {}).get("bins", {}).get(backend, "")
    if configured:
        return os.path.expanduser(configured)
    found = shutil.which(BIN_NAMES[backend])
    if found:
        return found
    for cand in FALLBACK_BINS[backend]:
        p = os.path.expanduser(cand)
        if os.path.exists(p):
            return p
    if backend == "devin" and IS_WIN:
        # Devin Desktop puts only devin-desktop on PATH; its CLI ships inside the app like the macOS fallback.
        desktop = shutil.which("devin-desktop")
        if desktop:
            candidate = (
                pathlib.Path(desktop).resolve().parent.parent
                / "resources" / "app" / "extensions" / "windsurf" / "devin" / "bin" / "devin.exe"
            )
            if candidate.is_file():
                return str(candidate)
    return BIN_NAMES[backend]


def _dsh_from_cli(cli_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    override = os.environ.get("AGENT_WORKER_DSH_EXE", "")
    exe = pathlib.Path(os.path.expanduser(override)) if override else None
    if exe is None:
        for parent in cli_path.parents:
            if (parent / "resources").is_dir():
                exe = parent / "DeepSeek Harness.exe"
                break
    return exe or pathlib.Path("DeepSeek Harness.exe"), cli_path


def _dsh_cli_exists(cli_path: pathlib.Path) -> bool:
    if cli_path.is_file():
        return True
    for parent in cli_path.parents:
        if parent.name.lower() == "app.asar" and parent.is_file():
            return True
    return False


def _dsh_candidates():
    if not IS_WIN:
        return
    roots = []
    for env_name, suffix in (
        ("LOCALAPPDATA", os.path.join("Programs", "DeepSeek Harness")),
        ("PROGRAMFILES", "DeepSeek Harness"),
        ("ProgramFiles(x86)", "DeepSeek Harness"),
    ):
        base = os.environ.get(env_name, "")
        if base:
            roots.append(pathlib.Path(base) / suffix)
    for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        root = pathlib.Path(f"{letter}:/")
        if root.is_dir():
            roots.append(root / "deepseek harness")
    for root in roots:
        yield _dsh_from_cli(root / DSH_CLI_REL)


def _configured_dsh(config=None):
    """The (exe, cli.js) pair named by the environment or config `bins.dsh`; None when unset."""
    configured = (
        os.environ.get("AGENT_WORKER_DSH_BIN", "")
        or os.environ.get("CLI_WORKER_DSH_BIN", "")
        or (config or {}).get("bins", {}).get("dsh", "")
    )
    if not configured:
        return None
    supplied = pathlib.Path(os.path.expanduser(configured)).absolute()
    if supplied.suffix.lower() == ".js":
        return _dsh_from_cli(supplied)
    return supplied, supplied.parent / DSH_CLI_REL


def resolve_dsh_paths(config=None):
    configured = _configured_dsh(config)
    if configured:
        exe, cli = configured
        if exe.is_file() and _dsh_cli_exists(cli):
            return str(exe), str(cli)
        return None
    for exe_path, cli_path in _dsh_candidates():
        if exe_path.is_file() and _dsh_cli_exists(cli_path):
            return str(exe_path), str(cli_path)
    return None


def dsh_missing_message(config=None) -> str:
    msg = "❌ 找不到 DeepSeek Harness：请设置 AGENT_WORKER_DSH_BIN 指向 cli.js（或 DeepSeek Harness.exe）"
    configured = _configured_dsh(config)
    if configured:
        msg += f"\n期望主程序: {configured[0]}\n期望 cli.js: {configured[1]}"
    return msg


def fmt_cost(total_cost_usd, total_credits) -> str:
    if isinstance(total_cost_usd, (int, float)) and total_cost_usd > 0:
        return f" · ${total_cost_usd:.2f}"
    if isinstance(total_credits, (int, float)):
        return f" · {total_credits:.2f} credits"
    return ""


def handle_tools(tools, ctx, ui, steps_ref: dict, seen: set) -> None:
    for idx, tc in enumerate(tools or []):
        if not isinstance(tc, dict):
            continue
        tid = str(tc.get("id") or "")
        key = tid or f"anon:{idx}:{json.dumps(tc, sort_keys=True, ensure_ascii=False)}"
        if key in seen:
            continue
        seen.add(key)
        steps_ref["steps"] += 1
        fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
        tname = fn.get("name") or tc.get("name") or ""
        args = parse_tool_args(fn.get("arguments", tc.get("arguments", {})))
        if tname in EDIT_TOOLS:
            fp = args.get("path") or args.get("file_path") or ""
            if fp:
                ui.sub("✏️", short_path(str(fp), ctx.repo))
        elif tname in BASH_TOOLS:
            cmdstr = args.get("command", "")
            if isinstance(cmdstr, str) and TEST_BUILD_RE.search(cmdstr):
                ui.sub("🧪", "运行测试/检查中…")
        elif tname == "AgentSwarm":
            items = args.get("items")
            count = f" ×{len(items)}" if isinstance(items, list) else ""
            ui.sub("🤝", f"swarm 子代理{count}")
        elif tname in TASK_TOOLS:
            desc = args.get("description") or args.get("subagent_type") or "subagent"
            ui.sub("🤝", f"子代理: {desc}")


class UI:
    def __init__(self):
        self.t0 = time.monotonic()
        self.last_print = self.t0
        self.has_body = False
        self.need_gap = True
        self.last_sub = None
        self.steps = 0
        self.progress_callback = None
        self.timeline_callback = None

    def note(self, msg: str) -> None:
        if self.need_gap:
            safe_print("")
        self.last_print = safe_print(format_block_with_time("💬", msg, self.elapsed()))
        self.has_body = True
        self.need_gap = False
        self.last_sub = None
        if self.progress_callback is not None:
            self.progress_callback("note", msg)
        if self.timeline_callback is not None:
            self.timeline_callback("💬", msg)

    def sub(self, icon: str, msg: str, *, activity: bool = True) -> None:
        clean_msg = msg.replace("…", "...")
        if self.last_sub == (icon, clean_msg):
            return
        self.last_sub = (icon, clean_msg)
        if not self.has_body:
            safe_print("")
            self.last_print = safe_print(format_block_with_time(icon, clean_msg, self.elapsed()))
        else:
            self.last_print = safe_print(f"   {icon} {clean_msg}")
        self.has_body = True
        self.need_gap = True
        if activity and self.progress_callback is not None:
            self.progress_callback("sub", clean_msg)
        if activity and self.timeline_callback is not None:
            self.timeline_callback(icon, clean_msg)

    def status(self, icon: str, msg: str, *, activity: bool = True, timeline: bool = False) -> None:
        clean_msg = msg.replace("…", "...")
        if not self.has_body:
            safe_print("")
        self.last_print = safe_print(format_block_with_time(icon, clean_msg, self.elapsed()))
        self.has_body = True
        self.need_gap = True
        self.last_sub = None
        if activity and self.progress_callback is not None:
            self.progress_callback("status", clean_msg)
        if (activity or timeline) and self.timeline_callback is not None:
            self.timeline_callback(icon, clean_msg)

    def heartbeat(self, seconds: int, steps: int) -> None:
        self.steps = int(steps)
        if seconds > 0 and (time.monotonic() - self.last_print) >= seconds:
            self.status("⏳", f"思考/执行中 ({steps} 步)...", activity=False)

    def elapsed(self) -> str:
        return fmt_elapsed(self.t0)


class LineSink:
    def __init__(self, process_line):
        self.process_line = process_line
        self.buf = bytearray()

    def feed(self, chunk: bytes) -> None:
        self.buf.extend(chunk)
        while True:
            idx = self.buf.find(b"\n")
            if idx < 0:
                return
            line = bytes(self.buf[:idx])
            del self.buf[: idx + 1]
            self.process_line(line)

    def finish(self) -> None:
        if self.buf:
            self.process_line(bytes(self.buf))
            self.buf.clear()


class RawSink:
    def __init__(self):
        self.data = bytearray()

    def feed(self, chunk: bytes) -> None:
        self.data.extend(chunk)

    def finish(self) -> None:
        pass


def jsonl_sink(events_file, handle_event) -> LineSink:
    """Decode one JSONL line at a time, log it verbatim, and hand dict events to the backend."""

    def process_line(line: bytes) -> None:
        raw = line.decode("utf-8", errors="replace").strip()
        if not raw:
            return
        events_file.write(raw + "\n")
        events_file.flush()
        try:
            ev = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            return
        if isinstance(ev, dict):
            handle_event(ev)

    return LineSink(process_line)


class Ctx:
    def __init__(self, args, is_review: bool, fixed_review_target: bool):
        self.a = args
        self.backend = args.backend
        self.title = TITLES[self.backend]
        self.repo = os.path.abspath(args.repo)
        self.repo_name = os.path.basename(self.repo.rstrip("/\\")) or self.repo
        if args.out_dir:
            self.out_dir = pathlib.Path(os.path.abspath(args.out_dir))
        elif IS_WIN:
            # /tmp is not guaranteed on Windows; use the system temp directory.
            self.out_dir = pathlib.Path(tempfile.mkdtemp(prefix=f"worker.{self.backend}."))
        else:
            self.out_dir = pathlib.Path(tempfile.mkdtemp(prefix=f"worker.{self.backend}.", dir="/tmp"))
        self.out_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.out_file = (
            pathlib.Path(os.path.abspath(args.out_file)) if args.out_file else self.out_dir / "out.md"
        )
        self.events_file = self.out_dir / "events.jsonl"
        self.stderr_file = self.out_dir / "stderr.log"
        self.sid_file = self.out_dir / "sid"
        self.exit_file = self.out_dir / "exit"
        self.progress_file = self.out_dir / "progress.json"
        self.stop_file = self.out_dir / "STOP"
        self.timeline_file = self.out_dir / "timeline.log"
        # Never let a reused -d leak the previous run's terminal state.
        self.exit_file.unlink(missing_ok=True)
        self.sid_file.unlink(missing_ok=True)
        self.stop_file.unlink(missing_ok=True)
        self.timeline_file.unlink(missing_ok=True)
        self.is_review = is_review
        self.fixed_review_target = fixed_review_target
        self.prompt = ""
        self.missing_bin = False
        self.canceled = False
        self.cancel_sig = int(signal.SIGTERM)
        self.config = getattr(args, "config", {})
        self.include_user_config = bool(getattr(args, "include_user_config", False))
        self.auth_or_connection_error = False
        self.model, self.effort = resolve_model_effort(args, is_review, self.config)
        self.task = getattr(args, "task", "")
        self.progress = None
        self.progress_warned = False
        self.progress_dirty = False
        self.progress_write_at = 0.0
        self.started_at = ""
        self.started_monotonic = 0.0
        self.last_activity_monotonic = 0.0
        self.last_checkpoint_activity = 0.0
        self.checkpoint_seconds = 3600.0
        self.next_checkpoint = float("inf")
        self.cancel_handler = None
        self.stopped = False
        self.ledger_warned = False
        self.board_warned = False
        self.timeline_warned = False
        self.ledger_id = uuid.uuid4().hex
        self.ui = None
        self.host = ""


def write_private_text(path: pathlib.Path, text: str) -> None:
    path.unlink(missing_ok=True)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)


def local_timestamp() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def write_progress(ctx: Ctx) -> bool:
    if ctx.progress is None:
        return False
    now = time.monotonic()
    ctx.progress["updated_at"] = local_timestamp()
    ctx.progress["elapsed_s"] = max(0, int(now - ctx.started_monotonic))
    if ctx.ui is not None:
        ctx.progress["steps"] = int(ctx.ui.steps)
    tmp_path = ctx.progress_file.with_name(ctx.progress_file.name + ".tmp")
    try:
        write_private_text(tmp_path, json.dumps(ctx.progress, ensure_ascii=False) + "\n")
        os.replace(str(tmp_path), str(ctx.progress_file))
    except (OSError, UnicodeError, ValueError):
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        if not ctx.progress_warned:
            print("⚠️ 无法更新 progress.json，继续运行", file=sys.stderr, flush=True)
            ctx.progress_warned = True
        return False
    ctx.progress_write_at = now
    ctx.progress_dirty = False
    return True


def start_progress(ctx: Ctx, state: str) -> None:
    now = time.monotonic()
    ctx.started_monotonic = now
    ctx.started_at = local_timestamp()
    ctx.last_activity_monotonic = now
    ctx.last_checkpoint_activity = now
    try:
        checkpoint_seconds = float(ctx.config.get("checkpoint_minutes", 60)) * 60
    except OverflowError:
        checkpoint_seconds = float("inf")
    ctx.checkpoint_seconds = checkpoint_seconds
    ctx.next_checkpoint = now + checkpoint_seconds
    ctx.progress = {
        "backend": ctx.backend,
        "model": ctx.model or "",
        "task": ctx.task,
        "repo": ctx.repo,
        "pid": os.getpid(),
        "out_dir": str(ctx.out_dir),
        "started_at": ctx.started_at,
        "updated_at": ctx.started_at,
        "last_activity_at": ctx.started_at,
        "elapsed_s": 0,
        "steps": 0,
        "first_note": "",
        "last_note": "",
        "state": state,
        "exit": None,
        "checkpoints": [],
    }
    write_progress(ctx)


def append_timeline(ctx: Ctx, icon: str, msg: str) -> None:
    line = datetime.datetime.now().strftime("%H:%M:%S") + f" {icon} "
    line = re.sub(r"[\r\n]+", " / ", line + msg)[:1000]
    try:
        with ctx.timeline_file.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
            fh.flush()
    except (OSError, UnicodeError):
        if not ctx.timeline_warned:
            print("⚠️ 无法写入 timeline.log，继续运行", file=sys.stderr, flush=True)
            ctx.timeline_warned = True


def progress_activity(ctx: Ctx, kind: str, msg: str) -> None:
    if ctx.progress is None:
        return
    now = time.monotonic()
    ctx.progress["last_activity_at"] = local_timestamp()
    ctx.progress["last_note"] = msg[:300]
    ctx.last_activity_monotonic = now
    ctx.progress_dirty = True
    if kind == "note" and not ctx.progress["first_note"]:
        ctx.progress["first_note"] = msg[:300]
        write_progress(ctx)
    elif now - ctx.progress_write_at >= 2:
        write_progress(ctx)


def progress_tick(ctx: Ctx) -> None:
    if ctx.progress is None:
        return
    if ctx.stop_file.exists() and not ctx.stopped:
        ctx.stopped = True
        if ctx.cancel_handler is not None:
            ctx.cancel_handler(int(signal.SIGTERM), None)
        else:
            ctx.canceled = True
            ctx.cancel_sig = int(signal.SIGTERM)

    now = time.monotonic()
    if ctx.ui is not None:
        ctx.progress["steps"] = int(ctx.ui.steps)
    while now >= ctx.next_checkpoint:
        elapsed_s = max(0, int(now - ctx.started_monotonic))
        idle_s = max(0, int(now - ctx.last_activity_monotonic))
        steps = int(ctx.ui.steps) if ctx.ui is not None else int(ctx.progress["steps"])
        last_note = ctx.progress["last_note"]
        recent = ctx.last_activity_monotonic > ctx.last_checkpoint_activity
        checkpoint = {
            "at": local_timestamp(),
            "elapsed_s": elapsed_s,
            "steps": steps,
            "idle_s": idle_s,
            "last_note": last_note[:300],
        }
        ctx.progress["checkpoints"].append(checkpoint)
        hours, remainder = divmod(elapsed_s, 3600)
        minutes = remainder // 60
        idle_minutes = idle_s // 60
        progress_label = "有新进展" if recent else "无新进展"
        ctx.ui.status(
            "⏰",
            f"已运行 {hours}小时{minutes}分 · {steps} 步 · 最近 {idle_minutes} 分钟{progress_label} · 最近进展: {last_note[:80]}",
            activity=False, timeline=True,
        )
        ctx.last_checkpoint_activity = now
        previous_checkpoint = ctx.next_checkpoint
        ctx.next_checkpoint += ctx.checkpoint_seconds
        if ctx.next_checkpoint <= previous_checkpoint:
            ctx.next_checkpoint = float("inf")
        write_progress(ctx)
        refresh_board(ctx)

    if ctx.progress_dirty and now - ctx.progress_write_at >= 2:
        write_progress(ctx)


def append_ledger(ctx: Ctx, entry: dict) -> None:
    ledger = ctx.config.get("ledger", "")
    if not ledger:
        return
    try:
        path = pathlib.Path(ledger).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            fh.flush()
    except (OSError, UnicodeError, ValueError):
        if not ctx.ledger_warned:
            print("⚠️ 无法写入 dispatch ledger，继续运行", file=sys.stderr, flush=True)
            ctx.ledger_warned = True


def board_escape(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def board_elapsed(seconds) -> str:
    try:
        seconds = max(0, int(seconds))
    except (TypeError, ValueError):
        return "—"
    hours, remainder = divmod(seconds, 3600)
    return f"{hours}:{remainder // 60:02d}"


def board_file_uri(path, child="") -> str:
    if not path:
        return ""
    try:
        target = pathlib.Path(path).expanduser()
        if child:
            target = target / child
        return pathlib.Path(os.path.abspath(target)).as_uri()
    except (OSError, TypeError, ValueError):
        return ""


def render_board(ledger_path, board_path) -> pathlib.Path:
    ledger_path = pathlib.Path(ledger_path).expanduser()
    board_path = pathlib.Path(board_path).expanduser()
    warnings = []
    grouped = {}
    ledger_text = ledger_path.read_text(encoding="utf-8") if ledger_path.exists() else ""
    for line_number, line in enumerate(ledger_text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            warnings.append(f"ledger 第 {line_number} 行无效，已跳过")
            continue
        if not isinstance(entry, dict) or not entry.get("id"):
            continue
        run_id = str(entry["id"])
        run = grouped.setdefault(run_id, {"id": run_id, "_ended": False})
        if entry.get("event") == "start":
            run.update(entry)
            run["_started_at"] = entry.get("ts", "")
        elif entry.get("event") == "end":
            run.update(entry)
            run["_ended_at"] = entry.get("ts", "")
            run["_ended"] = True

    runs = list(grouped.values())
    for run in runs:
        progress = {}
        out_dir = run.get("out_dir")
        if isinstance(out_dir, str) and out_dir:
            try:
                progress = json.loads((pathlib.Path(out_dir) / "progress.json").read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError):
                progress = {}
        if not isinstance(progress, dict):
            progress = {}
        progress_state = progress.get("state", "")
        run["_live"] = False
        if not run["_ended"] and progress_state in ("waiting_slot", "running"):
            if pid_is_alive(progress.get("pid")):
                run["_live"] = True
                run["_state"] = progress_state
            else:
                run["_state"] = "中断（runner 已退出）"
        else:
            run["_state"] = run.get("state") or progress_state or "未知"
        run["_elapsed_s"] = progress.get("elapsed_s", run.get("elapsed_s", 0))
        run["_steps"] = progress.get("steps", run.get("steps", 0))
        run["_first_note"] = progress.get("first_note", "")
        run["_last_note"] = progress.get("last_note", "")
        run["_last_activity"] = progress.get("last_activity_at", "")
        checkpoints = progress.get("checkpoints", [])
        run["_checkpoints"] = checkpoints if isinstance(checkpoints, list) else []

    tasks = []
    tasks_path = board_path.parent / "tasks.json"
    if tasks_path.exists():
        try:
            tasks_data = json.loads(tasks_path.read_text(encoding="utf-8"))
            if not isinstance(tasks_data, dict) or not isinstance(tasks_data.get("tasks", []), list):
                raise ValueError("tasks must be a list")
            tasks = [task for task in tasks_data.get("tasks", []) if isinstance(task, dict)]
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
            warnings.append("tasks.json 无法解析，仍显示运行记录")

    task_ids = {
        str(task["id"])
        for task in tasks
        if task.get("id") is not None
    }
    state_labels = {
        "waiting_slot": "等待空位",
        "running": "运行中",
        "done": "已完成",
        "failed": "失败",
        "stopped": "已中止",
        "canceled": "已取消",
    }
    state_classes = {
        "waiting_slot": "waiting",
        "running": "running",
        "done": "done",
        "failed": "failed",
        "stopped": "stopped",
        "canceled": "stopped",
        "中断（runner 已退出）": "failed",
    }

    def run_table(items):
        if not items:
            return '<p class="empty">暂无运行记录</p>'
        rows = []
        for run in items:
            state = run["_state"] if isinstance(run["_state"], str) else str(run["_state"])
            state_label = state_labels.get(state, state)
            state_class = state_classes.get(state, "unknown")
            checkpoints = run["_checkpoints"]
            latest = checkpoints[-1] if checkpoints and isinstance(checkpoints[-1], dict) else {}
            latest_line = ""
            if latest:
                latest_line = (
                    f'{latest.get("at", "")} · {board_elapsed(latest.get("elapsed_s"))} · '
                    f'{latest.get("steps", 0)} 步 · idle {latest.get("idle_s", 0)}s · '
                    f'{latest.get("last_note", "")}'
                )
            out_uri = board_file_uri(run.get("out_dir"))
            report_uri = board_file_uri(run.get("out_dir"), "out.md")
            links = []
            if out_uri:
                links.append(f'<a href="{board_escape(out_uri)}">目录</a>')
            if report_uri:
                links.append(f'<a href="{board_escape(report_uri)}">out.md</a>')
            rows.append(
                "<tr>"
                f'<td>{board_escape(run.get("backend", ""))}</td>'
                f'<td>{board_escape(run.get("task", ""))}</td>'
                f'<td>{board_escape(run.get("model", ""))}</td>'
                f'<td><span class="state {board_escape(state_class)}">{board_escape(state_label)}</span></td>'
                f'<td>{board_escape(run.get("_started_at", ""))}</td>'
                f'<td>{board_escape(board_elapsed(run.get("_elapsed_s")))}</td>'
                f'<td>{board_escape(run.get("_steps", ""))}</td>'
                f'<td class="note">{board_escape(run.get("_first_note", ""))}</td>'
                f'<td class="note">{board_escape(run.get("_last_note", ""))}</td>'
                f'<td>{board_escape(run.get("_last_activity", ""))}</td>'
                f'<td>{board_escape(len(checkpoints))}<br><span class="note">{board_escape(latest_line)}</span></td>'
                f'<td>{" · ".join(links)}</td>'
                "</tr>"
            )
        return (
            "<div class=\"table-wrap\"><table><thead><tr>"
            "<th>后端</th><th>任务 ID</th><th>模型</th><th>状态</th><th>开始时间</th><th>耗时</th>"
            "<th>步骤</th><th>开工计划</th><th>最近进展</th><th>最近活动</th>"
            "<th>检查点</th><th>输出</th>"
            "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>"
        )

    task_cards = []
    for task in tasks:
        task_id = task.get("id")
        task_runs = [
            run for run in runs
            if task_id is not None and str(run.get("task", "")) == str(task_id)
        ]
        title = task.get("title") or task_id or "未命名任务"
        task_cards.append(
            '<article class="task">'
            f'<h3>{board_escape(title)}</h3>'
            f'<p><b>ID</b> {board_escape(task_id)}　<b>类型</b> {board_escape(task.get("kind"))}　'
            f'<b>状态</b> {board_escape(task.get("status"))}　<b>更新</b> {board_escape(task.get("updated_at"))}</p>'
            f'<p class="note"><b>计划</b><br>{board_escape(task.get("plan"))}</p>'
            f'<p class="note"><b>审查</b><br>{board_escape(task.get("review"))}</p>'
            f'<p class="note"><b>备注</b><br>{board_escape(task.get("notes"))}</p>'
            f'{run_table(task_runs)}</article>'
        )
    running_runs = [run for run in runs if run["_live"]]
    unassigned_runs = [
        run for run in runs
        if str(run.get("task", "")) not in task_ids
    ]
    recent_runs = sorted(
        (run for run in runs if not run["_live"]),
        key=lambda run: str(run.get("_ended_at") or run.get("_started_at", "")),
        reverse=True,
    )[:50]
    warning_html = "".join(f'<p class="warning">⚠️ {board_escape(item)}</p>' for item in warnings)
    tasks_html = "".join(task_cards) if task_cards else '<p class="empty">暂无任务</p>'
    page = (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta http-equiv="refresh" content="60"><meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>Agent Worker 本地看板</title><style>'
        'body{font:14px system-ui,sans-serif;margin:24px;background:#f4f6f8;color:#20252b}'
        'h1,h2{margin:0 0 14px}section{margin:24px 0}article.task{background:#fff;padding:16px;margin:12px 0;border-radius:8px}'
        '.warning{padding:10px;background:#fff2cc;color:#684d00}.empty{color:#68727d}'
        '.table-wrap{overflow:auto}table{border-collapse:collapse;width:100%;background:#fff}'
        'th,td{border:1px solid #d8dee5;padding:8px;text-align:left;vertical-align:top}'
        '.note{white-space:pre-wrap;overflow-wrap:anywhere;min-width:100px}'
        '.state{font-weight:600}.done{color:#18733b}.running{color:#1769aa}.waiting{color:#8a6500}'
        '.failed,.stopped{color:#b42318}.unknown{color:#68727d}a{color:#1769aa}'
        '</style></head><body>'
        f'<header><h1>Agent Worker 本地看板</h1><p>生成于 {board_escape(local_timestamp())}</p></header>'
        f'{warning_html}<section><h2>任务</h2>'
        f'{tasks_html}</section>'
        f'<section><h2>正在运行</h2>{run_table(running_runs)}</section>'
        f'<section><h2>未归属任务的运行</h2>{run_table(unassigned_runs)}</section>'
        f'<section><h2>最近结束（最多 50 条）</h2>{run_table(recent_runs)}</section>'
        '</body></html>'
    )
    board_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = board_path.with_name(board_path.name + f".{os.getpid()}.tmp")
    try:
        tmp_path.write_text(page, encoding="utf-8")
        os.replace(str(tmp_path), str(board_path))
    finally:
        try:
            tmp_path.unlink()
        except FileNotFoundError:
            pass
    return board_path


def refresh_board(ctx: Ctx) -> None:
    board_path = ctx.config.get("board", "")
    if not board_path:
        return
    try:
        render_board(ctx.config.get("ledger", ""), board_path)
    except Exception:
        if not ctx.board_warned:
            print("⚠️ 无法刷新本地看板，继续运行", file=sys.stderr, flush=True)
            ctx.board_warned = True


def progress_state(ctx: Ctx, rc: int) -> str:
    if ctx.stopped:
        return "stopped"
    if ctx.canceled:
        return "canceled"
    return "done" if rc == 0 else "failed"


def resolve_model_effort(args, is_review: bool, config=None) -> tuple[str, str]:
    backend = args.backend
    configured = (config or {}).get("models", {}).get(backend, "")
    if is_review:
        review_default = {"claude": "opus", "qoder": "Ultimate"}.get(backend, "")
        model = args.model or review_default or configured
    else:
        regular_default = {"claude": "sonnet", "qoder": "DeepSeek-Flash"}.get(backend, "")
        model = args.model or configured or regular_default
    if backend == "codex":
        return model, args.effort or ("high" if is_review else "medium")
    if backend == "claude":
        return model, args.effort or ("high" if is_review else "medium")
    if backend == "qoder":
        return model, args.effort or "high"
    return model, ""


def write_report(ctx: Ctx, body: str, rc: int, ui: UI) -> None:
    ctx.out_file.write_text(body or "", encoding="utf-8")
    if not body and rc == 0:
        ui.status("⚠️", "报告内容为空")


def _killpg(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def _note_stderr(ctx: Ctx, err_out, text: str) -> None:
    """Record a runner diagnostic on the worker's stderr stream, or in stderr.log if it cannot write."""
    write = getattr(err_out, "write", None)
    if write is not None:
        write(text)
        flush = getattr(err_out, "flush", None)
        if flush is not None:
            flush()
        return
    try:
        with ctx.stderr_file.open("a", encoding="utf-8") as fh:
            fh.write(text)
    except OSError:
        pass


def execute(ctx: Ctx, cmd, *, cwd=None, feed_bytes=None, sink, tick=None, heartbeat=None,
            select_timeout: float = 5.0, timeout=None, stderr_mode: str = "w", stderr_target=None) -> int:
    rc = 0
    start = time.monotonic()
    # Errors always name the user-supplied binary, even when we launch a resolved entry instead.
    orig_bin = cmd[0]
    cmd = launch_argv(orig_bin) + list(cmd[1:])
    # stderr_target: a stream or subprocess constant for helper processes whose output must stay out
    # of stderr.log (the kimi server prints its local bearer token on startup).
    err_stream = (
        ctx.stderr_file.open(stderr_mode, encoding="utf-8")
        if stderr_target is None else contextlib.nullcontext(stderr_target)
    )
    with err_stream as err_out:
        try:
            proc, job, job_err = _resolve_spawn(
                cmd, cwd, feed_bytes is not None, err_out, ctx.backend,
                extra_env=(ctx.config or {}).get("env", {}).get(ctx.backend),
            )
        except FileNotFoundError:
            msg = f"❌ 找不到可执行文件 {orig_bin}，请确认已安装并在 PATH 中"
            _note_stderr(ctx, err_out, msg + "\n")
            print(msg, file=sys.stderr, flush=True)
            ctx.missing_bin = True
            return 127
        except OSError as exc:
            # Windows reports an unparsable image as ERROR_BAD_EXE_FORMAT (193) or
            # ERROR_EXE_MACHINE_TYPE_MISMATCH (216); both mean "not an executable".
            not_executable = isinstance(exc, PermissionError) or (
                IS_WIN and getattr(exc, "winerror", None) in (193, 216)
            )
            if not_executable:
                msg = f"❌ 无权限执行 {orig_bin}: {exc}"
                _note_stderr(ctx, err_out, msg + "\n")
                print(msg, file=sys.stderr, flush=True)
                return 126
            msg = f"❌ 启动失败 {orig_bin}: {exc}"
            _note_stderr(ctx, err_out, msg + "\n")
            print(msg, file=sys.stderr, flush=True)
            return 127

        pgid = proc.pid
        if IS_WIN and job is None:
            # Written now and flushed: the runner may be hard-killed before it can finish.
            _note_stderr(
                ctx, err_out,
                f"⚠️ Job Object 不可用（{job_err}），进程树回收回退为按父子关系终止；"
                "执行器自身被强行结束时 worker 可能残留\n",
            )
        cancel = {"deadline": None, "killed": False}
        timed_out = {"hit": False}

        def forward_sig(signum: int, _frame: object) -> None:
            ctx.canceled = True
            ctx.cancel_sig = int(signum)
            if cancel["deadline"] is not None:
                cancel["killed"] = True
                _hard_kill_tree(proc, job)
                return
            if IS_WIN and not _has_console():
                # No console: no graceful delivery path exists, so kill the tree now instead of
                # idling out the grace period.
                cancel["killed"] = True
                _hard_kill_tree(proc, job)
                return
            cancel["deadline"] = time.monotonic() + CANCEL_GRACE
            if IS_WIN:
                _terminate_tree(proc, job)
            else:
                _killpg(pgid, signum)

        old_handlers = {}
        for sig in _signal_names():
            try:
                old_handlers[sig] = signal.signal(sig, forward_sig)
            except (ValueError, OSError):
                pass
        ctx.cancel_handler = forward_sig

        sel = None
        stdout_q = None
        fd = None
        eof = {"done": False}
        try:
            if feed_bytes is not None:
                def feed_stdin() -> None:
                    assert proc.stdin is not None
                    try:
                        proc.stdin.write(feed_bytes)
                        proc.stdin.flush()
                    except (BrokenPipeError, OSError):
                        pass
                    finally:
                        try:
                            proc.stdin.close()
                        except (BrokenPipeError, OSError):
                            pass

                threading.Thread(target=feed_stdin, daemon=True).start()

            assert proc.stdout is not None
            if IS_WIN:
                stdout_q = _start_stdout_reader(proc)
            else:
                fd = proc.stdout.fileno()
                os.set_blocking(fd, False)
                sel = selectors.DefaultSelector()
                sel.register(proc.stdout, selectors.EVENT_READ)

                def pump() -> None:
                    for _ in range(16):
                        if eof["done"]:
                            return
                        try:
                            chunk = os.read(fd, 65536)
                        except (BlockingIOError, InterruptedError):
                            return
                        except OSError:
                            eof["done"] = True
                            return
                        if not chunk:
                            eof["done"] = True
                            return
                        sink.feed(chunk)

            drain_deadline = None
            while True:
                now = time.monotonic()
                if cancel["deadline"] is not None and not cancel["killed"] and now >= cancel["deadline"]:
                    cancel["killed"] = True
                    _hard_kill_tree(proc, job)
                if timeout is not None and not timed_out["hit"] and (now - start) >= timeout:
                    timed_out["hit"] = True
                    _hard_kill_tree(proc, job)

                if not eof["done"]:
                    # While draining after leader exit, poll the inherited pipe briefly.
                    wait = 0.1 if drain_deadline is not None else min(select_timeout, 0.2)
                    if IS_WIN:
                        try:
                            chunk = stdout_q.get(timeout=wait)
                        except queue.Empty:
                            chunk = None
                        while chunk is not None:
                            if not chunk:
                                eof["done"] = True
                                break
                            sink.feed(chunk)
                            try:
                                chunk = stdout_q.get_nowait()
                            except queue.Empty:
                                break
                    else:
                        try:
                            sel.select(timeout=wait)
                        except (OSError, ValueError):
                            eof["done"] = True
                        else:
                            pump()
                else:
                    # stdout closed but the leader may still be running: keep polling.
                    time.sleep(0.05)

                if tick is not None:
                    tick()
                if heartbeat is not None:
                    heartbeat()
                progress_tick(ctx)

                exited = proc.poll() is not None
                if exited and eof["done"]:
                    break
                if exited and not eof["done"]:
                    # A grandchild inherited stdout: drain briefly, then stop waiting.
                    if drain_deadline is None:
                        drain_deadline = time.monotonic() + DRAIN_DEADLINE
                    elif time.monotonic() >= drain_deadline:
                        if stdout_q is not None:
                            _drain_stdout_q(stdout_q, sink, eof)
                        eof["done"] = True
                        break
                if timed_out["hit"] and exited:
                    if stdout_q is not None:
                        _drain_stdout_q(stdout_q, sink, eof)
                    break

            wrc = proc.wait()
            rc = 124 if timed_out["hit"] else wrc
        finally:
            try:
                sink.finish()
            except Exception:
                pass
            if sel is not None:
                sel.close()
            for sig, old in old_handlers.items():
                try:
                    signal.signal(sig, old)
                except (ValueError, OSError):
                    pass
            # Always reclaim the process tree we created: the leader may already be gone while a
            # grandchild still holds the pipe or keeps working.
            if IS_WIN:
                _hard_kill_tree(proc, job)
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
                _close_job(job)
                # Deliberately not closing proc.stdout: the reader thread may still be blocked in
                # read1 holding the buffer lock, and closing would then block. The daemon thread
                # exits once the tree is dead and the pipe's writers are gone.
            else:
                _killpg(pgid, signal.SIGTERM)
                grace_until = (
                    cancel["deadline"]
                    if (cancel["deadline"] is not None and not cancel["killed"])
                    else (time.monotonic() + 1.0)
                )
                while not cancel["killed"] and time.monotonic() < grace_until:
                    try:
                        os.kill(-pgid, 0)
                    except ProcessLookupError:
                        break
                    except PermissionError:
                        pass
                    time.sleep(0.05)
                _killpg(pgid, signal.SIGKILL)
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
                if proc.stdout is not None:
                    try:
                        proc.stdout.close()
                    except OSError:
                        pass
            ctx.cancel_handler = None

    # A job-terminated Windows process reports a big NTSTATUS (or the job's 1); use the signal
    # number the caller sent instead, matching POSIX's 128+signum.
    if IS_WIN and ctx.canceled and not timed_out["hit"]:
        rc = 128 + ctx.cancel_sig
    if rc < 0:
        rc = 128 + abs(rc)
    if tick is not None:
        tick()
    return rc


def run_codex(ctx: Ctx, ui: UI) -> tuple[int, int, str]:
    a = ctx.a
    stage = ctx.out_dir / f".out.stage.{os.getpid()}.md"
    stage.unlink(missing_ok=True)

    cmd = [resolve_bin("codex", ctx.config), "exec", "-C", ctx.repo]
    auto_provider = detect_codex_provider() if a.include_user_config is None else ""
    if auto_provider:
        ctx.include_user_config = True
        ui.status("ℹ️", f"检测到自定义 Codex provider ({auto_provider})，已自动保留用户配置", activity=False)
    if not ctx.include_user_config:
        cmd.append("--ignore-user-config")
    cmd.append("--dangerously-bypass-approvals-and-sandbox")
    if a.skip_git_repo_check:
        cmd.append("--skip-git-repo-check")
    if a.ephemeral:
        cmd.append("--ephemeral")
    if ctx.model:
        cmd.extend(["-m", ctx.model])
    cmd.extend([
        "-c", f"model_reasoning_effort={ctx.effort}",
        "-c", f"service_tier={a.tier}",
    ])
    if auto_provider:
        cmd.extend(["-c", "model_reasoning_summary=concise"])
    if not ctx.is_review:
        cmd.extend(["-c", f"developer_instructions={PROGRESS_HINT}"])

    if a.resume is not None:
        cmd.extend(["resume", "--json", "-o", str(stage), a.resume, "-"])
    elif a.fork is not None:
        cmd.extend(["fork", "--json", "-o", str(stage), a.fork, "-"])
    elif ctx.is_review:
        cmd.extend(["review", "--json", "-o", str(stage)])
        if a.base:
            cmd.extend(["--base", a.base])
        elif a.commit:
            cmd.extend(["--commit", a.commit])
        elif a.uncommitted:
            cmd.append("--uncommitted")
        elif ctx.prompt.strip():
            cmd.append("-")
    else:
        cmd.extend(["--json", "-o", str(stage), "-"])

    st = {
        "sid": "", "steps": 0, "last_agent_text": "", "pending_note": "",
        "last_files_sig": "", "last_test_announce": -1e9, "active_tests": set(),
        "is_error": False,
    }

    def flush_pending_note() -> None:
        if st["pending_note"]:
            cleaned = clean_progress_text(st["pending_note"])
            st["pending_note"] = ""
            if cleaned:
                ui.note(cleaned)
                st["last_files_sig"] = ""

    def handle_event(ev: dict) -> None:
        etype = ev.get("type", "")
        if etype == "thread.started":
            st["sid"] = ev.get("thread_id", "")
            if st["sid"] and not a.ephemeral:
                ctx.sid_file.write_text(st["sid"] + "\n", encoding="utf-8")
        elif etype == "item.started":
            flush_pending_note()
            item = ev.get("item") or {}
            if item.get("type") == "command_execution":
                cstr = item.get("command", "")
                if isinstance(cstr, str) and TEST_BUILD_RE.search(cstr):
                    st["active_tests"].add(item.get("id", ""))
                    if (time.monotonic() - st["last_test_announce"]) >= 15.0:
                        ui.sub("🧪", "运行测试/检查中…")
                        st["last_test_announce"] = time.monotonic()
        elif etype == "item.completed":
            item = ev.get("item") or {}
            itype = item.get("type", "")
            if itype == "agent_message":
                txt = item.get("text", "")
                if txt.strip():
                    flush_pending_note()
                    st["last_agent_text"] = txt
                    st["pending_note"] = txt
            elif itype == "file_change":
                flush_pending_note()
                st["steps"] += 1
                paths = []
                for ch in item.get("changes") or []:
                    p = ch.get("path", "")
                    if p:
                        paths.append(short_path(p, ctx.repo))
                if paths:
                    sig_str = ", ".join(dict.fromkeys(paths))
                    if sig_str != st["last_files_sig"]:
                        ui.sub("✏️", sig_str)
                        st["last_files_sig"] = sig_str
            elif itype == "command_execution":
                flush_pending_note()
                st["steps"] += 1
                iid = item.get("id", "")
                rc_cmd = item.get("exit_code")
                if iid in st["active_tests"]:
                    st["active_tests"].discard(iid)
                    if rc_cmd not in (0, None):
                        ui.sub("⚠️", f"测试未通过 (exit={rc_cmd})，继续修复…")
                        st["last_test_announce"] = -1e9
            elif itype in ("mcp_tool_call", "web_search"):
                flush_pending_note()
                st["steps"] += 1
        elif etype == "turn.completed":
            st["pending_note"] = ""
            st["is_error"] = False
        elif etype == "turn.failed":
            st["is_error"] = True
            err = ev.get("error")
            if isinstance(err, dict):
                emsg = err.get("message") or json.dumps(err, ensure_ascii=False)
            else:
                emsg = ev.get("message") or err or str(ev)
            if AUTH_CONNECTION_RE.search(str(emsg)):
                ctx.auth_or_connection_error = True
            ui.status("⚠️", f"错误: {str(emsg)[:160]}")
        elif etype == "error":
            emsg = ev.get("message") or str(ev)
            if AUTH_CONNECTION_RE.search(str(emsg)):
                ctx.auth_or_connection_error = True
            ui.status("⚠️", f"重试/提示: {str(emsg)[:160]}")

    def heartbeat() -> None:
        ui.heartbeat(a.heartbeat, st["steps"])

    try:
        with ctx.events_file.open("w", encoding="utf-8") as ev_out:
            rc = execute(
                ctx,
                cmd,
                feed_bytes=None if ctx.fixed_review_target else ctx.prompt.encode("utf-8"),
                sink=jsonl_sink(ev_out, handle_event),
                heartbeat=heartbeat,
            )
        if rc == 0 and st["is_error"]:
            rc = 1
        if stage.exists() and stage.stat().st_size > 0:
            try:
                os.replace(str(stage), str(ctx.out_file))
            except OSError:
                shutil.move(str(stage), str(ctx.out_file))
        elif st["last_agent_text"]:
            write_report(ctx, st["last_agent_text"], rc, ui)
        elif rc == 0:
            write_report(ctx, "", rc, ui)
    finally:
        stage.unlink(missing_ok=True)
    return rc, st["steps"], ""


def run_claude_like(ctx: Ctx, ui: UI) -> tuple[int, int, str]:
    a = ctx.a
    backend = ctx.backend
    bin_path = resolve_bin(backend, ctx.config)
    if backend == "claude":
        cmd = [
            bin_path, "-p", "--verbose", "--output-format", "stream-json",
            "--dangerously-skip-permissions", "--model", ctx.model,
            "--effort", ctx.effort, "--append-system-prompt", PROGRESS_HINT,
        ]
    else:
        cmd = [
            bin_path, "-p", "-w", ctx.repo, "--dangerously-skip-permissions",
            "--output-format", "stream-json", "-m", ctx.model,
            "--reasoning-effort", ctx.effort, "--append-system-prompt", PROGRESS_HINT,
        ]
    if not ctx.include_user_config:
        cmd.extend(["--strict-mcp-config", "--setting-sources", "project,local"])

    sid = ""
    if a.resume is not None:
        sid = a.resume
        cmd.extend(["-r", sid])
        ctx.sid_file.write_text(sid + "\n", encoding="utf-8")
    elif a.fork is not None:
        # Publish the parent only after the backend reports the actual new session ID.
        sid = a.fork
        cmd.extend(["-r", sid, "--fork-session"])
    elif a.ephemeral:
        cmd.append("--no-session-persistence")
    else:
        sid = str(uuid.uuid4()).lower()
        cmd.extend(["--session-id", sid])
        ctx.sid_file.write_text(sid + "\n", encoding="utf-8")

    st = {
        "sid": sid, "steps": 0, "seen_texts": set(), "buffered_texts": {},
        "flushed_mids": set(), "seen_tools": set(), "last_assistant_text": "",
        "final_result_text": "", "total_cost_usd": None, "total_credits": None,
        "last_files_sig": "", "last_test_announce": -1e9, "is_error": False,
    }

    def flush_mid(mid: str) -> None:
        chunks = st["buffered_texts"].pop(mid, [])
        st["flushed_mids"].add(mid)
        for t in chunks:
            cleaned = clean_progress_text(t)
            if cleaned:
                ui.note(cleaned)
                st["last_files_sig"] = ""

    def handle_event(ev: dict) -> None:
        etype = ev.get("type", "")
        ev_sid = ev.get("session_id")
        if ev_sid and ev_sid != st["sid"]:
            st["sid"] = ev_sid
            if not a.ephemeral:
                ctx.sid_file.write_text(ev_sid + "\n", encoding="utf-8")

        if etype == "assistant":
            msg = ev.get("message") or {}
            mid = str(msg.get("id") or "default")
            stop_reason = msg.get("stop_reason")
            blocks = msg.get("content") or []
            has_tool = any(isinstance(b, dict) and b.get("type") == "tool_use" for b in blocks)

            for block in blocks:
                if not isinstance(block, dict) or block.get("type") != "text":
                    continue
                txt = block.get("text", "")
                key = (mid, txt.strip())
                if txt.strip() and key not in st["seen_texts"]:
                    st["seen_texts"].add(key)
                    st["last_assistant_text"] = txt
                    if mid in st["flushed_mids"] or has_tool or stop_reason == "tool_use":
                        cleaned = clean_progress_text(txt)
                        if cleaned:
                            ui.note(cleaned)
                            st["last_files_sig"] = ""
                        st["flushed_mids"].add(mid)
                    elif stop_reason != "end_turn":
                        st["buffered_texts"].setdefault(mid, []).append(txt)

            if stop_reason == "tool_use" or has_tool:
                flush_mid(mid)
            elif stop_reason == "end_turn":
                st["buffered_texts"].pop(mid, None)

            for block in blocks:
                if not isinstance(block, dict) or block.get("type") != "tool_use":
                    continue
                tid = str(block.get("id") or "")
                if tid and tid in st["seen_tools"]:
                    continue
                if tid:
                    st["seen_tools"].add(tid)
                st["steps"] += 1
                tname = block.get("name", "")
                tinp = block.get("input") or {}
                if tname in EDIT_TOOLS:
                    fp = tinp.get("file_path") or tinp.get("path") or ""
                    if fp:
                        rp = short_path(fp, ctx.repo)
                        if rp != st["last_files_sig"]:
                            ui.sub("✏️", rp)
                            st["last_files_sig"] = rp
                elif tname in BASH_TOOLS:
                    cstr = tinp.get("command", "")
                    if isinstance(cstr, str) and TEST_BUILD_RE.search(cstr) and (time.monotonic() - st["last_test_announce"]) >= 15.0:
                        ui.sub("🧪", "运行测试/检查中…")
                        st["last_test_announce"] = time.monotonic()
                elif tname in TASK_TOOLS:
                    desc = tinp.get("description") or tinp.get("subagent_type") or "subagent"
                    ui.sub("🤝", f"子代理: {desc}")

        elif etype == "result":
            st["buffered_texts"].clear()
            if isinstance(ev.get("result"), str) and ev["result"].strip():
                st["final_result_text"] = ev["result"]
            if isinstance(ev.get("total_cost_usd"), (int, float)):
                st["total_cost_usd"] = ev["total_cost_usd"]
            if ev.get("total_credits") is not None:
                st["total_credits"] = ev["total_credits"]
            if ev.get("is_error"):
                st["is_error"] = True
                detail = str(ev.get("subtype") or ev.get("result") or "unknown error")
                if AUTH_CONNECTION_RE.search(detail):
                    ctx.auth_or_connection_error = True
                ui.status("⚠️", f"{ctx.title} 错误: {detail[:160]}")

    feed = f"{ctx.prompt.rstrip()}\n\n[注：{PROGRESS_HINT}]\n".encode("utf-8")
    with ctx.events_file.open("w", encoding="utf-8") as ev_out:
        rc = execute(
            ctx,
            cmd,
            cwd=ctx.repo if backend == "claude" else None,
            feed_bytes=feed,
            sink=jsonl_sink(ev_out, handle_event),
            heartbeat=lambda: ui.heartbeat(a.heartbeat, st["steps"]),
        )

    if rc == 0 and st["is_error"]:
        rc = 1

    write_report(ctx, st["final_result_text"] or st["last_assistant_text"], rc, ui)

    if backend == "qoder" and ctx.stderr_file.exists():
        for eline in ctx.stderr_file.read_text(errors="ignore").splitlines():
            if "not available right now" in eline:
                ui.status("⚠️", f"模型回退: {eline.strip()}")

    return rc, st["steps"], fmt_cost(st["total_cost_usd"], st["total_credits"])


class SwarmSetupError(Exception):
    """The kimi session could not be put into swarm mode; the message is safe to log."""


def _free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _kimi_api(opener, base: str, token: str, method: str, path: str, body=None) -> dict:
    """Call the local kimi server and return its `data` object."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method)
    req.add_header("Authorization", "Bearer " + token)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with opener.open(req, timeout=20) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise SwarmSetupError(f"{method} {path} 返回 HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise SwarmSetupError(f"{method} {path} 失败: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("code") != 0 or not isinstance(payload.get("data"), dict):
        raise SwarmSetupError(f"{method} {path} 返回异常: {json.dumps(payload, ensure_ascii=False)[:300]}")
    return payload["data"]


def kimi_swarm_session(ctx: Ctx, ui: UI) -> str:
    """Put the session this run will use into Kimi swarm mode and return its ID ("" on failure).

    Print mode never turns swarm mode on: "/swarm ..." reaches the model as plain text, and the
    model's own AgentSwarm call is rejected because only a user-side switch may enter it. The local
    kimi server can enter it, and the enter event is durable, so kimi -S keeps the session in swarm
    mode after the server is gone. The server's bearer token stays in memory: its output is never
    written to stderr.log.
    """
    a = ctx.a
    ui.status("🤝", "正在开启 swarm 模式…")
    state = {"port": 0, "token": "", "sid": "", "error": "", "done": False, "tail": []}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def server_line(line: bytes) -> None:
        text = line.decode("utf-8", errors="replace").rstrip()
        state["tail"] = (state["tail"] + [text])[-15:]
        found = KIMI_SERVER_URL_RE.search(text)
        if found and not state["token"]:
            state["port"], state["token"] = int(found.group(1)), found.group(2)

    def prepare() -> None:
        if not state["token"] or state["done"]:
            return
        base = f"http://127.0.0.1:{state['port']}"
        token = state["token"]
        error, sid = "", ""
        try:
            for attempt in range(6):
                try:
                    _kimi_api(opener, base, token, "GET", "/api/v1/healthz")
                    break
                except SwarmSetupError:
                    if attempt == 5:
                        raise
                    time.sleep(0.5)
            if a.resume is not None:
                sid = a.resume.strip()
                if not KIMI_SESSION_RE.fullmatch(sid):
                    raise SwarmSetupError(f"会话 ID 无效: {sid[:80]!r}")
                _kimi_api(opener, base, token, "POST", f"/api/v1/sessions/{sid}/profile",
                          {"agent_config": {"swarm_mode": True}})
            else:
                created = _kimi_api(opener, base, token, "POST", "/api/v1/sessions", {
                    "title": f"agent-worker: {ctx.repo_name}",
                    "metadata": {"cwd": os.path.abspath(ctx.repo)},
                    "agent_config": {"swarm_mode": True},
                })
                sid = str(created.get("id") or "")
                if not KIMI_SESSION_RE.fullmatch(sid):
                    raise SwarmSetupError(f"新建会话返回的 ID 无效: {sid[:80]!r}")
                # default_plan_mode applies to server-created sessions and print mode cannot approve a
                # plan, so leave Plan mode here or the worker could only write the plan file.
                _kimi_api(opener, base, token, "POST", f"/api/v1/sessions/{sid}/profile",
                          {"agent_config": {"plan_mode": False, "swarm_mode": True}})
        except SwarmSetupError as exc:
            error, sid = str(exc), ""
        # Shut the server down either way: kimi -S cannot open a session it still holds, and a
        # failure must surface now rather than at the timeout.
        try:
            _kimi_api(opener, base, token, "POST", "/api/v1/shutdown", {})
        except SwarmSetupError as exc:
            error = error or f"会话已就绪，但无法正常关闭本地服务: {exc}"
            sid = ""
        state.update({"done": True, "sid": sid, "error": error})

    rc = execute(
        ctx,
        [resolve_bin("kimi", ctx.config), "web", "--no-open", "--port", str(_free_loopback_port())],
        sink=LineSink(server_line),
        tick=prepare,
        stderr_target=subprocess.STDOUT,
        timeout=KIMI_SWARM_TIMEOUT,
    )
    if ctx.canceled or ctx.missing_bin:
        return ""
    if state["sid"]:
        return state["sid"]

    token = state["token"]
    tail = [
        KIMI_TOKEN_REDACT_RE.sub(r"\1<token>", line.replace(token, "<token>") if token else line)
        for line in state["tail"]
    ]
    message = "\n".join([f"❌ 未能为 kimi 开启 swarm 模式: {state['error'] or f'本地服务未就绪 (exit {rc})'}", *tail])
    with ctx.stderr_file.open("a", encoding="utf-8") as fh:
        fh.write(message + "\n")
    print(message, file=sys.stderr, flush=True)
    return ""


def run_kimi(ctx: Ctx, ui: UI) -> tuple[int, int, str]:
    a = ctx.a
    bin_path = resolve_bin("kimi", ctx.config)

    fork_ran = False
    resume_sid = ""
    if a.swarm:
        resume_sid = kimi_swarm_session(ctx, ui)
        if ctx.missing_bin:
            return 127, 0, ""
        if ctx.canceled:
            return 128 + ctx.cancel_sig, 0, ""
        if not resume_sid:
            return 1, 0, ""
        ctx.sid_file.write_text(resume_sid + "\n", encoding="utf-8")
    elif a.fork is not None:
        fork_sink = RawSink()
        fork_rc = execute(
            ctx,
            [bin_path, "fork", a.fork, "--yes", "--cwd", ctx.repo],
            sink=fork_sink,
            timeout=KIMI_FORK_TIMEOUT,
        )
        fork_ran = True
        combined = bytes(fork_sink.data).decode("utf-8", errors="replace")
        if ctx.stderr_file.exists():
            combined += ctx.stderr_file.read_text(encoding="utf-8", errors="replace")
        match = re.search(r"Forked to (session_\S+)", combined)
        if ctx.missing_bin:
            return 127, 0, ""
        if ctx.canceled:
            return 128 + ctx.cancel_sig, 0, ""
        if fork_rc == 124:
            msg = "❌ Kimi fork 超时（30s）"
        elif fork_rc != 0 or not match:
            if fork_rc == 0:
                fork_rc = 1
            msg = f"❌ Kimi fork 失败 (exit {fork_rc}): {combined.strip()[:300]}"
        else:
            msg = ""
        if msg:
            with ctx.stderr_file.open("a", encoding="utf-8") as fh:
                fh.write(msg + "\n")
            print(msg, file=sys.stderr, flush=True)
            return fork_rc, 0, ""
        resume_sid = match.group(1)
        ctx.sid_file.write_text(resume_sid + "\n", encoding="utf-8")
    elif a.resume is not None:
        resume_sid = a.resume
        ctx.sid_file.write_text(resume_sid + "\n", encoding="utf-8")

    full_prompt = f"{ctx.prompt.rstrip()}\n\n[注：{PROGRESS_HINT}]\n"
    prompt_file = None
    use_file = len(full_prompt.encode("utf-8")) > KIMI_PROMPT_FILE_THRESHOLD
    if IS_WIN:
        # If we still cannot resolve the wrapper, args would go through cmd.exe re-parsing.
        launch = launch_argv(bin_path)
        if len(launch) == 1 and pathlib.Path(launch[0]).suffix.lower() in (".cmd", ".bat"):
            use_file = True
    if use_file:
        prompt_file = ctx.out_dir / f".prompt.{os.getpid()}.md"
        write_private_text(prompt_file, full_prompt)
        arg_prompt = f"Read all instructions from {prompt_file} and execute them."
    else:
        arg_prompt = full_prompt

    cmd = [bin_path, "--output-format", "stream-json"]
    if resume_sid:
        cmd.extend(["-S", resume_sid])
    if ctx.model:
        cmd.extend(["-m", ctx.model])
    cmd.extend(["-p", arg_prompt])

    st = {"steps": 0, "last_assistant_text": "", "is_error": False, "tool_seen": set()}

    def handle_event(ev: dict) -> None:
        role = ev.get("role", "")
        etype = ev.get("type", "")
        if role == "meta" and etype == "session.resume_hint":
            new_sid = ev.get("session_id")
            if new_sid:
                ctx.sid_file.write_text(str(new_sid) + "\n", encoding="utf-8")
            return
        if role == "error" or etype == "error":
            st["is_error"] = True
            msg = ev.get("message") or ev.get("content") or str(ev)
            ui.status("⚠️", f"错误: {str(msg)[:160]}")
            return
        if role != "assistant":
            return

        txt = content_text(ev.get("content"))
        tools = ev.get("tool_calls") or []
        if tools:
            if txt.strip():
                cleaned = clean_progress_text(txt)
                if cleaned:
                    ui.note(cleaned)
            handle_tools(tools, ctx, ui, st, st["tool_seen"])
        elif txt.strip():
            st["last_assistant_text"] = txt

    try:
        with ctx.events_file.open("w", encoding="utf-8") as ev_out:
            rc = execute(
                ctx,
                cmd,
                cwd=ctx.repo,
                sink=jsonl_sink(ev_out, handle_event),
                heartbeat=lambda: ui.heartbeat(a.heartbeat, st["steps"]),
                stderr_mode="a" if fork_ran else "w",
            )
    finally:
        if prompt_file is not None:
            prompt_file.unlink(missing_ok=True)

    if rc == 0 and st["is_error"]:
        rc = 1
    write_report(ctx, st["last_assistant_text"], rc, ui)
    return rc, st["steps"], ""


def validate_dsh_model(ap: argparse.ArgumentParser, model: str) -> None:
    if not model:
        return
    provider, sep, model_name = model.partition("/")
    if (
        not sep or not DSH_PROVIDER_RE.fullmatch(provider)
        or not DSH_MODEL_RE.fullmatch(model_name)
    ):
        ap.error(
            "dsh model must be <provider>/<model>, for example -m deepseek/deepseek-chat; "
            "run: run_worker.py models dsh"
        )


def run_dsh(ctx: Ctx, ui: UI) -> tuple[int, int, str]:
    a = ctx.a
    resolved = resolve_dsh_paths(ctx.config)
    if resolved is None:
        msg = dsh_missing_message(ctx.config)
        ctx.stderr_file.write_text(msg + "\n", encoding="utf-8")
        print(msg, file=sys.stderr, flush=True)
        ctx.missing_bin = True
        return 127, 0, ""

    exe, cli = resolved
    cmd = [exe, cli, "headless"]
    model_file = None
    try:
        for patch in ctx.config.get("dsh_patch", []):
            cmd.extend(["--patch", patch])
        if ctx.model:
            provider, model = ctx.model.split("/", 1)
            model_file = ctx.out_dir / f".dsh-model.{os.getpid()}.yml"
            write_private_text(
                model_file,
                f"- id: agent-default-model\n  config:\n    provider: {provider}\n    model: {model}\n",
            )
            cmd.extend(["--patch", str(model_file)])
        else:
            print(
                "提示: dsh 未指定模型，将使用它自己的默认路由；需要时用 -m <provider>/<model> 指定",
                file=sys.stderr,
                flush=True,
            )
        cmd.extend(["--json", "--permission-mode", "danger-full-access", "--approval-policy", "never"])
        if a.resume is not None:
            cmd.extend(["--session-id", a.resume])
            ctx.sid_file.write_text(a.resume + "\n", encoding="utf-8")
        cmd.append("-")

        st = {
            "steps": 0, "pending": "", "final": "", "is_error": False, "seen_calls": set(),
        }

        def flush_pending() -> None:
            cleaned = clean_progress_text(st["pending"])
            st["pending"] = ""
            if cleaned:
                ui.note(cleaned)

        def error_message(value) -> str:
            if isinstance(value, dict):
                nested = value.get("error")
                if isinstance(nested, dict) and nested.get("message"):
                    return str(nested["message"])
                if value.get("message"):
                    return str(value["message"])
            return str(value or "unknown error")

        def handle_event(ev: dict) -> None:
            etype = ev.get("type", "")
            if etype == "session":
                sid = ev.get("sessionId", "")
                if sid:
                    ctx.sid_file.write_text(str(sid) + "\n", encoding="utf-8")
            elif etype == "text":
                text = ev.get("text", "")
                st["pending"] = text if isinstance(text, str) else ""
            elif etype == "tool_call":
                flush_pending()
                call_id = str(ev.get("callId") or "")
                if call_id and call_id in st["seen_calls"]:
                    return
                if call_id:
                    st["seen_calls"].add(call_id)
                st["steps"] += 1
                tool = str(ev.get("tool") or "")
                lowered = tool.lower()
                tool_input = ev.get("input") if isinstance(ev.get("input"), dict) else {}
                if lowered in (
                    "edit", "write", "multiedit", "notebookedit", "strreplacefile",
                    "writefile", "fs-write", "fs-edit",
                ):
                    path = tool_input.get("path") or tool_input.get("file_path") or ""
                    if path:
                        ui.sub("✏️", short_path(str(path), ctx.repo))
                elif lowered in ("bash", "shell", "pwsh", "powershell"):
                    command = tool_input.get("command", "")
                    if isinstance(command, str) and TEST_BUILD_RE.search(command):
                        ui.sub("🧪", "运行测试/检查中…")
                elif lowered in ("task", "agent", "subagent", "tool-subagent"):
                    ui.sub("🤝", f"子代理: {tool_input.get('description') or 'subagent'}")
                else:
                    path = tool_input.get("path") or tool_input.get("file_path") or ""
                    ui.sub("🔧", f"{tool} {short_path(str(path), ctx.repo)}" if path else tool)
            elif etype == "final":
                reason = ev.get("reason") if isinstance(ev.get("reason"), dict) else {}
                if reason.get("kind") == "error":
                    st["is_error"] = True
                    ui.status("⚠️", f"错误: {error_message(reason)}")
                else:
                    text = ev.get("text", "")
                    st["final"] = text if isinstance(text, str) and text else st["pending"]
            elif etype == "error":
                st["is_error"] = True
                ui.status("⚠️", f"错误: {ev.get('message') or 'unknown error'}")

        old_electron = os.environ.get("ELECTRON_RUN_AS_NODE")
        had_electron = "ELECTRON_RUN_AS_NODE" in os.environ
        feed = f"{ctx.prompt.rstrip()}\n\n[注：{PROGRESS_HINT}]\n".encode("utf-8")
        try:
            os.environ["ELECTRON_RUN_AS_NODE"] = "1"
            with ctx.events_file.open("w", encoding="utf-8") as ev_out:
                rc = execute(
                    ctx,
                    cmd,
                    cwd=ctx.repo,
                    feed_bytes=feed,
                    sink=jsonl_sink(ev_out, handle_event),
                    heartbeat=lambda: ui.heartbeat(a.heartbeat, st["steps"]),
                )
        finally:
            if had_electron:
                os.environ["ELECTRON_RUN_AS_NODE"] = old_electron
            else:
                os.environ.pop("ELECTRON_RUN_AS_NODE", None)
    finally:
        if model_file is not None:
            model_file.unlink(missing_ok=True)

    if rc == 0 and st["is_error"]:
        rc = 1
    write_report(ctx, st["final"] or st["pending"], rc, ui)
    return rc, st["steps"], ""


def _resolve_devin_sid(conn: sqlite3.Connection, sid: str) -> str:
    row = conn.execute("SELECT id FROM sessions WHERE id = ?", (sid,)).fetchone()
    if row:
        return str(row[0])
    rows = conn.execute("SELECT id FROM sessions WHERE id LIKE ? ORDER BY id", (sid + "%",)).fetchall()
    if len(rows) == 1:
        return str(rows[0][0])
    return ""


def run_devin(ctx: Ctx, ui: UI) -> tuple[int, int, str]:
    a = ctx.a
    bin_path = resolve_bin("devin", ctx.config)
    prompt_file = ctx.out_dir / f".prompt.{os.getpid()}.txt"
    write_private_text(prompt_file, f"{ctx.prompt.rstrip()}\n\n[注：{PROGRESS_HINT}]\n")

    cmd = [bin_path, "--permission-mode", "dangerous", "--respect-workspace-trust", "false"]
    if ctx.model:
        cmd.extend(["--model", ctx.model])
    if a.resume is not None:
        cmd.extend(["-r", a.resume])
    cmd.extend(["--prompt-file", str(prompt_file), "-p"])

    db_path = pathlib.Path(
        os.environ.get("AGENT_WORKER_DEVIN_DB")
        or os.environ.get("CLI_WORKER_DEVIN_DB")
        or (
            os.path.join(os.environ["APPDATA"], "devin", "cli", "sessions.db")
            if IS_WIN and os.environ.get("APPDATA")
            else os.path.expanduser("~/.local/share/devin/cli/sessions.db")
        )
    )
    real_repo = os.path.realpath(ctx.repo)
    launch_epoch = time.time() - 1.0
    st = {
        "sid": a.resume or "", "steps": 0, "nodes_seen": set(), "tool_seen": set(),
        "sid_written": False, "sid_ambiguous": False, "db_warned": False, "last_poll": -1e9,
    }
    db_state = {"pre_sids": set(), "baseline_nodes": set()}

    if db_path.exists():
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=0.5)
        except sqlite3.Error:
            conn = None
        if conn is not None:
            try:
                db_state["pre_sids"] = {str(r[0]) for r in conn.execute("SELECT id FROM sessions")}
                if a.resume is not None:
                    full = _resolve_devin_sid(conn, a.resume)
                    if full:
                        st["sid"] = full
                        db_state["baseline_nodes"] = {
                            str(r[0])
                            for r in conn.execute(
                                "SELECT node_id FROM message_nodes WHERE session_id = ?", (full,)
                            )
                        }
            except sqlite3.Error:
                pass
            finally:
                conn.close()

    if st["sid"]:
        ctx.sid_file.write_text(st["sid"] + "\n", encoding="utf-8")
        st["sid_written"] = True

    def warn_db_once(exc: Exception) -> None:
        if not st["db_warned"]:
            st["db_warned"] = True
            ui.status("⚠️", f"Devin 会话数据库读取异常: {str(exc)[:160]}")

    def poll_once(conn: sqlite3.Connection, ev_out) -> None:
        if st["sid_ambiguous"]:
            return
        if a.resume is None:
            rows = conn.execute(
                "SELECT id FROM sessions WHERE working_directory = ? AND last_activity_at >= ?",
                (real_repo, launch_epoch),
            ).fetchall()
            candidates = [str(r[0]) for r in rows if str(r[0]) not in db_state["pre_sids"]]
            if len(candidates) > 1:
                st["sid"] = ""
                st["sid_ambiguous"] = True
                ctx.sid_file.unlink(missing_ok=True)
                ui.status("⚠️", "无法确定本次 Devin 会话 ID（多个新会话），仅保留 stdout 报告")
                return
            if len(candidates) == 1 and not st["sid"]:
                st["sid"] = candidates[0]
                if not st["sid_written"]:
                    ctx.sid_file.write_text(st["sid"] + "\n", encoding="utf-8")
                    st["sid_written"] = True
        if not st["sid"]:
            return

        row = conn.execute("SELECT main_chain_id FROM sessions WHERE id = ?", (st["sid"],)).fetchone()
        main_id = row[0] if row else None
        rows = conn.execute(
            "SELECT node_id, parent_node_id, chat_message FROM message_nodes WHERE session_id = ?",
            (st["sid"],),
        ).fetchall()
        nodes = {}
        rowid_order = []
        for node_id, parent_id, chat in rows:
            if node_id in (None, ""):
                continue
            key = str(node_id)
            nodes[key] = (str(parent_id) if parent_id not in (None, "") else None, chat)
            rowid_order.append(key)

        if main_id not in (None, ""):
            chain = []
            seen = set()
            cur = str(main_id)
            while cur and cur in nodes and cur not in seen:
                seen.add(cur)
                chain.append(cur)
                cur = nodes[cur][0]
            chain.reverse()
        else:
            chain = rowid_order

        for key in chain:
            if key in db_state["baseline_nodes"] or key in st["nodes_seen"]:
                continue
            chat = nodes[key][1]
            raw = chat if isinstance(chat, str) else json.dumps(chat, ensure_ascii=False)
            ev_out.write(raw.rstrip("\n") + "\n")
            ev_out.flush()
            try:
                cm = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                cm = None
            if isinstance(cm, dict) and cm.get("role") == "assistant":
                tools = cm.get("tool_calls") or []
                if tools:
                    txt = content_text(cm.get("content"))
                    if txt.strip():
                        cleaned = clean_progress_text(txt)
                        if cleaned:
                            ui.note(cleaned)
                    handle_tools(tools, ctx, ui, st, st["tool_seen"])
            st["nodes_seen"].add(key)

    def poll_db(force: bool = False) -> None:
        if not db_path.exists():
            return
        now = time.monotonic()
        if not force and (now - st["last_poll"]) < DEVIN_POLL_INTERVAL:
            return
        st["last_poll"] = now
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=0.5)
        except sqlite3.Error as exc:
            if "locked" not in str(exc) and "busy" not in str(exc):
                warn_db_once(exc)
            return
        try:
            poll_once(conn, ev_out)
        except sqlite3.OperationalError as exc:
            text = str(exc)
            if "locked" not in text and "busy" not in text:
                warn_db_once(exc)
        except (sqlite3.DatabaseError, ValueError, TypeError, KeyError, OSError) as exc:
            warn_db_once(exc)
        finally:
            conn.close()

    sink = RawSink()
    ev_out = ctx.events_file.open("w", encoding="utf-8")
    try:
        rc = execute(
            ctx,
            cmd,
            cwd=ctx.repo,
            sink=sink,
            tick=poll_db,
            heartbeat=lambda: ui.heartbeat(a.heartbeat, st["steps"]),
            select_timeout=1.0,
        )
        poll_db(force=True)
    finally:
        ev_out.close()
        prompt_file.unlink(missing_ok=True)

    raw_text = bytes(sink.data).decode("utf-8", errors="replace")
    write_report(ctx, raw_text, rc, ui)
    return rc, st["steps"], ""


def allowed_settings(ap: argparse.ArgumentParser, config: dict, cfg_path: pathlib.Path):
    env_allowed = os.environ.get("AGENT_WORKER_ALLOWED", "").strip()
    if env_allowed:
        if env_allowed in ("*", "all"):
            return None, "AGENT_WORKER_ALLOWED"
        allowed = [b.strip() for b in env_allowed.split(",") if b.strip()]
        unknown = [b for b in allowed if b not in BACKENDS]
        if unknown:
            ap.error(f"invalid backend(s) in AGENT_WORKER_ALLOWED: {', '.join(unknown)}")
        return allowed, "AGENT_WORKER_ALLOWED"
    if "allowed_backends" not in config:
        return None, ""
    raw_list = config["allowed_backends"]
    if not isinstance(raw_list, list) or not all(isinstance(x, str) for x in raw_list):
        ap.error(f"allowed_backends in {cfg_path} must be a list of backend names")
    allowed = [b.strip() for b in raw_list if b.strip()]
    unknown = [b for b in allowed if b not in BACKENDS]
    if unknown:
        ap.error(f"invalid backend(s) in {cfg_path} allowed_backends: {', '.join(unknown)}")
    return allowed, str(cfg_path)


def read_kimi_settings():
    path = pathlib.Path.home() / ".kimi-code" / "config.toml"
    aliases = []
    default = ""
    top_level = True
    try:
        fh = path.open(encoding="utf-8", errors="replace")
    except OSError as exc:
        reason = f"文件不存在: {path}" if not path.exists() else f"无法读取 {path}: {exc}"
        return path, aliases, default, reason
    with fh:
        for line in fh:
            if re.match(r"^\s*\[", line):
                top_level = False
            header = re.match(
                r'^\s*\[models\.(?:"((?:\\.|[^"\\])*)"|([^\]\s"]+))\]\s*(?:#.*)?$',
                line.rstrip("\r\n"),
            )
            if header:
                if header.group(1) is not None:
                    raw = header.group(1)
                    try:
                        alias = json.loads('"' + raw + '"')
                    except (json.JSONDecodeError, ValueError):
                        alias = raw
                else:
                    alias = header.group(2)
                aliases.append(alias)
                continue
            if top_level:
                match = re.match(r'^\s*default_model\s*=\s*("(?:\\.|[^"\\])*")\s*(?:#.*)?$', line)
                if match:
                    try:
                        value = json.loads(match.group(1))
                        if isinstance(value, str):
                            default = value
                    except (json.JSONDecodeError, ValueError):
                        pass
    return path, aliases, default, ""


def read_codex_settings():
    home = pathlib.Path.home()
    cache_path = home / ".codex" / "models_cache.json"
    config_path = home / ".codex" / "config.toml"
    default = ""
    top_level = True
    try:
        fh = config_path.open(encoding="utf-8", errors="replace")
    except OSError:
        fh = None
    if fh is not None:
        with fh:
            for line in fh:
                if re.match(r"^\s*\[", line):
                    top_level = False
                if top_level:
                    match = re.match(r'^\s*model\s*=\s*("(?:\\.|[^"\\])*")\s*(?:#.*)?$', line)
                    if match:
                        try:
                            value = json.loads(match.group(1))
                            if isinstance(value, str):
                                default = value
                                break
                        except (json.JSONDecodeError, ValueError):
                            pass
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        raw_models = data["models"]
        models = [
            item["slug"] for item in raw_models
            if isinstance(item, dict) and isinstance(item.get("slug"), str)
        ] if isinstance(raw_models, list) else []
        error = ""
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        models = []
        if not cache_path.exists():
            error = f"文件不存在: {cache_path}"
        else:
            error = f"无法读取 {cache_path}: {exc}"
    return cache_path, default, models, error


def parse_dsh_dump(text: str) -> tuple[str, list]:
    default = ""
    models = []
    lines = text.splitlines()
    starts = [idx for idx, line in enumerate(lines) if re.match(r"^- id:", line)]
    for pos, start in enumerate(starts):
        end = starts[pos + 1] if pos + 1 < len(starts) else len(lines)
        for marker in range(start + 1, end):
            if lines[marker].startswith("# =="):
                end = marker
                break
        entry_id = lines[start].split(":", 1)[1].strip()
        block = lines[start + 1:end]
        if entry_id == "agent-default-model":
            provider = ""
            model = ""
            for line in block:
                match = re.match(r"^\s+provider:\s*([^\s#]+)\s*$", line)
                if match and DSH_PROVIDER_RE.fullmatch(match.group(1)):
                    provider = match.group(1)
                match = re.match(r"^\s+model:\s*([^\s#]+)\s*$", line)
                if match and DSH_MODEL_RE.fullmatch(match.group(1)):
                    model = match.group(1)
            if provider and model:
                default = f"{provider}/{model}"
        elif entry_id == "llm-pi-ai":
            provider = ""
            in_models = False
            models_indent = 0
            for line in block:
                if re.match(r"^ {6}[^\s]+:\s*$", line):
                    provider_match = re.match(r"^ {6}([A-Za-z0-9._-]+):\s*$", line)
                    provider = provider_match.group(1) if provider_match else ""
                    in_models = False
                    continue
                if not provider:
                    continue
                models_match = re.match(r"^(\s+)models:\s*$", line)
                if models_match:
                    in_models = True
                    models_indent = len(models_match.group(1))
                    continue
                if in_models and line.strip() and not line.lstrip().startswith("#"):
                    indent = len(line) - len(line.lstrip())
                    if indent <= models_indent:
                        in_models = False
                        continue
                    model_match = re.match(r"^\s+- id:\s*([^\s#]+)\s*$", line)
                    if model_match and DSH_MODEL_RE.fullmatch(model_match.group(1)):
                        models.append(f"{provider}/{model_match.group(1)}")
    return default, models


def dsh_model_settings(config: dict):
    source = "<cli.js> headless --dump-config"
    resolved = resolve_dsh_paths(config)
    if resolved is None:
        return source, "", [], "未找到 DeepSeek Harness；设置 AGENT_WORKER_DSH_BIN"
    exe, cli = resolved
    source = f"{cli} headless --dump-config"
    cmd = [exe, cli, "headless"]
    for patch in config.get("dsh_patch", []):
        cmd.extend(["--patch", patch])
    cmd.append("--dump-config")
    env = os.environ.copy()
    env["ELECTRON_RUN_AS_NODE"] = "1"
    try:
        proc = subprocess.run(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=env, timeout=30, check=False,
        )
    except subprocess.TimeoutExpired:
        return source, "", [], "dsh --dump-config 超时（30 秒）"
    except OSError as exc:
        return source, "", [], f"无法启动 dsh --dump-config: {exc}"
    if proc.returncode != 0:
        return source, "", [], f"dsh --dump-config 失败（退出码 {proc.returncode}）"
    text = proc.stdout.decode("utf-8", errors="replace")
    default, models = parse_dsh_dump(text)
    return source, default, models, ""


def collect_models(backend: str, config: dict):
    configured = config.get("models", {}).get(backend, "")
    if backend == "kimi":
        path, models, native_default, error = read_kimi_settings()
        source = "~/.kimi-code/config.toml"
    elif backend == "codex":
        path, native_default, models, error = read_codex_settings()
        source = "~/.codex/models_cache.json"
    elif backend == "dsh":
        source, native_default, models, error = dsh_model_settings(config)
    else:
        native_default = {"claude": "sonnet", "qoder": "DeepSeek-Flash"}.get(backend, "")
        models, error = DOCUMENTED_MODELS[backend], ""
        source = "文档常用名"
    return {
        "backend": backend,
        "source": source,
        "default": configured or native_default,
        "models": models,
        "from_config": bool(configured),
        "error": error,
    }


def models_main(argv) -> int:
    ap = argparse.ArgumentParser(prog="run_worker.py models")
    ap.add_argument("backend", nargs="?", choices=BACKENDS)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    config, _ = load_config(ap)
    backends = [args.backend] if args.backend else list(BACKENDS)
    results = [collect_models(backend, config) for backend in backends]
    if args.json:
        output = [
            {key: result[key] for key in ("backend", "source", "default", "models", "error")}
            for result in results
        ]
        safe_print(json.dumps(output[0] if args.backend else output, ensure_ascii=False))
        return 0
    for result in results:
        safe_print(f"{result['backend']}（来源: {result['source']}）")
        default = result["default"] or "未设置"
        suffix = f"（来自配置 models.{result['backend']}）" if result["from_config"] else ""
        safe_print(f"  默认: {default}{suffix}")
        for model in result["models"]:
            safe_print(f"  {model}")
        if result["error"]:
            safe_print(f"  无法离线枚举: {result['error']}")
    return 0


def status_main(argv) -> int:
    ap = argparse.ArgumentParser(prog="run_worker.py status")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--host", default="", choices=HOSTS + ("none",))
    args = ap.parse_args(argv)
    config, cfg_path = load_config(ap)
    host, evidence = resolve_host(ap, args.host)
    policy = config.get("self_dispatch", "deny")
    allowed, allowed_source = allowed_settings(ap, config, cfg_path)
    workers = []
    for backend in BACKENDS:
        is_self = host == backend and host in SELF_BACKENDS
        if backend == "dsh":
            resolved = resolve_dsh_paths(config)
            found = resolved is not None
            bin_path = resolved[1] if resolved else ""
        else:
            candidate = resolve_bin(backend, config)
            found_path = shutil.which(candidate)
            found = os.path.isfile(candidate) or bool(found_path)
            bin_path = found_path or (os.path.abspath(candidate) if found else "")
        backend_allowed = allowed is None or backend in allowed
        worker = {
            "backend": backend,
            "found": found,
            "bin": bin_path,
            "allowed": backend_allowed,
            "is_self": is_self,
            "dispatch": policy if is_self else "allow",
            "model": config.get("models", {}).get(backend, ""),
        }
        limit = parallel_limit(config, backend)
        if limit:
            worker["running"] = count_busy(backend, limit)
            worker["max_parallel"] = limit
        if backend == "kimi":
            worker["swarm"] = config.get("kimi_swarm", False)
        workers.append(worker)
    result = {
        "host": host, "host_evidence": evidence, "self_dispatch": policy, "workers": workers,
    }
    if args.json:
        safe_print(json.dumps(result, ensure_ascii=False))
        return 0

    if host == "unknown":
        safe_print("宿主: unknown")
    elif evidence in ("--host", "AGENT_WORKER_HOST"):
        safe_print(f"宿主: {host}（依据 {evidence}）")
    else:
        safe_print(f"宿主: {host}（依据环境变量 {evidence}）")
    if host in SELF_BACKENDS:
        policy_label = {"deny": "拒绝", "warn": "仅警告", "allow": "允许"}[policy]
        suffix = "（同名 worker 需要加 --allow-self；可在配置里改 self_dispatch）" if policy == "deny" else ""
        safe_print(f"派给自己: {policy_label}{suffix}")
    else:
        safe_print(f"派给自己: 不适用（宿主 {host} 没有同名 worker）")
    for worker in workers:
        backend = worker["backend"]
        parallel = (
            f" · 运行中 {worker['running']}/{worker['max_parallel']}"
            if "running" in worker else ""
        )
        if not worker["allowed"]:
            safe_print(f"❌ {backend} 已被 {allowed_source} 禁用{parallel}")
            continue
        if worker["is_self"]:
            relation = {
                "deny": "你自己 → 默认拒绝", "warn": "你自己 → 仅警告", "allow": "你自己 → 允许",
            }[policy]
        else:
            relation = "可派"
        swarm_default = " · swarm 默认开" if backend == "kimi" and config.get("kimi_swarm", False) else ""
        model = f" · 默认模型 {worker['model'] or '未设置'}"
        if worker["found"]:
            detail = f" · {worker['bin']}"
        elif backend == "dsh":
            detail = " · 未找到 DeepSeek Harness；用 AGENT_WORKER_DSH_BIN 指向 cli.js 或 DeepSeek Harness.exe"
        else:
            detail = " · 未找到"
        icon = "✅" if worker["found"] else "❌"
        safe_print(f"{icon} {backend:<8} {relation}{model}{detail}{swarm_default}{parallel}")
    safe_print("说明: zcode 目前只能当宿主，不能当 worker（原因见 README「宿主与 worker」一节）。")
    return 0


def stop_main(argv) -> int:
    ap = argparse.ArgumentParser(prog="run_worker.py stop")
    ap.add_argument("-d", "--out-dir", required=True, help="Output directory of the run to stop")
    args = ap.parse_args(argv)
    out_dir = pathlib.Path(os.path.abspath(os.path.expanduser(args.out_dir)))
    progress_file = out_dir / "progress.json"
    if not progress_file.is_file():
        ap.error(f"progress.json not found in {out_dir}")
    try:
        progress = json.loads(progress_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        ap.error(f"could not read progress.json in {out_dir}")
    if not isinstance(progress, dict):
        ap.error(f"invalid progress.json in {out_dir}")
    if progress.get("state") not in ("waiting_slot", "running"):
        safe_print("该运行已结束")
        return 0
    try:
        (out_dir / "STOP").touch(exist_ok=True)
    except OSError:
        ap.error(f"could not create STOP in {out_dir}")
    safe_print(f"已请求停止: {out_dir}")
    return 0


def board_main(argv) -> int:
    ap = argparse.ArgumentParser(prog="run_worker.py board")
    ap.add_argument("--out", default="", help="Output HTML file (overrides config board)")
    args = ap.parse_args(argv)
    config, cfg_path = load_config(ap)
    ledger = config.get("ledger", "")
    if not ledger:
        ap.error(f'board requires "ledger" in {cfg_path}; set it in the config')
    output = args.out or config.get("board", "")
    if not output:
        ap.error(f'board output is not configured; set "board" in {cfg_path} or pass --out')
    output_path = pathlib.Path(output).expanduser()
    try:
        render_board(ledger, output_path)
    except (OSError, UnicodeError, ValueError) as exc:
        ap.error(f"could not render board: {exc}")
    safe_print(str(pathlib.Path(os.path.abspath(output_path))))
    return 0


def handoff_main(argv) -> int:
    ap = argparse.ArgumentParser(prog="run_worker.py handoff")
    ap.add_argument("-d", "--out-dir", required=True)
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    out_dir = pathlib.Path(os.path.abspath(os.path.expanduser(args.out_dir)))
    progress_file = out_dir / "progress.json"
    if not progress_file.is_file():
        ap.error(f"progress.json not found in {out_dir}")
    try:
        progress = json.loads(progress_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        ap.error(f"could not read progress.json in {out_dir}")
    if not isinstance(progress, dict):
        ap.error(f"invalid progress.json in {out_dir}")

    state = {
        "waiting_slot": "等待空位", "running": "运行中", "done": "已结束",
        "failed": "失败", "stopped": "中止", "canceled": "已取消",
    }.get(progress.get("state"), str(progress.get("state", "未知")))
    sid = ""
    try:
        sid = (out_dir / "sid").read_text(encoding="utf-8").strip()
    except OSError:
        pass
    timeline_path = out_dir / "timeline.log"
    try:
        lines = timeline_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    omitted = max(0, len(lines) - 60)
    status_text = diff_stat = "Git 查询失败"
    repo = str(progress.get("repo", ""))
    if repo:
        try:
            inside = subprocess.run(["git", "-C", repo, "rev-parse", "--is-inside-work-tree"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
            if inside.returncode != 0 or inside.stdout.strip() != "true":
                status_text = diff_stat = "非 Git 工作树"
            else:
                status = subprocess.run(["git", "-C", repo, "status", "--porcelain"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
                diff = subprocess.run(["git", "-C", repo, "diff", "--stat"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
                if status.returncode == diff.returncode == 0:
                    status_text, diff_stat = status.stdout.rstrip() or "无", diff.stdout.rstrip() or "无"
        except (OSError, subprocess.TimeoutExpired):
            pass
    task = str(progress.get("task", ""))
    backend = str(progress.get("backend", ""))
    model = str(progress.get("model", ""))
    first_note = str(progress.get("first_note", ""))
    last_note = str(progress.get("last_note", ""))
    repo_files = "\n".join(line[3:] for line in status_text.splitlines()) if status_text not in ("无", "Git 查询失败", "非 Git 工作树") else status_text
    resume = f"同一个 worker 可续跑：run_worker.py {backend} --resume {sid} -C {repo} ..." if sid else "没有 session ID，不能使用 --resume。"
    checkpoints = progress.get("checkpoints", [])
    checkpoint_text = "\n".join(
        f"- {item.get('at', '')} · {board_elapsed(item.get('elapsed_s'))} · {item.get('steps', 0)} 步 · idle {item.get('idle_s', 0)}s · {item.get('last_note', '')}"
        for item in checkpoints if isinstance(item, dict)
    ) or "无"
    timeline_text = "\n".join(lines[-60:]) or "无"
    report = ""
    try:
        report = (out_dir / "out.md").read_text(encoding="utf-8", errors="replace")[-3000:]
    except OSError:
        pass
    report_section = f"\n\n## 已有报告\n````text\n{report}\n````" if report else ""
    content = (
        "## 概况\n"
        f"- task: {task}\n- backend: {backend}\n- model: {model}\n- 状态: {state}\n"
        f"- exit: {progress.get('exit', '—')}\n- started_at: {progress.get('started_at', '')}\n"
        f"- updated_at: {progress.get('updated_at', '')}\n- elapsed: {board_elapsed(progress.get('elapsed_s'))}\n"
        f"- steps: {progress.get('steps', 0)}\n- repo: {repo}\n- out_dir: {out_dir}\n"
        f"\n## 续跑\n{resume}\n\n## 开工计划\n{first_note or '无'}\n\n## 每小时检查点\n{checkpoint_text}"
        f"\n\n## 最近进展\n{last_note or '无'}\n\n## 过程记录\n（省略较早的 {omitted} 行）\n````text\n{timeline_text}\n````"
        f"\n\n## 仓库改动\nstatus --porcelain:\n````text\n{status_text}\n````\ndiff --stat:\n````text\n{diff_stat}\n````"
        f"{report_section}"
        f"\n\n## 交接提示词模板\n````text\n接手任务：{task}。上一个 worker（{backend} / {model}）在 {progress.get('updated_at', '')} {state}，原因：<由主会话填写>。\n"
        f"它的计划：{first_note}\n已完成：<由主会话根据下面记录填写>\n未完成或走错的方向：<由主会话填写>\n仓库当前改动：{repo_files}\n"
        "请在现有改动的基础上继续，先核对这些改动是否正确，再做最小完整修改并只运行受影响的必要检查。\n````\n"
    )
    output = pathlib.Path(os.path.abspath(os.path.expanduser(args.out))) if args.out else out_dir / "handoff.md"
    tmp = output.with_name(output.name + f".{os.getpid()}.tmp")
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        write_private_text(tmp, content)
        os.replace(str(tmp), str(output))
    except OSError as exc:
        ap.error(f"could not write handoff: {exc}")
    finally:
        tmp.unlink(missing_ok=True)
    safe_print(str(output))
    return 0


INSTALL_TARGETS = {
    "claude": ".claude/skills", "codex": ".codex/skills", "dsh": ".dsh/skills",
    "zcode": ".zcode/skills", "gemini": ".gemini/skills", "cursor": ".cursor/skills",
    "agents": ".agents/skills",
}


def is_link_or_junction(path: pathlib.Path) -> bool:
    if os.path.islink(path):
        return True
    try:
        attrs = getattr(os.lstat(path), "st_file_attributes", 0)
        return bool(attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    except (OSError, AttributeError):
        return False


def same_existing_path(left: pathlib.Path, right: pathlib.Path) -> bool:
    try:
        return os.path.samefile(left, right)
    except (OSError, ValueError):
        return False


def remove_link(path: pathlib.Path) -> None:
    try:
        os.rmdir(path)
    except OSError:
        os.unlink(path)


def create_skill_link(target: pathlib.Path, link: pathlib.Path) -> None:
    if not IS_WIN:
        os.symlink(str(target), str(link))
        return
    try:
        os.symlink(str(target), str(link), target_is_directory=True)
    except OSError:
        import _winapi
        _winapi.CreateJunction(str(target), str(link))


def _skill_link_name(skill_dir: pathlib.Path) -> str:
    try:
        text = (skill_dir / "SKILL.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "codex-worker"
    fm = re.match(r"^---\r?\n([\s\S]*?)\r?\n---(?:\r?\n|$)", text)
    if fm:
        m = re.search(r"^name:\s*([A-Za-z0-9._-]+)\s*$", fm.group(1), re.MULTILINE)
        if m:
            return m.group(1)
    return "codex-worker"


def install_main(argv) -> int:
    ap = argparse.ArgumentParser(prog="run_worker.py install")
    # Checked by hand: `nargs="*"` with `choices` crashes argparse before Python 3.12.
    ap.add_argument("targets", nargs="*")
    ap.add_argument("--skill-dir", default=str(pathlib.Path(__file__).resolve().parent.parent))
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)
    unknown = [name for name in args.targets if name not in INSTALL_TARGETS]
    if unknown:
        ap.error(f"invalid target(s) {', '.join(unknown)}; choose from: {', '.join(INSTALL_TARGETS)}")
    skill_dir = pathlib.Path(os.path.abspath(os.path.expanduser(args.skill_dir)))
    if not (skill_dir / "SKILL.md").is_file():
        ap.error(f"--skill-dir must be the skill directory holding SKILL.md: {skill_dir}")
    link_name = _skill_link_name(skill_dir)
    home = pathlib.Path.home()
    if not args.targets:
        for name, relative in INSTALL_TARGETS.items():
            link = home / relative / link_name
            if same_existing_path(link, skill_dir):
                state = "已可见"
            elif os.path.lexists(link):
                state = "已有链接指向别处" if is_link_or_junction(link) else "已有真实目录或文件"
            else:
                state = "未安装"
            safe_print(f"{name}  {link}  {state}")
        return 0

    failed = False
    for name in args.targets:
        link = home / INSTALL_TARGETS[name] / link_name
        if same_existing_path(link, skill_dir):
            safe_print(f"{name}  {link}  已存在，无需处理")
            continue
        exists = os.path.lexists(link)
        if exists and not is_link_or_junction(link):
            safe_print(f"❌ {name}  {link}  是真实目录或文件，未删除或覆盖")
            failed = True
            continue
        if exists:
            if not args.force:
                safe_print(f"❌ {name}  {link}  已有链接指向别处；需要替换时请使用 --force")
                failed = True
                continue
            try:
                remove_link(link)
            except OSError as exc:
                safe_print(f"❌ {name}  无法删除旧链接 {link}: {exc}")
                failed = True
                continue
        try:
            link.parent.mkdir(parents=True, exist_ok=True)
            create_skill_link(skill_dir, link)
            safe_print(f"✅ {name}  {link} -> {skill_dir}")
        except OSError as exc:
            safe_print(f"❌ {name}  创建链接失败 {link}: {exc}")
            if IS_WIN:
                safe_print(f'手动命令: mklink /J "{link}" "{skill_dir}"')
            failed = True
    return 1 if failed else 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Run a local coding CLI (codex/claude/qoder/kimi/devin/dsh) with live progress and isolated logs."
    )
    ap.add_argument("backend", choices=BACKENDS, help="Worker backend to run")
    ap.add_argument("--host", default="", choices=HOSTS + ("none",), help="Override host detection, or use none")
    ap.add_argument("--allow-self", action="store_true", help="Allow this run to dispatch to the current host")
    ap.add_argument("-C", "-w", "--cd", "--cwd", dest="repo", default=".", help="Target repository / working directory")
    ap.add_argument("-d", "--out-dir", default="", help="Output temp dir (a worker.<backend>.XXXXXX dir under the system temp dir if omitted)")
    ap.add_argument("-o", "--out-file", default="", help="Override final report path (defaults to <out-dir>/out.md)")
    ap.add_argument("--task", default="", help="Short label for progress.json and the dispatch ledger (max 200 characters)")
    ap.add_argument("-m", "--model", default="", help="Model (backend-aware defaults when omitted)")
    ap.add_argument("-e", "--effort", default="", help="Reasoning effort (backend-aware defaults when omitted)")
    ap.add_argument("--tier", default="default", help="Codex service_tier (keep default unless user explicitly asks)")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("-r", "--resume", default=None, metavar="SID", help="Resume an existing session ID")
    mode.add_argument("--fork", default=None, metavar="SID", help="Fork an existing session ID into a new session")
    mode.add_argument("--review", action="store_true", help="Review mode / review default model")
    target = ap.add_mutually_exclusive_group()
    target.add_argument("--base", default="", help="Codex: review diff against base branch (implies --review)")
    target.add_argument("--commit", default="", help="Codex: review a specific commit SHA (implies --review)")
    target.add_argument("--uncommitted", action="store_true", help="Codex: review uncommitted changes (implies --review)")
    ap.add_argument("--skip-git-repo-check", action="store_true", help="Codex: allow running outside a Git repository")
    user_config = ap.add_mutually_exclusive_group()
    user_config.add_argument("--include-user-config", action="store_true", default=None,
                             help="Keep global user config/MCPs instead of isolated defaults")
    user_config.add_argument("--ignore-user-config", dest="include_user_config", action="store_false",
                             help="Force isolated mode and skip Codex custom-provider auto-detection")
    ap.add_argument("--ephemeral", "--no-session-persistence", dest="ephemeral", action="store_true",
                    help="Do not persist the session (codex/claude/qoder only; never with --resume/--fork; unsupported by kimi/devin/dsh)")
    ap.add_argument("--heartbeat", type=int, default=40, help="Seconds of silence before printing a heartbeat")
    swarm = ap.add_mutually_exclusive_group()
    swarm.add_argument("--swarm", dest="swarm", action="store_const", const=True, default=None,
                    help="Kimi: turn on swarm mode so the worker may call AgentSwarm (kimi only; not with --fork)")
    swarm.add_argument("--no-swarm", dest="swarm", action="store_const", const=False, default=None,
                       help="Kimi: do not turn on swarm mode even if config kimi_swarm is true")
    ap.add_argument("--prompt-file", metavar="PATH", help="Read the prompt from a UTF-8 file")
    ap.add_argument("prompt", nargs="?", default=None, help="Prompt text (reads UTF-8 stdin if omitted)")
    return ap


def read_stdin_nonblocking() -> str:
    if sys.stdin is None:
        return ""
    if IS_WIN:
        return _win_read_stdin_nonblocking()
    sel_in = selectors.DefaultSelector()
    try:
        sel_in.register(sys.stdin, selectors.EVENT_READ)
        if sel_in.select(timeout=0.0):
            return os.read(sys.stdin.fileno(), 4096).decode("utf-8", errors="replace")
    except OSError:
        pass
    finally:
        sel_in.close()
    return ""


def check_allowed_backend(
    ap: argparse.ArgumentParser, backend: str, config=None, cfg_path=None,
) -> None:
    if config is None or cfg_path is None:
        config, cfg_path = load_config(ap)
    allowed, source = allowed_settings(ap, config, cfg_path)
    if allowed is not None and backend not in allowed:
        if source == "AGENT_WORKER_ALLOWED":
            ap.error(
                f"backend '{backend}' is disabled by AGENT_WORKER_ALLOWED "
                f"(allowed: {', '.join(allowed) or 'none'})"
            )
        ap.error(
            f"backend '{backend}' is disabled by {cfg_path} "
            f"(allowed_backends: {', '.join(allowed) or 'none'})"
        )


def check_self_dispatch(ap: argparse.ArgumentParser, args, config: dict) -> None:
    host, _ = resolve_host(ap, args.host)
    policy = config.get("self_dispatch", "deny")
    if host not in SELF_BACKENDS or host != args.backend:
        return
    if policy == "deny" and not args.allow_self:
        ap.error(
            f"host is {host}; dispatching to the {args.backend} worker sends the task back to the same agent. "
            "Pick another worker (run: run_worker.py status), or pass --allow-self when the user explicitly asked for it."
        )
    if policy == "warn" or (policy == "deny" and args.allow_self):
        print(f"⚠️ 当前宿主是 {host}，正在把任务派给 {args.backend} 自己", file=sys.stderr, flush=True)


def check_kimi_model(ap: argparse.ArgumentParser, args, config: dict, model: str) -> None:
    if args.backend != "kimi" or not model or os.environ.get("AGENT_WORKER_SKIP_MODEL_CHECK") == "1":
        return
    path, aliases, _, _ = read_kimi_settings()
    if not aliases or model in aliases:
        return
    source = "-m" if args.model else "配置 models.kimi"
    ap.error(
        f"kimi model '{model}' is not in {path}; available aliases: {', '.join(aliases)}; "
        f"model came from {source}; set AGENT_WORKER_SKIP_MODEL_CHECK=1 to skip this check"
    )


def resolve_user_config(
    ap: argparse.ArgumentParser, args: argparse.Namespace, config: dict, cfg_path: pathlib.Path,
):
    if args.include_user_config is not None:
        return args.include_user_config

    env_value = os.environ.get("AGENT_WORKER_INCLUDE_USER_CONFIG", "").strip()
    if env_value:
        if env_value.lower() in ("1", "true", "all", "*"):
            return True
        if env_value.lower() in ("0", "false", "none"):
            return False
        names = [name.strip() for name in env_value.split(",")]
        if any(name not in BACKENDS for name in names):
            ap.error("AGENT_WORKER_INCLUDE_USER_CONFIG must be a boolean or comma-separated backend names")
        return args.backend in names

    if "include_user_config" in config:
        value = config["include_user_config"]
        if isinstance(value, bool):
            return value
        if not isinstance(value, list) or any(name not in BACKENDS for name in value):
            ap.error(f"include_user_config in {cfg_path} must be a boolean or list of backend names")
        if args.backend in value:
            return True
    return None


def read_codex_root_fallback(source: str) -> dict:
    """Read simple top-level provider assignments on Python 3.9–3.10 without tomllib."""
    values = {}
    start = 0
    containers = []
    for token in TOML_VALUE_TOKEN_RE.finditer(source + "\n"):
        text = token[0]
        if text in ('"', "'"):
            return {}
        if text in ("[", "{"):
            if text == "[" and not containers and not source[start:token.start()].strip():
                header = source[token.start():].partition("\n")[0]
                return values if re.fullmatch(r"\[.+\][ \t]*(?:#.*)?", header) else {}
            containers.append("]" if text == "[" else "}")
        elif text in ("]", "}"):
            if not containers or containers.pop() != text:
                return {}
        elif text == "\n" and not containers:
            line = source[start:token.start()].strip()
            start = token.end()
            if not line or line.startswith("#"):
                continue
            key, sep, value = line.partition("=")
            key, value = key.strip(), value.strip()
            if not sep or not key or not value or value.startswith("#"):
                return {}
            if key[0] in ('"', "'") and key[-1] == key[0]:
                key = key[1:-1]
            if key in CODEX_PROVIDER_KEYS:
                if key in values:
                    return {}
                match = TOML_STRING_VALUE_RE.fullmatch(value)
                if match:
                    quoted = match[1]
                    values[key] = json.loads(quoted) if quoted.startswith('"') else quoted[1:-1]
                elif value.startswith(('"', "'")):
                    return {}
                else:
                    values[key] = None
    return {} if containers else values


def detect_codex_provider() -> str:
    try:
        codex_home = pathlib.Path(os.environ.get("CODEX_HOME") or (pathlib.Path.home() / ".codex")).expanduser()
        source = (codex_home / "config.toml").read_text(encoding="utf-8")
        config = tomllib.loads(source) if tomllib is not None else read_codex_root_fallback(source)
    except (OSError, ValueError, RuntimeError):
        return ""

    provider = config.get("model_provider")
    if isinstance(provider, str) and provider.strip() and provider.strip().lower() != "openai":
        label = "".join(ch for ch in " ".join(provider.split()) if ch.isprintable())
        return label or "model_provider"
    base_url = config.get("openai_base_url")
    return "openai_base_url" if isinstance(base_url, str) and base_url.strip() else ""


def isolated_auth_or_connection_failed(ctx: Ctx) -> bool:
    if ctx.canceled or ctx.stopped or ctx.missing_bin or ctx.include_user_config or ctx.backend not in ISOLATED_BACKENDS:
        return False
    if ctx.auth_or_connection_error:
        return True
    try:
        with ctx.stderr_file.open(encoding="utf-8", errors="replace") as log:
            return any(AUTH_CONNECTION_RE.search(line) for line in log)
    except OSError:
        return False


def main() -> int:
    _reconfigure_stdio()
    if len(sys.argv) > 1:
        if sys.argv[1] == "status":
            return status_main(sys.argv[2:])
        if sys.argv[1] == "models":
            return models_main(sys.argv[2:])
        if sys.argv[1] == "install":
            return install_main(sys.argv[2:])
        if sys.argv[1] == "stop":
            return stop_main(sys.argv[2:])
        if sys.argv[1] == "board":
            return board_main(sys.argv[2:])
        if sys.argv[1] == "handoff":
            return handoff_main(sys.argv[2:])
    ap = build_parser()
    args = ap.parse_intermixed_args()
    if args.prompt is not None and args.prompt_file is not None:
        ap.error("--prompt-file cannot be combined with a positional prompt")
    prompt_file_text = None
    if args.prompt_file is not None:
        try:
            prompt_file_text = pathlib.Path(args.prompt_file).read_bytes().decode("utf-8-sig")
        except (OSError, UnicodeError) as exc:
            ap.error(f"Could not read prompt file: {exc}")
    if len(args.task) > 200:
        ap.error("--task must be at most 200 characters")
    config, cfg_path = load_config(ap)
    args.config = config
    check_allowed_backend(ap, args.backend, config, cfg_path)
    check_self_dispatch(ap, args, config)
    args.include_user_config = resolve_user_config(ap, args, config, cfg_path)

    if args.resume is not None and not args.resume.strip():
        ap.error("--resume requires a non-empty session ID")
    if args.fork is not None and not args.fork.strip():
        ap.error("--fork requires a non-empty session ID")

    fixed_review_target = bool(args.base or args.commit or args.uncommitted)
    if fixed_review_target and args.backend != "codex":
        ap.error("--base/--commit/--uncommitted are only supported by the codex backend; pass a read-only git diff prompt via stdin instead")
    if (args.resume is not None or args.fork is not None) and fixed_review_target:
        ap.error("--resume/--fork cannot be combined with --base/--commit/--uncommitted (review mode)")
    if args.backend in ("devin", "dsh") and args.fork is not None:
        ap.error(f"{args.backend} backend does not support --fork; use --resume or a fresh run")
    if args.backend != "codex" and args.tier != "default":
        ap.error("--tier is only supported by the codex backend")
    if args.ephemeral and args.backend in ("kimi", "devin", "dsh"):
        ap.error(f"{args.backend} backend does not support --ephemeral")
    if args.ephemeral and (args.resume is not None or args.fork is not None):
        ap.error("--ephemeral cannot be combined with --resume or --fork")
    if args.swarm is None:
        args.swarm = args.backend == "kimi" and config.get("kimi_swarm", False)
        if args.swarm and args.fork is not None:
            args.swarm = False
            print("提示: 配置 kimi_swarm 与 --fork 不能同用，本次不开启 swarm 模式", file=sys.stderr, flush=True)
    if args.swarm and args.backend != "kimi":
        ap.error("--swarm is only supported by the kimi backend")
    if args.swarm and args.fork is not None:
        ap.error("--swarm cannot be combined with --fork; use --resume <SID> --swarm instead")

    is_review = bool(args.review or fixed_review_target)
    selected_model, _ = resolve_model_effort(args, is_review, config)
    if args.backend == "dsh":
        validate_dsh_model(ap, selected_model)
    check_kimi_model(ap, args, config, selected_model)

    if args.prompt_file is not None:
        prompt_text = prompt_file_text
    else:
        prompt_text = args.prompt or ""
        if not prompt_text and (sys.stdin is None or not sys.stdin.isatty()):
            if args.backend == "codex" and fixed_review_target:
                prompt_text = read_stdin_nonblocking()
            elif sys.stdin is None:
                prompt_text = ""
            else:
                prompt_text = sys.stdin.buffer.read().decode("utf-8", errors="replace")

    if fixed_review_target and prompt_text.strip():
        ap.error("--base/--commit/--uncommitted do not accept a prompt")
    if not prompt_text.strip() and not fixed_review_target and not (args.backend == "codex" and is_review):
        ap.error("Prompt is required")

    ctx = Ctx(args, is_review, fixed_review_target)
    ctx.prompt = prompt_text

    if not os.path.isdir(ctx.repo):
        msg = f"❌ 目标目录不存在或不是目录: {ctx.repo}"
        ctx.stderr_file.write_text(msg + "\n", encoding="utf-8")
        print(msg, file=sys.stderr, flush=True)
        ctx.exit_file.write_text("2\n", encoding="utf-8")
        return 2
    if ctx.out_file.exists() and ctx.out_file.is_dir():
        msg = f"❌ 输出报告路径不能是目录: {ctx.out_file}"
        ctx.stderr_file.write_text(msg + "\n", encoding="utf-8")
        print(msg, file=sys.stderr, flush=True)
        ctx.exit_file.write_text("2\n", encoding="utf-8")
        return 2

    ui = UI()

    if args.resume is not None:
        mode_label = f"resume:{args.resume[:8]}"
    elif args.fork is not None:
        mode_label = f"fork:{args.fork[:8]}"
    elif args.swarm:
        mode_label = "swarm"
    else:
        mode_label = "review" if is_review else "exec"
    ctx.host, _ = resolve_host(ap, args.host)
    ctx.ui = ui
    ui.progress_callback = lambda kind, msg: progress_activity(ctx, kind, msg)
    ui.timeline_callback = lambda icon, msg: append_timeline(ctx, icon, msg)
    limit = parallel_limit(config, ctx.backend)
    start_progress(ctx, "waiting_slot" if limit > 0 else "running")
    append_ledger(ctx, {
        "event": "start",
        "id": ctx.ledger_id,
        "ts": ctx.started_at,
        "backend": ctx.backend,
        "model": ctx.model or "",
        "task": ctx.task,
        "host": ctx.host,
        "repo": ctx.repo,
        "out_dir": str(ctx.out_dir),
        "mode": mode_label,
        "pid": os.getpid(),
    })
    refresh_board(ctx)

    meta_parts = []
    if ctx.backend in ("codex", "claude", "qoder"):
        meta_parts.append(ctx.effort)
    if ctx.backend == "codex" and args.tier != "default":
        meta_parts.append(args.tier)
    if mode_label != "exec":
        meta_parts.append(mode_label)

    model_display = ctx.model or "default"
    task_display = f" · 任务 {ctx.task}" if ctx.task else ""
    if meta_parts:
        safe_print(f"🚀 {ctx.title} · {model_display} ({' · '.join(meta_parts)}) · {ctx.repo_name}{task_display}")
    else:
        safe_print(f"🚀 {ctx.title} · {model_display} · {ctx.repo_name}{task_display}")
    ui.last_print = safe_print(RULE_LINE)

    rc = 2
    steps = 0
    cost = ""
    try:
        ctx.slot_handle = acquire_slot(ctx.backend, limit, ui, ctx)
        if not ctx.stopped:
            ctx.progress["state"] = "running"
            write_progress(ctx)
            progress_tick(ctx)
        if ctx.stopped:
            rc = 128 + ctx.cancel_sig
        elif ctx.backend == "codex":
            rc, steps, cost = run_codex(ctx, ui)
        elif ctx.backend in ("claude", "qoder"):
            rc, steps, cost = run_claude_like(ctx, ui)
        elif ctx.backend == "kimi":
            rc, steps, cost = run_kimi(ctx, ui)
        elif ctx.backend == "dsh":
            rc, steps, cost = run_dsh(ctx, ui)
        else:
            rc, steps, cost = run_devin(ctx, ui)
    except KeyboardInterrupt:
        ctx.canceled = True
        ctx.cancel_sig = int(signal.SIGINT)
        rc = 128 + ctx.cancel_sig
    finally:
        ui.steps = int(steps)
        state = progress_state(ctx, rc)
        ctx.progress["state"] = state
        ctx.progress["exit"] = int(rc)
        write_progress(ctx)
        ctx.exit_file.write_text(f"{rc}\n", encoding="utf-8")
        try:
            sid = ctx.sid_file.read_text(encoding="utf-8").strip()
        except OSError:
            sid = ""
        append_ledger(ctx, {
            "event": "end",
            "id": ctx.ledger_id,
            "ts": local_timestamp(),
            "exit": int(rc),
            "state": state,
            "sid": sid,
            "elapsed_s": max(0, int(time.monotonic() - ctx.started_monotonic)),
            "steps": int(steps),
        })
        refresh_board(ctx)

    if ctx.missing_bin:
        return rc

    safe_print("")
    safe_print(RULE_LINE)
    if rc == 0:
        safe_print(format_block_with_time("✅", f"完成 · {steps} 步{cost}", ui.elapsed()))
        safe_print(f"   报告: {ctx.out_file}")
    else:
        safe_print(format_block_with_time("❌", f"失败 (exit {rc}) · {steps} 步", ui.elapsed()))
        safe_print(f"   日志: {ctx.stderr_file}")
        if isolated_auth_or_connection_failed(ctx):
            safe_print("   提示: 当前为隔离模式；若使用中转或自定义配置，请加 --include-user-config 重试")
    return rc


if __name__ == "__main__":
    sys.exit(main())
