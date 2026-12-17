<div align="center">

<img src="docs/banner.svg" alt="Session Master Kit: one master session, many coding agents, one shared plan, mixed providers" width="100%">

[![tests](https://github.com/lsliwko/session-master-kit/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/lsliwko/session-master-kit/actions/workflows/tests.yml)
![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-3776ab)
![Dependencies: none](https://img.shields.io/badge/dependencies-none-16a34a)
![Platforms: macOS, Linux, Windows](https://img.shields.io/badge/platforms-macOS%20%7C%20Linux%20%7C%20Windows-64748b)
[![Licence: MIT](https://img.shields.io/badge/licence-MIT-4f46e5)](LICENSE)

**Version 11.8.0** · [Quick start](#quick-start) · [Dashboard](#dashboard) · [Manual](INSTRUCTIONS.md) · [Plugins](PLUGINS.md) · [Changelog](CHANGELOG.md)

</div>

Run several AI coding sessions on one project without losing track of them. **Mixed providers are supported:** Claude Code,
Codex, Gemini, GitHub Copilot and others can work on the same project at the same time, and the kit takes care of the
communication between them through a shared inbox. One session is the **master**: it plans, writes briefs and reviews results.
Sub-agents do the work. Tasks, questions, messages and token use are kept in plain files next to your code, so the next
session, from any supported provider, continues where the last one stopped.

<img src="docs/dashboard-overview.png" alt="Dashboard: context window, sub-agents, efficiency and token usage" width="100%">

<p align="center"><sub>The local dashboard, shown with demo data.</sub></p>

## What you get

<table>
<tr>
<td width="33%" valign="top">

### 👑 One master
The newest session claims the lock. Older sessions finish their work and report through a durable inbox.

</td>
<td width="33%" valign="top">

### 📋 Tasks and questions
Numbered `T<n>` and `Q<n>` items in an append-only ledger, with Markdown views, history and progress.

</td>
<td width="33%" valign="top">

### 🤖 Briefed agents
`brief JOB` takes an open task number or creates a task for a new label, then writes the brief using the resulting job name. Use the printed name for later agent commands. Agents answer with a six-line report and a status file.

</td>
</tr>
<tr>
<td valign="top">

### 🔍 Search, not whole files
Section search for documents and symbol search for code, backed by SQLite, also as an MCP server and a [REST API](DASHBOARD-API.md#code-and-docs-indexes).

</td>
<td valign="top">

### 📊 Token accounting
Tokens, time and cost per task, agent, model, tool and provider, read from the session transcripts.

</td>
<td valign="top">

### 🛟 Safe compaction
Handover, lock and running agents are saved before the context is compacted and restored after it.

</td>
</tr>
<tr>
<td valign="top">

### 🌿 Parallel copies
Each agent edits its own copy of the project. `merge-copies` merges the copies one by one and runs your tests.

</td>
<td valign="top">

### 🚦 Quota guard
Checks the remaining allowance of a provider before work is delegated to it, then warns or skips.

</td>
<td valign="top">

### 🧩 Plugins
Add commands, hooks and checks in your own files. The kit itself stays unmodified.

</td>
</tr>
<tr>
<td valign="top">

### 🧾 Full task history
`t-trace N` joins the request, state changes, questions, agents, tokens and changed files of one task in time order.

</td>
<td valign="top">

### 🧹 Maintains itself
Archives old records, rotates logs, removes the folders of finished agents and refreshes stale search indexes.

</td>
<td valign="top">

### ↩️ Safe updates
`install` tests the new version in a temporary project and can go back to the previous one with `--rollback`.

</td>
</tr>
</table>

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

## Quick start

Ask your agent to "install from https://github.com/lsliwko/session-master-kit".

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

**Global command.** `pipx install /path/to/session-master-kit` adds `smk`. Run `smk setup .` in a project, `smk setup . --dry-run`
to preview, and `smk dashboard` to open the dashboard. Details: [Interactive setup and CLI](INSTRUCTIONS.md#interactive-setup-and-cli).

**Manual copy.** `python3 -I <kit>/session-master-kit/master.py install <project>` copies the kit into `<project>/session-master-kit/`
and creates the takeover skills. Add `--dry-run` to list the files first. Your plugins, briefs and configuration are never replaced.
Then merge the hook template of your agent from the [table below](#supported-agents).
Details: [Install into a project](INSTRUCTIONS.md#install-into-a-project).

**Configuration.** Copy `session-master-config.json` to `session-master-kit/session-master-config.json` and change what you need.
The file is JSON5 and explains every setting in a comment.

**MCP search.** `smk setup --mcp` registers `search_docs` and `search_code` in [project settings](INSTRUCTIONS.md#mcp-server) and lists manual entries for global configurations. Check usage with `smk index-use [JOB] [--json]`. For Claude Code, the equivalent project `.mcp.json` entry is shown below.

```json
{"mcpServers": {"session-master-search": {"command": "python3", "args": ["-I", "session-master-kit/search-mcp.py"]}}}
```

**HTTP search.** Agents without SQLite or MCP can [query, check and update the code and docs indexes](DASHBOARD-API.md#code-and-docs-indexes) through the local dashboard at `/api/v2/index/`.

**Scripts in the checkout.** Each one exists as `.sh` and `.bat`, takes `--dir PROJECT` and prints its options with `-h`.

| Script | What it does |
|---|---|
| `dashboard.sh` | Starts the dashboard in the background and prints its address; `--stop` ends it |
| `tasks-add.sh` | Adds a task to the project's ledger |
| `tasks-list.sh` | Prints the project's current tasks; `--all` adds the closed ones |
| `update.sh` | Downloads the newest kit and installs it into the project |

</details>

## Dashboard

Dashboard starts (by default) on [http://localhost:8765](http://localhost:8765).

```sh
python3 -I session-master-kit/dashboard.py
```

Open the address it prints (the last port used, or the first free port from 8765). The page refreshes itself, pauses while you work in a dialog and remembers your panel order,
panel settings and colour scheme. A new browser or address starts with the view preferences saved for the project.

<img src="docs/dashboard-tasks.png" alt="Dashboard: open tasks with status, importance, model, progress and tokens" width="100%">

<p align="center"><sub>Open tasks, shown with demo data.</sub></p>

- **See** the context size of the master and its agents, tokens by hour, task and agent, estimated cost, cache hit rate, search
  statistics, running processes and file locks.
- **Act** on tasks and questions: add, start, prioritize, close, answer and comment. Use **After** to wait for a task or kit version, or **Block on question** to wait for an existing or new question. The Tasks panel groups these dependencies under **Blocked by** and links the task and question numbers.
- **Open local paths** from a question or reply. Use an absolute path, a home-relative path such as `~/notes.txt`, or a path relative to the question's project. Quote paths with spaces or use Markdown links such as `[Draft](<docs/first draft.md>)`. A regular click on the dashboard host opens folders in its file manager and files in their default viewer. Scripts and executables reveal their containing folder. Open the link in a new tab to preview text, raster images or folder contents in the browser. Browser previews exclude hidden and secret-like paths and limit files to 8 MiB. The link target must exist inside the project or the dashboard user's home.
- **Configure** providers, model tiers, context limits and quota thresholds.

The charts and provider cards include local GitHub Copilot CLI and OpenCode usage for the project. A signed-in GitHub CLI supplies
Copilot plan allowances. OpenCode shows its recorded cost and **No published limit** when no quota percentage is known.

Each model tier (`light`, `mid`, `top`, `deep`) can set a reasoning effort. Use **Model tiers** on the provider card or enter a value
such as `"opus, high"` in `model_tiers` in `session-master-config.json`. A model by itself or with `, auto` uses the provider default.
`master.py brief JOB --effort LEVEL` overrides the tier for one job. The dashboard and `master.py maintenance --dry-run --part health`
flag tier models absent from an available local model list, with no network lookup. The Gemini provider exposes the Antigravity CLI's
`agy --effort` option.

The server needs only Python and listens on your machine. The page loads its interface libraries from a public CDN.
`dashboard.py --json` prints the same data, and the [REST API](DASHBOARD-API.md) serves it to your own tools.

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

Each provider is one file in [`session-master-kit/providers/`](session-master-kit/providers/). What the kit can measure depends on
the transcripts and hook events the agent offers.

### Model tiers

A brief names a tier, and the kit picks the model. Ordinary implementation and review use `mid`.

| Tier | Use it for | Claude | Gemini | GPT |
|---|---|---|---|---|
| `light` | Scans and mechanical work | haiku | flash_lite | gpt-6-luna |
| `mid` | Default coding and review | sonnet | flash | gpt-6.2-sol |
| `top` | Master session and complex coding | opus | pro | gpt-6.3-astra |
| `deep` | Architecture and design | fable | pro-high | gpt-6.3-astra |

```sh
python3 -I session-master-kit/master.py brief scan   --task 9  --model light
python3 -I session-master-kit/master.py brief design --task 10 --model top --model-reason "New storage format"
```

`top` and `deep` need a written reason, which is stored with the task. Change the models in `session-master-config.json` or in the
dashboard under **Providers Settings**.

### Delegation and agent results

`brief JOB --copy [SOURCE]` prepares `copy/` inside the job's work folder and records the edit path, source, read-only Git rule
and master merge command. `SOURCE` defaults to `copies.source` or the project's folder. A registered copy is reused, including
on `brief JOB --continue`. If no work root is configured, copy briefs use `<state>/agents/JOB/`.

Set `"brief": {"auto_copy_kinds": ["code"], "auto_copy_max_bytes": 2147483648}` in `session-master-config.json` to enable copies
for selected brief kinds or linked task categories. The default kind list is empty. `--no-copy` skips the copy for one brief.
Automatic copies use the copy ignore list and stop before registration if the source exceeds the limit (2 GiB by default).
The command prints an explicit `brief ... --copy` invocation for proceeding. Explicit copies bypass this size limit.
`brief-check` and `brief-launch` warn about missing copy folders and Git commands blocked by the agent guard.

With multiple providers enabled, `brief` recommends a provider and model using cached quota. The task loop shows the
provider order for unbound tasks. A known healthy quota ranks ahead of unknown cloud quota. Exhausted providers
wait for reset. Use `--provider P` to choose explicitly. `helper_llm.backends` defaults to `auto` for quota order.
A list keeps its order and skips exhausted entries. Codex reads the root `model` from `$CODEX_HOME/config.toml`
(default `~/.codex/config.toml`) for ordinary work. Explicit tier overrides and the project pricing table take precedence.

```sh
python3 -I session-master-kit/master.py agent-done review --kind code --result fixed --rework 1 --note "Added a boundary check"
python3 -I session-master-kit/master.py models --kind code
python3 -I session-master-kit/master.py models --json
```

The v2 dashboard and `models` group runs by provider, model and kind. Result shares use judged runs only.
Missing verdicts count as unjudged, except that a handoff counts as partial. After three judged runs,
`brief` prefers higher quality within the eligible providers, breaking ties by quota. Good earns one point,
fixed half a point, partial and bad zero. The score is the mean. See [agent statistics](INSTRUCTIONS.md#agent-results)
for maintenance thresholds and proposed instructions.

When `agent-done`, `sweep-work` or `archive` removes a job's work folder, it saves the selected files first.
Use `results [JOB]` to find them. See [saved job results](INSTRUCTIONS.md#saved-job-results) for selection and retention settings.

## Commands worth knowing

All of them start with `python3 -I session-master-kit/master.py`, for example `master.py helper status`.

| Command | What it does |
|---|---|
| `status-all [--full]` | Agents that need attention, tasks with unmet dependencies, unhandled answers, and counts of finished and unregistered reports. `--full` lists individual unregistered reports, handoffs and manual close suggestions. |
| `agent-run JOB BRIEF_FILE` | Run a [foreground Codex job](INSTRUCTIONS.md#foreground-agent-jobs) with a workspace sandbox by default and print its report |
| `results [JOB]` | List saved job results, or list the files of one job |
| `q-ask`, `q-list --master`, `q-reply`, `q-reopen` | Either side can start a numbered conversation. Use **Add question** to choose a project or leave it to the master. Change projects in the conversation at any time. |
| `q-add --approval`, `q-review` | Review up to three picture choices in the dashboard, approve a letter, or send a redo note. |
| `q-handled N[,N] [NOTE]` | Record that the master acted on the answers to these questions. |
| `q-topic`, `q-export` | Group question conversations by project and topic. Use **Export decisions** to write the topic's decisions to Markdown in the project. |
| `t-list`, `q-list`, `t-history N`, `t-trace N` | Open tasks and questions, the ledger events of one task, its joined trace (agents, files, release) |
| `post`, `inbox` | Messages between sessions, also across providers |
| `report --weekly --by model` | Tokens, time and cost; `t-tokens` and `t-spend` add what the transcripts cannot show |
| `maintenance --dry-run` | What the [periodic maintenance](INSTRUCTIONS.md#periodic-maintenance) would close, archive, rotate or remove |
| `install PROJECT --rollback` | Puts the [previous kit version](INSTRUCTIONS.md#self-test-and-rollback) back |
| `copy JOB`, `copy-refresh JOB`, `merge-copies JOB...` | [Parallel working copies](INSTRUCTIONS.md#parallel-working-copies) with copy-on-write on supported volumes and a three-way merge |
| `context-tune` | [Context limits](INSTRUCTIONS.md#context-limits-and-compaction) per model, computed from your own sessions |
| `helper status` | An [optional local model](INSTRUCTIONS.md#helper-llm-optional-local-model) that improves the order of search results |
| `quota` | Remaining allowance per provider |
| `plugins --check` | Checks the plugins in `session-master-kit/plugins/` |
| `help <command>` | Options and examples of one command |

`claim`, `status-all` and `q-list` show up to ten unhandled answers, newest first. The master can clear a warning with
`q-handled` or by recording a later ledger event for a linked task. Answers the master records with
`q-answer` or `q-review` are marked handled immediately. Inbox acknowledgement marks the post read. Answer tracking starts with
answers saved by this version in ledger mode.

## Extend it

Put a Python file into `session-master-kit/plugins/` to add commands, react to events or block an action. The
[plugin guide](PLUGINS.md) covers the API, and the manual has a [short summary](INSTRUCTIONS.md#plugins). Ready to copy from
[`examples/plugins/`](examples/plugins/):

| Plugin | Adds |
|---|---|
| `task_progress` | Progress, estimates and the next-task loop |
| `master_notes` | Questions from sub-agents and improvement notes in `docs/master-improvement-ledger.jsonl` |
| `provider_quota_plugin` | Quota checks before delegation |
| `fast_handover` | `handover-start`: claim, inbox, agents, tasks and questions in one fast command |
| `deploy_gate`, `cloud_guard`, `disk_space_guard` | Checks before risky or expensive commands |
| `activity_log`, `host_telemetry`, `keep_awake`, `rag_index` | Activity history, session health, no sleep during work, fresh search indexes |

## Requirements

- macOS, Linux or Windows 10/11 with Python 3.8 or newer. On Windows use `python` or `py -3` instead of `python3`.
- Nothing else: the kit uses only the Python standard library and runs without Git, packages or Node.js.
- At least one supported agent. Limits per system are listed under [Known limits](INSTRUCTIONS.md#known-limits).

Every release is tested on Ubuntu (Python 3.8 and 3.12) and Windows.

<details>
<summary><b>Repository layout</b></summary>

<br>

| Path | Content |
|---|---|
| `session-master-kit/` | The folder that is installed into a project |
| `session-master-kit/master.py` | Command line entry; the `master_*.py` files are its parts |
| `session-master-kit/dashboard.py`, `assets/` | Dashboard server, REST API and page |
| `session-master-kit/kit_loader.py` | Loads the kit's modules and keeps their compiled code in `.state/pycache/` |
| `session-master-kit/platform_compat.py` | All code that depends on the operating system |
| `session-master-kit/state_files.py` | Reading, writing and locking of the state files (JSON, JSONL) |
| `session-master-kit/providers/` | One file per supported agent |
| `session-master-kit/templates/` | Hard rules, brief, handover, skill and hook templates |
| `examples/` | Example plugins and hook settings |
| `benchmark/` | Benchmark scripts |
| `tests/` | Tests for macOS, Linux and Windows |

</details>

## Tests

Run `./tests.sh` on Linux or macOS, or `tests.bat` on Windows. Both run smoke and default checks. Use `--smoke` for the Python-only checks used by GitHub Actions. Use `--integration` for all three packs before a release. The [test guide](INSTRUCTIONS.md#test-suites) covers discovery, coverage and optional dependencies.

## Documentation

[**INSTRUCTIONS.md**](INSTRUCTIONS.md) full manual · [**PLUGINS.md**](PLUGINS.md) plugin guide ·
[**DASHBOARD-API.md**](DASHBOARD-API.md) REST API · [**CHANGELOG.md**](CHANGELOG.md) releases ·
[**benchmark/README.md**](benchmark/README.md) benchmarks

## Licence

[MIT](LICENSE)
