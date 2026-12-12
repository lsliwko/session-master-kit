# Session-master kit

Coordination for many **Claude Code**, **Gemini (Antigravity IDE/App/CLI & Gemini CLI)**, **GPT (OpenAI Codex)**, **Cursor**, **Windsurf / Cascade**, **Cline / Roo Code**, **OpenCode**, **Aider**, **GitHub Copilot CLI**, **Kiro / Amazon Q**, and **Ollama / local** sessions and sub-agents working on one project.

A successful claim makes the new session master. Earlier sessions finish their running work and report through the inbox. The kit tracks numbered tasks and questions. Token coverage depends on which transcripts and hook events the host supplies.

**Version 10.5.1** is the latest release recorded in `VERSION`. The default branch also includes unreleased 10.6.0 features. See the [changelog](CHANGELOG.md), [installation guide](INSTRUCTIONS.md) and [plugin guide](PLUGINS.md).

## Quick install

Ask your agent: "Install the session-master kit from https://github.com/lsliwko/session-master-kit." It follows
[INSTRUCTIONS.md "Install into a project"](INSTRUCTIONS.md#install-into-a-project):

1. `python3 -I <kit>/session-master-kit/master.py install <project>` (`--dry-run` lists files first) installs the kit into
   `<project>/session-master-kit/` and creates provider-specific takeover skills in the host's project skill directory. Run it again
   from a newer kit to upgrade; generated skills are refreshed, while unmarked project-authored files and the kit's `plugins/`,
   `briefs/` and `session-master.json` are kept. Provider hook examples are in `session-master-kit/templates/`.
2. Copy `session-master-kit/templates/hard-rules.md` to `docs/hard-rules.md`; optionally `session-master.example.json` to
   `session-master-kit/session-master.json`.
3. Configure hooks for your agent(s):
   - **Claude Code:** merge `session-master-kit/templates/hooks.claude.example.json` (Windows: `hooks.claude.windows.example.json`) into `.claude/settings.json`.
   - **Antigravity (Gemini):** copy `session-master-kit/templates/hooks.antigravity.example.json` to `.agents/hooks.json`.
   - **Gemini CLI / OpenAI Codex:** use `session-master-kit/templates/hooks.gemini-cli.example.json` or
     `session-master-kit/templates/hooks.codex.example.json`; Codex uses `.codex/hooks.json` in trusted projects.
   - **Cursor / Windsurf / GitHub Copilot CLI:** use the matching files in `session-master-kit/templates/` (`.cursor/hooks.json`,
     `.windsurf/hooks.json`, `.github/hooks/session-master.json`).
   - **Cline / Roo Code / OpenCode / Aider / Kiro / Ollama:** auto-detected via CLI/env (`$SESSION_MASTER_PROVIDER`); coordinate via `master.py`, `post --to` / `inbox --for`, `lock-files`, and `provider_quota.py`.
4. Paste the rules from `INSTRUCTIONS.md` into your `AGENTS.md` or `CLAUDE.md`.

An older install in `tools/session-master/` (or a forked copy): `python3 -I session-master-kit/master.py migrate [--from DIR]`.

## Live dashboard

After editing the kit, choose **Restart** in the live dashboard. It checks that the edited code renders before replacing the server on the same port. Refreshing your browser alone keeps the old server running. Static HTML has no restart control.

The dashboard remembers window and panel scroll positions within the tab for each checkout. **Reset layout** clears those positions and restores the two chart ranges. Weekly, two-week and monthly views aggregate the last 7, 14 and 30 groups of 24 hourly buckets.

Run `python3 -I session-master-kit/dashboard.py --port 8765` (or `master.py dashboard --port 8765`) for a zero-dependency local web UI (`http://127.0.0.1:8765/`, JSON at `/api/snapshot`). It supports configurable auto-refresh (**Off / 5s / 10s / 30s / 60s / 5m**, pausing automatically while a modal, menu, or drag is active), cookie-persisted **drag-and-drop panel reordering**, **per-panel settings (`⚙`)** with scrollable cards (`maxHeight`, `wide` 2-col span, row limits/sorts), a **Panels** visibility menu + per-panel **`×`** close buttons, and displays:
- **Context Window** meter for the master session (with live fencing token & unread inbox badge) and all sub-agents across providers, showing each recorded session's start time and elapsed transcript span (first-to-last event; may include idle gaps)
- **Efficiency & Spend** (estimated USD, cache hit rate, re-reads, and cold-cache spikes)
- Two stacked **Token Usage** charts with independent selectors for 24 hours, weekly, 2 weeks, and monthly ranges. The upper chart defaults to 24 hours; the lower defaults to weekly. Provider and fresh/all series controls apply to both.
- **SQLite RAG read yield** for Docs and Code search: read calls, reads with results, empty reads, result rows, and average end-to-end read command time. The yield is based on returned search results, not SQLite's internal page-cache hit rate; only content-free counts and timing are recorded.
- **Daily / weekly tokens** by task group and by agent, plus top activities
- **Clickable Open Tasks** with **`+ Add Task`**, inline **`Start`** (marks `in_progress` + triggers master), **`Prioritize`** (`low → medium → high → critical`), **`Close`**, importance badges, progress bars, status badges & ETA (`examples/plugins/task_progress.py`) + **Recently Completed** tasks (default last 5, 3-line clamp)
- **Clickable Open Questions** with inline **Answer** & **Close** actions (`POST /api/q-answer`, `/api/q-close`), running processes/agents, and advisory file locks
- **Providers Settings** panel with account-visible Codex models and installed Ollama models. Other catalogs are marked unverified. Use this panel to enable/disable session providers (default = master provider only; selecting >1 enables cross-provider delegation), live **provider quota badges & inline Quota modal** (`POST /api/provider-quota`), and configurable **Warn / Auto-skip quota thresholds**

| Open tasks, 24h token chart & controls | Multi-provider & sub-agent view | Live project snapshot |
|---|---|---|
| ![Dashboard tasks & 24h chart](docs/dashboard-tasks.png) | ![Multi-provider dashboard](docs/dashboard-multi-agent.png) | ![Live project dashboard](docs/dashboard-live.png) |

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
- **Sub-agent question requests and master improvements** (optional master_notes.py plugin). Agents send q-request to the master inbox; only the master promotes a request to Q<n>. Provider-attributed improvement notes live in append-only docs/master-improvement-ledger.jsonl and support timestamped comments from the live dashboard. When idle, the master runs `improvements queue` and executes the linked tasks.
- **Reporting.** `master.py report --daily|--weekly|--monthly`, grouped `--by task|category|kind|model|kit|activity|tool|file|provider`, metric
  tokens / time / spend (`t-spend`, `t-tokens` for master-session work); rework, default-OK, author-wait, and cold-cache spike rates; detailed tracing
  per item with `t-history N` / `q-history N`; `stats` (including `stats backfill`) and `tokens` per transcript and agent.
- **Model tiering.** Provider-aware `model_tiers` (`top`, `mid`, `light`, `deep`): Opus / Gemini Pro / GPT-5 for master, design and judgement; Sonnet / Flash / GPT-5-mini for reviews and checks; Haiku / Flash Lite / GPT-5-nano for read-only mechanical sweeps; Fable / deep tier only as an exception (`brief --model fable` needs `--fable-reason "..."`).
- **Token controls.** Fresh sessions at ~200k context, one owner agent per job, debounced user messages, opt-in sub-agent context cap,
  section search (`doc-search.py`) and code search (`code-search.py`) instead of whole-file reads.
- **Plugins.** Project features in `session-master-kit/plugins/*.py` beside an unmodified `master.py` (zero-fork upgrades): commands, hook events, kit
  actions; `master.py plugins --check`, `master.py plugin-api`, `master.py help <cmd>`. Guide: [PLUGINS.md](PLUGINS.md), summary: [INSTRUCTIONS.md "Plugins"](INSTRUCTIONS.md#plugins).
- **Smaller tools.** Feedback ledger, build staleness check, keep-awake, TODO view, quote check after doc slimming.
- **Multi-provider (10.4.0–10.6.0).** Native support for **11 AI coding agents** (**Claude Code**, **Gemini / Antigravity & Gemini CLI**, **GPT / Codex**, **Cursor**, **Windsurf / Cascade**, **Cline / Roo Code**, **OpenCode**, **Aider**, **GitHub Copilot CLI**, **Kiro / Amazon Q**, and **Ollama / local**) via `session-master-kit/providers.py`: process/env detection, multi-protocol hooks (Claude, Antigravity, Gemini CLI, Codex, Cursor, Windsurf, Copilot), multi-provider transcript stats (`session-stats.py`), `model_tiers`, per-provider context thresholds, cross-provider mailbox (`post --to` / `inbox --for`), advisory file locks (`lock-files`), duplicate-read guard (`reread-guard-hook.py`), efficiency/USD reporting (`report --by provider`), `t-done --auto-size`, and live local dashboard (`dashboard.py`).
- **Provider quota guard (`provider_quota.py` + `examples/plugins/provider_quota_plugin.py`).** Checks remaining token/quota availability before cross-provider delegation (authenticated Codex account limits with rollout fallback, recent transcript rate-limit error scan, configurable CLI probe commands, local 24h/7d budget fallback, and manual/dashboard overrides with auto-expiry). Automatically warns or skips exhausted providers (e.g. Claude Code at 1% weekly remaining) in `main-context-hook.py`, `master.py quota`, and Providers Settings.
- **Ownership and recovery.** A claim records the process start time and advances the fence. An unverifiable recorded owner yields `UNKNOWN`. Retry with host process access before writing. Protected ledger writes check supplied fences and use platform locks plus atomic file replacement. Use `master.py archive-state` to archive older records.
- **Optional health history.** Install [host telemetry](PLUGINS.md#15-host-telemetry) to review claim fences and available lifecycle signals without collecting prompt or tool content.
- **Cross-platform.** macOS, Linux and Windows; tests run in GitHub Actions on every push.

## Measured token savings

On a multi-module project (hundreds of sub-agents), average input per sub-agent fell from 15.6M to 10.4M tokens after the 9.1.0 token
rules; section search used 4 % of the tokens of whole-doc reads, code search 39 % of grep output. Details:
[INSTRUCTIONS.md "9.1.0"](INSTRUCTIONS.md#910-fewer-tokens); measure your own project with `master.py stats`.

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
| `session-master-kit/master.py` | CLI router, lock, election, inbox, registry, briefs, hooks, plugins (lazy-loads `ledger.py`, `reporting.py`, `installer.py`) |
| `session-master-kit/ledger.py`, `reporting.py`, `installer.py` | Lazy-loaded submodules: Q/T JSONL ledger & views, token/USD reports, `install` / `migrate` / `platform-check` |
| `session-master-kit/*.py` | Hooks (brief, write gate, context cap), stats, doc/code search, feedback ledger, helpers |
| `session-master-kit/templates/` | Hard rules, brief, handover, master handoff and start skill templates |
| `examples/plugins/` | Example plugins: `deploy_gate`, `keep_awake`, `activity_log`, `task_progress`, `disk_space_guard`, `cloud_guard`, `fast_handover`, `host_telemetry`, `master_notes`, `provider_quota_plugin` |
| `settings.*.example.json`, `session-master.example.json` | Hook settings (+ Windows variants) and example configuration |
| `tests/` | Test scripts for macOS, Linux (Docker) and Windows |
| `LICENSE` | MIT licence |
