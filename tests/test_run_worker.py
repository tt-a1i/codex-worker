#!/usr/bin/env python3
"""Tests for the unified worker runner using mock CLI executables and a temporary Devin SQLite DB."""
from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "run_worker.py"
IS_WIN = os.name == "nt"
HOST_ENV_VARS = (
    "AGENT_WORKER_HOST",
    "KIMI_CODE_SESSION_ID", "KIMI_CODE_WORKSPACE_ID",
    "ZCODE_SESSION_ID", "ZCODE_PROJECT_DIR",
    "DSH_SESSION_ID", "DSH_SHELL",
    "CODEX_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SHELL", "CODEX_CI",
    "CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_PROJECT_DIR",
    "GEMINI_CLI", "QWEN_CODE_SESSION_ID", "QWEN_CODE",
    "ANTIGRAVITY_AGENT", "ANTIGRAVITY_CLI_ALIAS",
    "CURSOR_TRACE_ID", "CURSOR_AGENT",
)

_RUNNER_IMPORT_COUNTER = 0


def load_runner_module():
    """Import scripts/run_worker.py under a unique name so a test can monkeypatch its globals."""
    global _RUNNER_IMPORT_COUNTER
    _RUNNER_IMPORT_COUNTER += 1
    name = f"run_worker_under_test_{_RUNNER_IMPORT_COUNTER}"
    spec = importlib.util.spec_from_file_location(name, SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module

MOCK_HEADER = """#!/usr/bin/env python3
import json, os, signal, sqlite3, subprocess, sys, time
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:
        pass
_argv = os.environ.get("MOCK_ARGV")
if _argv:
    with open(_argv, "w", encoding="utf-8") as _fh:
        _fh.write(json.dumps(sys.argv[1:]))
"""

DEVIN_SCHEMA = """
CREATE TABLE sessions (id TEXT PRIMARY KEY, working_directory TEXT, last_activity_at REAL, main_chain_id TEXT);
CREATE TABLE message_nodes (node_id TEXT, parent_node_id TEXT, session_id TEXT, chat_message TEXT);
"""


def tool_node(path, name="Edit", text="正在处理"):
    return json.dumps(
        {
            "role": "assistant",
            "content": text,
            "tool_calls": [
                {"id": "t-" + path, "function": {"name": name, "arguments": json.dumps({"path": path})}}
            ],
        },
        ensure_ascii=False,
    )


class WorkerTests(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self._tmp.name)
        self.repo = self.dir / "repo"
        self.repo.mkdir()
        self.codex_home = self.dir / "codex-home"
        self.codex_home.mkdir()
        self._counter = 0

    def tearDown(self):
        self._tmp.cleanup()

    def path(self, name):
        self._counter += 1
        return self.dir / f"{name}-{self._counter}"

    def write_mock(self, backend, body):
        path = self.path(f"mock-{backend}")
        path.write_text(MOCK_HEADER + textwrap.dedent(body), encoding="utf-8")
        path.chmod(0o755)
        return path

    def env_for(self, backend, mock, env_extra=None):
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["CODEX_HOME"] = str(self.codex_home)
        env["AGENT_WORKER_CONFIG"] = ""
        env.pop("CODEX_WORKER_CONFIG", None)
        env["AGENT_WORKER_HOST"] = "none"
        env.pop("AGENT_WORKER_ALLOWED", None)
        env.pop("AGENT_WORKER_INCLUDE_USER_CONFIG", None)
        env[f"CLI_WORKER_{backend.upper()}_BIN"] = str(mock)
        if env_extra:
            env.update(env_extra)
        return env

    def run_cli(self, backend, mock, *args, prompt=None, stdin_text=None, env_extra=None,
                timeout=90, repo=None, cwd=None, outdir=None):
        if outdir is None:
            outdir = self.path("out")
        outdir_path = pathlib.Path(outdir)
        if not outdir_path.is_absolute():
            outdir_path = pathlib.Path(cwd or os.getcwd()) / outdir_path
        cmd = [sys.executable, str(SCRIPT), backend, "-C", str(repo or self.repo), "-d", str(outdir), *args]
        if prompt is not None:
            cmd.append(prompt)
        proc = subprocess.run(
            cmd,
            input=stdin_text if stdin_text is not None else "",
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            env=self.env_for(backend, mock, env_extra),
            timeout=timeout,
            cwd=cwd,
        )
        return proc, outdir_path

    def run_argv(self, argv, *, stdin_text="", env=None, cwd=None, timeout=90):
        if env is None:
            env = os.environ.copy()
            env["CODEX_HOME"] = str(self.codex_home)
            env["AGENT_WORKER_CONFIG"] = ""
            env.pop("CODEX_WORKER_CONFIG", None)
            env["AGENT_WORKER_HOST"] = "none"
            env.pop("AGENT_WORKER_ALLOWED", None)
            env.pop("AGENT_WORKER_INCLUDE_USER_CONFIG", None)
        return subprocess.run(
            [sys.executable, str(SCRIPT), *argv],
            input=stdin_text,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            cwd=cwd,
            timeout=timeout,
        )

    def read(self, outdir, name):
        return (outdir / name).read_text(encoding="utf-8")

    def init_devin_db(self, db=None):
        db = pathlib.Path(db) if db is not None else self.dir / "sessions.db"
        db.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db))
        conn.executescript(DEVIN_SCHEMA)
        conn.commit()
        conn.close()
        return db

    def clean_env(self, home=None):
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["AGENT_WORKER_CONFIG"] = ""
        env.pop("CODEX_WORKER_CONFIG", None)
        for name in HOST_ENV_VARS:
            env.pop(name, None)
        env.pop("CODEX_HOME", None)
        env.pop("AGENT_WORKER_ALLOWED", None)
        env.pop("AGENT_WORKER_INCLUDE_USER_CONFIG", None)
        env.pop("AGENT_WORKER_SKIP_MODEL_CHECK", None)
        for backend in ("codex", "claude", "qoder", "kimi", "devin", "dsh"):
            env.pop(f"AGENT_WORKER_{backend.upper()}_BIN", None)
            env.pop(f"CLI_WORKER_{backend.upper()}_BIN", None)
        env.pop("AGENT_WORKER_DSH_EXE", None)
        if home is not None:
            env["HOME"] = str(home)
            env["USERPROFILE"] = str(home)
        return env

    def write_dsh(self, body):
        root = self.path("dsh-install")
        cli = root / pathlib.Path(
            "resources/app.asar/dsh/node_modules/@deepseek-ai/dsh-desktop-host/lib/cli.js"
        )
        cli.parent.mkdir(parents=True)
        probe = """
            if "--dump-config" not in sys.argv:
                prompt = sys.stdin.read()
                argv = sys.argv[1:]
                model_patches = []
                for i, arg in enumerate(argv[:-1]):
                    if arg == "--patch" and ".dsh-model." in os.path.basename(argv[i + 1]):
                        with open(argv[i + 1], encoding="utf-8") as fh:
                            model_patches.append(fh.read())
                if os.environ.get("MOCK_DSH_INFO"):
                    with open(os.environ["MOCK_DSH_INFO"], "w", encoding="utf-8") as fh:
                        json.dump({"prompt": prompt, "electron": os.environ.get("ELECTRON_RUN_AS_NODE"),
                                   "model_patches": model_patches}, fh)
        """
        cli.write_text(MOCK_HEADER + textwrap.dedent(probe) + textwrap.dedent(body), encoding="utf-8")
        cli.chmod(0o755)
        return cli

    def dsh_env_extra(self, cli, extra=None):
        env = {
            "AGENT_WORKER_DSH_BIN": str(cli),
            "AGENT_WORKER_DSH_EXE": sys.executable,
        }
        if extra:
            env.update(extra)
        return env

    @staticmethod
    def _pid_alive(pid):
        if IS_WIN:
            # os.kill(pid, 0) *terminates* the target on Windows, so probe with the process handle.
            import ctypes
            from ctypes import wintypes

            SYNCHRONIZE = 0x00100000
            WAIT_TIMEOUT = 0x00000102
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            k32.WaitForSingleObject.restype = wintypes.DWORD
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = k32.OpenProcess(SYNCHRONIZE, False, int(pid))
            if not handle:
                return False
            try:
                return k32.WaitForSingleObject(handle, 0) == WAIT_TIMEOUT
            finally:
                k32.CloseHandle(handle)
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
        stat = out.stdout.strip()
        return bool(stat) and not stat.startswith("Z")

    def assert_pid_reaped(self, pid, timeout=4.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self._pid_alive(pid):
                return
            time.sleep(0.05)
        self.assertFalse(self._pid_alive(pid), f"process {pid} still alive")

    # ------------------------------------------------------------------ codex

    def test_codex_exec_stream_and_report(self):
        argv_file = self.dir / "codex-argv.json"
        mock = self.write_mock("codex", """
            events = [
                {"type": "thread.started", "thread_id": "th-123"},
                {"type": "item.started", "item": {"id": "c1", "type": "command_execution", "command": "pytest -q"}},
                {"type": "item.completed", "item": {"id": "c1", "type": "command_execution", "command": "pytest -q", "exit_code": 0}},
                {"type": "item.completed", "item": {"id": "f1", "type": "file_change", "changes": [{"path": "a.py"}]}},
                {"type": "item.completed", "item": {"id": "m1", "type": "agent_message", "text": "Final report body"}},
                {"type": "turn.completed"},
            ]
            for ev in events:
                print(json.dumps(ev), flush=True)
        """)
        proc, outdir = self.run_cli("codex", mock, prompt="do it", env_extra={"MOCK_ARGV": str(argv_file)})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md"), "Final report body")
        self.assertEqual(self.read(outdir, "sid").strip(), "th-123")
        self.assertIn("🚀 Codex · default (medium)", proc.stdout)
        self.assertIn("✏️ a.py", proc.stdout)
        self.assertIn("🧪", proc.stdout)
        self.assertIn("✅ 完成", proc.stdout)
        self.assertIn("2 步", proc.stdout)
        argv = json.loads(argv_file.read_text())
        self.assertIn("--ignore-user-config", argv)
        self.assertIn("model_reasoning_effort=medium", argv)
        self.assertIn("service_tier=default", argv)
        self.assertEqual(list(outdir.glob(".out.stage.*")), [])

    def test_prompt_file_preserves_content_and_rejects_conflicts(self):
        prompt = '请原样保留 "ASCII quotes" 和中文。'
        prompt_file = self.dir / "prompt.txt"
        prompt_file.write_bytes(b"\xef\xbb\xbf" + prompt.encode("utf-8"))
        captured = self.dir / "prompt-captured.txt"
        mock = self.write_mock("codex", """
            with open(os.environ["MOCK_PROMPT"], "w", encoding="utf-8") as fh:
                fh.write(sys.stdin.read())
            for ev in [
                {"type": "item.completed", "item": {"id": "m1", "type": "agent_message", "text": "done"}},
                {"type": "turn.completed"},
            ]:
                print(json.dumps(ev), flush=True)
        """)
        proc, _ = self.run_cli(
            "codex", mock, "--prompt-file", str(prompt_file),
            env_extra={"MOCK_PROMPT": str(captured)},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(captured.read_text(encoding="utf-8"), prompt)

        conflict, _ = self.run_cli("codex", mock, "--prompt-file", str(prompt_file), prompt=prompt)
        self.assertEqual(conflict.returncode, 2)
        self.assertIn("--prompt-file cannot be combined", conflict.stderr)

        empty_file = self.dir / "empty-prompt.txt"
        empty_file.write_bytes(b"")
        empty, _ = self.run_cli("codex", mock, "--prompt-file", str(empty_file))
        self.assertEqual(empty.returncode, 2)
        self.assertIn("Prompt is required", empty.stderr)

    def test_codex_review_base_native(self):
        argv_file = self.dir / "codex-review-argv.json"
        mock = self.write_mock("codex", """
            for ev in [
                {"type": "item.completed", "item": {"id": "m1", "type": "agent_message", "text": "native review"}},
                {"type": "turn.completed"},
            ]:
                print(json.dumps(ev), flush=True)
        """)
        proc, outdir = self.run_cli("codex", mock, "--base", "main", env_extra={"MOCK_ARGV": str(argv_file)})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md"), "native review")
        self.assertIn("🚀 Codex · default (high · review)", proc.stdout)
        argv = json.loads(argv_file.read_text())
        self.assertIn("review", argv)
        self.assertEqual(argv[argv.index("--base") + 1], "main")

    def test_codex_review_with_prompt_uses_stdin_dash(self):
        argv_file = self.dir / "codex-review-prompt-argv.json"
        mock = self.write_mock("codex", """
            print(json.dumps({"type": "item.completed", "item": {"id": "m1", "type": "agent_message", "text": "reviewed"}}), flush=True)
            print(json.dumps({"type": "turn.completed"}), flush=True)
        """)
        proc, outdir = self.run_cli("codex", mock, "--review", prompt="please review", env_extra={"MOCK_ARGV": str(argv_file)})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md"), "reviewed")
        argv = json.loads(argv_file.read_text())
        self.assertEqual(argv[-1], "-")
        self.assertIn("model_reasoning_effort=high", argv)

    def test_codex_turn_failed_forces_nonzero(self):
        mock = self.write_mock("codex", """
            print(json.dumps({"type": "turn.failed", "error": {"message": "quota exhausted"}}), flush=True)
        """)
        proc, outdir = self.run_cli("codex", mock, prompt="do it")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(self.read(outdir, "exit").strip(), "1")
        self.assertIn("⚠️", proc.stdout)
        self.assertIn("quota exhausted", proc.stdout)

    def test_codex_final_note_not_echoed_as_progress(self):
        mock = self.write_mock("codex", """
            print(json.dumps({"type": "item.completed", "item": {"id": "m1", "type": "agent_message", "text": "FINAL ANSWER"}}), flush=True)
            print(json.dumps({"type": "turn.completed"}), flush=True)
        """)
        proc, outdir = self.run_cli("codex", mock, "--heartbeat", "0", prompt="do it")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md"), "FINAL ANSWER")
        self.assertNotIn("FINAL ANSWER", proc.stdout)
        self.assertNotIn("💬", proc.stdout)

    def test_codex_stale_out_dir_is_not_reused(self):
        outdir = self.path("reused")
        outdir.mkdir()
        (outdir / "out.md").write_text("STALE REPORT", encoding="utf-8")
        (outdir / "sid").write_text("stale-sid\n", encoding="utf-8")
        (outdir / "exit").write_text("9\n", encoding="utf-8")
        mock = self.write_mock("codex", """
            print(json.dumps({"type": "thread.started", "thread_id": "th-new"}), flush=True)
            print(json.dumps({"type": "item.completed", "item": {"id": "m1", "type": "agent_message", "text": "fresh report"}}), flush=True)
            print(json.dumps({"type": "turn.completed"}), flush=True)
        """)
        proc, _ = self.run_cli("codex", mock, prompt="x", outdir=outdir)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md"), "fresh report")
        self.assertEqual(self.read(outdir, "sid").strip(), "th-new")
        self.assertEqual(self.read(outdir, "exit").strip(), "0")

    def test_codex_stale_out_without_output_is_not_kept(self):
        outdir = self.path("reused-empty")
        outdir.mkdir()
        (outdir / "out.md").write_text("STALE REPORT", encoding="utf-8")
        mock = self.write_mock("codex", "pass\n")
        proc, _ = self.run_cli("codex", mock, prompt="x", outdir=outdir)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotEqual(self.read(outdir, "out.md"), "STALE REPORT")

    # ----------------------------------------------------------------- claude

    def test_claude_stream_cost_and_sid(self):
        argv_file = self.dir / "claude-argv.json"
        mock = self.write_mock("claude", """
            events = [
                {"type": "assistant", "session_id": "sess-c", "message": {"id": "m1", "stop_reason": "tool_use", "content": [
                    {"type": "text", "text": "先看代码"},
                    {"type": "tool_use", "id": "t1", "name": "Edit", "input": {"file_path": "a.py"}},
                ]}},
                {"type": "result", "session_id": "sess-c", "is_error": False, "result": "all done", "total_cost_usd": 0.05},
            ]
            for ev in events:
                print(json.dumps(ev, ensure_ascii=False), flush=True)
        """)
        proc, outdir = self.run_cli("claude", mock, prompt="fix it", env_extra={"MOCK_ARGV": str(argv_file)})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md"), "all done")
        self.assertEqual(self.read(outdir, "sid").strip(), "sess-c")
        self.assertIn("🚀 Claude · sonnet (medium)", proc.stdout)
        self.assertIn("$0.05", proc.stdout)
        self.assertIn("先看代码", proc.stdout)
        self.assertIn("✏️ a.py", proc.stdout)
        argv = json.loads(argv_file.read_text())
        self.assertIn("--strict-mcp-config", argv)
        self.assertEqual(argv[argv.index("--effort") + 1], "medium")
        self.assertIn("--session-id", argv)
        self.assertIn("--dangerously-skip-permissions", argv)

    def test_claude_review_defaults_to_opus_high(self):
        argv_file = self.dir / "claude-review-argv.json"
        mock = self.write_mock("claude", """
            print(json.dumps({"type": "result", "session_id": "s", "is_error": False, "result": "ok"}), flush=True)
        """)
        proc, _ = self.run_cli("claude", mock, "--review", prompt="review", env_extra={"MOCK_ARGV": str(argv_file)})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("🚀 Claude · opus (high · review)", proc.stdout)
        argv = json.loads(argv_file.read_text())
        self.assertEqual(argv[argv.index("--model") + 1], "opus")
        self.assertEqual(argv[argv.index("--effort") + 1], "high")

    def test_claude_include_user_config_keeps_global_settings(self):
        argv_file = self.dir / "claude-user-argv.json"
        mock = self.write_mock("claude", """
            print(json.dumps({"type": "result", "session_id": "s", "is_error": False, "result": "ok"}), flush=True)
        """)
        proc, _ = self.run_cli("claude", mock, "--include-user-config", prompt="go", env_extra={"MOCK_ARGV": str(argv_file)})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv = json.loads(argv_file.read_text())
        self.assertNotIn("--strict-mcp-config", argv)

    def test_claude_fork_does_not_publish_parent_sid(self):
        outdir = self.path("fork-sid")
        mock = self.write_mock("claude", """
            print(json.dumps({"type": "result", "is_error": False, "result": "boom"}), flush=True)
            sys.exit(1)
        """)
        proc, _ = self.run_cli("claude", mock, "--fork", "parent-sid", prompt="go", outdir=outdir)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertFalse((outdir / "sid").exists())

    # ------------------------------------------------------------------ qoder

    def test_qoder_review_credits_and_tools(self):
        argv_file = self.dir / "qoder-argv.json"
        mock = self.write_mock("qoder", """
            events = [
                {"type": "assistant", "session_id": "sess-q", "message": {"id": "m1", "stop_reason": "tool_use", "content": [
                    {"type": "text", "text": "评审中"},
                    {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "pytest -q"}},
                ]}},
                {"type": "result", "session_id": "sess-q", "is_error": False, "result": "review ok", "total_credits": 1.25},
            ]
            for ev in events:
                print(json.dumps(ev, ensure_ascii=False), flush=True)
        """)
        proc, outdir = self.run_cli("qoder", mock, "--review", prompt="review this", env_extra={"MOCK_ARGV": str(argv_file)})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md"), "review ok")
        self.assertEqual(self.read(outdir, "sid").strip(), "sess-q")
        self.assertIn("🚀 Qoder · Ultimate (high · review)", proc.stdout)
        self.assertIn("1.25 credits", proc.stdout)
        self.assertIn("🧪", proc.stdout)
        argv = json.loads(argv_file.read_text())
        self.assertEqual(argv[argv.index("-m") + 1], "Ultimate")
        self.assertEqual(argv[argv.index("--reasoning-effort") + 1], "high")
        self.assertIn("--strict-mcp-config", argv)
        self.assertIn("project,local", argv)

    def test_qoder_default_model_is_deepseek_flash(self):
        argv_file = self.dir / "qoder-default-argv.json"
        mock = self.write_mock("qoder", """
            print(json.dumps({"type": "result", "session_id": "s", "is_error": False, "result": "ok"}), flush=True)
        """)
        proc, _ = self.run_cli("qoder", mock, prompt="go", env_extra={"MOCK_ARGV": str(argv_file)})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("🚀 Qoder · DeepSeek-Flash (high)", proc.stdout)
        argv = json.loads(argv_file.read_text())
        self.assertEqual(argv[argv.index("-m") + 1], "DeepSeek-Flash")

    # ------------------------------------------------------------------- kimi

    def test_kimi_stream_tools_and_resume_hint(self):
        argv_file = self.dir / "kimi-argv.json"
        mock = self.write_mock("kimi", """
            events = [
                {"role": "assistant", "content": [{"type": "text", "text": "检查中"}],
                 "tool_calls": [{"id": "tc1", "function": {"name": "Bash", "arguments": json.dumps({"command": "pytest -q"})}}]},
                {"role": "assistant", "content": "kimi final answer", "tool_calls": []},
                {"role": "meta", "type": "session.resume_hint", "session_id": "session_abc"},
            ]
            for ev in events:
                print(json.dumps(ev, ensure_ascii=False), flush=True)
        """)
        proc, outdir = self.run_cli("kimi", mock, prompt="do kimi", env_extra={"MOCK_ARGV": str(argv_file)})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md"), "kimi final answer")
        self.assertEqual(self.read(outdir, "sid").strip(), "session_abc")
        self.assertIn("🚀 Kimi · default", proc.stdout)
        self.assertIn("检查中", proc.stdout)
        self.assertIn("🧪", proc.stdout)
        argv = json.loads(argv_file.read_text())
        self.assertIn("--output-format", argv)
        self.assertEqual(argv[argv.index("--output-format") + 1], "stream-json")
        self.assertNotIn("--auto", argv)
        self.assertNotIn("-m", argv)
        self.assertIn("-p", argv)

    def test_kimi_fork_resolves_new_session(self):
        argv_file = self.dir / "kimi-fork-argv.json"
        mock = self.write_mock("kimi", """
            if "fork" in sys.argv:
                print("Forked to session_forked_1", flush=True)
                sys.exit(0)
            events = [
                {"role": "assistant", "content": "forked run ok", "tool_calls": []},
                {"role": "meta", "type": "session.resume_hint", "session_id": "session_forked_1"},
            ]
            for ev in events:
                print(json.dumps(ev, ensure_ascii=False), flush=True)
        """)
        proc, outdir = self.run_cli("kimi", mock, "--fork", "session_old", prompt="continue", env_extra={"MOCK_ARGV": str(argv_file)})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md"), "forked run ok")
        self.assertEqual(self.read(outdir, "sid").strip(), "session_forked_1")
        argv = json.loads(argv_file.read_text())
        self.assertIn("-S", argv)
        self.assertEqual(argv[argv.index("-S") + 1], "session_forked_1")

    def test_kimi_fork_failure_preserves_exit_and_logs(self):
        mock = self.write_mock("kimi", """
            if "fork" in sys.argv:
                print("fatal: cannot fork", file=sys.stderr, flush=True)
                sys.exit(23)
        """)
        proc, outdir = self.run_cli("kimi", mock, "--fork", "session_old", prompt="continue")
        self.assertEqual(proc.returncode, 23, proc.stderr)
        self.assertEqual(self.read(outdir, "exit").strip(), "23")
        log = self.read(outdir, "stderr.log")
        self.assertIn("fatal: cannot fork", log)
        self.assertIn("Kimi fork 失败", log)
        self.assertFalse((outdir / "sid").exists())

    def test_kimi_large_prompt_uses_file(self):
        copy_file = self.dir / "kimi-prompt-copy.md"
        mock = self.write_mock("kimi", """
            argv = sys.argv[1:]
            prompt = argv[argv.index("-p") + 1]
            path = prompt.split(" from ", 1)[1].split(" and execute", 1)[0]
            try:
                data = open(path, encoding="utf-8").read()
            except Exception as exc:
                data = "READ-ERROR:" + str(exc)
            open(os.environ["MOCK_PROMPT_COPY"], "w", encoding="utf-8").write(data)
            print(json.dumps({"role": "assistant", "content": "large prompt ok", "tool_calls": []}), flush=True)
        """)
        proc, outdir = self.run_cli(
            "kimi", mock, stdin_text="长" * 64000,
            env_extra={"MOCK_PROMPT_COPY": str(copy_file)},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md"), "large prompt ok")
        copied = copy_file.read_text(encoding="utf-8")
        self.assertNotIn("READ-ERROR", copied)
        self.assertIn("长", copied)
        self.assertGreater(len(copied.encode("utf-8")), 96_000)
        self.assertEqual(list(outdir.glob(".prompt.*")), [])

    def test_kimi_error_event_forces_failure(self):
        mock = self.write_mock("kimi", """
            print(json.dumps({"role": "error", "message": "boom"}), flush=True)
        """)
        proc, outdir = self.run_cli("kimi", mock, prompt="go")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(self.read(outdir, "exit").strip(), "1")
        self.assertIn("❌ 失败 (exit 1)", proc.stdout)

    KIMI_SWARM_SERVER = """
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        def log(entry):
            with open(os.environ["MOCK_SWARM_LOG"], "a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\\n")

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, payload):
                data = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                log({"method": "GET", "path": self.path,
                     "auth": self.headers.get("Authorization"), "body": None})
                self._send({"code": 0, "data": {}})

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = json.loads(raw.decode("utf-8") or "null")
                log({"method": "POST", "path": self.path,
                     "auth": self.headers.get("Authorization"), "body": body})
                if self.path == "/api/v1/sessions" and os.environ.get("MOCK_SWARM_MODE") == "create-fail":
                    self._send({"code": 40931, "message": "session conflict"})
                    return
                data = {"id": "session_swarm_new"} if self.path == "/api/v1/sessions" else {}
                self._send({"code": 0, "data": data})
                if self.path == "/api/v1/shutdown":
                    threading.Thread(target=self.server.shutdown, daemon=True).start()

        server = HTTPServer(("127.0.0.1", int(sys.argv[sys.argv.index("--port") + 1])), Handler)
        print("Kimi server ready", flush=True)
        print(f"Local:    http://127.0.0.1:{server.server_address[1]}/#token=testtoken123456", flush=True)
        server.serve_forever()
    """

    def write_kimi_swarm_mock(self):
        code = textwrap.dedent("""
            if "web" in sys.argv:
                if os.environ.get("MOCK_SWARM_MODE") == "no-server":
                    print("Local:    http://localhost:0/#token=testtoken123456", flush=True)
                    print("kimi: unknown command 'web'", file=sys.stderr, flush=True)
                    sys.exit(1)
                __SERVER__
                raise SystemExit(0)
            argv = sys.argv[1:]
            sid = argv[argv.index("-S") + 1] if "-S" in argv else "session_swarm_new"
            events = [
                {"role": "assistant", "content": "派出子代理", "tool_calls": [
                    {"id": "sw1", "function": {"name": "AgentSwarm", "arguments": json.dumps(
                        {"prompt_template": "检查 {{item}}", "items": ["a", "b", "c"]})}}]},
                {"role": "assistant", "content": "swarm run ok", "tool_calls": []},
                {"role": "meta", "type": "session.resume_hint", "session_id": sid},
            ]
            for ev in events:
                print(json.dumps(ev, ensure_ascii=False), flush=True)
        """).replace(
            "__SERVER__", textwrap.indent(textwrap.dedent(self.KIMI_SWARM_SERVER), " " * 4)
        )
        path = self.path("mock-kimi")
        path.write_text(MOCK_HEADER + code, encoding="utf-8")
        path.chmod(0o755)
        return path

    def swarm_env(self, mode=""):
        log_file = self.dir / "swarm-requests.jsonl"
        argv_file = self.dir / "kimi-argv.json"
        extra = {"MOCK_SWARM_LOG": str(log_file), "MOCK_ARGV": str(argv_file)}
        if mode:
            extra["MOCK_SWARM_MODE"] = mode
        return extra, log_file, argv_file

    def swarm_requests(self, log_file):
        return [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]

    def assert_no_swarm_token(self, outdir, proc):
        texts = [proc.stdout, proc.stderr]
        for name in ("stderr.log", "events.jsonl"):
            if (outdir / name).exists():
                texts.append(self.read(outdir, name))
        for text in texts:
            self.assertNotIn("testtoken123456", text)

    def test_kimi_swarm_creates_session_then_runs_worker(self):
        mock = self.write_kimi_swarm_mock()
        extra, log_file, argv_file = self.swarm_env()
        proc, outdir = self.run_cli("kimi", mock, "--swarm", prompt="go in parallel", env_extra=extra)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md"), "swarm run ok")
        self.assertEqual(self.read(outdir, "sid").strip(), "session_swarm_new")
        self.assertIn("🚀 Kimi · default (swarm)", proc.stdout)
        self.assertIn("正在开启 swarm 模式", proc.stdout)
        self.assertIn("🤝 swarm 子代理 ×3", proc.stdout)
        requests = self.swarm_requests(log_file)
        self.assertEqual(
            [(r["method"], r["path"]) for r in requests],
            [
                ("GET", "/api/v1/healthz"),
                ("POST", "/api/v1/sessions"),
                ("POST", "/api/v1/sessions/session_swarm_new/profile"),
                ("POST", "/api/v1/shutdown"),
            ],
        )
        self.assertEqual({r["auth"] for r in requests}, {"Bearer testtoken123456"})
        created = requests[1]["body"]
        self.assertTrue(created["agent_config"]["swarm_mode"])
        self.assertEqual(created["metadata"]["cwd"], os.path.abspath(self.repo))
        self.assertTrue(created["title"].startswith("agent-worker: "))
        self.assertEqual(
            requests[2]["body"], {"agent_config": {"plan_mode": False, "swarm_mode": True}}
        )
        argv = json.loads(argv_file.read_text())
        self.assertEqual(argv[argv.index("-S") + 1], "session_swarm_new")
        self.assertIn("-p", argv)
        self.assertNotIn("web", argv)
        self.assert_no_swarm_token(outdir, proc)

    def test_kimi_swarm_config_default_enables_swarm(self):
        mock = self.write_kimi_swarm_mock()
        extra, log_file, argv_file = self.swarm_env()
        cfg = self.path("kimi-swarm-config")
        cfg.write_text(json.dumps({"kimi_swarm": True}), encoding="utf-8")
        extra["AGENT_WORKER_CONFIG"] = str(cfg)
        proc, outdir = self.run_cli("kimi", mock, prompt="go in parallel", env_extra=extra)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "sid").strip(), "session_swarm_new")
        self.assertTrue(self.swarm_requests(log_file))
        argv = json.loads(argv_file.read_text())
        self.assertEqual(argv[argv.index("-S") + 1], "session_swarm_new")
        self.assertNotIn("web", argv)

    def test_kimi_no_swarm_overrides_config_default(self):
        mock = self.write_kimi_swarm_mock()
        extra, log_file, argv_file = self.swarm_env()
        cfg = self.path("kimi-swarm-config")
        cfg.write_text(json.dumps({"kimi_swarm": True}), encoding="utf-8")
        extra["AGENT_WORKER_CONFIG"] = str(cfg)
        proc, outdir = self.run_cli(
            "kimi", mock, "--no-swarm", prompt="go normally", env_extra=extra
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md"), "swarm run ok")
        self.assertFalse(log_file.exists())
        argv = json.loads(argv_file.read_text())
        self.assertNotIn("web", argv)

    def test_kimi_swarm_config_default_yields_to_fork(self):
        extra, log_file, argv_file = self.swarm_env()
        fork_argv_file = self.dir / "kimi-fork-command.json"
        cfg = self.path("kimi-swarm-config")
        cfg.write_text(json.dumps({"kimi_swarm": True}), encoding="utf-8")
        extra.update({
            "AGENT_WORKER_CONFIG": str(cfg),
            "MOCK_FORK_ARGV": str(fork_argv_file),
        })
        mock = self.write_mock("kimi", """
            if "web" in sys.argv:
                with open(os.environ["MOCK_SWARM_LOG"], "w", encoding="utf-8") as fh:
                    fh.write("web called")
                sys.exit(0)
            if "fork" in sys.argv:
                with open(os.environ["MOCK_FORK_ARGV"], "w", encoding="utf-8") as fh:
                    json.dump(sys.argv[1:], fh)
                print("Forked to session_forked_1", flush=True)
                sys.exit(0)
            events = [
                {"role": "assistant", "content": "forked run ok", "tool_calls": []},
                {"role": "meta", "type": "session.resume_hint", "session_id": "session_forked_1"},
            ]
            for ev in events:
                print(json.dumps(ev, ensure_ascii=False), flush=True)
        """)
        proc, outdir = self.run_cli(
            "kimi", mock, "--fork", "session_old", prompt="continue", env_extra=extra
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("提示: 配置 kimi_swarm 与 --fork 不能同用，本次不开启 swarm 模式", proc.stderr)
        self.assertFalse(log_file.exists())
        self.assertEqual(self.read(outdir, "sid").strip(), "session_forked_1")
        argv = json.loads(argv_file.read_text())
        self.assertEqual(argv[argv.index("-S") + 1], "session_forked_1")

    def test_kimi_swarm_with_resume_only_turns_that_session_on(self):
        mock = self.write_kimi_swarm_mock()
        extra, log_file, argv_file = self.swarm_env()
        proc, outdir = self.run_cli(
            "kimi", mock, "--swarm", "--resume", "session_old", prompt="more", env_extra=extra
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md"), "swarm run ok")
        self.assertEqual(self.read(outdir, "sid").strip(), "session_old")
        requests = self.swarm_requests(log_file)
        self.assertEqual(
            [(r["method"], r["path"], r["body"]) for r in requests],
            [
                ("GET", "/api/v1/healthz", None),
                ("POST", "/api/v1/sessions/session_old/profile", {"agent_config": {"swarm_mode": True}}),
                ("POST", "/api/v1/shutdown", {}),
            ],
        )
        argv = json.loads(argv_file.read_text())
        self.assertEqual(argv[argv.index("-S") + 1], "session_old")
        self.assert_no_swarm_token(outdir, proc)

    def test_kimi_swarm_rejects_other_backends_and_fork(self):
        mock = self.write_kimi_swarm_mock()
        proc, outdir = self.run_cli("codex", mock, "--swarm", prompt="x")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("--swarm is only supported by the kimi backend", proc.stderr)
        codex_mock = self.write_mock("codex", """
            for ev in [
                {"type": "item.completed", "item": {"id": "m1", "type": "agent_message", "text": "no swarm"}},
                {"type": "turn.completed"},
            ]:
                print(json.dumps(ev), flush=True)
        """)
        proc, outdir = self.run_cli("codex", codex_mock, "--no-swarm", prompt="x")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md"), "no swarm")
        extra, log_file, argv_file = self.swarm_env()
        proc, outdir = self.run_cli(
            "kimi", mock, "--swarm", "--fork", "session_old", prompt="x", env_extra=extra
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("--swarm cannot be combined with --fork", proc.stderr)
        self.assertFalse(log_file.exists())
        self.assertFalse(argv_file.exists())

    def test_kimi_swarm_setup_failure_fails_before_the_worker_runs(self):
        mock = self.write_kimi_swarm_mock()
        extra, log_file, argv_file = self.swarm_env("no-server")
        proc, outdir = self.run_cli("kimi", mock, "--swarm", prompt="go in parallel", env_extra=extra)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(self.read(outdir, "exit").strip(), "1")
        self.assertIn("❌ 失败 (exit 1)", proc.stdout)
        log = self.read(outdir, "stderr.log")
        self.assertIn("未能为 kimi 开启 swarm 模式: 本地服务未就绪 (exit 1)", log)
        self.assertIn("kimi: unknown command 'web'", log)
        self.assertIn("#token=<token>", log)
        argv = json.loads(argv_file.read_text())
        self.assertIn("web", argv)
        self.assertNotIn("-p", argv)
        self.assertFalse((outdir / "sid").exists())
        self.assert_no_swarm_token(outdir, proc)

    def test_kimi_swarm_missing_binary_exits_127(self):
        missing = self.dir / "definitely-not-here"
        proc, outdir = self.run_cli("kimi", missing, "--swarm", prompt="x")
        self.assertEqual(proc.returncode, 127, proc.stderr)
        self.assertIn("找不到可执行文件", proc.stderr)
        self.assertEqual(self.read(outdir, "exit").strip(), "127")
        self.assertFalse((outdir / "sid").exists())

    def test_kimi_swarm_create_error_is_reported_and_server_stops(self):
        mock = self.write_kimi_swarm_mock()
        extra, log_file, argv_file = self.swarm_env("create-fail")
        proc, outdir = self.run_cli("kimi", mock, "--swarm", prompt="go in parallel", env_extra=extra)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("未能为 kimi 开启 swarm 模式: POST /api/v1/sessions 返回异常", proc.stderr)
        log = self.read(outdir, "stderr.log")
        self.assertIn("未能为 kimi 开启 swarm 模式: POST /api/v1/sessions 返回异常", log)
        self.assertIn("40931", log)
        requests = self.swarm_requests(log_file)
        self.assertEqual([r["path"] for r in requests][-1], "/api/v1/shutdown")
        argv = json.loads(argv_file.read_text())
        self.assertNotIn("-p", argv)
        self.assertFalse((outdir / "sid").exists())
        self.assert_no_swarm_token(outdir, proc)

    # ------------------------------------------------------------------ devin

    def test_devin_sqlite_polling_and_raw_stdout(self):
        db = self.init_devin_db()
        argv_file = self.dir / "devin-argv.json"
        copy_file = self.dir / "devin-prompt-copy.txt"
        node1 = tool_node("a.py", text="检查中")
        node2 = tool_node("b.py", text="继续")
        mock = self.write_mock("devin", f"""
            argv = sys.argv[1:]
            prompt_path = argv[argv.index("--prompt-file") + 1]
            open(os.environ["MOCK_PROMPT_COPY"], "w", encoding="utf-8").write(open(prompt_path, encoding="utf-8").read())
            db = sqlite3.connect(os.environ["CLI_WORKER_DEVIN_DB"])
            repo = os.path.realpath(os.getcwd())
            db.execute("INSERT INTO sessions VALUES (?,?,?,?)", ("sess-devin", repo, time.time(), "n2"))
            db.execute("INSERT INTO message_nodes VALUES (?,?,?,?)", ("n1", None, "sess-devin", {node1!r}))
            db.commit()
            time.sleep(1.15)
            db.execute("INSERT INTO message_nodes VALUES (?,?,?,?)", ("n2", "n1", "sess-devin", {node2!r}))
            db.commit()
            db.close()
            sys.stdout.write("devin final")
            sys.stdout.flush()
        """)
        proc, outdir = self.run_cli(
            "devin",
            mock,
            prompt="do devin",
            env_extra={
                "CLI_WORKER_DEVIN_DB": str(db),
                "MOCK_ARGV": str(argv_file),
                "MOCK_PROMPT_COPY": str(copy_file),
            },
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md"), "devin final")
        self.assertEqual(self.read(outdir, "sid").strip(), "sess-devin")
        events = self.read(outdir, "events.jsonl")
        self.assertIn("a.py", events)
        self.assertIn("b.py", events)
        self.assertIn("💬 检查中", proc.stdout)
        self.assertIn("✏️ a.py", proc.stdout)
        self.assertIn("✏️ b.py", proc.stdout)
        self.assertIn("2 步", proc.stdout)
        self.assertIn("[注：", copy_file.read_text(encoding="utf-8"))
        self.assertEqual(list(outdir.glob(".prompt.*")), [])
        argv = json.loads(argv_file.read_text())
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "dangerous")
        self.assertIn("--prompt-file", argv)
        self.assertNotIn("--model", argv)

    @unittest.skipUnless(IS_WIN, "Windows Devin CLI database path is Windows-specific")
    def test_devin_uses_windows_default_session_db(self):
        appdata = self.dir / "appdata"
        db = appdata / "devin" / "cli" / "sessions.db"
        self.init_devin_db(db)
        node = tool_node("a.py", text="默认数据库")
        mock = self.write_mock("devin", f"""
            db_path = os.path.join(os.environ["APPDATA"], "devin", "cli", "sessions.db")
            db = sqlite3.connect(db_path)
            repo = os.path.realpath(os.getcwd())
            db.execute("INSERT INTO sessions VALUES (?,?,?,?)", ("sess-devin-default", repo, time.time(), "n1"))
            db.execute("INSERT INTO message_nodes VALUES (?,?,?,?)", ("n1", None, "sess-devin-default", {node!r}))
            db.commit()
            db.close()
            time.sleep(1.15)
            sys.stdout.write("devin default db")
            sys.stdout.flush()
        """)
        env = self.clean_env()
        env.pop("AGENT_WORKER_DEVIN_DB", None)
        env.pop("CLI_WORKER_DEVIN_DB", None)
        env.update({
            "APPDATA": str(appdata),
            "CLI_WORKER_DEVIN_BIN": str(mock),
        })
        outdir = self.path("devin-default-db-out")
        proc = self.run_argv(
            ["devin", "-C", str(self.repo), "-d", str(outdir), "go"], env=env, timeout=30
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "sid").strip(), "sess-devin-default")

    @unittest.skipUnless(IS_WIN, "Windows Devin Desktop layout is Windows-specific")
    def test_status_finds_devin_cli_bundled_with_desktop(self):
        install = self.dir / "Devin"
        desktop_bin = install / "bin"
        desktop_bin.mkdir(parents=True)
        (desktop_bin / "devin-desktop.cmd").write_text("@echo off\n", encoding="utf-8")
        cli = install / "resources" / "app" / "extensions" / "windsurf" / "devin" / "bin" / "devin.exe"
        cli.parent.mkdir(parents=True)
        cli.write_bytes(b"fake")

        env = self.clean_env()
        env.pop("AGENT_WORKER_DEVIN_BIN", None)
        env.pop("CLI_WORKER_DEVIN_BIN", None)
        env["AGENT_WORKER_CONFIG"] = ""
        env["PATH"] = os.pathsep.join((str(desktop_bin), os.path.join(os.environ["SystemRoot"], "System32")))
        proc = self.run_argv(["status", "--json"], env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        workers = {worker["backend"]: worker for worker in json.loads(proc.stdout)["workers"]}
        self.assertTrue(workers["devin"]["found"])
        self.assertEqual(
            os.path.normcase(os.path.realpath(workers["devin"]["bin"])),
            os.path.normcase(os.path.realpath(cli)),
        )

    def test_devin_ignores_preexisting_sessions(self):
        db = self.init_devin_db()
        repo = os.path.realpath(str(self.repo))
        old_node = tool_node("old_file.py", text="旧会话")
        conn = sqlite3.connect(str(db))
        conn.execute("INSERT INTO sessions VALUES (?,?,?,?)", ("sess-old", repo, time.time(), "o1"))
        conn.execute("INSERT INTO message_nodes VALUES (?,?,?,?)", ("o1", None, "sess-old", old_node))
        conn.commit()
        conn.close()
        new_node = tool_node("new_file.py", text="新会话")
        mock = self.write_mock("devin", f"""
            db = sqlite3.connect(os.environ["CLI_WORKER_DEVIN_DB"])
            repo = os.path.realpath(os.getcwd())
            db.execute("INSERT INTO sessions VALUES (?,?,?,?)", ("sess-new", repo, time.time(), "n1"))
            db.execute("INSERT INTO message_nodes VALUES (?,?,?,?)", ("n1", None, "sess-new", {new_node!r}))
            db.commit()
            db.close()
            sys.stdout.write("new report")
            sys.stdout.flush()
        """)
        proc, outdir = self.run_cli(
            "devin", mock, prompt="go", env_extra={"CLI_WORKER_DEVIN_DB": str(db)}, timeout=30
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "sid").strip(), "sess-new")
        self.assertIn("new_file.py", proc.stdout)
        self.assertNotIn("old_file.py", proc.stdout)
        self.assertNotIn("旧会话", proc.stdout)
        self.assertIn("1 步", proc.stdout)

    def test_devin_main_chain_branch_excluded(self):
        db = self.init_devin_db()
        branch = tool_node("zz_branch.py", text="分支")
        main = tool_node("aaa_main.py", text="主链")
        mock = self.write_mock("devin", f"""
            db = sqlite3.connect(os.environ["CLI_WORKER_DEVIN_DB"])
            repo = os.path.realpath(os.getcwd())
            db.execute("INSERT INTO sessions VALUES (?,?,?,?)", ("sess-tree", repo, time.time(), "n3"))
            db.execute("INSERT INTO message_nodes VALUES (?,?,?,?)", ("n1", None, "sess-tree", json.dumps({{"role": "user", "content": "hi"}})))
            db.execute("INSERT INTO message_nodes VALUES (?,?,?,?)", ("n2", "n1", "sess-tree", {branch!r}))
            db.execute("INSERT INTO message_nodes VALUES (?,?,?,?)", ("n3", "n1", "sess-tree", {main!r}))
            db.commit()
            db.close()
            sys.stdout.write("tree report")
            sys.stdout.flush()
        """)
        proc, outdir = self.run_cli(
            "devin", mock, prompt="go", env_extra={"CLI_WORKER_DEVIN_DB": str(db)}, timeout=30
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("aaa_main.py", proc.stdout)
        self.assertNotIn("zz_branch.py", proc.stdout)
        self.assertIn("1 步", proc.stdout)
        events = self.read(outdir, "events.jsonl")
        self.assertIn("aaa_main.py", events)
        self.assertNotIn("zz_branch.py", events)

    def test_devin_resume_skips_baseline_nodes(self):
        db = self.init_devin_db()
        sid = "sess-resume-123456"
        repo = os.path.realpath(str(self.repo))
        old_node = tool_node("history.py", text="历史")
        conn = sqlite3.connect(str(db))
        conn.execute("INSERT INTO sessions VALUES (?,?,?,?)", (sid, repo, time.time() - 60, "n1"))
        conn.execute("INSERT INTO message_nodes VALUES (?,?,?,?)", ("n1", None, sid, old_node))
        conn.commit()
        conn.close()
        new_node = tool_node("followup.py", text="新步骤")
        mock = self.write_mock("devin", f"""
            db = sqlite3.connect(os.environ["CLI_WORKER_DEVIN_DB"])
            db.execute("INSERT INTO message_nodes VALUES (?,?,?,?)", ("n2", "n1", {sid!r}, {new_node!r}))
            db.execute("UPDATE sessions SET main_chain_id = ? WHERE id = ?", ("n2", {sid!r}))
            db.commit()
            db.close()
            sys.stdout.write("resume report")
            sys.stdout.flush()
        """)
        proc, outdir = self.run_cli(
            "devin", mock, "--resume", sid, prompt="continue",
            env_extra={"CLI_WORKER_DEVIN_DB": str(db)}, timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "sid").strip(), sid)
        self.assertIn("followup.py", proc.stdout)
        self.assertNotIn("history.py", proc.stdout)
        self.assertIn("1 步", proc.stdout)
        events = self.read(outdir, "events.jsonl")
        self.assertIn("followup.py", events)
        self.assertNotIn("history.py", events)

    # ------------------------------------------------------------ stream edges

    def test_utf8_multibyte_boundary_integrity(self):
        text = "多字节中文边界" * 3000
        line = json.dumps(
            {"type": "result", "session_id": "sess-u", "is_error": False, "result": text, "total_cost_usd": 0.0},
            ensure_ascii=False,
        ).encode("utf-8")
        mock = self.write_mock("claude", f"sys.stdout.buffer.write({line!r})\nsys.stdout.buffer.flush()\n")
        proc, outdir = self.run_cli("claude", mock, prompt="utf8")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md"), text)
        self.assertGreater(len(line), 8192 * 4)

    def test_eof_line_without_trailing_newline(self):
        mock = self.write_mock("claude", """
            sys.stdout.write(json.dumps({"type": "result", "session_id": "s", "is_error": False, "result": "eof ok"}))
            sys.stdout.flush()
        """)
        proc, outdir = self.run_cli("claude", mock, prompt="eof")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md"), "eof ok")

    def test_is_error_with_zero_exit_becomes_failure(self):
        mock = self.write_mock("claude", """
            print(json.dumps({"type": "result", "session_id": "s", "is_error": True, "result": "boom"}), flush=True)
        """)
        proc, outdir = self.run_cli("claude", mock, prompt="fail")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(self.read(outdir, "exit").strip(), "1")
        self.assertIn("❌ 失败 (exit 1)", proc.stdout)

    def test_large_prompt_to_failing_child_no_broken_pipe_crash(self):
        mock = self.write_mock("claude", "sys.exit(3)\n")
        proc, outdir = self.run_cli("claude", mock, stdin_text="A" * 120_000)
        self.assertEqual(proc.returncode, 3, proc.stderr)
        self.assertEqual(self.read(outdir, "exit").strip(), "3")
        self.assertNotIn("Traceback", proc.stderr)

    # ------------------------------------------------------- process lifecycle

    def test_grandchild_holding_stdout_does_not_hang(self):
        pid_file = self.dir / "grandchild.pid"
        grandchild = "import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\ntime.sleep(15)\n"
        mock = self.write_mock("claude", f"""
            p = subprocess.Popen([sys.executable, "-c", {grandchild!r}])
            open({str(pid_file)!r}, "w").write(str(p.pid))
            sys.stdout.write("leader done")
            sys.stdout.flush()
        """)
        start = time.monotonic()
        proc, _ = self.run_cli("claude", mock, prompt="go", timeout=20)
        elapsed = time.monotonic() - start
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertLess(elapsed, 10.0)
        self.assert_pid_reaped(int(pid_file.read_text()))

    def test_sigterm_kills_grandchild_surviving_leader(self):
        pid_file = self.dir / "grandchild.pid"
        grandchild = "import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\ntime.sleep(60)\n"
        mock = self.write_mock("claude", f"""
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            p = subprocess.Popen([sys.executable, "-c", {grandchild!r}])
            open({str(pid_file)!r}, "w").write(str(p.pid))
            time.sleep(60)
        """)
        outdir = self.path("sigterm-out")
        cmd = [sys.executable, str(SCRIPT), "claude", "-C", str(self.repo), "-d", str(outdir), "go"]
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
            env=self.env_for("claude", mock),
        )
        try:
            deadline = time.monotonic() + 10
            while not pid_file.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(pid_file.exists(), "grandchild never started")
            start = time.monotonic()
            os.kill(proc.pid, signal.SIGTERM)
            proc.communicate(timeout=20)
            elapsed = time.monotonic() - start
            self.assertLess(elapsed, 12.0)
            self.assert_pid_reaped(int(pid_file.read_text()))
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()

    # ------------------------------------------------------------------ paths

    def test_relative_out_dir_with_devin(self):
        copy_file = self.dir / "devin-relative-prompt.txt"
        mock = self.write_mock("devin", """
            argv = sys.argv[1:]
            path = argv[argv.index("--prompt-file") + 1]
            try:
                data = open(path, encoding="utf-8").read()
            except Exception as exc:
                data = "READ-ERROR:" + str(exc)
            open(os.environ["MOCK_PROMPT_COPY"], "w", encoding="utf-8").write(data)
            sys.stdout.write("relative ok")
            sys.stdout.flush()
        """)
        proc, outdir = self.run_cli(
            "devin", mock, prompt="rel", cwd=self.dir, outdir="relative-out",
            env_extra={"MOCK_PROMPT_COPY": str(copy_file), "CLI_WORKER_DEVIN_DB": str(self.dir / "none.db")},
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue((self.dir / "relative-out").is_dir())
        copied = copy_file.read_text(encoding="utf-8")
        self.assertNotIn("READ-ERROR", copied)
        self.assertIn("[注：", copied)

    def test_relative_out_dir_with_kimi(self):
        copy_file = self.dir / "kimi-relative-prompt.md"
        mock = self.write_mock("kimi", """
            argv = sys.argv[1:]
            prompt = argv[argv.index("-p") + 1]
            path = prompt.split(" from ", 1)[1].split(" and execute", 1)[0]
            try:
                data = open(path, encoding="utf-8").read()
            except Exception as exc:
                data = "READ-ERROR:" + str(exc)
            open(os.environ["MOCK_PROMPT_COPY"], "w", encoding="utf-8").write(data)
            print(json.dumps({"role": "assistant", "content": "rel kimi ok", "tool_calls": []}), flush=True)
        """)
        proc, outdir = self.run_cli(
            "kimi", mock, stdin_text="长" * 64000, cwd=self.dir, outdir="relative-kimi",
            env_extra={"MOCK_PROMPT_COPY": str(copy_file)},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        copied = copy_file.read_text(encoding="utf-8")
        self.assertNotIn("READ-ERROR", copied)
        self.assertGreater(len(copied.encode("utf-8")), 96_000)

    # ------------------------------------------------------------- validation

    def test_intermixed_options_after_prompt(self):
        mock = self.write_mock("claude", """
            print(json.dumps({"type": "result", "session_id": "s", "is_error": False, "result": "intermixed ok"}), flush=True)
        """)
        outdir = self.path("intermixed")
        proc = self.run_argv(
            ["claude", "go", "-C", str(self.repo), "-d", str(outdir)],
            env=self.env_for("claude", mock),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md"), "intermixed ok")

    def test_review_target_mutex(self):
        missing = self.dir / "missing"
        proc, _ = self.run_cli("codex", missing, "--base", "main", "--commit", "abc123", prompt="x")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("not allowed with", proc.stderr)

    def test_ephemeral_rejected_for_kimi_and_devin(self):
        missing = self.dir / "missing"
        proc, _ = self.run_cli("kimi", missing, "--ephemeral", prompt="x")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("kimi backend does not support --ephemeral", proc.stderr)
        proc, _ = self.run_cli("devin", missing, "--ephemeral", prompt="x")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("devin backend does not support --ephemeral", proc.stderr)

    def test_ephemeral_rejected_with_resume(self):
        missing = self.dir / "missing"
        proc, _ = self.run_cli("claude", missing, "--ephemeral", "--resume", "abc", prompt="x")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("--ephemeral cannot be combined with --resume or --fork", proc.stderr)

    def test_empty_resume_and_fork_rejected(self):
        missing = self.dir / "missing"
        proc, _ = self.run_cli("claude", missing, "--resume", "", prompt="x")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("non-empty", proc.stderr)

        proc, _ = self.run_cli("claude", missing, "--fork", "", prompt="x")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("non-empty", proc.stderr)

    def test_base_rejected_on_non_codex(self):
        missing = self.dir / "missing"
        proc, _ = self.run_cli("claude", missing, "--base", "main", prompt="x")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("only supported by the codex backend", proc.stderr)

    def test_fork_rejected_on_devin(self):
        missing = self.dir / "missing"
        proc, _ = self.run_cli("devin", missing, "--fork", "abc", prompt="x")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("does not support --fork", proc.stderr)

    def test_prompt_required(self):
        missing = self.dir / "missing"
        proc, _ = self.run_cli("claude", missing)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("Prompt is required", proc.stderr)

    def test_tier_rejected_on_non_codex(self):
        missing = self.dir / "missing"
        proc, _ = self.run_cli("claude", missing, "--tier", "fast", prompt="x")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("--tier is only supported by the codex backend", proc.stderr)

    def test_missing_binary_exits_127(self):
        missing = self.dir / "definitely-not-here"
        proc, outdir = self.run_cli("claude", missing, prompt="x")
        self.assertEqual(proc.returncode, 127, proc.stderr)
        self.assertIn("找不到可执行文件", proc.stderr)
        self.assertEqual(self.read(outdir, "exit").strip(), "127")
        self.assertIn("找不到可执行文件", self.read(outdir, "stderr.log"))

    def test_non_executable_binary_exits_126(self):
        if IS_WIN:
            # Windows ignores chmod, so use an .exe whose bytes are not a PE image.
            mock = self.dir / "not-a-pe.exe"
            mock.write_bytes(b"this is not a PE image\n")
        else:
            mock = self.write_mock("claude", "print('nope')\n")
            mock.chmod(0o644)
        proc, outdir = self.run_cli("claude", mock, prompt="x")
        self.assertEqual(proc.returncode, 126, proc.stderr)
        self.assertEqual(self.read(outdir, "exit").strip(), "126")
        self.assertIn("无权限执行", self.read(outdir, "stderr.log"))

    def test_repo_must_exist(self):
        mock = self.write_mock("claude", "print('unused')\n")
        missing_repo = self.dir / "no-such-repo"
        proc, outdir = self.run_cli("claude", mock, prompt="x", repo=missing_repo)
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(self.read(outdir, "exit").strip(), "2")
        self.assertIn("目标目录不存在", self.read(outdir, "stderr.log"))

    def test_out_file_cannot_be_directory(self):
        mock = self.write_mock("codex", "print('unused')\n")
        existing_dir = self.dir / "some-dir"
        existing_dir.mkdir()
        proc, outdir = self.run_cli("codex", mock, "-o", str(existing_dir), prompt="x")
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(self.read(outdir, "exit").strip(), "2")
        self.assertIn("不能是目录", self.read(outdir, "stderr.log"))

    def test_codex_transient_error_recovered(self):
        mock = self.write_mock(
            "codex",
            """
import json, pathlib, sys
sys.stdin.read()
args = sys.argv[1:]
out = pathlib.Path(args[args.index("-o") + 1])
out.write_text("recovered report\\n", encoding="utf-8")
print(json.dumps({"type": "thread.started", "thread_id": "sid-rec"}))
print(json.dumps({"type": "error", "message": "Reconnecting... 1/5"}))
print(json.dumps({"type": "item.completed", "item": {"id": "m1", "type": "agent_message", "text": "recovered report"}}))
print(json.dumps({"type": "turn.completed"}))
""",
        )
        proc, outdir = self.run_cli("codex", mock, prompt="work")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Reconnecting", proc.stdout)
        self.assertEqual(self.read(outdir, "out.md").strip(), "recovered report")

    def test_bottom_right_timestamp_wrapping_and_dedup(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("rw", str(SCRIPT))
        rw = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rw)

        short_blk = rw.format_block_with_time("💬", "我先检查这两个文件的内容。", "00:02")
        self.assertEqual(len(short_blk.splitlines()), 1)
        self.assertTrue(short_blk.endswith("00:02"))
        self.assertEqual(rw.disp_width(short_blk), rw.CARD_WIDTH)

        long_blk = rw.format_block_with_time(
            "💬",
            "已定位问题：mul 返回的是和而不是积，现在重写 run_worker.py 并补充边界测试。",
            "01:14",
        )
        lines = long_blk.splitlines()
        self.assertGreaterEqual(len(lines), 2)
        self.assertFalse(lines[0].endswith("01:14"))
        self.assertTrue(lines[-1].endswith("01:14"))
        self.assertEqual(rw.disp_width(lines[-1]), rw.CARD_WIDTH)
        self.assertIn("run_worker.py", long_blk)

    def test_allowed_backends_config_and_env_override(self):
        cfg = self.dir / "config.json"
        cfg.write_text(json.dumps({"allowed_backends": ["codex", "qoder"]}), encoding="utf-8")
        mock_claude = self.write_mock(
            "claude",
            """
            print(json.dumps({"type": "result", "session_id": "s1", "is_error": False, "result": "claude ok"}), flush=True)
            """,
        )
        mock_qoder = self.write_mock(
            "qoder",
            """
            print(json.dumps({"type": "result", "session_id": "s2", "is_error": False, "result": "qoder ok"}), flush=True)
            """,
        )

        # Blocked by config.json
        proc_blocked, _ = self.run_cli(
            "claude", mock_claude, prompt="hi", env_extra={"AGENT_WORKER_CONFIG": str(cfg)}
        )
        self.assertEqual(proc_blocked.returncode, 2)
        self.assertIn("backend 'claude' is disabled", proc_blocked.stderr)
        self.assertIn("codex, qoder", proc_blocked.stderr)

        # Allowed by config.json
        proc_ok, out_ok = self.run_cli(
            "qoder", mock_qoder, prompt="hi", env_extra={"AGENT_WORKER_CONFIG": str(cfg)}
        )
        self.assertEqual(proc_ok.returncode, 0, proc_ok.stderr)
        self.assertEqual(self.read(out_ok, "out.md"), "qoder ok")

        # AGENT_WORKER_ALLOWED=* overrides restrictive config.json
        proc_override, out_override = self.run_cli(
            "claude",
            mock_claude,
            prompt="hi",
            env_extra={"AGENT_WORKER_CONFIG": str(cfg), "AGENT_WORKER_ALLOWED": "*"},
        )
        self.assertEqual(proc_override.returncode, 0, proc_override.stderr)
        self.assertEqual(self.read(out_override, "out.md"), "claude ok")

        # AGENT_WORKER_ALLOWED restricts directly without config.json
        proc_env_block, _ = self.run_cli(
            "claude", mock_claude, prompt="hi", env_extra={"AGENT_WORKER_ALLOWED": "qoder"}
        )
        self.assertEqual(proc_env_block.returncode, 2)
        self.assertIn("disabled by AGENT_WORKER_ALLOWED", proc_env_block.stderr)

    # ------------------------------------------------------------- multi-host

    def test_host_detection_all_variables_and_precedence(self):
        cases = [
            ("kimi", "KIMI_CODE_SESSION_ID", "x"),
            ("kimi", "KIMI_CODE_WORKSPACE_ID", "x"),
            ("zcode", "ZCODE_SESSION_ID", "x"),
            ("zcode", "ZCODE_PROJECT_DIR", "x"),
            ("dsh", "DSH_SESSION_ID", "x"),
            ("dsh", "DSH_SHELL", "1"),
            ("codex", "CODEX_SESSION_ID", "x"),
            ("codex", "CODEX_THREAD_ID", "x"),
            ("codex", "CODEX_SHELL", "x"),
            ("codex", "CODEX_CI", "1"),
            ("claude", "CLAUDECODE", "1"),
            ("claude", "CLAUDE_CODE_SESSION_ID", "x"),
            ("claude", "CLAUDE_PROJECT_DIR", "x"),
            ("gemini", "GEMINI_CLI", "x"),
            ("qwen", "QWEN_CODE_SESSION_ID", "x"),
            ("qwen", "QWEN_CODE", "1"),
            ("antigravity", "ANTIGRAVITY_AGENT", "1"),
            ("antigravity", "ANTIGRAVITY_CLI_ALIAS", "agy"),
            ("cursor", "CURSOR_TRACE_ID", "trace-1"),
            ("cursor", "CURSOR_AGENT", "1"),
        ]
        for expected, name, value in cases:
            with self.subTest(variable=name):
                env = self.clean_env()
                env[name] = value
                proc = self.run_argv(["status", "--json"], env=env)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                data = json.loads(proc.stdout)
                self.assertEqual((data["host"], data["host_evidence"]), (expected, name))

        env = self.clean_env()
        proc = self.run_argv(["status", "--json"], env=env)
        self.assertEqual(json.loads(proc.stdout)["host"], "unknown")
        env["ZCODE_SESSION_ID"] = "z"
        env["CLAUDE_CODE_SESSION_ID"] = "c"
        env["CLAUDE_PROJECT_DIR"] = "p"
        proc = self.run_argv(["status", "--json"], env=env)
        self.assertEqual(json.loads(proc.stdout)["host"], "zcode")
        env2 = self.clean_env()
        env2["CURSOR_TRACE_ID"] = "cursor-terminal"
        env2["CLAUDECODE"] = "1"
        proc = self.run_argv(["status", "--json"], env=env2)
        self.assertEqual(json.loads(proc.stdout)["host"], "claude")

    def test_host_overrides_and_invalid_values(self):
        env = self.clean_env()
        proc = self.run_argv(["status", "--json", "--host", "codex"], env=env)
        data = json.loads(proc.stdout)
        self.assertEqual((data["host"], data["host_evidence"]), ("codex", "--host"))
        env["AGENT_WORKER_HOST"] = "zcode"
        proc = self.run_argv(["status", "--json", "--host", "codex"], env=env)
        data = json.loads(proc.stdout)
        self.assertEqual((data["host"], data["host_evidence"]), ("zcode", "AGENT_WORKER_HOST"))
        env["AGENT_WORKER_HOST"] = "none"
        proc = self.run_argv(["status", "--json"], env=env)
        self.assertEqual(json.loads(proc.stdout)["host"], "none")
        env["AGENT_WORKER_HOST"] = "not-a-host"
        proc = self.run_argv(["status"], env=env)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("choose from", proc.stderr)
        proc = self.run_argv(["status", "--host", "not-a-host"], env=self.clean_env())
        self.assertEqual(proc.returncode, 2)

    def test_self_dispatch_deny_and_allow_self(self):
        mock = self.write_mock("claude", """
            print(json.dumps({"type": "result", "is_error": False, "result": "self ok"}), flush=True)
        """)
        host = {"AGENT_WORKER_HOST": "claude"}
        proc, _ = self.run_cli("claude", mock, prompt="go", env_extra=host)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("dispatching to the claude worker", proc.stderr)
        proc, outdir = self.run_cli("claude", mock, "--allow-self", prompt="go", env_extra=host)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md"), "self ok")

    def test_self_dispatch_warn_allow_and_other_host(self):
        mock = self.write_mock("claude", """
            print(json.dumps({"type": "result", "is_error": False, "result": "policy ok"}), flush=True)
        """)
        for policy, warning in (("warn", True), ("allow", False)):
            with self.subTest(policy=policy):
                cfg = self.path("self-config")
                cfg.write_text(json.dumps({"self_dispatch": policy}), encoding="utf-8")
                proc, outdir = self.run_cli(
                    "claude", mock, prompt="go",
                    env_extra={"AGENT_WORKER_HOST": "claude", "AGENT_WORKER_CONFIG": str(cfg)},
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual("当前宿主是 claude" in proc.stderr, warning)
                self.assertEqual(self.read(outdir, "out.md"), "policy ok")
        proc, _ = self.run_cli(
            "claude", mock, prompt="go", env_extra={"AGENT_WORKER_HOST": "codex"}
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_worker_nested_runner_detects_worker_not_host(self):
        mock = self.write_mock("kimi", """
            probe = subprocess.run(
                [sys.executable, os.environ["MOCK_SCRIPT"], "status", "--json"],
                capture_output=True, text=True, encoding="utf-8",
            )
            host = json.loads(probe.stdout)["host"]
            print(json.dumps({"role": "assistant", "content": host, "tool_calls": []}), flush=True)
        """)
        proc, outdir = self.run_cli(
            "kimi", mock, prompt="go",
            env_extra={"AGENT_WORKER_HOST": "claude", "MOCK_SCRIPT": str(SCRIPT)},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md").strip(), "kimi")

    def test_self_dispatch_invalid_config(self):
        cfg = self.dir / "bad-self.json"
        cfg.write_text(json.dumps({"self_dispatch": "sometimes"}), encoding="utf-8")
        proc = self.run_argv(["status"], env={**self.clean_env(), "AGENT_WORKER_CONFIG": str(cfg)})
        self.assertEqual(proc.returncode, 2)
        self.assertIn("self_dispatch", proc.stderr)

    def test_status_text_and_json(self):
        mock = self.write_mock("kimi", "pass\n")
        cfg = self.path("status-config")
        cfg.write_text(json.dumps({"kimi_swarm": True}), encoding="utf-8")
        env = self.clean_env()
        env.update({
            "AGENT_WORKER_CONFIG": str(cfg),
            "AGENT_WORKER_HOST": "kimi",
            "AGENT_WORKER_ALLOWED": "codex,kimi,devin,dsh",
            "CLI_WORKER_KIMI_BIN": str(mock),
            "CLI_WORKER_CODEX_BIN": str(mock),
            "CLI_WORKER_DEVIN_BIN": str(self.dir / "missing-devin"),
            "AGENT_WORKER_DSH_BIN": str(self.dir / "missing-dsh" / "cli.js"),
            "AGENT_WORKER_DSH_EXE": str(self.dir / "missing-dsh" / "DeepSeek Harness.exe"),
        })
        proc = self.run_argv(["status", "--json"], env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        workers = {w["backend"]: w for w in data["workers"]}
        self.assertTrue(workers["kimi"]["is_self"])
        self.assertEqual(workers["kimi"]["dispatch"], "deny")
        self.assertTrue(workers["kimi"]["swarm"])
        self.assertNotIn("swarm", workers["codex"])
        self.assertFalse(workers["devin"]["found"])
        self.assertFalse(workers["claude"]["allowed"])
        proc = self.run_argv(["status"], env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("宿主: kimi（依据 AGENT_WORKER_HOST）", proc.stdout)
        self.assertIn("swarm 默认开", proc.stdout)
        self.assertIn("claude 已被 AGENT_WORKER_ALLOWED 禁用", proc.stdout)
        self.assertIn("未找到 DeepSeek Harness", proc.stdout)
        disabled = self.run_argv(
            ["status"], env={**env, "AGENT_WORKER_ALLOWED": "codex"}
        )
        self.assertIn("❌ kimi 已被 AGENT_WORKER_ALLOWED 禁用", disabled.stdout)
        self.assertNotIn("swarm 默认开", disabled.stdout)

    def test_models_kimi_and_codex_do_not_leak_other_config_values(self):
        home = self.dir / "models-home"
        kimi_dir = home / ".kimi-code"
        kimi_dir.mkdir(parents=True)
        fake_key = "FAKE_KIMI_KEY_DO_NOT_PRINT"
        (kimi_dir / "config.toml").write_text(textwrap.dedent(f'''\
            default_model = "acme/native-default"
            [providers.acme]
            api_key = "{fake_key}"
            [models."acme/kimi-k3.1-pro-highspeed"]
            model = "hidden-model-value"
            [models.kimi-code/k3]
            [models."escaped\\/alias"]
        '''), encoding="utf-8")
        env = self.clean_env(home)
        proc = self.run_argv(["models", "kimi"], env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("默认: acme/native-default", proc.stdout)
        self.assertLess(proc.stdout.index("acme/kimi-k3.1-pro-highspeed"), proc.stdout.index("kimi-code/k3"))
        self.assertIn("escaped/alias", proc.stdout)
        self.assertNotIn(fake_key, proc.stdout)
        self.assertNotIn("hidden-model-value", proc.stdout)

        codex_dir = home / ".codex"
        codex_dir.mkdir()
        (codex_dir / "models_cache.json").write_text(json.dumps({
            "models": [{"slug": "gpt-one"}, {"slug": "gpt-two"}, {"name": "ignored"}]
        }), encoding="utf-8")
        (codex_dir / "config.toml").write_text(
            'model = "gpt-native"\n[section]\nmodel = "not-top-level"\n', encoding="utf-8"
        )
        proc = self.run_argv(["models", "codex"], env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("默认: gpt-native", proc.stdout)
        self.assertIn("  gpt-one\n  gpt-two", proc.stdout)
        self.assertNotIn("not-top-level", proc.stdout)

    def test_models_dsh_fake_and_missing_sources(self):
        cli = self.write_dsh("""
            print(os.environ["DSH_DUMP"])
        """)
        dump = "\n".join([
            "- id: agent-default-model",
            "  config:",
            "    provider: acme",
            "    model: native-model",
            "# ==",
            "- id: llm-pi-ai",
            "  config:",
            "    api_key: FAKE_DSH_KEY_DO_NOT_PRINT",
            "    providers:",
            "      acme:",
            "        models:",
            "          - id: deepseek-v4-pro",
            "          - id: invalid/model",
            "      other.provider:",
            "        models:",
            "          - id: model:two",
            "      bad!provider:",
            "        models:",
            "          - id: dropped",
            "# ==",
        ])
        argv_file = self.dir / "dsh-models-argv.json"
        cfg = self.dir / "models-dsh-config.json"
        cfg.write_text(json.dumps({
            "models": {"dsh": "configured/model"}, "dsh_patch": ["extra.yml"]
        }), encoding="utf-8")
        env = self.clean_env(self.dir / "empty-home")
        env.update(self.dsh_env_extra(cli, {
            "DSH_DUMP": dump, "MOCK_ARGV": str(argv_file), "AGENT_WORKER_CONFIG": str(cfg),
        }))
        proc = self.run_argv(["models", "dsh"], env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("默认: configured/model（来自配置 models.dsh）", proc.stdout)
        self.assertIn("  acme/deepseek-v4-pro", proc.stdout)
        self.assertIn("  other.provider/model:two", proc.stdout)
        self.assertNotIn("bad!provider", proc.stdout)
        self.assertNotIn("invalid/model", proc.stdout)
        self.assertNotIn("FAKE_DSH_KEY_DO_NOT_PRINT", proc.stdout)
        argv = json.loads(argv_file.read_text(encoding="utf-8"))
        self.assertEqual(argv[0:3], ["headless", "--patch", "extra.yml"])
        self.assertEqual(argv[-1], "--dump-config")
        proc = self.run_argv(["models", "dsh", "--json"], env=env)
        data = json.loads(proc.stdout)
        self.assertEqual(
            set(data), {"backend", "source", "default", "models", "error"},
        )
        self.assertEqual(data["error"], "")
        self.assertEqual(data["models"], ["acme/deepseek-v4-pro", "other.provider/model:two"])
        self.assertNotIn("FAKE_DSH_KEY_DO_NOT_PRINT", proc.stdout)
        env["AGENT_WORKER_CONFIG"] = ""
        proc = self.run_argv(["models", "dsh", "--json"], env=env)
        self.assertEqual(json.loads(proc.stdout)["default"], "acme/native-model")

        for backend in ("kimi", "codex", "dsh"):
            with self.subTest(missing=backend):
                env = self.clean_env(self.dir / ("missing-" + backend))
                if backend == "dsh":
                    env.update(self.dsh_env_extra(self.dir / "none" / "cli.js"))
                proc = self.run_argv(["models", backend], env=env)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn("无法离线枚举:", proc.stdout)
                proc = self.run_argv(["models", backend, "--json"], env=env)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertTrue(json.loads(proc.stdout)["error"])
                if backend == "dsh":
                    self.assertIn("设置 AGENT_WORKER_DSH_BIN", proc.stdout)

    def test_models_documented_backend_defaults(self):
        env = self.clean_env(self.dir / "documented-models-home")
        for backend, default in (("claude", "sonnet"), ("qoder", "DeepSeek-Flash"), ("devin", "未设置")):
            with self.subTest(backend=backend):
                proc = self.run_argv(["models", backend], env=env)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn(f"默认: {default}", proc.stdout)

    def test_dsh_bin_from_config_and_packed_asar_detection(self):
        cli = self.write_dsh("""
            print(json.dumps({"type": "final", "reason": {"kind": "completed"}, "text": "config dsh ok"}), flush=True)
        """)
        cfg = self.dir / "dsh-bin-config.json"
        cfg.write_text(json.dumps({"bins": {"dsh": str(cli)}}), encoding="utf-8")
        outdir = self.path("dsh-config-out")
        env = self.clean_env()
        env.update({"AGENT_WORKER_CONFIG": str(cfg), "AGENT_WORKER_DSH_EXE": sys.executable})
        proc = self.run_argv(
            ["dsh", "-C", str(self.repo), "-d", str(outdir), "go"], env=env
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md"), "config dsh ok")

        packed_cli = self.dir / "packed/resources/app.asar/dsh/node_modules/@deepseek-ai/dsh-desktop-host/lib/cli.js"
        (self.dir / "packed/resources").mkdir(parents=True)
        (self.dir / "packed/resources/app.asar").write_bytes(b"fake asar container")
        cfg.write_text(json.dumps({"bins": {"dsh": str(packed_cli)}}), encoding="utf-8")
        proc = self.run_argv(["status", "--json"], env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        workers = {w["backend"]: w for w in json.loads(proc.stdout)["workers"]}
        self.assertTrue(workers["dsh"]["found"])
        self.assertEqual(workers["dsh"]["bin"], str(packed_cli))

    def test_dsh_stream_progress_report_and_environment(self):
        info_file = self.dir / "dsh-info.json"
        cli = self.write_dsh("""
            events = [
                {"type": "session", "sessionId": "sess-dsh"},
                {"type": "status", "phase": "turn_start", "usage": {"secret": "ignored"}},
                {"type": "thinking", "text": "hidden thinking"},
                {"type": "text", "text": "先修改"},
                {"type": "tool_call", "callId": "c1", "tool": "Edit", "input": {"path": "a.py"}},
                {"type": "tool_call", "callId": "c1", "tool": "Edit", "input": {"path": "a.py"}},
                {"type": "tool_call", "callId": "c2", "tool": "Bash", "input": {"command": "pytest -q"}},
                {"type": "tool_call", "callId": "c3", "tool": "Task", "input": {"description": "检查测试"}},
                {"type": "tool_call", "callId": "c4", "tool": "CustomTool", "input": {}},
                {"type": "tool_call", "callId": "c5", "tool": "read", "input": {"file_path": "src/app/main.py"}},
                {"type": "tool_call", "callId": "c6", "tool": "Read", "input": {"path": "E:/elsewhere/other/notes.md"}},
                {"type": "final", "sessionId": "sess-dsh", "reason": {"kind": "completed"}, "text": "dsh final"},
            ]
            for event in events:
                print(json.dumps(event, ensure_ascii=False), flush=True)
        """)
        proc, outdir = self.run_cli(
            "dsh", cli, prompt="do dsh",
            env_extra=self.dsh_env_extra(cli, {"MOCK_DSH_INFO": str(info_file)}),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md"), "dsh final")
        self.assertEqual(self.read(outdir, "sid").strip(), "sess-dsh")
        self.assertIn("先修改", proc.stdout)
        self.assertEqual(proc.stdout.count("先修改"), 1)
        self.assertIn("✏️ a.py", proc.stdout)
        self.assertIn("🧪 运行测试/检查中", proc.stdout)
        self.assertIn("🤝 子代理: 检查测试", proc.stdout)
        self.assertIn("🔧 CustomTool", proc.stdout)
        self.assertIn("🔧 read src/app/main.py", proc.stdout)
        self.assertIn("🔧 Read elsewhere/other/notes.md", proc.stdout)
        self.assertIn("6 步", proc.stdout)
        self.assertIn("hidden thinking", self.read(outdir, "events.jsonl"))
        self.assertNotIn("hidden thinking", proc.stdout)
        self.assertIn("提示: dsh 未指定模型", proc.stderr)
        info = json.loads(info_file.read_text(encoding="utf-8"))
        self.assertEqual(info["electron"], "1")
        self.assertTrue(info["prompt"].startswith("do dsh\n\n[注："))

    def test_dsh_model_resume_and_config_patches(self):
        info_file = self.dir / "dsh-model-info.json"
        argv_file = self.dir / "dsh-run-argv.json"
        cli = self.write_dsh("""
            print(json.dumps({"type": "final", "reason": {"kind": "completed"}, "text": "patched ok"}), flush=True)
        """)
        cfg = self.dir / "dsh-run-config.json"
        cfg.write_text(json.dumps({"dsh_patch": ["first.yml", "second.yml"]}), encoding="utf-8")
        extra = self.dsh_env_extra(cli, {
            "MOCK_DSH_INFO": str(info_file), "MOCK_ARGV": str(argv_file),
            "AGENT_WORKER_CONFIG": str(cfg),
        })
        proc, outdir = self.run_cli(
            "dsh", cli, "--resume", "resume-dsh", "-m", "deepseek/deepseek-chat",
            prompt="continue", env_extra=extra,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md"), "patched ok")
        self.assertEqual(self.read(outdir, "sid").strip(), "resume-dsh")
        self.assertEqual(list(outdir.glob(".dsh-model.*.yml")), [])
        info = json.loads(info_file.read_text(encoding="utf-8"))
        self.assertEqual(info["model_patches"], [
            "- id: agent-default-model\n  config:\n    provider: deepseek\n    model: deepseek-chat\n"
        ])
        argv = json.loads(argv_file.read_text(encoding="utf-8"))
        self.assertEqual(argv[0], "headless")
        patches = [argv[i + 1] for i, arg in enumerate(argv[:-1]) if arg == "--patch"]
        self.assertEqual(patches[:2], ["first.yml", "second.yml"])
        self.assertIn(".dsh-model.", patches[-1])
        self.assertLess(argv.index(patches[-1]), argv.index("--json"))
        self.assertEqual(argv[argv.index("--session-id") + 1], "resume-dsh")
        self.assertEqual(argv[-1], "-")
        self.assertNotIn("提示: dsh 未指定模型", proc.stderr)

    def test_dsh_final_error_forces_exit_one(self):
        cli = self.write_dsh("""
            print(json.dumps({"type": "final", "reason": {"kind": "error", "error": {"message": "bad dsh model"}}, "text": ""}), flush=True)
        """)
        proc, outdir = self.run_cli("dsh", cli, prompt="go", env_extra=self.dsh_env_extra(cli))
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(self.read(outdir, "exit").strip(), "1")
        self.assertIn("错误: bad dsh model", proc.stdout)

    def test_dsh_missing_binary_exits_127(self):
        cli = self.dir / "missing-dsh-root" / "resources/app.asar/dsh/node_modules/@deepseek-ai/dsh-desktop-host/lib/cli.js"
        extra = self.dsh_env_extra(cli, {"AGENT_WORKER_DSH_EXE": str(self.dir / "no-python.exe")})
        proc, outdir = self.run_cli("dsh", cli, prompt="go", env_extra=extra)
        self.assertEqual(proc.returncode, 127, proc.stderr)
        self.assertIn("找不到 DeepSeek Harness", proc.stderr)
        self.assertIn("期望主程序", proc.stderr)
        self.assertIn("期望 cli.js", proc.stderr)
        self.assertIn("找不到 DeepSeek Harness", self.read(outdir, "stderr.log"))
        self.assertEqual(self.read(outdir, "exit").strip(), "127")

    def test_dsh_rejects_unsupported_modes_and_bad_models(self):
        cli = self.write_dsh("pass\n")
        for option in ("--fork", "--ephemeral"):
            with self.subTest(option=option):
                args = [option, "sid"] if option == "--fork" else [option]
                proc, _ = self.run_cli("dsh", cli, *args, prompt="go", env_extra=self.dsh_env_extra(cli))
                self.assertEqual(proc.returncode, 2)
                self.assertIn(f"dsh backend does not support {option}", proc.stderr)
        for model in ("deepseek", "bad provider/model", "deepseek/bad/model", "deepseek/bad model"):
            with self.subTest(model=model):
                proc, _ = self.run_cli(
                    "dsh", cli, "-m", model, prompt="go", env_extra=self.dsh_env_extra(cli)
                )
                self.assertEqual(proc.returncode, 2)
                self.assertIn("deepseek/deepseek-chat", proc.stderr)
                self.assertIn("run_worker.py models dsh", proc.stderr)

    def test_config_model_precedence_normal_and_review(self):
        mock = self.write_mock("claude", """
            print(json.dumps({"type": "result", "is_error": False, "result": "precedence ok"}), flush=True)
        """)
        cfg = self.dir / "model-precedence.json"
        cfg.write_text(json.dumps({"models": {"claude": "configured-model"}}), encoding="utf-8")
        cases = [
            ([], "configured-model"),
            (["--review"], "opus"),
            (["--review", "-m", "explicit-model"], "explicit-model"),
        ]
        for options, expected in cases:
            with self.subTest(expected=expected):
                argv_file = self.path("precedence-argv")
                proc, _ = self.run_cli(
                    "claude", mock, *options, prompt="go",
                    env_extra={"AGENT_WORKER_CONFIG": str(cfg), "MOCK_ARGV": str(argv_file)},
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                argv = json.loads(argv_file.read_text(encoding="utf-8"))
                self.assertEqual(argv[argv.index("--model") + 1], expected)

    def test_config_bins_and_bad_config_with_env_allowlist(self):
        cfg_mock = self.write_mock("claude", """
            print(json.dumps({"type": "result", "is_error": False, "result": "config bin"}), flush=True)
        """)
        env_mock = self.write_mock("claude", """
            print(json.dumps({"type": "result", "is_error": False, "result": "env bin"}), flush=True)
        """)
        cfg = self.dir / "bins.json"
        cfg.write_text(json.dumps({"bins": {"claude": str(cfg_mock)}}), encoding="utf-8")
        env = self.clean_env()
        env["AGENT_WORKER_CONFIG"] = str(cfg)
        for extra, expected in (({}, "config bin"), ({"CLI_WORKER_CLAUDE_BIN": str(env_mock)}, "env bin")):
            outdir = self.path("bin-out")
            proc = self.run_argv(
                ["claude", "-C", str(self.repo), "-d", str(outdir), "go"], env={**env, **extra}
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(self.read(outdir, "out.md"), expected)
        bad = self.dir / "broken.json"
        bad.write_text("{not json", encoding="utf-8")
        outdir = self.path("bad-config-out")
        proc = self.run_argv(
            ["claude", "-C", str(self.repo), "-d", str(outdir), "go"],
            env={
                **env, "AGENT_WORKER_CONFIG": str(bad), "AGENT_WORKER_ALLOWED": "*",
                "CLI_WORKER_CLAUDE_BIN": str(env_mock),
            },
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md"), "env bin")

    def test_invalid_new_config_types_exit_two(self):
        bad_values = [
            {"models": []}, {"bins": []}, {"dsh_patch": "x"},
            {"models": {"unknown": "x"}}, {"bins": {"claude": 1}},
            {"kimi_swarm": "yes"},
            {"env": {"codex": {"A": 1}}}, {"env": {"nope": {}}}, {"env": []},
            {"max_parallel": -1}, {"max_parallel": "2"}, {"max_parallel": True},
            {"max_parallel": {"codex": -1}}, {"max_parallel": {"nope": 1}},
            {"max_parallel": {"codex": True}},
            {"checkpoint_minutes": 0}, {"checkpoint_minutes": True}, {"ledger": 5},
            {"board": 5},
        ]
        for value in bad_values:
            with self.subTest(value=value):
                cfg = self.path("invalid-config")
                cfg.write_text(json.dumps(value), encoding="utf-8")
                proc = self.run_argv(["status"], env={**self.clean_env(), "AGENT_WORKER_CONFIG": str(cfg)})
                self.assertEqual(proc.returncode, 2)
                if "kimi_swarm" in value:
                    self.assertIn("config key kimi_swarm must be true or false", proc.stderr)
                if "env" in value:
                    self.assertIn(
                        f"env in {cfg} must be an object of backend names to objects of string values",
                        proc.stderr,
                    )
                if "max_parallel" in value:
                    self.assertIn(
                        f"max_parallel in {cfg} must be a non-negative integer or "
                        "an object of backend names to non-negative integers",
                        proc.stderr,
                    )
                if "checkpoint_minutes" in value:
                    self.assertIn(f"checkpoint_minutes in {cfg} must be a positive number", proc.stderr)
                if "ledger" in value:
                    self.assertIn(f"ledger in {cfg} must be a string", proc.stderr)
                if "board" in value:
                    self.assertIn(f"board in {cfg} must be a string", proc.stderr)

    def test_config_env_is_backend_scoped_and_host_is_pinned(self):
        cfg = self.path("worker-env-config")
        cfg.write_text(json.dumps({
            "env": {
                "codex": {
                    "AW_TEST_ENV": "only-codex",
                    "AGENT_WORKER_HOST": "spoofed",
                },
            },
        }), encoding="utf-8")

        codex_env_file = self.path("codex-worker-env.json")
        codex_mock = self.write_mock("codex", """
            with open(os.environ["MOCK_ENV_FILE"], "w", encoding="utf-8") as fh:
                json.dump({
                    "v": os.environ.get("AW_TEST_ENV"),
                    "h": os.environ.get("AGENT_WORKER_HOST"),
                }, fh)
            for ev in [
                {"type": "item.completed", "item": {"id": "m1", "type": "agent_message", "text": "codex ok"}},
                {"type": "turn.completed"},
            ]:
                print(json.dumps(ev), flush=True)
        """)
        codex_process_env = self.clean_env()
        codex_process_env.pop("AW_TEST_ENV", None)
        codex_process_env.update({
            "AGENT_WORKER_CONFIG": str(cfg),
            "CLI_WORKER_CODEX_BIN": str(codex_mock),
            "MOCK_ENV_FILE": str(codex_env_file),
        })
        codex_out = self.path("codex-env-out")
        proc = self.run_argv(
            ["codex", "-C", str(self.repo), "-d", str(codex_out), "go"],
            env=codex_process_env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            json.loads(codex_env_file.read_text(encoding="utf-8")),
            {"v": "only-codex", "h": "codex"},
        )

        claude_env_file = self.path("claude-worker-env.json")
        claude_mock = self.write_mock("claude", """
            with open(os.environ["MOCK_ENV_FILE"], "w", encoding="utf-8") as fh:
                json.dump({
                    "v": os.environ.get("AW_TEST_ENV"),
                    "h": os.environ.get("AGENT_WORKER_HOST"),
                }, fh)
            print(json.dumps({
                "type": "result", "session_id": "sess-env", "is_error": False, "result": "claude ok",
            }), flush=True)
        """)
        claude_process_env = self.clean_env()
        claude_process_env.pop("AW_TEST_ENV", None)
        claude_process_env.update({
            "AGENT_WORKER_CONFIG": str(cfg),
            "CLI_WORKER_CLAUDE_BIN": str(claude_mock),
            "MOCK_ENV_FILE": str(claude_env_file),
        })
        claude_out = self.path("claude-env-out")
        proc = self.run_argv(
            ["claude", "-C", str(self.repo), "-d", str(claude_out), "go"],
            env=claude_process_env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            json.loads(claude_env_file.read_text(encoding="utf-8")),
            {"v": None, "h": "claude"},
        )

    def test_backend_specific_max_parallel_status(self):
        cfg = self.path("backend-max-parallel-config")
        cfg.write_text(json.dumps({"max_parallel": {"default": 1, "codex": 2}}), encoding="utf-8")
        env = {**self.clean_env(), "AGENT_WORKER_CONFIG": str(cfg)}
        status_json = self.run_argv(["status", "--json"], env=env)
        status_text = self.run_argv(["status"], env=env)
        self.assertEqual(status_json.returncode, 0, status_json.stderr)
        self.assertEqual(status_text.returncode, 0, status_text.stderr)
        workers = {w["backend"]: w for w in json.loads(status_json.stdout)["workers"]}
        self.assertEqual(workers["codex"]["max_parallel"], 2)
        self.assertEqual(workers["kimi"]["max_parallel"], 1)
        self.assertIn("运行中 0/2", status_text.stdout)
        self.assertIn("运行中 0/1", status_text.stdout)

    def test_max_parallel_waits_for_backend_slot(self):
        cfg = self.path("max-parallel-config")
        cfg.write_text(json.dumps({"max_parallel": 1}), encoding="utf-8")
        slot_tmp = self.path("slot-temp")
        slot_tmp.mkdir()
        started_a = self.dir / "started-A"
        started_b = self.dir / "started-B"
        release = self.dir / "release"
        mock = self.write_mock("codex", """
            tag = os.environ["MOCK_TAG"]
            marker = os.path.join(os.environ["MOCK_ROOT"], "started-" + tag)
            with open(marker, "w", encoding="utf-8") as fh:
                fh.write("started")
            release = os.path.join(os.environ["MOCK_ROOT"], "release")
            deadline = time.monotonic() + 20
            while not os.path.exists(release) and time.monotonic() < deadline:
                time.sleep(0.05)
            if not os.path.exists(release):
                sys.exit(1)
            for ev in [
                {"type": "item.completed", "item": {"id": "m1", "type": "agent_message", "text": "slot ok"}},
                {"type": "turn.completed"},
            ]:
                print(json.dumps(ev), flush=True)
        """)
        temp_env = {"TMP": str(slot_tmp), "TEMP": str(slot_tmp), "TMPDIR": str(slot_tmp)}

        def worker_env(tag):
            return self.env_for("codex", mock, {
                **temp_env,
                "AGENT_WORKER_CONFIG": str(cfg),
                "MOCK_ROOT": str(self.dir),
                "MOCK_TAG": tag,
            })

        def worker_cmd(outdir):
            return [sys.executable, str(SCRIPT), "codex", "-C", str(self.repo), "-d", str(outdir), "go"]

        def wait_for(path, proc):
            deadline = time.monotonic() + 5
            while not path.exists() and proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(path.exists(), f"worker did not start: {proc.poll()}")

        proc_a = proc_b = None
        output_thread = None
        b_lines = []
        wait_line_seen = threading.Event()
        try:
            out_a = self.path("max-out-A")
            proc_a = subprocess.Popen(
                worker_cmd(out_a), env=worker_env("A"), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace",
            )
            wait_for(started_a, proc_a)

            status_env = self.env_for("codex", mock, {**temp_env, "AGENT_WORKER_CONFIG": str(cfg)})
            status_json = self.run_argv(["status", "--json"], env=status_env)
            self.assertEqual(status_json.returncode, 0, status_json.stderr)
            status_text = self.run_argv(["status"], env=status_env)
            self.assertEqual(status_text.returncode, 0, status_text.stderr)

            out_b = self.path("max-out-B")
            proc_b = subprocess.Popen(
                worker_cmd(out_b), env=worker_env("B"), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace",
            )

            def read_b_stdout():
                for line in proc_b.stdout:
                    b_lines.append(line)
                    if "⏳" in line and "等待空闲" in line:
                        wait_line_seen.set()

            output_thread = threading.Thread(target=read_b_stdout, daemon=True)
            output_thread.start()
            wait_line_seen.wait(3)
            self.assertFalse(started_b.exists(), "second worker started while the only slot was busy")
            self.assertEqual(
                {path.name for path in out_b.iterdir()}, {"progress.json"},
                "waiting run should only publish its progress state before acquiring a slot",
            )
            self.assertEqual(json.loads(self.read(out_b, "progress.json"))["state"], "waiting_slot")

            release.touch()
            stdout_a, stderr_a = proc_a.communicate(timeout=10)
            proc_b.wait(timeout=10)
            output_thread.join(timeout=2)
            stderr_b = proc_b.stderr.read()

            self.assertEqual(proc_a.returncode, 0, stderr_a or stdout_a)
            self.assertEqual(proc_b.returncode, 0, stderr_b or "".join(b_lines))
            self.assertTrue(started_b.exists())
            self.assertTrue(wait_line_seen.is_set(), "".join(b_lines))
            proc_b.stdout.close()
            proc_b.stderr.close()
            workers = json.loads(status_json.stdout)["workers"]
            codex = next(worker for worker in workers if worker["backend"] == "codex")
            self.assertEqual((codex["running"], codex["max_parallel"]), (1, 1))
            self.assertTrue(all(worker["max_parallel"] == 1 for worker in workers))
            self.assertTrue(
                any("codex" in line and "运行中 1/1" in line for line in status_text.stdout.splitlines()),
                status_text.stdout,
            )
        finally:
            release.touch(exist_ok=True)
            for proc in (proc_a, proc_b):
                if proc is not None and proc.poll() is None:
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.terminate()
                        try:
                            proc.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait(timeout=3)
            if output_thread is not None:
                output_thread.join(timeout=2)
            for proc in (proc_a, proc_b):
                if proc is not None:
                    if proc.stdout is not None:
                        proc.stdout.close()
                    if proc.stderr is not None:
                        proc.stderr.close()

    def test_progress_checkpoint_task_and_dispatch_ledger(self):
        commentary = "I will inspect the requested code."
        prompt = "PROMPT_SECRET_MUST_NOT_BE_IN_LEDGER"
        ledger = self.path("dispatch-ledger.jsonl")
        config = self.path("progress-config.json")
        config.write_text(json.dumps({
            "checkpoint_minutes": 0.01,
            "ledger": str(ledger),
            "board": str(self.path("progress-board.html")),
        }), encoding="utf-8")
        mock = self.write_mock("codex", f"""
            events = [
                {{"type": "item.completed", "item": {{"id": "m1", "type": "agent_message", "text": {commentary!r}}}}},
                {{"type": "item.started", "item": {{"id": "c1", "type": "command_execution", "command": "echo ok"}}}},
            ]
            for event in events:
                print(json.dumps(event), flush=True)
            time.sleep(1.2)
            for event in [
                {{"type": "item.completed", "item": {{"id": "c1", "type": "command_execution", "exit_code": 0}}}},
                {{"type": "turn.completed"}},
            ]:
                print(json.dumps(event), flush=True)
        """)
        too_long = self.run_argv(
            ["codex", "--task", "x" * 201, "-C", str(self.repo), "go"],
            env=self.env_for("codex", mock),
        )
        self.assertEqual(too_long.returncode, 2)
        self.assertIn("--task must be at most 200 characters", too_long.stderr)
        proc, outdir = self.run_cli(
            "codex", mock, "--task", "t1", prompt=prompt,
            env_extra={"AGENT_WORKER_CONFIG": str(config)},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("⏰", proc.stdout)
        self.assertIn("任务 t1", proc.stdout)

        progress = json.loads(self.read(outdir, "progress.json"))
        self.assertEqual(set(progress), {
            "backend", "model", "task", "pid", "repo", "out_dir", "started_at", "updated_at",
            "last_activity_at", "elapsed_s", "steps", "first_note", "last_note",
            "state", "exit", "checkpoints",
        })
        self.assertEqual((progress["state"], progress["exit"], progress["task"]), ("done", 0, "t1"))
        self.assertEqual(progress["first_note"], commentary)
        self.assertEqual(progress["last_note"], commentary)
        self.assertNotIn(prompt, json.dumps(progress))
        self.assertTrue(progress["checkpoints"])
        self.assertEqual(set(progress["checkpoints"][0]), {"at", "elapsed_s", "steps", "idle_s", "last_note"})
        self.assertGreaterEqual(progress["steps"], 1)

        ledger_lines = ledger.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(ledger_lines), 2)
        start, end = (json.loads(line) for line in ledger_lines)
        self.assertEqual((start["event"], end["event"]), ("start", "end"))
        self.assertEqual(start["id"], end["id"])
        self.assertEqual((start["task"], end["exit"], end["state"]), ("t1", 0, "done"))
        self.assertNotIn(prompt, "\n".join(ledger_lines))
        board = pathlib.Path(json.loads(config.read_text(encoding="utf-8"))["board"])
        self.assertTrue(board.is_file())
        self.assertIn("t1", board.read_text(encoding="utf-8"))

    def test_stop_cancels_worker_and_handles_finished_or_missing_progress(self):
        pid_file = self.path("stoppable-worker.pid")
        release_file = self.path("stoppable-worker.release")
        mock = self.write_mock("claude", f"""
            with open({str(pid_file)!r}, "w", encoding="utf-8") as fh:
                fh.write(str(os.getpid()))
            deadline = time.monotonic() + 20
            while not os.path.exists({str(release_file)!r}) and time.monotonic() < deadline:
                time.sleep(0.05)
            print(json.dumps({{"type": "result", "is_error": False, "result": "finished"}}), flush=True)
        """)
        outdir = self.path("stoppable-out")
        env = self.env_for("claude", mock)
        proc = subprocess.Popen(
            [sys.executable, str(SCRIPT), "claude", "-C", str(self.repo), "-d", str(outdir), "go"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            encoding="utf-8", errors="replace", env=env,
        )
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if pid_file.exists() and (outdir / "progress.json").exists():
                    progress = json.loads(self.read(outdir, "progress.json"))
                    if progress.get("state") == "running":
                        break
                if proc.poll() is not None:
                    break
                time.sleep(0.05)
            self.assertTrue(pid_file.exists(), "worker did not start")
            self.assertTrue((outdir / "progress.json").is_file(), "progress.json was not created")
            self.assertEqual(json.loads(self.read(outdir, "progress.json"))["state"], "running")

            stopped = self.run_argv(["stop", "-d", str(outdir)], env=env)
            self.assertEqual(stopped.returncode, 0, stopped.stderr)
            self.assertTrue((outdir / "STOP").is_file())
            stdout, stderr = proc.communicate(timeout=10)
            self.assertEqual(proc.returncode, 143, stderr or stdout)
            progress = json.loads(self.read(outdir, "progress.json"))
            self.assertEqual((progress["state"], progress["exit"]), ("stopped", 143))
            self.assert_pid_reaped(int(pid_file.read_text(encoding="utf-8")))

            finished = self.run_argv(["stop", "-d", str(outdir)], env=env)
            self.assertEqual(finished.returncode, 0, finished.stderr)
            self.assertIn("该运行已结束", finished.stdout)
            missing = self.run_argv(["stop", "-d", str(self.path("no-progress"))], env=env)
            self.assertEqual(missing.returncode, 2)
        finally:
            release_file.touch(exist_ok=True)
            if proc.poll() is None:
                try:
                    proc.communicate(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.communicate(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.communicate(timeout=3)

    def test_handoff_captures_timeline_repo_and_resume_hint(self):
        tracked = self.repo / "tracked.py"
        tracked.write_text("before = True\n", encoding="utf-8")
        for args in (
            ["git", "-C", str(self.repo), "init", "-q"],
            ["git", "-C", str(self.repo), "config", "user.name", "Worker Test"],
            ["git", "-C", str(self.repo), "config", "user.email", "worker-test@example.invalid"],
            ["git", "-C", str(self.repo), "add", "tracked.py"],
            ["git", "-C", str(self.repo), "commit", "-qm", "initial"],
        ):
            subprocess.run(args, check=True, capture_output=True, text=True, encoding="utf-8")

        mock = self.write_mock("codex", """
            with open(os.path.join(os.environ["MOCK_REPO"], "tracked.py"), "w", encoding="utf-8") as fh:
                fh.write("after = True\\n")
            for event in [
                {"type": "thread.started", "thread_id": "sid-handoff"},
                {"type": "item.completed", "item": {"id": "m1", "type": "agent_message", "text": "PLAN-XYZ"}},
                {"type": "item.completed", "item": {"id": "f1", "type": "file_change", "changes": [{"path": "tracked.py"}]}},
                {"type": "item.completed", "item": {"id": "m2", "type": "agent_message", "text": "REPORT-XYZ"}},
                {"type": "turn.completed"},
            ]:
                print(json.dumps(event), flush=True)
        """)
        outdir = self.path("handoff-out")
        outdir.mkdir()
        (outdir / "timeline.log").write_text("STALE-TIMELINE\n", encoding="utf-8")
        prompt = "PROMPT-MUST-NOT-LEAK"
        proc, outdir = self.run_cli(
            "codex", mock, "--task", "handoff-task", prompt=prompt, outdir=outdir,
            env_extra={"MOCK_REPO": str(self.repo)},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        progress = json.loads(self.read(outdir, "progress.json"))

        timeline_path = outdir / "timeline.log"
        self.assertTrue(timeline_path.is_file())
        timeline = timeline_path.read_text(encoding="utf-8")
        self.assertNotIn("STALE-TIMELINE", timeline)
        self.assertIn("PLAN-XYZ", timeline)
        self.assertIn("tracked.py", timeline)
        self.assertNotIn("⏳", timeline)
        self.assertTrue(all(re.match(r"^\d{2}:\d{2}:\d{2} ", line) for line in timeline.splitlines()))
        self.assertEqual(progress["repo"], str(self.repo))

        handoff = self.run_argv(["handoff", "-d", str(outdir)], env=self.clean_env())
        self.assertEqual(handoff.returncode, 0, handoff.stderr)
        handoff_path = outdir / "handoff.md"
        self.assertTrue(handoff_path.is_file())
        content = handoff_path.read_text(encoding="utf-8")
        self.assertIn("PLAN-XYZ", content)
        self.assertIn("tracked.py", content)
        self.assertIn("sid-handoff", content)
        self.assertIn("--resume", content)
        self.assertNotIn(prompt, content)
        self.assertIn("REPORT-XYZ", content)
        self.assertNotIn("ponytail", content)
        self.assertNotIn("test-value", content)
        self.assertIn(f"报告: {outdir / 'out.md'}", proc.stdout)

        missing = self.run_argv(["handoff", "-d", str(self.path("no-progress"))], env=self.clean_env())
        self.assertEqual(missing.returncode, 2)

    def test_board_command_renders_tasks_runs_and_escapes_html(self):
        root = self.path("board-data")
        root.mkdir()
        ledger = root / "ledger.jsonl"
        board = root / "board.html"
        tasks = root / "tasks.json"
        config = root / "board-config.json"
        config.write_text(json.dumps({"ledger": str(ledger)}), encoding="utf-8")
        tasks.write_text(json.dumps({
            "tasks": [{
                "id": "task-a",
                "title": "Task Alpha",
                "kind": "代码",
                "status": "进行中",
                "plan": "Split the review across workers",
                "review": "Review pending",
                "notes": "Keep the change read-only",
                "updated_at": "2026-11-26T10:00:00+08:00",
            }],
        }), encoding="utf-8")

        done_dir = root / "run-done"
        live_dir = root / "run-live"
        dead_dir = root / "run-dead"
        for outdir in (done_dir, live_dir, dead_dir):
            outdir.mkdir()
        dead_proc = subprocess.Popen([sys.executable, "-c", "pass"])
        dead_pid = dead_proc.pid
        dead_proc.wait(timeout=5)
        self.assertFalse(self._pid_alive(dead_pid))

        def run_record(run_id, backend, task, outdir, pid, progress, end=None):
            progress["pid"] = pid
            (outdir / "progress.json").write_text(json.dumps(progress), encoding="utf-8")
            return [
                {
                    "event": "start", "id": run_id, "ts": "2026-11-26T10:00:00+08:00",
                    "backend": backend, "model": "model-x", "task": task, "host": "dsh",
                    "repo": str(self.repo), "out_dir": str(outdir), "mode": "exec", "pid": pid,
                },
                *([{
                    "event": "end", "id": run_id, "ts": "2026-11-26T10:02:00+08:00",
                    "exit": 0, "state": "done", "sid": f"sid-{run_id}",
                    "elapsed_s": 120, "steps": 4,
                }] if end else []),
            ]

        entries = []
        entries.extend(run_record(
            "run-done", "codex", "task-a", done_dir, os.getpid(),
            {"state": "done", "elapsed_s": 120, "steps": 4, "first_note": "done plan",
             "last_note": "done progress", "last_activity_at": "2026-11-26T10:01:00+08:00",
             "checkpoints": []},
            end=True,
        ))
        entries.extend(run_record(
            "run-live", "claude", "unassigned", live_dir, os.getpid(),
            {"state": "running", "elapsed_s": 45, "steps": 2, "first_note": "live plan",
             "last_note": "live progress", "last_activity_at": "2026-11-26T10:01:00+08:00",
             "checkpoints": []},
        ))
        entries.extend(run_record(
            "run-dead", "kimi", "unassigned", dead_dir, dead_pid,
            {"state": "running", "elapsed_s": 30, "steps": 1, "first_note": "dead plan",
             "last_note": "<script>alert(1)</script>", "last_activity_at": "2026-11-26T10:01:00+08:00",
             "checkpoints": [{"elapsed_s": 15, "steps": 1, "idle_s": 0, "last_note": "checkpoint"}]},
        ))
        # A fresh install has no ledger yet; the board must still render.
        proc = self.run_argv(["board", "--out", str(board)], env={**self.clean_env(), "AGENT_WORKER_CONFIG": str(config)})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Task Alpha", board.read_text(encoding="utf-8"))
        ledger.write_text("".join(json.dumps(entry, ensure_ascii=False) + "\n" for entry in entries), encoding="utf-8")

        proc = self.run_argv(
            ["board", "--out", str(board)],
            env={**self.clean_env(), "AGENT_WORKER_CONFIG": str(config)},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(board.is_file())
        rendered = board.read_text(encoding="utf-8")
        self.assertIn("Task Alpha", rendered)
        self.assertIn("Split the review across workers", rendered)
        self.assertIn("Review pending", rendered)
        self.assertIn("Keep the change read-only", rendered)
        task_section = rendered.split("<section><h2>正在运行</h2>", 1)[0]
        self.assertIn("done plan", task_section)
        self.assertIn("codex", rendered)
        self.assertIn("claude", rendered)
        self.assertIn("kimi", rendered)
        self.assertIn("运行中", rendered)
        self.assertIn("中断（runner 已退出）", rendered)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", rendered)
        self.assertNotIn("<script>alert(1)", rendered)
        self.assertIn(done_dir.as_uri(), rendered)
        self.assertIn((done_dir / "out.md").as_uri(), rendered)

        tasks.write_text("{invalid json", encoding="utf-8")
        invalid_tasks = self.run_argv(
            ["board", "--out", str(board)],
            env={**self.clean_env(), "AGENT_WORKER_CONFIG": str(config)},
        )
        self.assertEqual(invalid_tasks.returncode, 0, invalid_tasks.stderr)
        rendered = board.read_text(encoding="utf-8")
        self.assertIn("⚠️ tasks.json 无法解析", rendered)
        self.assertIn("codex", rendered)

    def test_kimi_alias_precheck_skip_and_missing_file(self):
        home = self.dir / "kimi-check-home"
        config_dir = home / ".kimi-code"
        config_dir.mkdir(parents=True)
        (config_dir / "config.toml").write_text(
            '[models."known/one"]\n[models.known-two]\n', encoding="utf-8"
        )
        mock = self.write_mock("kimi", """
            print(json.dumps({"role": "assistant", "content": "alias ok", "tool_calls": []}), flush=True)
        """)
        home_env = {"HOME": str(home), "USERPROFILE": str(home), "AGENT_WORKER_SKIP_MODEL_CHECK": "0"}
        proc, _ = self.run_cli("kimi", mock, "-m", "wrong/model", prompt="go", env_extra=home_env)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("known/one", proc.stderr)
        self.assertIn("known-two", proc.stderr)
        self.assertIn("-m", proc.stderr)
        skip_env = {**home_env, "AGENT_WORKER_SKIP_MODEL_CHECK": "1"}
        proc, outdir = self.run_cli("kimi", mock, "-m", "wrong/model", prompt="go", env_extra=skip_env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md"), "alias ok")
        missing_home = self.dir / "no-kimi-config"
        proc, _ = self.run_cli(
            "kimi", mock, "-m", "any/model", prompt="go",
            env_extra={"HOME": str(missing_home), "USERPROFILE": str(missing_home)},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_install_plan_create_and_repeat(self):
        home = self.dir / "install-home"
        home.mkdir()
        skill = self.dir / "skill-source"
        skill.mkdir()
        (skill / "SKILL.md").write_text("", encoding="utf-8")
        env = self.clean_env(home)
        not_a_skill = self.dir / "not-a-skill"
        not_a_skill.mkdir()
        proc = self.run_argv(["install", "codex", "--skill-dir", str(not_a_skill)], env=env)
        self.assertEqual(proc.returncode, 2)
        self.assertFalse((home / ".codex").exists())
        proc = self.run_argv(["install", "codex", "nope", "--skill-dir", str(skill)], env=env)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("choose from", proc.stderr)
        self.assertFalse((home / ".codex").exists())
        proc = self.run_argv(["install", "--skill-dir", str(skill)], env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("未安装", proc.stdout)
        self.assertFalse((home / ".claude").exists())
        proc = self.run_argv(["install", "claude", "cursor", "agents", "--skill-dir", str(skill)], env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for target in (
            home / ".claude/skills/codex-worker",
            home / ".cursor/skills/codex-worker",
            home / ".agents/skills/codex-worker",
        ):
            self.assertTrue(os.path.samefile(target, skill))
        proc = self.run_argv(["install", "claude", "--skill-dir", str(skill)], env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("已存在，无需处理", proc.stdout)

    def test_install_force_replaces_link_but_never_real_directory(self):
        home = self.dir / "install-force-home"
        home.mkdir()
        first = self.dir / "first-skill"
        second = self.dir / "second-skill"
        for skill in (first, second):
            skill.mkdir()
            (skill / "SKILL.md").touch()
        env = self.clean_env(home)
        link = home / ".codex/skills/codex-worker"
        proc = self.run_argv(["install", "codex", "--skill-dir", str(first)], env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        proc = self.run_argv(["install", "codex", "--skill-dir", str(second)], env=env)
        self.assertEqual(proc.returncode, 1)
        self.assertTrue(os.path.samefile(link, first))
        proc = self.run_argv(["install", "codex", "--skill-dir", str(second), "--force"], env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(os.path.samefile(link, second))

        real = home / ".dsh/skills/codex-worker"
        real.mkdir(parents=True)
        marker = real / "keep.txt"
        marker.write_text("keep", encoding="utf-8")
        proc = self.run_argv(["install", "dsh", "--skill-dir", str(second), "--force"], env=env)
        self.assertEqual(proc.returncode, 1)
        self.assertTrue(real.is_dir())
        self.assertEqual(marker.read_text(encoding="utf-8"), "keep")

    def test_install_force_replaces_link_whose_target_is_gone(self):
        home = self.dir / "install-dangling-home"
        home.mkdir()
        first = self.dir / "gone-skill"
        second = self.dir / "live-skill"
        for skill in (first, second):
            skill.mkdir()
            (skill / "SKILL.md").touch()
        env = self.clean_env(home)
        proc = self.run_argv(["install", "zcode", "--skill-dir", str(first)], env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        shutil.rmtree(first)
        link = home / ".zcode/skills/codex-worker"
        self.assertTrue(os.path.lexists(link))
        proc = self.run_argv(["install", "zcode", "--skill-dir", str(second), "--force"], env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(os.path.samefile(link, second))
        self.assertFalse(first.exists())

    # -------------------------------------------------------------- Windows-only

    @unittest.skipUnless(IS_WIN, "npm .cmd wrapper resolution is Windows-specific")
    def test_windows_cmd_wrapper_preserves_arguments(self):
        """A .cmd wrapper is resolved to its real entry, so args are not re-parsed by cmd.exe."""
        argv_file = self.dir / "wrapper-argv.json"
        script = self.write_mock("claude", """
            print(json.dumps({"type": "result", "session_id": "s", "is_error": False, "result": "wrapper ok"}), flush=True)
        """)
        wrapper = self.dir / "wrapper.cmd"
        wrapper.write_bytes(
            ("@echo off" + chr(13) + chr(10) + '"%~dp0' + script.name + '" %*' + chr(13) + chr(10)).encode("utf-8")
        )
        payload = "a" + chr(10) + 'b "q" %USERNAME% & ^ 中文🚀'
        proc, outdir = self.run_cli(
            "claude", wrapper, "-m", payload, prompt="go", env_extra={"MOCK_ARGV": str(argv_file)}
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md"), "wrapper ok")
        argv = json.loads(argv_file.read_text(encoding="utf-8"))
        self.assertEqual(argv[argv.index("--model") + 1], payload)

    @unittest.skipUnless(IS_WIN, "cmd.exe truncates arguments above 8191 chars")
    def test_windows_cmd_wrapper_delivers_long_prompt(self):
        argv_file = self.dir / "wrapper-kimi-argv.json"
        script = self.write_mock("kimi", """
            print(json.dumps({"role": "assistant", "content": "long ok", "tool_calls": []}), flush=True)
        """)
        wrapper = self.dir / "kimi-wrapper.cmd"
        wrapper.write_bytes(
            ("@echo off" + chr(13) + chr(10) + '"%~dp0' + script.name + '" %*' + chr(13) + chr(10)).encode("utf-8")
        )
        prompt = "A" * 9000
        proc, outdir = self.run_cli(
            "kimi", wrapper, prompt=prompt, env_extra={"MOCK_ARGV": str(argv_file)}, timeout=60
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md"), "long ok")
        argv = json.loads(argv_file.read_text(encoding="utf-8"))
        got = argv[argv.index("-p") + 1]
        self.assertTrue(got.startswith(prompt))
        self.assertGreater(len(got), 8191)
        # 9000 bytes is below the Windows 24000-byte threshold, so it must ride the command line.
        self.assertEqual(list(outdir.glob(".prompt.*")), [])

    @unittest.skipUnless(IS_WIN, "npm .cmd wrapper resolution is Windows-specific")
    def test_windows_cmd_wrapper_prefers_node_beside_wrapper(self):
        """The standard npm wrapper's `SET "_prog=%dp0%\node.exe"` is resolved next to the wrapper."""
        rw = load_runner_module()
        wrapper_dir = self.dir / "npm"
        entry = wrapper_dir / "node_modules" / "p" / "dist" / "main.mjs"
        entry.parent.mkdir(parents=True)
        entry.write_text("", encoding="utf-8")
        wrapper_text = textwrap.dedent("""\
            @ECHO off
            :find_dp0
            SET dp0=%~dp0
            IF EXIST "%dp0%\\node.exe" (
              SET "_prog=%dp0%\\node.exe"
            ) ELSE (
              SET "_prog=node"
            )
            "%_prog%"  "%dp0%\\node_modules\\p\\dist\\main.mjs" %*
            """)
        wrapper = wrapper_dir / "p.cmd"
        wrapper.write_text(wrapper_text, encoding="utf-8")
        on_path = [None]
        original_which = rw.shutil.which
        rw.shutil.which = lambda name: on_path[0]
        try:
            self.assertEqual(rw.launch_argv(str(wrapper)), [str(entry)])  # no node anywhere
            on_path[0] = "node-on-path"
            self.assertEqual(rw.launch_argv(str(wrapper)), ["node-on-path", str(entry)])
            (wrapper_dir / "node.exe").write_bytes(b"")  # a local node wins over PATH
            self.assertEqual(rw.launch_argv(str(wrapper)), [str(wrapper_dir / "node.exe"), str(entry)])
        finally:
            rw.shutil.which = original_which

    @unittest.skipUnless(IS_WIN, "Windows Job Object keeps the whole tree together")
    def test_runner_termination_kills_worker_tree(self):
        """TerminateProcess on the runner must take the worker and its grandchild down (Job Object)."""
        pid_file = self.dir / "worker-tree.pid"
        grandchild = (
            "import signal, time" + chr(10)
            + "signal.signal(signal.SIGTERM, signal.SIG_IGN)" + chr(10)
            + "time.sleep(120)" + chr(10)
        )
        mock = self.write_mock("claude", f"""
            p = subprocess.Popen([sys.executable, "-c", {grandchild!r}])
            with open({str(pid_file)!r}, "w") as fh:
                fh.write(str(os.getpid()) + " " + str(p.pid))
            time.sleep(120)
        """)
        outdir = self.path("killtree-out")
        proc = subprocess.Popen(
            [sys.executable, str(SCRIPT), "claude", "-C", str(self.repo), "-d", str(outdir), "go"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            encoding="utf-8", errors="replace", env=self.env_for("claude", mock),
        )
        try:
            deadline = time.monotonic() + 15
            content = ""
            while time.monotonic() < deadline:
                if pid_file.exists():
                    content = pid_file.read_text().strip()
                    if content:
                        break
                time.sleep(0.05)
            self.assertTrue(content, "worker never reported its pids")
            worker_pid, grandchild_pid = (int(x) for x in content.split())
            proc.kill()
            proc.communicate(timeout=15)
            self.assert_pid_reaped(worker_pid, timeout=8)
            self.assert_pid_reaped(grandchild_pid, timeout=8)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()

    @unittest.skipUnless(IS_WIN, "GBK console code page is Windows-specific")
    def test_windows_gbk_pipe_emits_utf8_without_crashing(self):
        """Without PYTHONIOENCODING the runner must still emit UTF-8 progress (emoji) safely."""
        mock = self.write_mock("claude", """
            print(json.dumps({"role": "progress", "text": "进度"}), flush=True)
            print(json.dumps({"type": "result", "session_id": "s", "is_error": False, "result": "编码 ok ✅"}), flush=True)
        """)
        env = self.env_for("claude", mock)
        env.pop("PYTHONIOENCODING", None)
        outdir = self.path("gbk-out")
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "claude", "-C", str(self.repo), "-d", str(outdir), "go"],
            input="", capture_output=True, encoding="utf-8", errors="replace", env=env, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertNotIn("UnicodeEncodeError", proc.stderr)
        self.assertIn("🚀 Claude", proc.stdout)
        self.assertIn("✅ 完成", proc.stdout)
        self.assertEqual(self.read(outdir, "out.md"), "编码 ok ✅")

    @unittest.skipUnless(IS_WIN, "default out dir uses the system temp dir on Windows")
    def test_windows_default_out_dir_under_temp(self):
        # The marker lands in this run's own events.jsonl, so only that directory is inspected and
        # removed; other worker.<backend>.* dirs may belong to concurrently running workers.
        marker = f"marker-{os.getpid()}"
        mock = self.write_mock("claude", f"""
            print(json.dumps({{"type": "result", "session_id": "s", "is_error": False, "result": "temp ok", "marker": {marker!r}}}), flush=True)
        """)
        temp_root = pathlib.Path(tempfile.gettempdir())
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "claude", "-C", str(self.repo), "go"],
            input="", capture_output=True, encoding="utf-8", errors="replace",
            env=self.env_for("claude", mock), timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        created = [
            d for d in temp_root.glob("worker.claude.*")
            if (d / "events.jsonl").is_file() and marker in (d / "events.jsonl").read_text(encoding="utf-8", errors="replace")
        ]
        self.assertEqual(len(created), 1, "expected exactly one worker.claude.* dir carrying this run's marker")
        d = created[0]
        try:
            self.assertTrue((d / "out.md").exists(), d)
            self.assertEqual((d / "out.md").read_text(encoding="utf-8"), "temp ok")
            self.assertEqual((d / "exit").read_text(encoding="utf-8").strip(), "0")
        finally:
            shutil.rmtree(d, ignore_errors=True)

    @unittest.skipUnless(IS_WIN, "Windows tree-reclaim fallback")
    def test_job_failure_falls_back_to_tree_kill(self):
        """With no Job Object, a grandchild surviving the leader must still be reclaimed."""
        pid_file = self.dir / "jobfallback.pid"
        grandchild = (
            "import signal, time" + chr(10)
            + "signal.signal(signal.SIGTERM, signal.SIG_IGN)" + chr(10)
            + "time.sleep(60)" + chr(10)
        )
        mock = self.dir / "mock-leader"
        mock.write_text(
            "#!/usr/bin/env python3" + chr(10)
            + "import os, subprocess, sys, time" + chr(10)
            + "p = subprocess.Popen([sys.executable, '-c', " + repr(grandchild) + "])" + chr(10)
            + "open(" + repr(str(pid_file)) + ", 'w').write(str(p.pid))" + chr(10)
            + "time.sleep(1.0)" + chr(10),
            encoding="utf-8",
        )
        rw = load_runner_module()
        outdir = self.path("jobfallback-out")
        args = rw.build_parser().parse_intermixed_args(["claude", "-C", str(self.repo), "-d", str(outdir), "go"])
        ctx = rw.Ctx(args, False, False)
        ctx.prompt = "go"
        original = rw._create_job
        # A stub returning a bare None, as a caller-level injected failure.
        rw._create_job = lambda proc: None
        grandchild_pid = None
        try:
            try:
                rc = rw.execute(ctx, [str(mock), "x"], sink=rw.RawSink())
            finally:
                rw._create_job = original
            log = self.read(outdir, "stderr.log")
            self.assertIn("Job Object", log)
            self.assertEqual(rc, 0, log)
            deadline = time.monotonic() + 10
            while not pid_file.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(pid_file.exists(), "grandchild pid was never recorded")
            grandchild_pid = int(pid_file.read_text().strip())
            self.assert_pid_reaped(grandchild_pid, timeout=8)
        finally:
            if grandchild_pid is not None:
                rw._terminate_pid(grandchild_pid)

    @unittest.skipUnless(IS_WIN, "Toolhelp tree kill is Windows-specific")
    def test_kill_tree_by_pid_reaps_descendants_and_respects_exit_time(self):
        rw = load_runner_module()
        grandchild_src = "import time" + chr(10) + "time.sleep(60)" + chr(10)
        cleanup = []

        def spawn_root(tag):
            marker = self.dir / ("tree-" + tag + ".txt")
            src = (
                "import os, subprocess, sys, time" + chr(10)
                + "p = subprocess.Popen([sys.executable, '-c', " + repr(grandchild_src) + "])" + chr(10)
                + "open(" + repr(str(marker)) + ", 'w').write(str(os.getpid()) + ' ' + str(p.pid))" + chr(10)
                + "time.sleep(0.7)" + chr(10)
            )
            proc = subprocess.Popen([sys.executable, "-c", src],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            cleanup.append(proc)
            deadline = time.monotonic() + 15
            content = ""
            while time.monotonic() < deadline:
                if marker.exists():
                    content = marker.read_text().strip()
                    if content:
                        break
                time.sleep(0.05)
            self.assertTrue(content, tag + ": root never reported its pids")
            root_pid, gc_pid = (int(x) for x in content.split())
            cleanup.append(root_pid)
            cleanup.append(gc_pid)
            return proc, root_pid, gc_pid

        try:
            # (a) Root already exited: its grandchild is still reachable, an unrelated process is not.
            root, root_pid, gc_pid = spawn_root("a")
            root.wait(timeout=15)
            root_exit_ft = rw._proc_exit_ft(root)
            self.assertTrue(root_exit_ft, "root exit time unavailable")
            unrelated = subprocess.Popen([sys.executable, "-c", "import time" + chr(10) + "time.sleep(60)"],
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            cleanup.append(unrelated)
            rw._kill_tree_by_pid(root_pid, root_exit_ft)
            self.assert_pid_reaped(gc_pid, timeout=8)
            self.assertTrue(self._pid_alive(unrelated.pid), "unrelated process must not be killed")

            # (b) Creation-time filter: a descendant newer than the given exit time must be skipped.
            root2, root2_pid, gc2_pid = spawn_root("b")
            root2.wait(timeout=15)
            gc_ft = rw._process_creation_ft(gc2_pid)
            self.assertTrue(gc_ft, "grandchild creation time unavailable")
            rw._kill_tree_by_pid(root2_pid, gc_ft - 1)
            self.assertTrue(self._pid_alive(gc2_pid), "creation-time filter did not skip the grandchild")
            rw._kill_tree_by_pid(root2_pid, None)  # no filter now
            self.assert_pid_reaped(gc2_pid, timeout=8)
        finally:
            for item in cleanup:
                if isinstance(item, int):
                    rw._terminate_pid(item)
                elif item.poll() is None:
                    item.kill()
                    item.communicate()

    @unittest.skipUnless(IS_WIN, "creation-time check needs GetProcessTimes")
    def test_terminate_pid_skips_pid_with_other_creation_time(self):
        rw = load_runner_module()
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time" + chr(10) + "time.sleep(60)" + chr(10)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            created = rw._process_creation_ft(proc.pid)
            self.assertTrue(created, "creation time unavailable")
            rw._terminate_pid(proc.pid, created + 1)  # as if the pid had been reused meanwhile
            self.assertTrue(self._pid_alive(proc.pid), "a mismatching creation time must not be killed")
            rw._terminate_pid(proc.pid, created)
            self.assert_pid_reaped(proc.pid, timeout=8)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()

    @unittest.skipUnless(IS_WIN, "console/CTRL_BREAK semantics are Windows-specific")
    def test_has_console_treats_null_handle_as_no_console(self):
        rw = load_runner_module()

        class _NoConsoleK32:
            def GetConsoleWindow(self):
                return None  # ctypes reports a null HWND as None, not 0

            def GetConsoleCP(self):
                return 0

        original = rw._K32
        rw._K32 = _NoConsoleK32()
        try:
            rw._reset_console_cache()
            self.assertFalse(rw._has_console())
            self.assertTrue(rw._creation_flags() & subprocess.CREATE_NO_WINDOW)
        finally:
            rw._K32 = original
            rw._reset_console_cache()

    def test_codex_custom_provider_auto_detection_and_auth_retry_hint(self):
        argv_file = self.dir / "codex-provider-argv.json"
        custom_home = self.dir / "custom-codex-home"
        custom_home.mkdir()
        (custom_home / "config.toml").write_text('model_provider = "relay"\n', encoding="utf-8")
        mock = self.write_mock("codex", """
            print(json.dumps({"type": "item.completed", "item": {"id": "m1", "type": "agent_message", "text": "relay ok"}}), flush=True)
            print(json.dumps({"type": "turn.completed"}), flush=True)
        """)
        proc, outdir = self.run_cli(
            "codex", mock, prompt="go",
            env_extra={"CODEX_HOME": str(custom_home), "MOCK_ARGV": str(argv_file)},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read(outdir, "out.md"), "relay ok")
        self.assertIn("检测到自定义 Codex provider (relay)", proc.stdout)
        argv = json.loads(argv_file.read_text(encoding="utf-8"))
        self.assertNotIn("--ignore-user-config", argv)
        self.assertIn("model_reasoning_summary=concise", argv)

        forced_proc, _ = self.run_cli(
            "codex", mock, "--ignore-user-config", prompt="go",
            env_extra={"CODEX_HOME": str(custom_home), "MOCK_ARGV": str(argv_file)},
        )
        self.assertEqual(forced_proc.returncode, 0, forced_proc.stderr)
        self.assertIn("--ignore-user-config", json.loads(argv_file.read_text(encoding="utf-8")))

        fail_mock = self.write_mock("codex", """
            sys.stderr.write("401 Unauthorized: invalid API key\\n")
            sys.exit(1)
        """)
        fail_proc, _ = self.run_cli("codex", fail_mock, prompt="go")
        self.assertEqual(fail_proc.returncode, 1)
        self.assertIn("--include-user-config", fail_proc.stdout)


if __name__ == "__main__":
    unittest.main()
