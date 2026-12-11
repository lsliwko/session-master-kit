# Session-master kit

Coordination for many Claude Code sessions and sub-agents working on one project. Long sessions get expensive, so it pays to start a
new session once the context grows large, but the old session often still has agents running. The kit makes the newest session the
**master**: older sessions finish their own work, report to it and go idle, sub-agents follow the project's rules (enforced by hooks,
not left to the model to remember), and every task, question and token is recorded.

**Version 10.5.1** (see `VERSION`; every version is tagged `v<VERSION>` and published as a GitHub release with a zip). What each
version added: [CHANGELOG.md](CHANGELOG.md). Full guide: [INSTRUCTIONS.md](INSTRUCTIONS.md). Plugins: [PLUGINS.md](PLUGINS.md).

## Quick install

Ask your agent: "Install the session-master kit from https://github.com/lsliwko/session-master-kit." It follows
[INSTRUCTIONS.md "Install into a project"](INSTRUCTIONS.md#install-into-a-project):

1. `python3 -I <kit>/session-master-kit/master.py install <project>` (`--dry-run` lists the files first) puts the whole kit into ONE
   folder, `<project>/session-master-kit/`. Run it again from a newer kit to upgrade; the project's `plugins/`, `briefs/` and
   `session-master.json` there are never replaced.
2. Copy `session-master-kit/templates/hard-rules.md` to `docs/hard-rules.md`; optionally `session-master.example.json` to
   `session-master-kit/session-master.json`.
3. Merge `settings.hooks.example.json` (Windows: `settings.hooks.windows.example.json`) into `.claude/settings.json`.
4. Paste the rules from `INSTRUCTIONS.md` into your `AGENTS.md` or `CLAUDE.md`.

An older install in `tools/session-master/` (or a forked copy): `python3 -I session-master-kit/master.py migrate [--from DIR]`.

## Quick start

```bash
# New session: become master, read the inbox, check running work and open items
python3 -I session-master-kit/master.py claim <this-session-name>
python3 -I session-master-kit/master.py inbox
python3 -I session-master-kit/master.py status-all
python3 -I session-master-kit/master.py t-list
python3 -I session-master-kit/master.py q-list

# Brief an agent (hard rules, status file, pitfalls), record it when done
python3 -I session-master-kit/master.py brief JOB --task 12
python3 -I session-master-kit/master.py agent-done <agent> --tokens 120000 --model sonnet --task 12

# Older session: find the master and report to it
python3 -I session-master-kit/master.py who --me <own-name>
python3 -I session-master-kit/master.py post --from <own-name> "3-line summary"

# Where tokens and time went
python3 -I session-master-kit/master.py report --weekly --by task
```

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
- **Reporting.** `report --daily|--weekly|--monthly`, grouped `--by task|category|kind|model|kit|activity|tool|file`, metric
  tokens / time / spend (`t-spend`, `t-tokens` for master-session work); rework, default-OK and author-wait rates; detailed tracing
  per item with `t-history N` / `q-history N`; `stats` and `tokens` per transcript and agent.
- **Model tiering.** Top model (Opus) by default for master, design and judgement; Sonnet for reviews and checks; Haiku for
  read-only mechanical sweeps; Fable only as an exception, `brief --model fable` needs `--fable-reason "..."`.
- **Token controls.** Fresh sessions at ~200k context, one owner agent per job, debounced user messages, opt-in sub-agent context cap,
  section search (`doc-search.py`) and code search (`code-search.py`) instead of whole-file reads.
- **Plugins.** Project features in `session-master-kit/plugins/*.py` beside an unmodified `master.py`: commands, hook events, kit
  actions; `master.py plugins --check`. Guide: [PLUGINS.md](PLUGINS.md), summary: [INSTRUCTIONS.md "Plugins"](INSTRUCTIONS.md#plugins).
- **Smaller tools.** Feedback ledger, build staleness check, keep-awake, TODO view, quote check after doc slimming.
- **Multi-provider (10.4.0–10.5.0).** Native support for **Claude Code**, **Gemini (Antigravity IDE/App/CLI + Gemini CLI)**, and **GPT (OpenAI Codex)** via `session-master-kit/providers.py`: session detection, multi-protocol hooks, multi-provider transcript stats (`session-stats.py`), `model_tiers`, per-provider context thresholds, cross-provider mailbox (`post --to` / `inbox --for`), advisory file locks (`lock-files`), duplicate-read guard (`reread-guard-hook.py`), efficiency/USD reporting (`report --by provider`), `t-done --auto-size`, and live local dashboard (`dashboard.py` / `master.py dashboard`).
- **Cross-platform.** macOS, Linux and Windows; tests run in GitHub Actions on every push.

## Live dashboard

Run `python3 -I session-master-kit/dashboard.py --port 8765` (or `master.py dashboard --port 8765`) for a zero-dependency local web UI (`http://127.0.0.1:8765/`, JSON at `/api/snapshot`). It auto-refreshes every **5 seconds** (pausing automatically while a detail modal is open; refreshing transcript stats at most once every 15 seconds) and shows context window meter, spend & cache hit rate, provider breakdown, **daily / weekly tokens by task group**, **daily / weekly tokens by agent**, top activities, **clickable open tasks with progress bars, status badges & ETA** (with `examples/plugins/task_progress.py` providing `t-reg --est`, `t-est` for master/sub-agent estimate updates, and `t-progress`), **clickable open questions**, running processes/agents, and advisory file locks:

| Multi-provider & sub-agent view | Live project snapshot |
|---|---|
| ![Multi-provider dashboard](docs/dashboard-multi-agent.png) | ![Live project dashboard](docs/dashboard-live.png) |

## Measured token savings

On a multi-module project (hundreds of sub-agents), average input per sub-agent fell from 15.6M to 10.4M tokens after the 9.1.0 token
rules; section search used 4 % of the tokens of whole-doc reads, code search 39 % of grep output. Details:
[INSTRUCTIONS.md "9.1.0"](INSTRUCTIONS.md#910-fewer-tokens); measure your own project with `master.py stats`.

## Requirements

- Claude Code with hooks, and `ListAgents` / `SendMessage` for messages between sessions on the same machine.
- Python 3.8 or newer, standard library only. macOS, Linux or Windows 10/11 (PowerShell). On Windows use `python` or `py -3`.
- Per-OS limits: [INSTRUCTIONS.md "Known limits"](INSTRUCTIONS.md#known-limits).

## Contents

| Path | What it is |
|---|---|
| `INSTRUCTIONS.md` | Full guide: install, commands, rules to paste, token practices, known limits |
| `CHANGELOG.md` | What each version added |
| `PLUGINS.md` | Plugin development and adoption guide |
| `session-master-kit/` | The folder that installs into `<project>/session-master-kit/` |
| `session-master-kit/master.py` | Lock, election, inbox, registry, ledger, reports, briefs, hooks, `install`, `migrate` |
| `session-master-kit/*.py` | Hooks (brief, write gate, context cap), stats, doc/code search, feedback ledger, helpers |
| `session-master-kit/templates/` | Hard rules, brief, handover, master handoff and start skill templates |
| `examples/plugins/` | Example plugins: `deploy_gate`, `keep_awake`, `activity_log` |
| `settings.*.example.json`, `session-master.example.json` | Hook settings (+ Windows variants) and example configuration |
| `tests/` | Test scripts for macOS, Linux (Docker) and Windows |
| `LICENSE` | MIT licence |
