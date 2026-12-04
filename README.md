<div align="center">

<p align="center"><img src="assets/cover.png" alt="codex-worker cover" width="640"></p>

# codex-worker

**让任意宿主 AI Agent（Claude Code、ChatGPT/Codex、Antigravity、Cursor、DeepSeek Harness、Kimi Code、ZCode、Gemini CLI、Qwen Code 等）统一调度本机 `codex` / `claude` / `qoder` / `kimi` / `devin` / `dsh` 作为受控后台 Worker 与交叉审查员。**

*统一 CLI 入口 · 实时可读进度流 · 上下文零污染 · 进程组级干净回收 · 零第三方依赖*

<p>
  <a href="https://github.com/tt-a1i/codex-worker/actions/workflows/ci.yml"><img src="https://github.com/tt-a1i/codex-worker/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/Skill-Agent%20Skills%20Standard-2563EB?style=flat-square" alt="Agent Skills Standard">
  <img src="https://img.shields.io/badge/Python-3.9%2B%20(Stdlib)-10B981?style=flat-square" alt="Python 3.9+">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-64748B?style=flat-square" alt="MIT License"></a>
</p>

<p>
  <strong>简体中文</strong> · <a href="README.en.md">English</a>
</p>

</div>

---

## 安装与快速开始

```bash
# 方式 1：通过 skills CLI 安装到宿主 Agent
npx -y skills add tt-a1i/codex-worker

# 方式 2：直接克隆到任意 Agent 的 skills 目录（如 ~/.claude/skills 或 ~/.agents/skills）
git clone https://github.com/tt-a1i/codex-worker.git ~/.claude/skills/codex-worker
```

安装后直接在宿主对话中自然语言调用（如 *“让 Codex 修复这个模块的测试”*、*“用 Qoder 做一轮独立代码审查”*）或输入 `/codex-worker`。

### 实时进度展示效果

在宿主后台任务面板中实时显示干净的人话进展（自动隐藏底层繁杂命令与长篇结项报告，完整报告单独写入 `out.md`）：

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

## 特性

- **统一入口**：`scripts/run_worker.py <backend> ...`，六个后端共享同一套参数与输出约定。
- **实时进度**：把后端原始流式事件翻译成 `💬` 说明、`✏️` 文件改动、`🧪` 测试线索、`🤝` 子代理和 40 秒心跳，避免刷屏的原始日志。
- **干净上下文**：退出码为 0 时只需读取 `out.md`；原始事件、stderr、会话 ID、退出码分别落盘便于排障。
- **会话复用**：支持 `--resume` 续跑与 `--fork` 分叉（Devin、dsh 不支持 fork，Kimi 会自动解析分叉后新会话 ID）；dsh 支持续跑，但不支持 `--ephemeral`。
- **Kimi swarm 并行**：`kimi_swarm: true` 可让 Kimi worker 默认开启 swarm；也可用 `--swarm` 单次开启、`--no-swarm` 关闭。runner 会自动打开 Kimi 的 swarm 模式，worker 就能用 `AgentSwarm` 一次派出多个子代理并行干活，不需要你在交互界面里手动开启。
- **隔离运行（部分后端）**：`codex`/`claude`/`qoder` 默认跳过用户全局 MCP/插件配置（保留登录态），需要时用 `--include-user-config` 恢复（或用 `--ignore-user-config` 强制隔离）；Codex 在 `$CODEX_HOME/config.toml` 配置了自定义 `model_provider` 或 `openai_base_url` 时会自动保留用户配置；`kimi`/`devin`/`dsh` 沿用用户配置。
- **进程树生命周期**：POSIX 上把 SIGINT/SIGTERM/SIGHUP 转发到整个进程组，取消 5 秒未退出或收到二次信号即 SIGKILL；Windows 上由 Job Object 回收整棵进程树（见「Windows 说明」）；即使组长先退出也会回收仍存活的后代进程与继承的管道。
- **UTF-8 安全**：按字节缓冲、按行切分，跨 8192 字节块的多字节中文边界与末尾无换行均可正确处理。
- **仅标准库**：零第三方依赖。

## 环境要求

- Python 3.9+（仅标准库）。
- **macOS / Linux**：依赖进程组、POSIX 信号与 `select` 管道监督。
- **Windows 10/11（原生）**：使用系统 Job Object 管理进程树，无需额外依赖；Git Bash、PowerShell 与宿主 Agent 的后台任务均可运行。
- 至少安装并登录一个后端 CLI：
  - `codex`（Codex CLI）
  - `claude`（Claude Code）
  - `qodercli`（Qoder）
  - `kimi`（Kimi Code）
  - `devin`（Devin 桌面版内置 CLI）
  - `dsh`（DeepSeek Harness 桌面版的 headless 模式）
- macOS 与 Windows 上会自动探测部分后端的常见安装路径（Windows 为 `~/.local/bin` 与 `%APPDATA%\npm` 下的 `.exe`/`.cmd`）；其它情况请确保对应命令在 `PATH` 中，或用环境变量指定二进制。dsh 仅 Windows 支持自动探测；macOS / Linux 必须通过 `AGENT_WORKER_DSH_BIN` 或配置 `bins.dsh` 显式指定路径。

## 快速开始

```bash
git clone https://github.com/tt-a1i/codex-worker.git
d=$(mktemp -d /tmp/worker.codex.XXXXXX)
python3 codex-worker/scripts/run_worker.py codex -C /path/to/repo -d "$d" <<'EOF'
修复 tests/test_parser.py 中的失败用例；先复现，再最小改动修复，并只运行相关测试。
在 out.md 中报告实际执行的验证命令与未验证项。
EOF
cat "$d/out.md"
```

> **注意：worker 不经确认即可改动文件、执行命令。** `codex`、`claude`、`qoder`、`devin`、`dsh` 都以「关闭确认与沙箱」的方式启动（例如 `--dangerously-bypass-approvals-and-sandbox`、`--dangerously-skip-permissions`，dsh 是 `--permission-mode danger-full-access --approval-policy never`）；`kimi` 以 `-p` 无人值守模式运行，按 Kimi 官方文档，该模式默认自动放行文件与命令操作。只在你信任的仓库里派单；只读评审请在提示词里写明「不要修改文件」，那只是对模型的要求，不是强制隔离。

## Windows 说明

Windows 10/11 原生可用（Git Bash、PowerShell 与宿主 Agent 的后台任务均可）。Git Bash 下的命令与上面的 POSIX 示例相同，`mktemp -d /tmp/...` 也可用；若 `python3` 不在 `PATH` 中，改用 `python`。

- **安装位置与 PATH**：npm 安装的 CLI 通常是 `.cmd` 包装器，执行器会解析出真实入口（`.exe`，或包装器所在目录下的 `node.exe`，否则为 `PATH` 上的 `node` + 入口脚本）并直接启动，避免参数经 `cmd.exe` 重新解析；无扩展名且以 `#!` 开头的脚本按 shebang 选择解释器。
- Windows 上若 `devin` 不在 `PATH`，执行器会通过 PATH 中的 `devin-desktop` 定位 Devin Desktop 内置 CLI（`<install>\resources\app\extensions\windsurf\devin\bin\devin.exe`）；否则可设置 `AGENT_WORKER_DEVIN_BIN` 或 `bins.devin`。
- **取消语义**：有控制台时先向 worker 进程组发送 `CTRL_BREAK` 并保留 5 秒宽限，宽限内再次取消则强杀整棵树；未附着控制台时（常见于后台任务）没有优雅路径，首次取消即终止整棵进程树。执行器自身被结束时，worker 及其后代也会随之结束（Job Object）。若 Job Object 创建失败，会回退为按进程父子关系终止整棵树，并在 `stderr.log` 记录一行警告；处于该回退状态时，执行器自身被强行结束不会回收 worker 进程树，且中间父进程已退出的孤儿后代无法再按父子关系找到。
- **路径**：省略 `-d` 时输出目录创建在系统临时目录下（通常为 `%TEMP%\worker.<backend>.XXXXXX`，以 Python 的 `tempfile.gettempdir()` 为准）；本地配置文件默认为 `%APPDATA%\codex-worker\config.json`（兼容读取已有的 `%APPDATA%\agent-worker\config.json`）。
- **Kimi 提示词**：Windows 上提示词超过 24,000 字节时改走临时文件（POSIX 上为 96,000 字节）。
- **PowerShell 提示词**：Windows PowerShell 5.1 请将提示词写为 UTF-8 文件并用 `--prompt-file PATH` 传入（支持可选 BOM），避免原生参数中的双引号或换行被拆分；不可与位置提示词同用。
- PowerShell 等价写法：

```powershell
$p = Join-Path $env:TEMP ("prompt." + [guid]::NewGuid().ToString("N").Substring(0, 8) + ".md")
[IO.File]::WriteAllText($p, @"
修复 tests/test_parser.py 中的失败用例；先复现，再最小改动修复，并只运行相关测试。
在最终报告中列出实际执行的验证命令与未验证项。
"@, [Text.UTF8Encoding]::new($false))
py -3 C:\path\to\codex-worker\scripts\run_worker.py codex -C C:\path\to\repo --prompt-file $p
```

未验证项：`qoder` / `devin` 在 Windows 上的真实 CLI 行为（目前仅有 mock 测试覆盖）；真实终端里的 Ctrl+C 优雅取消路径未纳入自动化测试；CI 的 `windows-latest` 任务在合并前尚未运行过。

## 后端与默认模型

| 后端 | 日常任务 | 评审任务 |
| --- | --- | --- |
| `codex` | 省略 `-m` 时使用本机 Codex 默认模型（`-e medium`） | `-e high`（高难度架构/高风险评审可显式指定旗舰 `-m`） |
| `claude` | `sonnet`（`-e medium`） | `opus`（`-e high`） |
| `qoder` | `DeepSeek-Flash`（`-e high`） | `Ultimate`（`-e high`） |
| `kimi` | 省略 `-m` 时读取 `~/.kimi-code/config.toml` 的 `default_model` | 显式传 `-m <alias>` |
| `devin` | 省略 `-m` 时使用 Devin 已配置的默认模型 | `-m sonnet\|opus\|codex` |
| `dsh` | `-m <provider>/<model>`，如 `-m deepseek/deepseek-chat` | 同日常任务 |

其它 Qoder 模型 ID：`DeepSeek-V4-Pro`、`Qwen4-Max`、`Kimi-K3.1-Pro`、`GLM-5.3`、`Sonus`。Codex 的 `service_tier` 默认保持 `default`，不建议使用 `fast`/`ultrafast`，除非用户明确要求。

dsh 的可用模型用 `python3 scripts/run_worker.py models dsh` 离线查看。不带 `-m` 且配置中也没有 `models.dsh` 时，dsh 使用自己的默认路由，该路由需要 `DEEPSEEK_API_KEY`。常规运行时模型优先级为 `-m` > 配置 `models.<后端>` > 后端原有默认值；`--review` 时为 `-m` > 既有评审默认值 > 配置。

## 后端能力矩阵

| 后端 | `--ephemeral` | `--fork` | 配置隔离（默认） | 原生 diff 评审 | swarm 并行 |
| --- | --- | --- | --- | --- | --- |
| `codex` | ✅ | ✅ | ✅ `--ignore-user-config` | ✅ `--base`/`--commit`/`--uncommitted` | ❌ |
| `claude` | ✅（不可与 `--resume`/`--fork` 组合） | ✅ | ✅ 仅项目级配置/MCP | ❌ | ❌ |
| `qoder` | ✅（同上） | ✅ | ✅ 仅项目级配置/MCP | ❌ | ❌ |
| `kimi` | ❌ | ✅ 自动解析新会话 ID | ❌ 沿用用户配置 | ❌ | ✅ `--swarm` / 配置默认开启 |
| `devin` | ❌ | ❌ | ❌ 沿用用户配置 | ❌ | ❌ |
| `dsh` | ❌ | ❌ | ❌ 沿用用户配置 | ❌ | ❌ |

`--ephemeral` 只在能真正关闭持久化的后端生效，且与 `--resume`/`--fork` 互斥；`kimi`/`devin`/`dsh` 会在启动前直接拒绝。`sid` 保存会话 ID（用于 `--resume`/`--fork`）：新会话的 ID 由后端事件确认后才写入；带 `--resume` 时，`kimi`/`dsh` 会先登记传入的 ID，再由事件确认（分叉后的新 ID 同样由事件确认）。Devin 的 `events.jsonl` 来自其 SQLite 会话库（`sessions.db`），数据库不可读时可能为空进度。

### dsh 使用与已知限制

dsh 的提示词通过标准输入传入，不受命令行长度限制；支持 `--resume`，不支持 `--fork` / `--ephemeral`。续跑必须沿用同一个工作目录。

- dsh 以 `ELECTRON_RUN_AS_NODE=1` 启动，它派生的 shell 工具也会继承该变量；worker 在自己的 shell 中再启动其它 Electron 应用时，行为可能异常。
- 自定义 `dsh_patch` 覆盖文件若整段替换某个 provider 的 `models` 列表，该 provider 下就只剩覆盖文件列出的模型。

### kimi swarm 并行（`--swarm`）

Kimi 的 `AgentSwarm` 工具可以按一份模板一次派出多个子代理并行执行，但 swarm 模式只能由用户一侧开启：`kimi -p` 无人值守模式不处理 `/swarm`（会把它当成普通文本发给模型），模型自己调用 `AgentSwarm` 会被拒绝（`Swarm mode is off`）。配置 `kimi_swarm: true` 后，Kimi worker 默认开启 swarm；也可用 `--swarm` 单次开启或 `--no-swarm` 显式关闭。`--no-swarm` 对其它后端是无操作。默认开启时，`status` 会显示 `swarm 默认开`。

1. 在本机回环地址的一个空闲端口上临时启动 `kimi web --no-open`（不打开浏览器）。
2. 通过它的本地接口新建会话并打开 swarm 模式；如果你配置了 `default_plan_mode = true`，接口新建的会话会进入 Plan 模式，而无人值守模式没法批准计划，所以 runner 会同时让会话退出 Plan 模式。带 `--resume` 时不新建会话，只对传入的会话打开 swarm 模式。
3. 关闭这个临时服务，再用 `kimi -S <会话 ID> -p` 照常运行 worker。swarm 状态随会话保存，所以续跑时可带 `--resume`；若配置未默认开启，则用 `--swarm --resume`。

然后照常派单，在提示词里写明要用 `AgentSwarm` 并行：

```bash
python3 scripts/run_worker.py kimi -C "$repo" -d "$d" -m <alias> --swarm <<'EOF'
用 AgentSwarm 一次派出 3 个只读子代理，分别审查 src/auth、src/api、src/db（不要修改文件），
最后汇总每一路发现的问题。
EOF
```

进度里会显示 `🤝 swarm 子代理 ×N`；各子代理的结果合并成一条工具结果交回 worker 的主会话。

已知限制：

- 只支持 `kimi` 后端；显式 `--swarm` 与 `--fork` 同用会报错（续跑用 `--resume <SID> --swarm`）。若 `kimi_swarm: true` 会默认开启 swarm，且本次未显式传 `--no-swarm`，配合 `--fork` 时会提示并在本次关闭 swarm，然后照常分叉。
- 依赖 Kimi CLI 的 `web` 命令和它的本地服务接口，该接口在官方文档里标注为实验性的，未来版本可能变化。目前只在 Kimi CLI 2.8.0（Windows）上验证过。
- 子代理数量等于 `items` 的条数；Kimi 限制模型每条回复最多调用一次 `AgentSwarm`。每个子代理独立计 token，费用按子代理数量叠加。
- 建立的会话会留在 Kimi 的会话历史里并保持 swarm 模式。
- 临时服务只监听 `127.0.0.1`，用随机令牌认证，用完即关闭；令牌只保存在内存中，不写入 `stderr.log`、`events.jsonl` 或终端输出。服务 120 秒内未就绪或接口报错时，本次派单直接以退出码 1 失败（不生成 `out.md`），原因写入 `stderr.log`。
- 未验证：`coder` 类型的 swarm 子代理、超过 3 个子代理的规模、多个 `--swarm` worker 同时运行、`--review` 与 `--swarm` 同用、macOS / Linux 上的真实运行（只有 mock 测试覆盖）。

## 宿主与 worker

| 宿主 | Skill 目录 | 宿主识别环境变量（任一命中） | 可作 worker | worker 模型指定 |
| --- | --- | --- | --- | --- |
| Kimi Code | `~/.agents/skills` | `KIMI_CODE_SESSION_ID`、`KIMI_CODE_WORKSPACE_ID` | ✅ `kimi` | `-m <alias>` |
| ChatGPT/Codex 桌面版 | `~/.agents/skills`、`~/.codex/skills` | `CODEX_SESSION_ID`、`CODEX_THREAD_ID`、`CODEX_SHELL`，或 `CODEX_CI=1` | ✅ `codex` | `-m <model>` |
| DeepSeek Harness | `~/.agents/skills`、`~/.dsh/skills` | `DSH_SESSION_ID`，或 `DSH_SHELL=1` | ✅ `dsh` | `-m <provider>/<model>` |
| ZCode | `~/.agents/skills`、`~/.zcode/skills` | `ZCODE_SESSION_ID`、`ZCODE_PROJECT_DIR` | ❌ 本轮仅宿主 | 不适用 |
| Claude Code | `~/.claude/skills` | `CLAUDECODE=1`、`CLAUDE_CODE_SESSION_ID`、`CLAUDE_PROJECT_DIR` | ✅ `claude` | `-m sonnet` / `-m opus` 等 |
| Gemini CLI | `~/.gemini/skills` | `GEMINI_CLI` | ❌ 本轮仅宿主 | 不适用 |
| Qwen Code | 本版未定义专用目录 | `QWEN_CODE_SESSION_ID`，或 `QWEN_CODE=1` | ❌ 本轮仅宿主 | 不适用 |
| Antigravity | `~/.agents/skills` | `ANTIGRAVITY_AGENT`、`ANTIGRAVITY_CLI_ALIAS` | ❌ 本轮仅宿主 | 不适用 |
| Cursor | `~/.cursor/skills`、`~/.agents/skills` | `CURSOR_TRACE_ID`，或 `CURSOR_AGENT=1` | ❌ 本轮仅宿主 | 不适用 |

Kimi Code、ChatGPT/Codex、DeepSeek Harness 和 ZCode 都读取 `~/.agents/skills`，把 skill 放在这里即可对这四个宿主可见，无需分别安装。表中未写 `=1` 的变量以非空为命中；`AGENT_WORKER_HOST` 或 `--host` 可覆盖自动识别。ZCode 会同时设置 Claude 变量，因此识别顺序中 ZCode 位于 Claude 之前。

**每次派发前先运行 `status`，只选择不是当前宿主的 worker。** 同名派发默认拒绝；只有用户明确要求派给同一个 worker 时才加 `--allow-self`。配置 `self_dispatch` 可设为 `deny`（默认）、`warn` 或 `allow`。worker 进程会继承宿主的识别变量，所以 runner 启动 worker 时会把子进程的 `AGENT_WORKER_HOST` 固定为该 worker 的名字：worker 自己再用这个技能派单时，识别到的是它自己，不会把宿主误当成自己。

**`zcode` 本轮只能当宿主，不能当 worker**：`-p` 模式没有模型参数，只能依赖个人配置中的 `defaultModelSelection`；独立进程中的账号型模型还要求 ZCode CLI 自己的登录权益，只有桌面版登录并不足够。`app-server --stdio` 虽能携带模型选择，但同样受登录限制，且尚未真实跑通，因此本版不提供未经验证的 zcode worker。

## 常用命令

### 状态、模型与安装子命令

```text
python3 scripts/run_worker.py status [--json] [--host NAME]
python3 scripts/run_worker.py models [BACKEND] [--json]
python3 scripts/run_worker.py install [TARGET ...] [--skill-dir DIR] [--force]
```

- `status`：显示识别到的宿主及依据、同名派发策略，以及各 worker 是否找到、是否被白名单允许和默认模型；`--json` 输出等价的结构化结果。
- `models`：离线枚举模型，不联网、不发起模型请求；省略 `BACKEND` 时枚举全部后端。dsh 输出 `<provider>/<model>` 形式的模型名，来源不可读时给出原因，不因此报错。
- `install`：把当前 skill 目录以 `codex-worker`（或 `SKILL.md` 中的 `name`）为名链接到目标目录。目标为 `claude`、`codex`、`dsh`、`zcode`、`gemini`、`cursor`、`agents`，分别对应 `~/.claude/skills`、`~/.codex/skills`、`~/.dsh/skills`、`~/.zcode/skills`、`~/.gemini/skills`、`~/.cursor/skills`、`~/.agents/skills`。不带目标时只打印计划，不作修改；`--skill-dir` 指定要链接的 skill 目录。`--force` 只用于替换指向别处的旧链接，真实目录或文件一律不会被删除或覆盖。

### 执行任务

```bash
d=$(mktemp -d /tmp/worker.claude.XXXXXX)
python3 scripts/run_worker.py claude -C "$repo" -d "$d" -m sonnet -e medium <<'EOF'
<目标、已知复现步骤/错误/路径、验证期望、提交停止点>
EOF

# Kimi：让 worker 自己用 AgentSwarm 批量开子代理并行（见「kimi swarm 并行」）
python3 scripts/run_worker.py kimi -C "$repo" -d "$d4" -m <alias> --swarm <<'EOF'
用 AgentSwarm 一次派出 3 个只读子代理，分别审查 src/auth、src/api、src/db……
EOF
```

### 独立评审（计划或 diff）

```bash
# Codex 原生 diff 评审
python3 scripts/run_worker.py codex -C "$repo" -d "$d2" -o "$d2/review.md" --review --base main

# 其它后端：--review + 只读提示词
python3 scripts/run_worker.py qoder -C "$repo" -d "$d3" -o "$d3/review.md" --review <<'EOF'
只读评审（不要修改文件）：检查 `git diff main...HEAD`，报告真实缺陷、回归和缺失边界。
EOF
```

### 续跑与分叉

```bash
# 续跑（务必使用新的 -d，避免覆盖上次的日志）
d2=$(mktemp -d /tmp/worker.resume.XXXXXX)
python3 scripts/run_worker.py codex -C "$repo" -d "$d2" --resume "$(cat "$d/sid")" <<'EOF'
修复以下已确认问题并重新验证……
EOF

# 分叉出另一条路线（后端需与取得 sid 的后端一致）
python3 scripts/run_worker.py codex -C "$repo" -d "$d3" --fork "$(cat "$d/sid")" <<'EOF'
尝试另一种实现方案……
EOF
```

## 输出文件

| 文件 | 说明 |
| --- | --- |
| `out.md` | 最终报告（成功时只需读它） |
| `events.jsonl` | 后端原始事件流 |
| `stderr.log` | 后端 stderr（失败时查看） |
| `sid` | 会话 ID，用于 `--resume`/`--fork`（新会话由后端事件确认后写入；`--resume` 时 `kimi`/`dsh` 先登记传入的 ID） |
| `exit` | 最终退出码 |
| `progress.json` | 当前进度、最近活动、运行状态及检查点；不含提示词或环境变量 |
| `timeline.log` | UI 进度行的时间线；不含心跳或等待空位行 |
| `handoff.md` | `handoff -d` 生成的续跑摘要、过程记录和交接提示词模板 |
| `STOP` | `stop -d` 创建的中止标记；运行结束后保留 |
| `.prompt.*` | 超长 Kimi / Devin 临时提示词（POSIX 上权限 `0600`，Windows 上沿用用户目录的默认权限；运行结束自动删除） |
| `.dsh-model.*.yml` | dsh 指定模型时生成的临时覆盖文件，只含 provider/model，不含密钥；运行结束自动删除 |

## 进度、提醒与中止

长任务可用 `--task "标签"` 标记（最多 200 字符；会显示在启动行，并写入进度与派发记录）。`progress.json` 保存 backend/model/task、pid/repo/out_dir、开始和更新时间、最近活动时间、已运行秒数、步骤数、首条/最近一条进度说明、状态、退出码和检查点；不会保存提示词或环境变量。`last_activity_at` 只在 worker 产生 note/sub/status 输出时更新，心跳不算新进展。

每隔配置的 `checkpoint_minutes`（默认 60 分钟）会输出一条 `⏰` 检查点，包含已运行时间、步骤、最近活动间隔和最近进展；检查点用于人工判断，不会自动中止。需要停止运行时执行 `python3 scripts/run_worker.py stop -d "$d"`；runner 会按 SIGTERM 的既有取消路径回收 worker 进程树，退出码为 143，状态为 `stopped`。配置 `ledger` 为 JSONL 路径后，会追加 start/end 派发记录（路径中的 `~` 会展开），记录 task、模型、宿主、仓库、输出目录、模式、SID、状态和耗时，不含提示词或环境变量；省略或设为空字符串时关闭。

`timeline.log` 记录实际显示的进度行和检查点，不记录心跳或等待空位提示。运行失败或中止后执行 `python3 scripts/run_worker.py handoff -d "$d"`，生成 `handoff.md`，其中包含进度摘要、最近 60 行时间线、仓库状态与 diff 统计及已有报告末尾。典型流程：停止运行 → 生成 handoff → 主会话填写模板 → 派给其他 worker，或用同一 SID 续跑。

## 本地看板

将配置 `board` 设为 HTML 文件路径，并配置 `ledger`；运行中的 runner 会在派发开始、每次检查点和结束后原子刷新看板。也可执行 `python3 scripts/run_worker.py board` 手动刷新，或用 `--out PATH` 覆盖输出文件。HTML 自包含并每分钟刷新，展示任务及其运行、正在运行的 worker、未归属任务的运行和最近结束的运行；包括 `first_note` 计划、检查点和到输出目录/`out.md` 的本地链接，不包含提示词或环境变量。

主会话维护看板同目录下的 `tasks.json`，runner 只读取它，不会写入。任务的 `id` 应与派发时 `--task` 标签一致；缺失字段会留空。示例：

`kind` 可用 `代码`、`审查`、`调研`、`其他`（或任意自定义类型）；`status` 可用 `进行中`、`待审查`、`已完成`、`已中止` 或任意自定义文本。`title`、`plan`、`review`、`notes` 和 `updated_at` 均为可选文本字段。

```json
{
  "tasks": [{
    "id": "auth-refactor",
    "title": "重构鉴权中间件并补齐边界测试",
    "kind": "代码",
    "status": "进行中",
    "plan": "主会话的拆分和派单计划",
    "review": "审查结论",
    "notes": "备注",
    "updated_at": "2026-11-26T10:00:00+08:00"
  }]
}
```

## 环境变量与本地配置

| 变量 / 配置 | 作用 |
| --- | --- |
| `~/.config/codex-worker/config.json` | 可选本地配置，如 `{"allowed_backends": ["codex", "qoder"]}` 用于限制本机允许调用的后端（Windows 默认路径为 `%APPDATA%\codex-worker\config.json`，兼容回退读取 `agent-worker/config.json`） |
| `AGENT_WORKER_ALLOWED` | 逗号分隔的后端白名单（如 `codex,qoder`，传 `*` 放行全部），优先级高于配置文件 |
| `CODEX_WORKER_CONFIG` / `AGENT_WORKER_CONFIG` | 覆盖配置文件路径（传空字符串可跳过读取默认配置） |
| `AGENT_WORKER_<BACKEND>_BIN` | 覆盖后端可执行文件路径，如 `AGENT_WORKER_CODEX_BIN` |
| `AGENT_WORKER_DEVIN_DB` | 覆盖 Devin 会话数据库路径（POSIX 默认 `~/.local/share/devin/cli/sessions.db`；Windows 且设置了 `APPDATA` 时默认 `%APPDATA%\devin\cli\sessions.db`） |
| `AGENT_WORKER_HOST` | 覆盖自动宿主识别；接受宿主名或 `none`（也可用 `--host`） |
| `AGENT_WORKER_DSH_BIN` | 指定 dsh 的 `cli.js` 或 `DeepSeek Harness.exe` 路径，优先于配置 `bins.dsh` 与自动探测 |
| `AGENT_WORKER_DSH_EXE` | 已知 `cli.js` 路径时，显式指定配套的 `DeepSeek Harness.exe` 主程序 |
| `AGENT_WORKER_SKIP_MODEL_CHECK` | 设为 `1` 时跳过 Kimi 模型别名预检 |
| `AGENT_WORKER_INCLUDE_USER_CONFIG` | 覆盖配置中的 `include_user_config`：`1`/`true`/`all`/`*` 保留所有后端用户配置，`0`/`false`/`none` 强制隔离，或用逗号分隔后端列表（如 `codex,claude`） |
| 配置 `include_user_config` | 布尔值或后端名称数组，控制 `codex`/`claude`/`qoder` 是否保留全局用户配置；未显式禁用时 Codex 会自动检测自定义 provider |
| 配置 `self_dispatch` | 同名派发策略：`deny`（默认）、`warn`、`allow`；单次运行可用 `--allow-self` 放行 |
| 配置 `models` | 按后端设置默认模型的对象，如 `{"dsh": "deepseek/deepseek-chat"}` |
| 配置 `bins` | 按后端设置可执行文件路径的对象；常规后端按环境变量 > `bins.<后端>` > `PATH` > 内置回退路径解析，dsh 使用其专用解析顺序 |
| 配置 `env` | 按后端设置 worker 子进程环境变量；值只传给对应 worker 进程，不打印也不写日志。Windows 上 Codex WebSocket 忽略系统代理时可用此项配置代理。 |
| 配置 `max_parallel` | 非负整数时对所有后端统一限流；也可设为后端对象，`default` 缺省为 `0`（不限制），单独后端值覆盖默认值。限制对本机所有 runner 生效，超限等待。 |
| 配置 `checkpoint_minutes` | 正数（整数或小数），检查点间隔分钟数，默认 `60` |
| 配置 `ledger` | JSONL 派发记录路径，默认空字符串（关闭）；路径中的 `~` 会展开，记录不含提示词或环境变量 |
| 配置 `board` | 本地看板 HTML 文件路径，默认空字符串（关闭）；路径中的 `~` 会展开，需同时配置 `ledger` |
| 配置 `dsh_patch` | 额外 dsh 覆盖文件路径的字符串数组；runner 只把各路径作为 `--patch` 传入，不读取文件内容 |
| 配置 `kimi_swarm` | 布尔值，默认 `false`；设为 `true` 后 Kimi worker 默认开启 swarm，单次可用 `--no-swarm` 关闭 |

完整配置示例（所有字段均可选）：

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

## 测试

```bash
python3 -m unittest discover -s tests -v
python3 -m py_compile scripts/run_worker.py
```

测试使用临时 mock 可执行文件与临时 SQLite 数据库，不会调用真实模型。

## 目录结构

```text
codex-worker/
├── SKILL.md                 # 技能说明（供主机 Agent 阅读）
├── assets/
│   └── cover.png            # README 封面（来自 LiuShengyu-Tech/chatgpt-desktop-mcp，MIT）
├── scripts/
│   └── run_worker.py        # 统一执行器（仅标准库）
├── tests/
│   ├── test_run_worker.py   # 跨平台端到端单元测试
│   └── validate-skill.mjs   # Skill 契约校验测试
├── README.md
├── README.en.md
├── LICENSE
└── .gitignore
```

## 许可

MIT，见 [LICENSE](LICENSE)。

封面图片 `assets/cover.png` 来自 [LiuShengyu-Tech/chatgpt-desktop-mcp](https://github.com/LiuShengyu-Tech/chatgpt-desktop-mcp)（MIT）。
