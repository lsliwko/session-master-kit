# Session-master kit

Coordination for many **Claude Code**, **Gemini (Antigravity IDE/App/CLI & Gemini CLI)**, **GPT (OpenAI Codex)**, **Cursor**, **Windsurf / Cascade**, **Cline / Roo Code**, **OpenCode**, **Aider**, **GitHub Copilot CLI**, **Kiro / Amazon Q**, and **Ollama / local** sessions and sub-agents working on one project.

A successful claim makes the new session master. Earlier sessions finish their running work and report through the inbox. The kit tracks numbered tasks and questions. Token coverage depends on which transcripts and hook events the host supplies.

**Version 10.10.0** adds a pre-compaction guard (handover before compaction) with a compaction buffer and idle-ready checks, a live Claude plan allowance, a "DONE, PRE-RELEASE" task state, parallel working copies (`copy` / `merge-copies`), an optional helper LLM for search reranking, data-entry code search with a background index watcher, a provider self-test, a parallel task loop, crash-safety and coverage tests, and dashboard data fixes verified by per-panel tests. The 10.9 line added a paused task state, project labels on questions, a commented JSON5 configuration file, root-folder scripts, a sub-agent output console and opt-in per-model context limits (`context-tune`). The 10.8 line supports 11 providers and adds the task loop, lease locks, a dashboard shutdown button, mid-tier sub-agent enforcement and a modular `master.py`. See the [changelog](CHANGELOG.md), [installation guide](INSTRUCTIONS.md) and [plugin guide](PLUGINS.md).

```mermaid
flowchart LR
    L[Master lock] -->|selects| M[Active master]
    M -->|writes| B[Task briefs]
    B -->|guide| A[Sub-agents]
    M -->|registers agents| R[Agent registry]
    R -->|tracks progress for| M
    A -->|search| I[Shared SQLite indexes]
    M -->|searches| I
```

## Task lifecycle

The ledger (`docs/ledger.jsonl`) records whether a task is open or closed. The second line of each node is the state the optional [progress plugin](examples/plugins/task_progress.py) stores in SQLite at that point; the dashed arrow is a plugin hook.

```mermaid
flowchart LR
    Brief["brief JOB --task N"] -.->|agent_add on idle task| Open
    Add["t-add<br/>plugin: idle"] --> Open["Open<br/>plugin: in_progress · blocked · review"]
    Open -->|t-status| Open
    Open -->|t-done| Closed["Closed<br/>plugin: done · 100%"]
    Closed -->|"t-reopen<br/>plugin: idle"| Open
```

A linked agent starts an idle task in `in_progress`. The `t_status` hook recognizes prefixes such as `doing`, `blocked` and `review`.
Use `t-est` to update progress or report a failed attempt. Even `t-est N --state done` leaves the ledger open.
Close it with `t-done N "result"`. Reopening preserves the history shown by `t-history N` and resets progress to idle.

## Measured token savings

The [v10.2.0 benchmark report](https://github.com/lsliwko/session-master-kit/blob/v10.2.0/README.md#measured-token-savings) compares two periods on one multi-module project and two sets of 20 lookups.

| Measurement | Baseline | With the kit | Fewer tokens |
|---|---:|---:|---:|
| Mean input per sub-agent, including cache reads | 15,614k before the 9.1.0 rules (537 agents in 31 sessions) | 10,410k after (342 agents in 39 sessions) | **33.3%** |
| Documentation lookup, 20 queries | 500k for whole documents | 21k for the top three sections, with the needed rule in 19 of 20 results | **95.8%** |
| Code lookup, 20 queries | 18k for grep output | 7k for code search, with the target in all 20 results | **61.1%** |

The percentages compare token volumes. Actual savings may vary with the workload. To check the figures locally, run `git show v10.2.0:README.md` in a clone with tags. To measure your own project, see [transcript statistics and search commands](INSTRUCTIONS.md#910-fewer-tokens) and the [benchmark scripts](bench/README.md) (offline replay of recorded sessions, live A/B runs with and without the kit).

## Dashboard preview

| [Task progress and 24-hour token usage](docs/dashboard-tasks.png) | [Providers and sub-agents](docs/dashboard-multi-agent.png) | [Live project overview](docs/dashboard-live.png) |
|---|---|---|
| ![Task list and token chart](docs/dashboard-tasks.png) | ![Multi-provider dashboard](docs/dashboard-multi-agent.png) | ![Live project dashboard](docs/dashboard-live.png) |

[Run the dashboard](#live-dashboard) to inspect your own sessions.

## Quick install

From a trusted project, run the checkout's interactive installer. It previews project files and detected hook settings before asking for confirmation.

```sh
python3 -I /path/to/session-master-kit/session-master-kit/installer.py setup .
```

Add `--dry-run` to preview only, or repeat `--provider` to choose hosts. Existing settings get a `.bak` before merging.
To use the global CLI from a local checkout, run `pipx install /path/to/session-master-kit`, then `smk setup .` in the project.
[Setup and CLI details](INSTRUCTIONS.md#interactive-setup-and-cli) cover trust, backups, `uvx` and the remaining project rules.

### Root-folder scripts

Run from the kit checkout; `--dir PROJECT` names the project the kit is installed in (default: `$SESSION_MASTER_PROJECT_DIR`, else the
current directory). Each exists as `.sh` (bash) and `.bat` (cmd.exe); `-h` prints usage.

| Script | Action |
|---|---|
| `add-task.sh` / `add-task.bat` | `[--dir PROJECT] [--project LABEL] --title TITLE [--source S] [TEXT ...]`: `master.py t-add` in PROJECT; `--project` sets the task's project label. |
| `dashboard.sh` / `dashboard.bat` | `[--dir PROJECT] [--port N] [--stop] [--foreground]`: starts the dashboard detached (default port 8765), prints the URL; `--stop` ends it. |
| `update.sh` / `update.bat` | `[--dir PROJECT] [--no-pull] [--dry-run]`: `git pull --ff-only` in the checkout, then `master.py install PROJECT`; the project's configuration, plugins and briefs are kept. |

### Manual installation

Ask your agent: "Install the session-master kit from https://github.com/lsliwko/session-master-kit." It follows
[INSTRUCTIONS.md "Install into a project"](INSTRUCTIONS.md#install-into-a-project):

1. `python3 -I <kit>/session-master-kit/master.py install <project>` (`--dry-run` lists files first) installs the kit into
   `<project>/session-master-kit/` and creates provider-specific takeover skills in the host's project skill directory. Run it again
   from a newer kit to upgrade; generated skills are refreshed, while unmarked project-authored files and the kit's `plugins/`,
   `briefs/` and the configuration file (`session-master-config.json`, or the older name `session-master.json`) are kept. Provider hook examples are in `session-master-kit/templates/`.
2. Copy `session-master-kit/templates/hard-rules.md` to `docs/hard-rules.md`; optionally `session-master-config.json` (JSON5: comments on every
   setting, trailing commas and unquoted keys allowed) to `session-master-kit/session-master-config.json`. The kit reads
   `session-master-config.json`, then the older names `session-master.json` and `session-master.example.json`, in each of
   `.claude/` and `session-master-kit/`.
3. Configure hooks for your agent(s):
   - **Claude Code:** merge `session-master-kit/templates/hooks.claude.example.json` (Windows: `hooks.claude.windows.example.json`) into `.claude/settings.json`.
   - **Antigravity (Gemini):** copy `session-master-kit/templates/hooks.antigravity.example.json` to `.agents/hooks.json`.
   - **Gemini CLI / OpenAI Codex:** use `session-master-kit/templates/hooks.gemini-cli.example.json` or
     `session-master-kit/templates/hooks.codex.example.json`; Codex uses `.codex/hooks.json` in trusted projects.
   - **Cursor / Windsurf / GitHub Copilot CLI:** use the matching files in `session-master-kit/templates/` (`.cursor/hooks.json`,
     `.windsurf/hooks.json`, `.github/hooks/session-master.json`).
   - **Cline / Roo Code / OpenCode / Aider / Kiro / Ollama:** auto-detected via CLI/env (`$SESSION_MASTER_PROVIDER`); coordinate via `master.py`, `post --to` / `inbox --for`, `lock-files`, and `provider_quota.py`.
3a. **MCP search (optional):** register `session-master-search` (tools `search_docs`, `search_code`) in the project's `.mcp.json`, or run `smk setup --mcp`:
    `{"mcpServers": {"session-master-search": {"command": "python3", "args": ["-I", "session-master-kit/search-mcp.py"]}}}`.
    The dashboard lists these queries as "Docs RAG (MCP)" / "Code RAG (MCP)", separate from CLI queries.
4. Paste the rules from `INSTRUCTIONS.md` into your `AGENTS.md` or `CLAUDE.md`.

An older install in `tools/session-master/` (or a forked copy): `python3 -I session-master-kit/master.py migrate [--from DIR]`.

## Live dashboard

After editing the kit, choose **Restart** in the live dashboard. It checks that the edited code renders before replacing the server on the same port. Refreshing your browser alone keeps the old server running. Static HTML has no restart control.

**Shutdown** (next to Restart) asks for confirmation, then stops the dashboard server (same-origin POST only). Task cards show **Agent elapsed** (wall clock, overlapping agents counted once) next to **active** time (gaps over 10 minutes without status-file milestones removed); active shows n/a when no milestones exist, and token counts are never estimated.

The dashboard remembers window and panel scroll positions within the tab for each checkout. **Reset layout** clears those positions and restores the two chart ranges. Weekly, two-week and monthly views aggregate the last 7, 14 and 30 groups of 24 hourly buckets.

Run `python3 -I session-master-kit/dashboard.py --port 8765` (or `master.py dashboard --port 8765`) for a zero-dependency local web UI (`http://127.0.0.1:8765/`, JSON at `/api/snapshot`). It supports configurable auto-refresh (**Off / 5s / 10s / 30s / 60s / 5m**, pausing automatically while a modal, menu, or drag is active), cookie-persisted **drag-and-drop panel reordering**, **per-panel settings (`⚙`)** with scrollable cards (`maxHeight`, `wide` 2-col span, row limits/sorts), a **Panels** visibility menu + per-panel **`×`** close buttons, and displays:
- **Context Window** shows the master and agent start times, elapsed spans and active time. Estimates are labelled when recorded turn boundaries are unavailable.
- **Efficiency & Spend** (estimated USD, cache hit rate, re-reads, and cold-cache spikes)
- Two stacked **Token Usage** charts with independent selectors for 24 hours, weekly, 2 weeks, and monthly ranges. The upper chart defaults to 24 hours; the lower defaults to weekly. Provider and fresh/all series controls apply to both.
- **SQLite RAG metrics.** Docs and Code show successful searches, empty reads, result rows, yield and mean and p95 command latency. Index checks report unchanged files reused, files reindexed, deletions and the latest check and refresh. Metrics omit queries and result text.
- **Daily / weekly tokens** by task group and by agent, plus top activities
- **Clickable Open Tasks** with **`+ Add Task`**, inline **`Start`** (marks `in_progress` + triggers master), **`Prioritize`** (`low → medium → high → critical`), **`Close`**, importance badges, progress bars, status badges & ETA (`examples/plugins/task_progress.py`) + **Recently Completed** tasks (default last 5, 3-line clamp)
- **Clickable Open Questions** with inline **Answer** & **Close** actions (`POST /api/q-answer`, `/api/q-close`), running processes/agents, and advisory file locks
- **Providers Settings** panel with account-visible Codex models and installed Ollama models. Other catalogs are marked unverified. Use this panel to enable/disable session providers (default = master provider only; selecting >1 enables cross-provider delegation), live **provider quota badges & inline Quota modal** (`POST /api/provider-quota`), and configurable **Warn / Auto-skip quota thresholds**

For command-line quick start examples, see [INSTRUCTIONS.md "Quick start"](INSTRUCTIONS.md#quick-start).

## Features

- **Master lock + handover.** The newest session claims the lock (election if none is alive); slim handover template, size and
  staleness warnings, `start-load` shows what the session start costs.
- **Agent registry.** Processes and agents by PID + start time: running, finished, orphaned, quiet, unregistered; "safe to close"
  check per session; after-demo queue that runs commands once the user closes an app.
- **Briefs + six-line reports.** `brief JOB` writes the brief from the template; a hook blocks agents whose brief omits the hard-rules
  file; reports are DONE / CHECKS / JUDGEMENT CALLS / RULES / QUESTIONS / COST.
- **Durable inbox.** Reports and questions from older sessions survive in a file-backed inbox.
- **Question/task ledger.** Numbered `Q<n>` / `T<n>` in an append-only `docs/ledger.jsonl`, markdown views regenerated; master-only
  writes enforced by hooks.
- **Sub-agent question requests and master improvements** (optional `master_notes.py` plugin). Agents send `q-request` to the master inbox; only the master promotes a request to `Q<n>`. Provider-attributed improvement notes live in the append-only `docs/master-improvement-ledger.jsonl` and accept timestamped comments from the live dashboard. When idle, the master runs `improvements queue` and coordinates the linked tasks. The master delegates all coding and reviews results directly or through another sub-agent. To keep its context small, it delegates lengthy investigations and checks early, asks for concise findings and reads details from agent status files only as needed.
- **Reporting.** `master.py report --daily|--weekly|--monthly`, grouped `--by task|category|kind|model|kit|activity|tool|file|provider`, metric
  tokens / time / spend (`t-spend`, `t-tokens` for master-session work); rework, default-OK, author-wait, and cold-cache spike rates; detailed tracing
  per item with `t-history N` / `q-history N`; `stats` (including `stats backfill`) and `tokens` per transcript and agent.
- **Model tiering.** [Choose a model tier](#choose-a-model-tier) for each agent. Standard implementation and reviews default to `mid`.
- **Token controls.** Fresh sessions at ~200k context, one owner agent per job, debounced user messages, opt-in sub-agent context cap,
  section search (`doc-search.py`) and code search (`code-search.py`) instead of whole-file reads. Both refresh their index before a query when it is older than 15 s (`--no-index` skips).
- **Per-model context limits and compaction.** `master.py context-tune` computes the master's hard limit per model from the session
  statistics: the restart point with the lowest cost per useful request, counting the context re-reads, the measured warm-up of a
  new session and the handover, kept between a floor per model tier and the model's window, smoothed over 7 days and logged to a
  history (`--history`). Opt-in for the hooks (`context_tuning.enabled`; the hook then recomputes it daily); `--apply-claude` writes
  Claude Code's per-model auto-compact window (hard limit + `context_tuning.compact_buffer`, default 30000). With `main_context.auto_compact` the hard limit asks for `/compact` instead of a
  new session, but only once `master.py compact-ready` reports the master idle (no running agents, no unread inbox, handover current, no merge in progress); the master role, lock check, running agents and handover path are saved before a compaction and added back after it.
  Formula and provider table: [INSTRUCTIONS.md "Context limits and compaction"](INSTRUCTIONS.md#context-limits-and-compaction).
- **Parallel working copies.** `master.py copy JOB` gives each agent its own local clone of the repository (no branches needed);
  `master.py merge-copies JOB...` applies their changes one by one to the master's work tree with `git apply --3way`, follows
  files and folders renamed in the meantime, runs the tests after each copy, stops at the first conflict with the files named and
  resumes when run again. Nothing is committed. Details: [INSTRUCTIONS.md "Parallel working copies"](INSTRUCTIONS.md#parallel-working-copies).
- **Optional helper LLM.** A free local model on an Ollama-compatible server (`helper_llm`, off by default) reranks the keyword
  results of `doc-search.py q` and `code-search.py q` (embedding similarity with a per-text cache, or a chat model's ranking).
  Every call has a deadline; when the helper is off, busy, unreachable or slow, the keyword order is printed unchanged, and hooks
  never call it. `master.py helper status | ask | index` shows reachability and latencies, asks one question, and fills the
  embedding cache. Details: [INSTRUCTIONS.md "Helper LLM"](INSTRUCTIONS.md#helper-llm-optional-local-model).
- **Plugins.** Project features in `session-master-kit/plugins/*.py` beside an unmodified `master.py` (zero-fork upgrades): commands, hook events, kit
  actions; `master.py plugins --check`, `master.py plugin-api`, `master.py help <cmd>`. Guide: [PLUGINS.md](PLUGINS.md), summary: [INSTRUCTIONS.md "Plugins"](INSTRUCTIONS.md#plugins).
- **Smaller tools.** Feedback ledger, build staleness check, keep-awake, TODO view, quote check after doc slimming.
- **Multi-provider (10.4.0–10.7.0).** Native support for **11 AI coding agents** (**Claude Code**, **Gemini / Antigravity & Gemini CLI**, **GPT / Codex**, **Cursor**, **Windsurf / Cascade**, **Cline / Roo Code**, **OpenCode**, **Aider**, **GitHub Copilot CLI**, **Kiro / Amazon Q**, and **Ollama / local**) via `session-master-kit/providers.py`: process/env detection, multi-protocol hooks (Claude, Antigravity, Gemini CLI, Codex, Cursor, Windsurf, Copilot), multi-provider transcript stats (`session-stats.py`), `model_tiers`, per-provider context thresholds, cross-provider mailbox (`post --to` / `inbox --for`), advisory file locks (`lock-files`), duplicate-read guard (`reread-guard-hook.py`), efficiency/USD reporting (`report --by provider`), `t-done --auto-size`, and live local dashboard (`dashboard.py`).
- **Provider quota guard (`provider_quota.py` + `examples/plugins/provider_quota_plugin.py`).** Checks remaining token/quota availability before cross-provider delegation; first match wins: authenticated Codex account limits, manual/dashboard overrides with auto-expiry, configurable CLI probe commands, provider-native signals with rollout fallback and transcript rate-limit error scan, local 24h/7d budget fallback (order in INSTRUCTIONS.md "10.7.0"). Automatically warns or skips exhausted providers (e.g. Claude Code at 1% weekly remaining) in `main-context-hook.py`, `master.py quota`, and Providers Settings.
- **Ownership and recovery.** A claim records the process start time and advances the fence. An unverifiable recorded owner yields `UNKNOWN`. Retry with host process access before writing. Protected ledger writes check supplied fences and use platform locks plus atomic file replacement. Use `master.py archive-state` to archive older records.
- **Optional health history.** Install [host telemetry](PLUGINS.md#15-host-telemetry) to review claim fences and available lifecycle signals without collecting prompt or tool content.
- **Cross-platform.** Releases require passing Ubuntu and Windows tests. Hosted macOS runs only an optional CLI startup and version check.

## Choose a model tier

The master keeps architectural decisions. Agent briefs default to `mid` for ordinary implementation and review. Use `light` for read-only lookups and mechanical sweeps, `top` for design or exceptional coding problems, and `deep` for multi-step research.

| Provider | Mid | Light | Top | Deep |
|---|---|---|---|---|
| Claude | sonnet | haiku | opus | fable |
| Gemini | flash | flash_lite | pro | pro-high |
| GPT | gpt-5-mini | gpt-5-nano | gpt-6.2-astra | o3 |

Set `model_tiers` in [session-master-config.json](session-master-config.json). The kit merges individual overrides with [provider defaults](session-master-kit/providers.py). Project-local `general-settings.json` overrides take precedence. Models are preferences. Check the provider's accessible catalog before delegating.

In **Providers Settings**, select **Model Tiers** next to a provider. Edit the model IDs and choose **Save Tiers**. To restore that provider's current project values, choose **Use project defaults** and then **Save Tiers**. This leaves provider access, quota limits and delegation instructions unchanged.

Every provider can handle every task type. **Rules** sets context limits, task loop preferences, complexity and instructions. Editing or clearing those rules preserves previously saved activity metadata. The dashboard and `master.py report --by activity` still show activity breakdowns.

```sh
python3 -I session-master-kit/master.py brief review --provider claude --task 8
python3 -I session-master-kit/master.py brief scan --provider gpt --model light --task 9
python3 -I session-master-kit/master.py brief design --provider claude --model top --task 10 --model-reason "Resolve a change to the shared storage contract"
python3 -I session-master-kit/master.py t-history 10
```

Registered top and deep briefs require a 20–500 character justification and an existing task. The master records a `model_reason` event on each linked task. `--fable-reason` is still accepted. The brief selects the requested model. The host controls the actual invocation.

In **Providers Settings**, each provider has separate master and sub-agent context limits in tokens. The next-task loop defaults to enabled. Limits apply to the dashboard and installed context hooks. Environment overrides take precedence. The OpenCode status can show the latest local selection from a nonarchived session in the last 30 days. This does not verify access or count usage from other projects.

## Requirements

- One or more supported coding agents: **Claude Code**, **Gemini (Antigravity / Gemini CLI)**, **GPT (Codex)**, **Cursor**, **Windsurf / Cascade**, **Cline / Roo Code**, **OpenCode**, **Aider**, **GitHub Copilot CLI**, **Kiro / Amazon Q**, or **Ollama / local** (cross-provider coordination works via `post --to` / `inbox --for`, `lock-files`, and `provider_quota.py`).
- Python 3.8 or newer, standard library only. macOS, Linux or Windows 10/11 (PowerShell). On Windows use `python` or `py -3`.
- Per-OS limits: [INSTRUCTIONS.md "Known limits"](INSTRUCTIONS.md#known-limits).

## Contents

| Path | What it is |
|---|---|
| `INSTRUCTIONS.md` | Full guide: install, commands, rules to paste, token practices, known limits |
| `CHANGELOG.md` | What each version added |
| `PLUGINS.md` | Plugin development and adoption guide |
| `session-master-kit/` | The folder that installs into `<project>/session-master-kit/` |
| `session-master-kit/master.py` | CLI entry point and dispatch (`main`), lazy-loads `ledger.py`, `reporting.py`, `installer.py`; includes the `master_*.py` parts below |
| `session-master-kit/master_lock.py`, `master_state.py`, `master_hooks.py`, `master_tooling.py`, `master_plugins.py` | Parts of master.py, run inside its namespace: platform/lock/claim, registry/inbox/status, hooks, briefs/tooling, plugins/usage. Install them with master.py |
| `session-master-kit/ledger.py`, `reporting.py`, `installer.py`, `copies.py` | Lazy-loaded submodules: Q/T JSONL ledger & views, token/USD reports, `install` / `migrate` / `platform-check`, `copy` / `merge-copies` |
| `session-master-kit/*.py` | Hooks (brief, write gate, context cap), stats, doc/code search, feedback ledger, helpers |
| `session-master-kit/templates/` | Hard rules, brief, handover, master handoff and start skill templates |
| `examples/plugins/` | Example plugins: `deploy_gate`, `keep_awake`, `activity_log`, `task_progress`, `disk_space_guard`, `cloud_guard`, `fast_handover`, `host_telemetry`, `master_notes`, `provider_quota_plugin` |
| `examples/hooks/` | Example hook settings for each provider (Windows variants included) and a git pre-push hook |
| `session-master-config.json` | Example configuration (JSON5, a comment on every setting) |
| `tests/` | Test scripts for macOS, Linux (Docker) and Windows |
| `LICENSE` | MIT licence |
