<div align="center">

<p align="center"><img src="assets/cover.png" alt="codex-worker cover" width="640"></p>

# codex-worker

**Let any host AI agent (Claude Code, ChatGPT/Codex, Antigravity, Cursor, DeepSeek Harness, Kimi Code, ZCode, Gemini CLI, Qwen Code, etc.) orchestrate local `codex`, `claude`, `qoder`, `kimi`, `devin`, and `dsh` CLIs as disciplined background workers and cross-model reviewers.**

*One unified runner · Glanceable live progress · Zero context bloat · Clean process-group teardown · Zero dependencies*

<p>
  <a href="https://github.com/tt-a1i/codex-worker/actions/workflows/ci.yml"><img src="https://github.com/tt-a1i/codex-worker/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/Skill-Agent%20Skills%20Standard-2563EB?style=flat-square" alt="Agent Skills Standard">
  <img src="https://img.shields.io/badge/Python-3.9%2B%20(Stdlib)-10B981?style=flat-square" alt="Python 3.9+">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-64748B?style=flat-square" alt="MIT License"></a>
</p>

<p>
  <a href="README.md">简体中文</a> · <strong>English</strong>
</p>

</div>

---

## Installation

```bash
# Option 1: Install via the Agent Skills CLI
npx -y skills add tt-a1i/codex-worker

# Option 2: Clone directly into your agent's skills directory
git clone https://github.com/tt-a1i/codex-worker.git ~/.claude/skills/codex-worker
```

Once installed, ask your host agent naturally (*"Have Codex fix the failing parser tests"*, *"Run an independent review with Qoder"*) or invoke `/codex-worker`.

### Live Progress Stream

`run_worker.py` streams calm, human-readable milestones to the background task panel while keeping noisy shell output and the full final report isolated in `$d/out.md`:

```text
🚀 Qoder · DeepSeek-Flash (high) · my-repo
──────────────────────────────────────────────────────

💬 我先检查这两个文件的内容。                    00:02

💬 已定位问题：mul 返回的是和而不是积，现在修复并
   补充零值边界测试。                            00:04
   ✏️ src/math_ops.py
   ✏️ tests/test_math.py

💬 修复完成，现在运行测试验证。                  00:06
   🧪 运行测试/检查中...

──────────────────────────────────────────────────────
✅ 完成 · 5 步 · 0.27 credits                    00:09
   报告: /tmp/worker.qoder.A1b2C3/out.md
```

## Features

- **Unified entrypoint**: `scripts/run_worker.py <backend> ...` with shared flags and output conventions across all six backends.
- **Live progress**: raw streaming events are translated into `💬` commentary, `✏️` file edits, `🧪` test cues, `🤝` subagents, and 40-second heartbeats instead of noisy raw logs.
- **Clean context**: on exit 0 read only `out.md`; raw events, stderr, session ID, and exit code are persisted separately for debugging.
- **Session reuse**: `--resume` continues a session and `--fork` branches one (Devin and dsh do not support fork; Kimi resolves the forked session ID automatically). dsh supports resume but not `--ephemeral`.
- **Kimi swarm fan-out**: set `kimi_swarm: true` to make swarm the default for Kimi workers, or use `--swarm` / `--no-swarm` to override it for one run. The runner turns on Kimi's swarm mode itself, so the worker can fan out to many subagents with one `AgentSwarm` call. You do not have to switch it on in the interactive UI.
- **Isolated runtime (partial)**: `codex`/`claude`/`qoder` skip user-global MCP/plugin configuration by default (auth is preserved); add `--include-user-config` to restore it (or `--ignore-user-config` to force isolation). Codex automatically retains user config when `$CODEX_HOME/config.toml` configures a custom `model_provider` or `openai_base_url`. `kimi`/`devin`/`dsh` retain user config.
- **Process-tree lifecycle**: on POSIX, SIGINT/SIGTERM/SIGHUP are forwarded to the whole process group; a cancel that outlives a 5-second grace (or a second signal) escalates to SIGKILL. On Windows a Job Object reclaims the entire tree (see *Windows notes*); surviving descendants plus inherited pipes are reclaimed even after the group leader exits.
- **UTF-8 safe**: byte-level buffering with line splitting handles multibyte boundaries across 8192-byte chunks and EOF without a trailing newline.
- **Standard library only**.

## Requirements

- Python 3.9+ (stdlib only).
- **macOS / Linux**: process groups, POSIX signals, and `select`-based pipe supervision.
- **Windows 10/11 (native)**: uses the system Job Object for process-tree management and needs no extra dependencies; Git Bash, PowerShell, and a host agent's background tasks all work.
- At least one installed and authenticated backend CLI:
  - `codex` (Codex CLI)
  - `claude` (Claude Code)
  - `qodercli` (Qoder)
  - `kimi` (Kimi Code)
  - `devin` (the CLI bundled with the Devin desktop app)
  - `dsh` (headless mode in the DeepSeek Harness desktop app)
- Common install locations of some backends are probed automatically on macOS and Windows (on Windows: `.exe`/`.cmd` under `~/.local/bin` and `%APPDATA%\npm`); otherwise ensure the binary is on `PATH` or point to it via an environment variable. Automatic dsh detection is Windows-only; on macOS / Linux, set `AGENT_WORKER_DSH_BIN` or `bins.dsh` explicitly.

## Quick start

```bash
git clone https://github.com/tt-a1i/codex-worker.git
d=$(mktemp -d /tmp/worker.codex.XXXXXX)
python3 codex-worker/scripts/run_worker.py codex -C /path/to/repo -d "$d" <<'EOF'
Fix the failing case in tests/test_parser.py: reproduce first, then make the minimal fix and run only the affected tests.
In out.md, report the exact verification commands you ran and anything left unverified.
EOF
cat "$d/out.md"
```

> **Warning: workers change files and run commands without asking.** `codex`, `claude`, `qoder`, `devin`, and `dsh` are started with approvals and sandboxing disabled (for example `--dangerously-bypass-approvals-and-sandbox` and `--dangerously-skip-permissions`; dsh gets `--permission-mode danger-full-access --approval-policy never`). `kimi` runs in `-p` unattended mode, which by default approves file and command operations according to Kimi's official documentation. Dispatch only in repositories you trust. For a read-only review, say "do not modify files" in the prompt; that is a request to the model, not an enforced sandbox.

## Windows notes

Windows 10/11 is natively supported (Git Bash, PowerShell, and a host agent's background tasks). In Git Bash the commands above work as written, including `mktemp -d /tmp/...`; use `python` instead of `python3` if `python3` is not on `PATH`.

- **Install locations and PATH**: npm-installed CLIs are usually `.cmd` wrappers; the runner resolves the real entrypoint (an `.exe`, or the `node.exe` next to the wrapper, failing that `node` from `PATH`, plus the entry script) and launches it directly so arguments are not re-parsed by `cmd.exe`. Extensionless scripts starting with `#!` are launched via their shebang interpreter.
- On Windows, if `devin` is not on `PATH`, the runner finds the CLI bundled with Devin Desktop via `devin-desktop` on `PATH` (`<install>\resources\app\extensions\windsurf\devin\bin\devin.exe`); otherwise set `AGENT_WORKER_DEVIN_BIN` or `bins.devin`.
- **Cancellation**: with a console, `CTRL_BREAK` is sent to the worker's process group first, keeping the 5-second grace; cancelling again within the grace kills the whole tree. When no console is attached (typical for background tasks) there is no graceful path — the first cancel terminates the entire process tree. If the runner itself is killed, the worker and its descendants die with it (Job Object). If the Job Object cannot be created, the runner falls back to terminating the tree by parent-child links and logs a warning in `stderr.log`; in that fallback state, a forcibly killed runner does not reclaim the worker tree, and orphaned descendants whose intermediate parent already exited can no longer be found through parent-child links.
- **Paths**: without `-d`, the output directory is created under the system temp directory (usually `%TEMP%\worker.<backend>.XXXXXX`; whatever Python's `tempfile.gettempdir()` resolves to); the local config file defaults to `%APPDATA%\codex-worker\config.json` (falling back to `%APPDATA%\agent-worker\config.json` if present).
- **Kimi prompts**: on Windows, prompts above 24,000 bytes go through a temporary file (96,000 bytes on POSIX).
- **PowerShell prompts**: on Windows PowerShell 5.1, write prompts as UTF-8 files and pass `--prompt-file PATH` (optional BOM) to avoid native argument quote/newline splitting; it cannot be combined with a positional prompt.
- PowerShell equivalent:

```powershell
$p = Join-Path $env:TEMP ("prompt." + [guid]::NewGuid().ToString("N").Substring(0, 8) + ".md")
[IO.File]::WriteAllText($p, @"
Fix the failing case in tests/test_parser.py: reproduce first, then make the minimal fix and run only the affected tests.
Report the exact verification commands you ran and anything left unverified.
"@, [Text.UTF8Encoding]::new($false))
py -3 C:\path\to\codex-worker\scripts\run_worker.py codex -C C:\path\to\repo --prompt-file $p
```

Unverified: real `qoder` / `devin` CLI behavior on Windows (covered by mock tests only); the graceful Ctrl+C path in a real terminal is not covered by automated tests; the CI `windows-latest` job has not run before merge.

## Backends and default models

| Backend | Routine | Review |
| --- | --- | --- |
| `codex` | Codex built-in default when `-m` is omitted (`-e medium`) | `-e high` (pass an explicit flagship `-m` for hard architecture/high-stakes review) |
| `claude` | `sonnet` (`-e medium`) | `opus` (`-e high`) |
| `qoder` | `DeepSeek-Flash` (`-e high`) | `Ultimate` (`-e high`) |
| `kimi` | `-m` omitted → `default_model` from `~/.kimi-code/config.toml` | pass explicit `-m <alias>` |
| `devin` | `-m` omitted → Devin's configured default | `-m sonnet\|opus\|codex` |
| `dsh` | `-m <provider>/<model>`, e.g. `-m deepseek/deepseek-chat` | Same as routine |

Other Qoder model IDs: `DeepSeek-V4-Pro`, `Qwen4-Max`, `Kimi-K3.1-Pro`, `GLM-5.3`, `Sonus`. Codex keeps `service_tier=default`; do not use `fast`/`ultrafast` unless the user explicitly asks for it.

List dsh models offline with `python3 scripts/run_worker.py models dsh`. Without `-m` or `models.dsh` in config, dsh uses its own default route, which requires `DEEPSEEK_API_KEY`. For routine runs, model precedence is `-m` > config `models.<backend>` > the backend's existing default; for `--review`, it is `-m` > the existing review default > config.

## Backend capability matrix

| Backend | `--ephemeral` | `--fork` | Config isolation (default) | Native diff review | Swarm fan-out |
| --- | --- | --- | --- | --- | --- |
| `codex` | ✅ | ✅ | ✅ `--ignore-user-config` | ✅ `--base`/`--commit`/`--uncommitted` | ❌ |
| `claude` | ✅ (never with `--resume`/`--fork`) | ✅ | ✅ project-level config/MCP only | ❌ | ❌ |
| `qoder` | ✅ (same) | ✅ | ✅ project-level config/MCP only | ❌ | ❌ |
| `kimi` | ❌ | ✅ resolves the new session ID | ❌ user config retained | ❌ | ✅ `--swarm` / config default |
| `devin` | ❌ | ❌ | ❌ user config retained | ❌ | ❌ |
| `dsh` | ❌ | ❌ | ❌ user config retained | ❌ | ❌ |

`--ephemeral` exists only where the backend can truly disable persistence, and it is mutually exclusive with `--resume`/`--fork`; `kimi`/`devin`/`dsh` reject it up front. `sid` holds the session ID (for `--resume`/`--fork`): a new session's ID is written only after the backend confirms it in an event; with `--resume`, `kimi`/`dsh` record the ID you passed before launch and then confirm it from the event stream (a forked session's new ID is likewise confirmed by an event). Devin's `events.jsonl` is derived from its SQLite session database (`sessions.db`) and may be empty when the DB is unreadable.

### dsh usage and known limitations

dsh receives prompts through stdin, so they are not limited by command-line length. It supports `--resume`, but not `--fork` / `--ephemeral`. Resume dsh in the same working directory.

- dsh starts with `ELECTRON_RUN_AS_NODE=1`, which its spawned shell tools inherit. Launching another Electron app from the worker's own shell may therefore behave unexpectedly.
- If a custom `dsh_patch` override replaces a provider's entire `models` list, only the models listed in that override remain available under that provider.

### Kimi swarm fan-out (`--swarm`)

Kimi's `AgentSwarm` tool fans out to many subagents in parallel from one prompt template, but only the user side may turn swarm mode on: `kimi -p` unattended mode does not process `/swarm` (it reaches the model as plain text), and the model's own `AgentSwarm` call is rejected (`Swarm mode is off`). Set `kimi_swarm: true` to enable swarm by default for Kimi workers, or use `--swarm` to enable it and `--no-swarm` to explicitly disable it for one run. `--no-swarm` is a no-op on other backends. When the default is enabled, `status` shows `swarm 默认开`.

1. It starts `kimi web --no-open` (no browser window) on a free port of the loopback address.
2. Through that server's local API it creates a session with swarm mode on. If your config sets `default_plan_mode = true`, API-created sessions start in Plan mode and unattended mode cannot approve a plan, so the runner also leaves Plan mode. With `--resume` it creates nothing and only turns swarm mode on for the session you passed.
3. It shuts the temporary server down and runs the worker as usual with `kimi -S <session ID> -p`. The swarm state is stored with the session, so a later `--resume` works; if the config does not enable swarm by default, pass `--swarm --resume`.

Dispatch as usual and say in the prompt that the worker should use `AgentSwarm`:

```bash
python3 scripts/run_worker.py kimi -C "$repo" -d "$d" -m <alias> --swarm <<'EOF'
Use AgentSwarm to dispatch 3 read-only subagents in one call, one each for src/auth, src/api and src/db (do not modify files),
then summarize what each of them found.
EOF
```

Progress shows `🤝 swarm 子代理 ×N`; the subagent results come back to the worker's main session merged into one tool result.

Known limitations:

- `kimi` only. Explicit `--swarm` cannot be combined with `--fork` (use `--resume <SID> --swarm` to continue); other backends reject explicit `--swarm`. If `kimi_swarm: true` would enable swarm and `--no-swarm` was not passed, using `--fork` prints a notice and disables swarm for that run so the fork proceeds normally.
- It depends on the Kimi CLI `web` command and its local server API, which the official documentation marks as experimental and may change in future releases. Verified only on Kimi CLI 2.8.0 (Windows).
- The subagent count equals the number of `items`; Kimi allows at most one `AgentSwarm` call per model reply. Each subagent is billed separately, so cost grows with the number of subagents.
- The created session stays in Kimi's session history and keeps swarm mode on.
- The temporary server listens on `127.0.0.1` only, is authenticated with a random bearer token, and is shut down afterwards. The token lives in memory only: it is never written to `stderr.log`, `events.jsonl`, or the terminal. If the server is not ready within 120 seconds or the API returns an error, the dispatch fails with exit code 1 (no `out.md` is written) and the reason goes to `stderr.log`.
- Unverified: `coder`-type swarm subagents, more than 3 subagents, several `--swarm` workers running at once, `--review` together with `--swarm`, and real runs on macOS / Linux (covered by mock tests only).

## Hosts and workers

| Host | Skills directory | Host-detection environment variables (any match) | Worker | Worker model selection |
| --- | --- | --- | --- | --- |
| Kimi Code | `~/.agents/skills` | `KIMI_CODE_SESSION_ID`, `KIMI_CODE_WORKSPACE_ID` | ✅ `kimi` | `-m <alias>` |
| ChatGPT/Codex desktop | `~/.agents/skills`, `~/.codex/skills` | `CODEX_SESSION_ID`, `CODEX_THREAD_ID`, `CODEX_SHELL`, or `CODEX_CI=1` | ✅ `codex` | `-m <model>` |
| DeepSeek Harness | `~/.agents/skills`, `~/.dsh/skills` | `DSH_SESSION_ID`, or `DSH_SHELL=1` | ✅ `dsh` | `-m <provider>/<model>` |
| ZCode | `~/.agents/skills`, `~/.zcode/skills` | `ZCODE_SESSION_ID`, `ZCODE_PROJECT_DIR` | ❌ Host only in this release | N/A |
| Claude Code | `~/.claude/skills` | `CLAUDECODE=1`, `CLAUDE_CODE_SESSION_ID`, `CLAUDE_PROJECT_DIR` | ✅ `claude` | `-m sonnet`, `-m opus`, etc. |
| Gemini CLI | `~/.gemini/skills` | `GEMINI_CLI` | ❌ Host only in this release | N/A |
| Qwen Code | No dedicated directory defined in this release | `QWEN_CODE_SESSION_ID`, or `QWEN_CODE=1` | ❌ Host only in this release | N/A |
| Antigravity | `~/.agents/skills` | `ANTIGRAVITY_AGENT`, `ANTIGRAVITY_CLI_ALIAS` | ❌ Host only in this release | N/A |
| Cursor | `~/.cursor/skills`, `~/.agents/skills` | `CURSOR_TRACE_ID`, or `CURSOR_AGENT=1` | ❌ Host only in this release | N/A |

Kimi Code, ChatGPT/Codex, DeepSeek Harness, and ZCode all read `~/.agents/skills`, so placing the skill there makes it visible to all four without separate installs. Variables not marked `=1` match when non-empty; `AGENT_WORKER_HOST` or `--host` overrides automatic detection. ZCode also sets Claude variables, so host detection checks ZCode before Claude.

**Run `status` before every dispatch and select only a worker that is not the current host.** Same-name dispatch is denied by default; pass `--allow-self` only when the user explicitly asks for the same worker. Set `self_dispatch` in config to `deny` (default), `warn`, or `allow`. A worker process inherits the host's identity variables, so the runner pins the child's `AGENT_WORKER_HOST` to that worker's name: when the worker itself uses this skill, it detects itself as the host instead of mistaking the host for itself.

**`zcode` is host-only, not a worker, in this release**: its `-p` mode has no model parameter and depends on `defaultModelSelection` in personal config. Account-backed models in a standalone process also require entitlements from ZCode CLI's own login; a desktop login alone is insufficient. Although `app-server --stdio` can carry a model selection, it has the same login limitation and has not been successfully verified end to end, so this release does not include an unverified zcode worker.

## Common commands

### Status, models, and install subcommands

```text
python3 scripts/run_worker.py status [--json] [--host NAME]
python3 scripts/run_worker.py models [BACKEND] [--json]
python3 scripts/run_worker.py install [TARGET ...] [--skill-dir DIR] [--force]
```

- `status`: shows the detected host and its evidence, the same-name dispatch policy, and each worker's availability, allowlist status, and default model. `--json` emits the equivalent structured result.
- `models`: enumerates models offline without network access or model requests. Omit `BACKEND` to enumerate every backend. dsh models use `<provider>/<model>` form; an unreadable source produces a reason rather than an error.
- `install`: links the current skill directory as `codex-worker` (or the `name` from `SKILL.md`) under the target directory. Targets `claude`, `codex`, `dsh`, `zcode`, `gemini`, `cursor`, and `agents` map respectively to `~/.claude/skills`, `~/.codex/skills`, `~/.dsh/skills`, `~/.zcode/skills`, `~/.gemini/skills`, `~/.cursor/skills`, and `~/.agents/skills`. With no target, it only prints the plan and changes nothing. `--skill-dir` selects the skill directory to link. `--force` only replaces an existing link that points elsewhere; real directories and files are never deleted or overwritten.

### Execute a task

```bash
d=$(mktemp -d /tmp/worker.claude.XXXXXX)
python3 scripts/run_worker.py claude -C "$repo" -d "$d" -m sonnet -e medium <<'EOF'
<goal, known repro/errors/paths, verification expectations, and git stopping point>
EOF

# Kimi: let the worker fan out to subagents itself with AgentSwarm (see "Kimi swarm fan-out")
python3 scripts/run_worker.py kimi -C "$repo" -d "$d4" -m <alias> --swarm <<'EOF'
Use AgentSwarm to dispatch 3 read-only subagents in one call, one each for src/auth, src/api, src/db...
EOF
```

### Independent plan or diff review

```bash
# Codex native diff review
python3 scripts/run_worker.py codex -C "$repo" -d "$d2" -o "$d2/review.md" --review --base main

# Other backends: --review with a read-only prompt
python3 scripts/run_worker.py qoder -C "$repo" -d "$d3" -o "$d3/review.md" --review <<'EOF'
Read-only review (do not modify files): inspect `git diff main...HEAD` and report real bugs, regressions, and missing edge cases.
EOF
```

### Resume and fork

```bash
# Resume (always use a fresh -d so previous logs are not overwritten)
d2=$(mktemp -d /tmp/worker.resume.XXXXXX)
python3 scripts/run_worker.py codex -C "$repo" -d "$d2" --resume "$(cat "$d/sid")" <<'EOF'
Fix the verified findings below and re-run the checks...
EOF

# Branch a second approach (use the same backend that produced the sid)
python3 scripts/run_worker.py codex -C "$repo" -d "$d3" --fork "$(cat "$d/sid")" <<'EOF'
Try an alternative implementation...
EOF
```

## Output files

| File | Purpose |
| --- | --- |
| `out.md` | Final report (the only file to read on success) |
| `events.jsonl` | Raw backend event stream |
| `stderr.log` | Backend stderr (inspect on failure) |
| `sid` | Session ID for `--resume`/`--fork` (a new session is written once the backend confirms it; with `--resume`, `kimi`/`dsh` record the passed ID first) |
| `exit` | Final exit code |
| `progress.json` | Current progress, last activity, run state, and checkpoints; contains no prompt or environment variables |
| `timeline.log` | Timestamped UI progress lines; excludes heartbeats and slot-wait lines |
| `handoff.md` | Resume summary, recent timeline, and prompt template generated by `handoff -d` |
| `STOP` | Stop marker created by `stop -d`; retained after the run ends |
| `.prompt.*` | Oversized Kimi / Devin prompt files (mode `0600` on POSIX, default user-directory permissions on Windows; removed when the run ends) |
| `.dsh-model.*.yml` | Temporary override created when a dsh model is selected; contains only provider/model, no credentials, and is removed when the run ends |

## Progress, reminders and stopping

For long runs, pass `--task "label"` (up to 200 characters); it appears in the startup banner and is recorded in progress and dispatch records. `progress.json` contains backend/model/task, pid/repo/out_dir, start/update/last-activity times, elapsed seconds, steps, first/last progress note, state, exit code, and checkpoints. It never stores the prompt or environment variables. `last_activity_at` changes only when worker note/sub/status output appears, not on heartbeats.

Every `checkpoint_minutes` (60 minutes by default), the runner prints an `⏰` checkpoint with elapsed time, steps, idle time, and the latest progress note. Checkpoints are reminders for human review; they do not stop a run automatically. Stop a run with `python3 scripts/run_worker.py stop -d "$d"`; the runner uses its existing SIGTERM cancellation path to reclaim the worker process tree, returning exit code 143 and state `stopped`. Setting `ledger` to a JSONL path (with `~` expanded) appends start/end dispatch records containing task, model, host, repository, output directory, mode, SID, state, and elapsed time, but no prompt or environment values. An omitted or empty path disables the ledger.

`timeline.log` records displayed progress lines and checkpoints, but not heartbeats or slot-wait notices. After a failed or stopped run, use `python3 scripts/run_worker.py handoff -d "$d"` to create `handoff.md` with a progress summary, the latest 60 timeline lines, repository status and diff statistics, and the tail of any report. Typical flow: stop → generate handoff → fill its template → dispatch to another worker or resume the same SID.

## Local dashboard

Set `board` to an HTML file path and configure `ledger`; the runner atomically refreshes the dashboard after dispatch starts, each checkpoint, and dispatch end. Run `python3 scripts/run_worker.py board` to refresh it manually, or pass `--out PATH` to override the output file. The self-contained HTML refreshes every minute and shows tasks and their runs, live workers, runs not assigned to a task, and the 50 most recent ended runs. It includes the `first_note` plan, checkpoints, and local links to each output directory and `out.md`; prompts and environment variables are not included.

The main session maintains `tasks.json` beside the dashboard; the runner only reads it. Each task's `id` should match the `--task` label used for dispatch. Missing fields are shown as empty. Example:

`kind` can be `feature`, `bugfix`, `review`, `research`, or any custom label; `status` can be `进行中`, `待审查`, `已完成`, `已中止`, or any custom text. `title`, `plan`, `review`, `notes`, and `updated_at` are optional text fields.

```json
{
  "tasks": [{
    "id": "auth-refactor",
    "title": "Refactor auth middleware and add edge-case tests",
    "kind": "refactor",
    "status": "进行中",
    "plan": "Main session's split and dispatch plan",
    "review": "Review conclusion",
    "notes": "Notes",
    "updated_at": "2026-11-26T10:00:00+08:00"
  }]
}
```

## Environment variables and local config

| Variable / Config | Purpose |
| --- | --- |
| `~/.config/codex-worker/config.json` | Optional local config, e.g. `{"allowed_backends": ["codex", "qoder"]}` to restrict enabled backends on a machine (on Windows the default path is `%APPDATA%\codex-worker\config.json`, with fallback to `agent-worker/config.json`) |
| `AGENT_WORKER_ALLOWED` | Comma-separated backend allowlist (e.g. `codex,qoder`, or `*` for all); overrides the config file |
| `CODEX_WORKER_CONFIG` / `AGENT_WORKER_CONFIG` | Override the config file path (set to empty string `""` to skip loading the default config) |
| `AGENT_WORKER_<BACKEND>_BIN` | Override the backend executable path, e.g. `AGENT_WORKER_CODEX_BIN` |
| `AGENT_WORKER_DEVIN_DB` | Override the Devin session database path (POSIX default `~/.local/share/devin/cli/sessions.db`; on Windows with `APPDATA` set, default `%APPDATA%\devin\cli\sessions.db`) |
| `AGENT_WORKER_HOST` | Override automatic host detection; accepts a host name or `none` (`--host` is also available) |
| `AGENT_WORKER_DSH_BIN` | Path to dsh's `cli.js` or `DeepSeek Harness.exe`; takes precedence over `bins.dsh` and automatic detection |
| `AGENT_WORKER_DSH_EXE` | Explicit `DeepSeek Harness.exe` executable to pair with a known `cli.js` path |
| `AGENT_WORKER_SKIP_MODEL_CHECK` | Set to `1` to skip the Kimi model-alias precheck |
| `AGENT_WORKER_INCLUDE_USER_CONFIG` | Override config `include_user_config`: `1`/`true`/`all`/`*` retains user config on all backends, `0`/`false`/`none` forces isolation, or pass comma-separated backend names (e.g. `codex,claude`) |
| Config `include_user_config` | Boolean or array of backend names controlling whether `codex`/`claude`/`qoder` retain global user config; when not explicitly disabled, Codex auto-detects custom providers |
| Config `self_dispatch` | Same-name dispatch policy: `deny` (default), `warn`, or `allow`; `--allow-self` permits it for one run |
| Config `models` | Object of default models by backend, e.g. `{"dsh": "deepseek/deepseek-chat"}` |
| Config `bins` | Object of executable paths by backend; regular backends resolve environment variable > `bins.<backend>` > `PATH` > built-in fallback paths, while dsh uses its dedicated resolution order |
| Config `env` | Per-backend worker environment variables; values are passed only to that worker process and never printed or logged. On Windows, use this for Codex when its WebSocket ignores the system proxy. |
| Config `max_parallel` | A non-negative integer sets one limit for every backend; an object may set `default` (missing means `0`, unlimited) and per-backend overrides. Limits apply across runner processes on the machine; excess runs wait. |
| Config `checkpoint_minutes` | Positive integer or decimal interval in minutes for reminders; defaults to `60` |
| Config `ledger` | JSONL dispatch-ledger path, default empty (off); `~` is expanded and prompt/environment values are never recorded |
| Config `board` | Local dashboard HTML path, default empty (off); `~` is expanded and `ledger` must also be configured |
| Config `dsh_patch` | String array of additional dsh override paths; the runner passes each as `--patch` without reading its contents |
| Config `kimi_swarm` | Boolean, default `false`; when `true`, Kimi workers enable swarm by default, with `--no-swarm` available as a per-run override |

Complete config example (all fields are optional):

```json
{
  "allowed_backends": ["codex", "qoder", "kimi"],
  "max_parallel": {"default": 2, "dsh": 5},
  "checkpoint_minutes": 60,
  "ledger": "<path>",
  "board": "<path>",
  "models": {"dsh": "deepseek/deepseek-chat"},
  "bins": {"kimi": "/path/to/kimi"},
  "env": {"codex": {"HTTPS_PROXY": "http://127.0.0.1:7890", "HTTP_PROXY": "http://127.0.0.1:7890", "NO_PROXY": "127.0.0.1,localhost"}},
  "dsh_patch": [],
  "self_dispatch": "deny",
  "kimi_swarm": true
}
```

## Tests

```bash
python3 -m unittest discover -s tests -v
python3 -m py_compile scripts/run_worker.py
```

Tests use temporary mock executables and a temporary SQLite database; no real model is called.

## Layout

```text
codex-worker/
├── SKILL.md                 # Skill instructions for host agents
├── assets/
│   └── cover.png            # README cover (from LiuShengyu-Tech/chatgpt-desktop-mcp, MIT)
├── scripts/
│   └── run_worker.py        # Unified runner (stdlib only)
├── tests/
│   ├── test_run_worker.py   # End-to-end unit tests
│   └── validate-skill.mjs   # Skill contract validation
├── README.md
├── README.en.md
├── LICENSE
└── .gitignore
```

## License

MIT, see [LICENSE](LICENSE).

Cover image `assets/cover.png` is from [LiuShengyu-Tech/chatgpt-desktop-mcp](https://github.com/LiuShengyu-Tech/chatgpt-desktop-mcp) (MIT).
