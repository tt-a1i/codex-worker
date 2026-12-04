---
name: codex-worker
description: >-
  Delegate repository implementation, debugging, batch research/audits, plan or
  architecture critique, and independent cross-model code review to local coding
  agents (`codex`, `claude`, `qoder`, `kimi`, `devin`, `dsh`) from any desktop
  or CLI host session (Claude Code, ChatGPT/Codex, Antigravity, Cursor, DeepSeek
  Harness, Kimi Code, ZCode, Gemini CLI, Qwen Code, etc.) on macOS, Linux, or
  native Windows. Use when the user asks to dispatch Codex or another local
  worker, or when a task materially benefits from an autonomous edit-verify loop,
  parallel read-only reviews, Kimi swarm fan-out, or cross-model critique.
---

# Codex Worker

## 1. Main-Session Identity, Routing & Quota Discipline

- **Step 0 — check host identity & worker capacity (`status --json`)**:
  - Run `python3 "<skill-dir>/scripts/run_worker.py" status --json` (or `py -3` / `python` on Windows) before dispatching (including retries).
  - **Nested-worker stop rule**: if `host_evidence` is `"AGENT_WORKER_HOST"`, you are **already a dispatched worker**—do **not** recursively dispatch sub-workers unless your prompt explicitly delegates sub-orchestration; execute your assigned task directly.
  - **Avoid self-delegation**: pick a worker with `found: true`, `allowed: true`, and `is_self: false`. Same-name dispatch is denied by default (`self_dispatch: deny`); pass `--allow-self` only when the user explicitly requests the same agent.
  - **Capacity-aware routing**: if `max_parallel` is configured and a worker shows `running >= max_parallel`, route to another capable worker instead of queueing blindly unless no substitute fits.
- **When to delegate vs. handle in the main session**:
  - **Handle directly** when 1–2 commands, reading 1–2 files, or a clear 5–10 line edit suffices, or when user clarification is needed first.
  - **Delegate** iterative edit-test-fix loops, multi-file changes/refactors, root-cause-unknown debugging, decomposable batch audits (`kimi --swarm`), or independent plan/diff review (**never** review a change with the same worker that authored it).
- **Unattended permissions & side-effect boundary**:
  - `codex`, `claude`, `qoder`, `devin`, and `dsh` launch with interactive approvals and sandboxes disabled; `kimi` runs in `-p` unattended mode (which auto-approves file and shell operations). Dispatch only in repositories the user trusts.
  - In read-only tasks, state *"Read-only: do not create or modify any files, snapshots, or artifacts"* in the prompt (model instruction, not an OS sandbox; use an isolated `git worktree` if hard write isolation is required).
  - Keep irreversible external actions (`git push`, creating/merging PRs, deployments, external API calls, destructive deletions) in the **main session** under explicit user approval—forbid them in worker prompts unless the user specifically authorized worker execution.
- **Backend defaults, launch policy & failure fallback** (routine → review):
  - `codex`: `-m` omitted → Codex's default model (`-e medium` routine; `-e high` review, or explicit flagship `-m` for high-stakes architecture review). Keep `service_tier=default` unless the user explicitly asks for `fast`/`ultrafast`. Custom `model_provider` / `openai_base_url` in `$CODEX_HOME/config.toml` automatically retains user config unless `--ignore-user-config` is passed.
  - `claude`: routine `sonnet` (`-e medium`); review `opus` (`-e high`).
  - `qoder`: routine `DeepSeek-Flash` (`-e high`); review `Ultimate` (`-e high`); other IDs: `DeepSeek-V4-Pro`, `Qwen4-Max`, `Kimi-K3.1-Pro`, `GLM-5.3`, `Sonus`.
  - `kimi`: `-m` omitted → `~/.kimi-code/config.toml` `default_model` (or `-m <alias>`). `kimi_swarm: true` enables swarm by default; override per run with `--swarm` or `--no-swarm`.
  - `devin`: `-m` omitted → Devin's configured default (or `-m sonnet|opus|codex`); `--fork` is unsupported.
  - `dsh`: pass `-m <provider>/<model>` (e.g., `-m deepseek/deepseek-chat`); enumerate offline with `models dsh`. Without `-m` or `models.dsh`, dsh uses its default route (`DEEPSEEK_API_KEY`).
  - **Launch without pre-start questionnaires**: pick sensible defaults, note the chosen worker/model/output dir in one line, and start immediately. Ask upfront **only** before unrequested high-cost configurations (`Sonus`, `opus` on long loops, or accelerated tiers).
  - **Fallback**: if an isolated run fails with auth, proxy, or custom-provider errors, retry with `--include-user-config`. On quota/rate-limit/backend errors, inspect `stderr.log` and route to an alternate worker; if two distinct workers fail on the same task, stop and report both outcomes to the user.

## 2. Core Commands (POSIX & Native Windows)

Resolve `<skill-dir>` to the directory containing this `SKILL.md`. Use `python3` on macOS/Linux, or `py -3` / `python` on Windows.

```bash
python3 "<skill-dir>/scripts/run_worker.py" status --json     # host identity, worker availability & slot usage
python3 "<skill-dir>/scripts/run_worker.py" models [backend]  # offline model discovery (no network calls)
```

- **Output directory & clean context**: omit `-d` to create a fresh system temp directory (`%TEMP%\worker.<backend>.XXXXXX` on Windows, `/tmp/worker.<backend>.XXXXXX` on POSIX), or pass a unique `-d` per run (never reuse `-d`). On exit `0`, read **only** `out.md` (the exact path is printed in `报告: ...`); inspect `stderr.log` / `events.jsonl` only on failure, and verify worker conclusions/diffs before reporting to the user.
- **Windows & PowerShell discipline**:
  - On Windows PowerShell (especially PowerShell 5.1), **always** write prompts as UTF-8 files (e.g., Python `Path(...).write_text(..., encoding="utf-8")`) and pass `--prompt-file <PATH>` instead of inline positional arguments so ASCII quotes and newlines are never split.
  - Windows uses Job Objects to reclaim the entire worker process tree; when no console is attached (typical in background tasks), cancellation terminates the tree immediately. Default config path is `%APPDATA%\codex-worker\config.json` (falls back to `%APPDATA%\agent-worker\config.json`); Devin DB defaults to `%APPDATA%\devin\cli\sessions.db`.
- **Direct process ownership & completion wait**: launch each concurrent worker as its **own** native background tool call (never detach via `(&)` + `while sleep`, and never multiplex multiple workers via `&` + `wait` in one shell call). Never end an orchestrating turn while child `run_worker.py` processes bound to your turn lifetime are still running—wait for every dispatched worker to exit.

### Execute Task
```bash
d=$(mktemp -d /tmp/worker.codex.XXXXXX)
python3 "<skill-dir>/scripts/run_worker.py" codex -C "$repo" -d "$d" --task "fix-parser" <<'EOF'
Goal: <one-sentence objective>
Scope: <paths allowed to edit, and git stopping point (uncommitted diff vs commit)>
Verification: <fast, targeted checks proving the fix>
Start by stating your plan in 1-2 sentences before editing. Report exact commands run and unverified areas. Do not create report files in the repo.
EOF
```
```powershell
$p = Join-Path $env:TEMP ("prompt." + [guid]::NewGuid().ToString("N").Substring(0, 8) + ".md")
[IO.File]::WriteAllText($p, "<UTF-8 prompt text>", [Text.UTF8Encoding]::new($false))
py -3 "<skill-dir>\scripts\run_worker.py" codex -C $repo --task "fix-parser" --prompt-file $p
```
- Add `--skip-git-repo-check` only when `$repo` is outside Git; add `--ephemeral` only on `codex`/`claude`/`qoder` (never with `--resume`/`--fork`; `kimi`/`devin`/`dsh` reject it).
- **Kimi fan-out (`--swarm`)**: pass `--swarm` (or set `kimi_swarm: true` in config) when one Kimi worker should fan out to parallel subagents via `AgentSwarm`; specify in the prompt to call `AgentSwarm` and how to partition the work (progress shows `🤝 swarm 子代理 ×N`). Explicit `--swarm` cannot combine with `--fork` (use `--resume <SID> --swarm`).

### Independent Plan / Diff Review
```bash
# Codex native diff review (--base / --commit / --uncommitted reject a prompt):
python3 "<skill-dir>/scripts/run_worker.py" codex -C "$repo" --review --base "$base"

# Plan critique (all backends) or diff review on claude/qoder/kimi/devin/dsh:
python3 "<skill-dir>/scripts/run_worker.py" qoder -C "$repo" --review <<'EOF'
Read-only review (do not create or modify any files, snapshots, or artifacts): inspect git diff <base>...HEAD (or verify the plan against the codebase) and report real bugs, regressions, and missing edge cases.
EOF
```

### Resume / Fork
```bash
# Always use a fresh output dir (omit -d or create a new -d) so prior logs are preserved:
python3 "<skill-dir>/scripts/run_worker.py" codex -C "$repo" --resume "$(cat "$d/sid")" <<'EOF'
<verified findings to fix and re-test; remind the worker to re-read files if edited externally>
EOF
# Branch an alternative approach with `--fork "$(cat "$d/sid")"` (supported on codex/claude/qoder/kimi).
```

## 3. Supervision, Handoff & `git worktree` Guardrails

- **Long-run checkpoints, `stop`, and `handoff`**:
  - Pass `--task "<label>"` and monitor `"$d/progress.json"` (`state`, `elapsed_s`, `steps`, `last_activity_at`, `first_note`, `last_note`, `checkpoints`)—never read a half-written `out.md` mid-run.
  - Evaluate each `⏰` checkpoint: keep waiting while direction and activity are clear; if stalled or off-track, run `python3 "<skill-dir>/scripts/run_worker.py" stop -d "$d"` (exit `143`), then `python3 "<skill-dir>/scripts/run_worker.py" handoff -d "$d"` and build the replacement worker's prompt from `handoff.md` instead of reading raw logs.
  - When `board` and `ledger` are configured, keep `<board-dir>/tasks.json` (`id` = `--task`) updated in the main session and run `python3 "<skill-dir>/scripts/run_worker.py" board` when updating task metadata.
- **Session reuse (`--resume` vs `--fork` vs fresh)**: `--resume` while context is still lean; once a session has stacked many rounds, handle small follow-ups in the main session or start fresh from `handoff.md`.
- **Parallelism & `git worktree` discipline**:
  - **Read-only fan-out (no worktree needed)**: run concurrent reviews or audits against the same checkout in separate background calls, or use a single `kimi --swarm` worker for homogeneous subagent fan-out.
  - **Write tasks (batch first; split worktrees sparingly)**: never run two write workers in the same checkout concurrently (and two concurrent `devin` runs must use separate working directories so session IDs stay unambiguous). Prefer batching related edits into one worker; create external `git worktree` checkouts only for long-running, orthogonal changes that can run checks without heavy environment rebuilds, then clean up worktrees and temp dirs after landing.
