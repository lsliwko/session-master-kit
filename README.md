<div align="center">

<img src="docs/banner.svg" alt="Session Master Kit: one master session, many coding agents, one shared plan, mixed providers" width="100%">

[![tests](https://github.com/lsliwko/session-master-kit/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/lsliwko/session-master-kit/actions/workflows/tests.yml)
![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-3776ab)
![Dependencies: none](https://img.shields.io/badge/dependencies-none-16a34a)
![Platforms: macOS, Linux, Windows](https://img.shields.io/badge/platforms-macOS%20%7C%20Linux%20%7C%20Windows-64748b)
[![Licence: MIT](https://img.shields.io/badge/licence-MIT-4f46e5)](LICENSE)

**Version 11.9.0** · [Quick start](#quick-start) · [Dashboard](#dashboard) · [Engineering](#engineering) · [Manual](INSTRUCTIONS.md) · [Plugins](PLUGINS.md) · [Changelog](CHANGELOG.md)

</div>

**Session Master Kit coordinates several AI coding sessions on one project.** One session is the **master**: it plans, writes
briefs and reviews results. Sub-agents, from Claude Code, Codex, Gemini, GitHub Copilot and other providers, do the work.

**The problem.** When two or more AI sessions work on one project, they lose track of each other. They repeat work, forget
decisions once their context is compacted, and the next session starts from nothing.

**The answer.** Tasks, questions, messages and token use are kept in plain files next to your code. The kit hands out one
master role at a time, gives every agent a written brief, and passes decisions on through a shared inbox. The next session, from
any supported provider, continues where the last one stopped.

<img src="docs/dashboard-overview.png" alt="Dashboard: open questions, open tasks, context window with sub-agents, and token usage" width="100%">

<p align="center"><sub>The local dashboard, shown with demo data.</sub></p>

## What you get

| | | |
|---|---|---|
| <b>👑 One master</b><br>The newest session claims the lock. Older sessions finish their work and report through a durable inbox. | <b>📋 Tasks and questions</b><br>Numbered `T<n>` and `Q<n>` items with history and progress. Nothing lives only in a chat. | <b>🤖 Briefed agents</b><br>One command writes the brief: rules, work folder and status file. The agent answers with a short report. |
| <b>🔍 Fast lookup</b><br>Agents find a document section or a definition in a local index instead of reading whole files. | <b>📊 Token accounting</b><br>Tokens, time and cost per task, agent, model and provider, read from the session transcripts. | <b>🛟 Safe compaction</b><br>Handover, lock and running agents are saved before the context is compacted and restored after it. |
| <b>🌿 Parallel copies</b><br>Each agent edits its own copy of the project. The master merges the copies one by one and runs your tests. | <b>🚦 Quota guard</b><br>Checks the remaining allowance of a provider before work goes to it, then warns or picks another. | <b>🧩 Plugins</b><br>Add commands, hooks and checks in your own files. The kit itself stays unmodified. |
| <b>🧾 Full task history</b><br>One command joins the request, decisions, agents, tokens and changed files of a task in time order. | <b>🧹 Maintains itself</b><br>Archives old records, rotates logs and removes the folders of finished agents. | <b>↩️ Safe updates</b><br>A new version is tested in a temporary project first. `--rollback` restores the previous one. |

## How it works

```mermaid
flowchart LR
    You([You]) <-->|requests and decisions| M[Master session]
    M -->|brief| A1[Agent]
    M -->|brief| A2[Agent]
    M -->|brief| A3[Agent]
    A1 & A2 & A3 -->|report and status file| M
    M <-->|tasks, questions, handover| S[(Project files)]
    A1 & A2 & A3 -.->|search| I[(SQLite indexes)]
    S --> D[Dashboard]
```

A task stays open until the master closes it with a result. The optional
[progress plugin](examples/plugins/task_progress.py) adds the states inside the box.

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Open: t-add
    state Open {
        direction LR
        idle --> in_progress: agent starts
        in_progress --> review
        in_progress --> blocked
        blocked --> in_progress
    }
    Open --> Closed: t-done
    Closed --> Open: t-reopen
```

**The life of one job**

1. You ask for a change. The master records it as a task (`t-add`).
2. The master writes a brief (`brief`). It holds the hard rules, a work folder, a status file and, if wanted, a private copy of the project.
3. The agent works, saves early drafts to its status file and asks the master a question when it is blocked.
4. The agent ends with a six-line report and the status line `STATUS: DONE`. An agent that runs out of context ends with `STATUS: HANDOFF`, and `brief --continue` starts its successor.
5. The master reviews the result, merges the copy with `merge-copies` (your tests run after each merge) and closes the task (`t-done`).
6. Tokens, time and changed files stay joined to the task (`t-trace`). The handover tells the next session where things stand.

## Try it first: a 90-second offline tour

One task is blocked, a decision arrives, and a second session finishes it. The events are invented, the output comes from the same
renderer as `master.py t-trace`, and every step names the kit file that does the work. It needs no install, provider or network and writes nothing.

```sh
python3 -I examples/tour.py
```

```text
Step 2. The agent is blocked and a question is asked
  code: session-master-kit/master_tooling.py (t-block, q-add)
  2031-03-04 09:20:00  task block  on=['Q1'] reason=needs a decision on the column separator
  2031-03-04 09:20:30  Q1 add  Comma or semicolon as the separator?
```

## Quick start

Ask your agent to "install from https://github.com/lsliwko/session-master-kit", or do it yourself.

**1. Install into your project.** The installer lists every file and hook setting it would change, then asks.

```sh
git clone https://github.com/lsliwko/session-master-kit.git
python3 -I session-master-kit/session-master-kit/installer.py setup /path/to/project
```

**2. Add your rules.** In the project, copy `session-master-kit/templates/hard-rules.md` to `docs/hard-rules.md`, and paste the
[agent rules](INSTRUCTIONS.md#project-rules-to-paste) into `AGENTS.md` or `CLAUDE.md`.

**3. Start working.** Your agent runs these commands itself once the rules are in place:

```sh
python3 -I session-master-kit/master.py claim my-session       # become master
python3 -I session-master-kit/master.py t-add --title "Login page" "Add a login page"
python3 -I session-master-kit/master.py t-amend 1 "Add a reset link"   # more instructions for a task not started yet
python3 -I session-master-kit/master.py brief login-page --task 1
python3 -I session-master-kit/master.py t-done 1 "Login page added, tests pass"
python3 -I session-master-kit/master.py report --weekly --by task
```

<details>
<summary><b>Other ways to install</b>: global command, manual copy, MCP search</summary>

<br>

**Global command.** `pipx install /path/to/session-master-kit` adds `smk`. Run `smk setup .` in a project (`--dry-run` previews it)
and `smk dashboard` to open the dashboard.

**Manual copy.** `python3 -I <kit>/session-master-kit/master.py install <project>` copies the kit into `<project>/session-master-kit/`
and creates the takeover skills. Add `--dry-run` to list the files first. Your plugins, briefs and configuration are never replaced.
Then merge the hook template of your agent from the [table below](#supported-agents).

**Configuration and search.** Copy `session-master-config.json` to `session-master-kit/session-master-config.json` and change what
you need; the file is JSON5 and explains every setting. `smk setup --mcp` registers the `search_docs` and `search_code` tools for
your agent; agents without MCP can use the [HTTP search](DASHBOARD-API.md#code-and-docs-indexes) of the dashboard.

Details: [Interactive setup and CLI](INSTRUCTIONS.md#interactive-setup-and-cli), [Install into a project](INSTRUCTIONS.md#install-into-a-project),
[MCP server](INSTRUCTIONS.md#mcp-server), [root-folder scripts](INSTRUCTIONS.md#root-folder-scripts) (`dashboard.sh`, `update.sh`, ...).

</details>

## Dashboard

```sh
python3 -I session-master-kit/dashboard.py
```

Open the address it prints (by default [http://localhost:8765](http://localhost:8765)). The page refreshes itself and remembers
your panel order and colour scheme.

<img src="docs/dashboard-tasks.png" alt="Dashboard: open questions beside open tasks with status, importance, model, progress and tokens" width="100%">

<p align="center"><sub>Questions and open tasks, shown with demo data.</sub></p>

- **See** context size, tokens by hour, task and agent, estimated cost, cache hit rate, running processes and file locks.
- **Act** on tasks and questions: add, start, prioritise, close, answer and comment.
- **Configure** providers, model tiers, context limits and quota thresholds.
- Questions can link to local files and folders, which the dashboard opens or previews.
- The server needs only Python and listens on your machine only. The page loads its interface libraries from a public CDN.
  `dashboard.py --json` prints the same data, and the [REST API](DASHBOARD-API.md) serves it to your own tools.

More in the [manual](INSTRUCTIONS.md#dashboard).

## Measured savings

<table>
<tr>
<td align="center" width="33%"><h3>33.3 %</h3>fewer input tokens per sub-agent<br><sub>15,614k → 10,410k on average<br>537 and 342 agents</sub></td>
<td align="center" width="33%"><h3>95.8 %</h3>fewer tokens to find a rule in the documents<br><sub>500k → 21k for 20 lookups<br>19 of 20 found</sub></td>
<td align="center" width="33%"><h3>61.1 %</h3>fewer tokens to find code<br><sub>18k → 7k for 20 lookups<br>20 of 20 found</sub></td>
</tr>
</table>

Measured on one multi-module project: sub-agents before and after the token rules of version 9.1.0, document search against whole
files, code search against `grep`. Cache reads are included. Your numbers depend on your workload. See the
[full report](https://github.com/lsliwko/session-master-kit/blob/v10.2.0/README.md#measured-token-savings), or measure your own
project with the [benchmark scripts](benchmark/README.md).

## Supported agents

Sessions of different providers share one master, one ledger and one inbox. The kit detects the provider by itself; set
`SESSION_MASTER_PROVIDER` to override it.

| Agent | Hook template in `session-master-kit/templates/` | Goes into |
|---|---|---|
| **Claude Code** | `hooks.claude.example.json`, `hooks.claude.windows.example.json` | `.claude/settings.json` |
| **OpenAI Codex** | `hooks.codex.example.json` | `.codex/hooks.json` |
| **Gemini CLI** | `hooks.gemini-cli.example.json` | `.gemini/settings.json` |
| **Antigravity** | `hooks.antigravity.example.json` | `.agents/hooks.json` |
| **Cursor** | `hooks.cursor.example.json` | `.cursor/hooks.json` |
| **Devin Local in Devin Desktop** | `hooks.devin-desktop.example.json` | `.devin/hooks.v1.json` |
| **Windsurf / Cascade** | `hooks.windsurf.example.json` | `.windsurf/hooks.json` |
| **GitHub Copilot CLI** | `hooks.copilot.example.json` | `.github/hooks/session-master.json` |
| **Cline / Roo Code**, **OpenCode**, **Aider**, **Kiro / Amazon Q**, **Ollama** | none, they use the command line | |

What the kit can measure depends on the transcripts and hook events the agent offers.

**Model tiers.** A brief names a tier and the kit picks the model. Ordinary work uses `mid`; `top` and `deep` need a written
reason that is stored with the task. Change the models in `session-master-config.json` or in the dashboard.

| Tier | Use it for | Claude | Gemini | GPT |
|---|---|---|---|---|
| `light` | Scans and mechanical work | haiku | flash_lite | gpt-6-luna |
| `mid` | Default coding and review | sonnet | flash | gpt-6.2-sol |
| `top` | Master session and complex coding | opus | pro | gpt-6.3-astra |
| `deep` | Architecture and design | fable | pro-high | gpt-6.3-astra |

**Delegation.** `brief JOB --copy` gives an agent a private copy of the project, and `merge-copies` merges the results. With
several providers enabled, `brief` recommends the provider and model from the remaining quota and from the verdicts recorded with
`agent-done --result`; `models` lists them. When a job ends, its selected files are saved for `results JOB`. Details:
[briefs](INSTRUCTIONS.md#briefs), [agent results](INSTRUCTIONS.md#agent-results),
[saved job results](INSTRUCTIONS.md#saved-job-results), [working copies](INSTRUCTIONS.md#parallel-working-copies).

## Commands worth knowing

Run any of them as `python3 -I session-master-kit/master.py COMMAND`, for example `master.py helper status`. `help COMMAND` shows
options and examples.

| Command | What it does |
|---|---|
| `claim NAME` | Become the master and see the inbox, running agents and open items |
| `status-all` | Agents that need attention, blocked tasks and unhandled answers |
| `t-add`, `t-amend`, `t-done`, `t-list` | Create, extend, close and list tasks |
| `q-ask`, `q-list`, `q-reply`, `q-reopen` | Numbered question conversations between you and the master |
| `brief JOB --task N` | Write the brief of an agent |
| `agent-done JOB --result good` | Close an agent and record a verdict on its work |
| `copy JOB`, `merge-copies JOB...` | [Parallel working copies](INSTRUCTIONS.md#parallel-working-copies) and a three-way merge |
| `t-trace N`, `t-history N` | Everything that happened to a task, in time order |
| `post`, `inbox` | Messages between sessions, also across providers |
| `report --weekly --by model`, `t-tokens` | Tokens, time and cost |
| `context-tune` | [Context limits](INSTRUCTIONS.md#context-limits-and-compaction) per model, computed from your own sessions |
| `quota` | Remaining allowance per provider (plugin `provider_quota_plugin`, see [Extend it](#extend-it)) |
| `install PROJECT --rollback` | Puts the [previous kit version](INSTRUCTIONS.md#self-test-and-rollback) back |
| `helper status` | An [optional local model](INSTRUCTIONS.md#helper-llm-optional-local-model) that orders search results |

The [command reference](INSTRUCTIONS.md#command-reference) lists the rest.

## Extend it

Put a Python file into `session-master-kit/plugins/` to add commands, react to events or block an action. The
[plugin guide](PLUGINS.md) covers the API, `plugins --check` validates your files, and the manual has a
[short summary](INSTRUCTIONS.md#plugins). Ready to copy from [`examples/plugins/`](examples/plugins/):

| Plugin | Adds |
|---|---|
| `task_progress` | Progress, estimates and the next-task loop |
| `master_notes` | Questions from sub-agents and improvement notes in `docs/master-improvement-ledger.jsonl` |
| `provider_quota_plugin` | Quota checks before delegation |
| `fast_handover`, `deploy_gate`, `cloud_guard`, `disk_space_guard` | One-command handover; checks before risky or expensive commands |
| `activity_log`, `host_telemetry`, `keep_awake`, `rag_index` | Activity history, session health, no sleep during work, fresh search indexes |

## Engineering

- **Standard library only.** No packages, Git, Node.js or other installed programs. Operating-system specific code lives in one
  module, `platform_compat.py`, so macOS, Linux and Windows share the rest.
- **A ledger, not a database.** Tasks and questions are appended to a JSONL ledger, the single source of truth. The Markdown
  files you read are views generated from it, and a hand edit of a view is detected.
- **One master at a time.** The master lock carries a monotonic fencing token, and master-only commands
  refuse a session whose token is stale. Messages to other sessions wait in a durable inbox.
- **Careful state writes.** Whole files are written to a temporary file, flushed and replaced atomically; read-modify-write
  cycles and ledger appends run under a file lock. A damaged JSON file is copied aside before it is rewritten, and a damaged JSONL line is skipped and kept.
- **One file per provider.** Each agent host is a class in `session-master-kit/providers/` behind one interface, so supporting
  another host means adding one file ([how to](INSTRUCTIONS.md#how-to-add-a-provider)). Plugins extend the kit through a
  documented API.
- **Updates that can be undone.** An update copies the previous version aside, tests the new files in a temporary project, and
  restores the previous version when a check fails.
- **Three test packs.** Smoke (Python only), default (deterministic checks, run in isolated sandboxes) and integration (timing,
  live ports, external tools; run by hand before every release). GitHub Actions runs the smoke pack on Ubuntu with Python 3.8
  and 3.12 and on Windows. `tests/coverage.sh` measures line coverage over the whole run and can fail below a chosen minimum. See the [test guide](INSTRUCTIONS.md#test-suites).

## Requirements

macOS, Linux or Windows 10/11 with Python 3.8 or newer (on Windows use `python` or `py -3` instead of `python3`) and at least one
supported agent. Limits per system: [Known limits](INSTRUCTIONS.md#known-limits).

<details>
<summary><b>Repository layout</b></summary>

<br>

| Path | Content |
|---|---|
| `session-master-kit/` | The folder that is installed into a project. Inside it: |
| `master.py`, `dashboard.py` | Command line entry (the `master_*.py` files are its parts); dashboard server and page |
| `platform_compat.py`, `state_files.py` | All operating-system code; reading, writing and locking of state files |
| `providers/`, `templates/` | One file per supported agent; hard rules, brief, handover and hook templates |
| `examples/`, `benchmark/`, `tests/` | Example plugins and hook settings, benchmark scripts, tests |

</details>

## Documentation and licence

[**INSTRUCTIONS.md**](INSTRUCTIONS.md) full manual · [**PLUGINS.md**](PLUGINS.md) plugin guide ·
[**DASHBOARD-API.md**](DASHBOARD-API.md) REST API · [**CHANGELOG.md**](CHANGELOG.md) releases ·
[**benchmark/README.md**](benchmark/README.md) benchmarks · Licence: [MIT](LICENSE)
