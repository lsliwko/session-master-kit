<div align="center">

<img src="docs/banner.svg" alt="Session Master Kit: one master session, many coding agents, one shared plan, mixed providers" width="100%">

[![tests](https://github.com/lsliwko/session-master-kit/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/lsliwko/session-master-kit/actions/workflows/tests.yml)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776ab)
![Dependencies: none](https://img.shields.io/badge/dependencies-none-16a34a)
![Platforms: macOS, Linux, Windows](https://img.shields.io/badge/platforms-macOS%20%7C%20Linux%20%7C%20Windows-64748b)
[![Licence: MIT](https://img.shields.io/badge/licence-MIT-4f46e5)](LICENSE)

**Version 15.16.0** · [Technical Report (arXiv)](https://arxiv.org/abs/2612.39690) · [Quick start](#quick-start) · [Handoff](#what-happens-on-handoff) · [Dashboard](#dashboard) · [Providers](#supported-agents) · [Privacy](#data-privacy-and-limits) · [Engineering](#engineering) · [Manual](INSTRUCTIONS.md)

</div>

**Session Master Kit coordinates multiple AI coding sessions on one repository.**

Coding sessions that share a codebase without common state repeat each other's edits, lose decisions after compaction, and make every new session rebuild context from chat logs.

The kit keeps tasks, questions, messages, handover notes, and token usage in plain files next to your code. One session acts as **master**. It writes briefs for sub-agents on any supported provider, reviews their results, and closes tasks. The next session picks up from the same files, whichever supported provider runs it.

<img src="docs/dashboard-overview.png" alt="Dashboard: open questions, open tasks, context window with sub-agents, and token usage" width="100%">

<p align="center"><sub>The local dashboard, shown with demo data.</sub></p>

## Quick start

Ask your agent to install from [https://github.com/lsliwko/session-master-kit](https://github.com/lsliwko/session-master-kit)

Run setup only in a trusted project.

**1. Install and configure hooks.** The installer lists every file and hook setting it would change and defaults to no until you approve.

```sh
git clone https://github.com/lsliwko/session-master-kit.git
python3 -I session-master-kit/session-master-kit/installer.py setup /path/to/project
```

**2. Add your rules.** Switch to the target project, fill in your constraints at the end of `docs/hard-rules.md` (the install creates it from `session-master-kit/templates/starter/docs/hard-rules.md`; a file of yours is kept). Paste the [agent rules](INSTRUCTIONS.md#project-rules-to-paste) into `AGENTS.md` or `CLAUDE.md`, and add the [session start lines](INSTRUCTIONS.md#session-start) to your start instructions.

<details>
<summary><b>Other ways to install</b> (global command, manual install, configuration, search)</summary>

<br>

- **Global command.** `pipx install /path/to/session-master-kit` adds `smk`. Run `smk setup . --dry-run` to preview, `smk setup .` to apply, and `smk dashboard` to open the dashboard.
- **Manual install.** Run `python3 -I <kit>/session-master-kit/master.py install <project> --dry-run` to preview changes. Omit `--dry-run` to install into `<project>/session-master-kit/` and merge compaction hooks into existing Antigravity settings. **Upgrades replace the enabled `plugins/task_progress.py` at its standard path, including local edits.** Save customizations before installing. The installer warns before and after replacement and keeps no backup after success. Other plugins, `briefs/` and `session-master-config.json` are preserved. Each master claim or reclaim automatically installs the [incoming provider’s hooks](#supported-agents) and refreshes existing hook files. Review the `master-hooks` inbox notice.
- **Configuration.** Copy only the settings you want to override from the [JSON5 template](session-master-config.json) into `<project>/session-master-kit/session-master-config.json`. Some examples differ from the built-in defaults.
- **Search.** Agents query the SQLite indexes with `doc-search.py` and `code-search.py`.
- **Read-only tour.** `python3 -I examples/tour.py` prints a sample task trace without touching project files.

More in [Interactive setup and CLI](INSTRUCTIONS.md#interactive-setup-and-cli), [Install into a project](INSTRUCTIONS.md#install-into-a-project), and [kit checkout commands](INSTRUCTIONS.md#kit-checkout-commands).

</details>

### First session

Run these commands in the target project from a supported agent host (`claim` requires a detectable agent process). The task number `1` below assumes a fresh ledger.

**Open the task and prepare a brief.**

```sh
python3 -I session-master-kit/master.py claim my-session
python3 -I session-master-kit/master.py t-add --title "Login page" "Add a login page with form validation"
python3 -I session-master-kit/master.py t-amend 1 "Add a password reset link"
python3 -I session-master-kit/master.py brief login-page --task 1
python3 -I session-master-kit/master.py q-add --title "Reset destination" --newlines --default a "Where should the reset link go?\n(a) /reset-password\n(b) external auth page"
```

**Run the work and resolve questions.**

1. `brief` writes a skeleton to `session-master-kit/briefs/t1-login-page.md` and registers the `t1-` prefixed agent name. It does not launch a worker. Fill in or remove every placeholder in the generated brief (including project name, paths, goal, acceptance checks, and scope), then run `master.py brief-check t1-login-page`.
2. Start a worker in your host using that filled brief.
3. Review open questions with `master.py q-list` or in the dashboard, and record the answer with `master.py q-answer 1 "Use /reset-password"`.
4. Inspect the changed files and run your project tests before recording success.

**Close the task and check usage.**

```sh
python3 -I session-master-kit/master.py agent-done t1-login-page --task 1 --result good
python3 -I session-master-kit/master.py t-done 1 "Login page added and tests pass"
python3 -I session-master-kit/master.py report --weekly --by task
```

## What you get

| | | |
|---|---|---|
| **One master lock**<br>One session coordinates at a time. Older sessions report through a shared inbox. | **Tasks and questions**<br>Numbered `T<n>` and `Q<n>` threads with history, stored in project files. | **Written briefs**<br>Templates include project rules, work folder, and status file. Workers return short reports. |
| **Local search indexes**<br>Look up a doc section or code symbol in SQLite instead of reading whole files. | **Token accounting**<br>Tracks tokens, time, and estimated cost per task, agent, model, and provider. | **Handover support**<br>Handover files and inbox messages survive restarts and context resets. |
| **Parallel working copies**<br>Isolate agents in separate copies, merge in order, and test after each merge. | **Quota checks**<br>Uses cached allowance data to warn when low or suggest another provider. | [**Plugins**](INSTRUCTIONS.md#plugins)<br>Extend commands, observers, and checks in `session-master-kit/plugins/`. |

**Joint reviews.** Finished changes can be joined on one copy, tested together and reviewed together instead of one by one. The reviewer checks how the changes work with each other and plants faults in each change to see whether its tests catch them. Use `batch add JOB`, `batch run N` and `batch review N`; the review step needs the setting `batch.review` ([commands](INSTRUCTIONS.md#commands)).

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

A task stays open until the master closes it. The optional [progress plugin](examples/plugins/task_progress.py) adds the sub-states inside the box.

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

1. Log a request with `t-add`.
2. Prepare a brief with `brief` (and an isolated copy with `--copy` if needed).
3. Launch the worker in your host, and answer questions raised along the way.
4. The worker ends with a six-line report and `STATUS: DONE`, or `STATUS: HANDOFF` if context runs short.
5. Review the changes, merge any copy with `merge-copies`, run tests, and close the task with `t-done`.
6. Check the timeline with `t-trace` and update `docs/handover.md` for the next session.

## What happens on handoff

- **Master ownership.** `claim NAME` writes a lock tied to the host process PID, its start time, and a monotonically increasing token so stale sessions are refused by master-only commands. If process visibility is blocked, `who` reports `UNKNOWN` (exit 4) and leaves the existing lock untouched.
- **Project hooks.** On claim or reclaim, SMK installs the incoming provider’s hooks and refreshes existing hook files for other supported hosts. Check the `master-hooks` inbox notice for changes or failures. Run `master.py hook-status` to compare installed hooks with the templates.
- **Session restart and compaction.** When a configured `session-hook` or `prompt-hook` is active, it can reclaim ownership for the same session and provider once the previous process is confirmed dead. Compaction support varies by host. On other hosts, run `claim NAME` manually.
- **Worker continuation.** After a worker stops with `STATUS: HANDOFF`, run `master.py brief JOB --continue` to create a follow-up brief sharing the same status file, work folder, copy, and task links.
- **Inbox and handover notes.** Messages posted with `post` survive crashes and master switches. Keep `docs/handover.md` short (default limits 60 lines and 5,000 characters), because `claim` warns when it grows stale or oversized.

See [Master lock, inbox and handover](INSTRUCTIONS.md#master-lock-inbox-and-handover) and [Context limits and compaction](INSTRUCTIONS.md#context-limits-and-compaction).

## Dashboard

```sh
python3 -I session-master-kit/dashboard.py
```

Open the printed URL (default [http://localhost:8765](http://localhost:8765)). The page refreshes automatically and saves layout and theme preferences in the browser.

<img src="docs/dashboard-tasks.png" alt="Dashboard: open questions beside open tasks with status, importance, model, progress and tokens" width="100%">

<p align="center"><sub>Questions and open tasks, shown with demo data.</sub></p>

- **Inspect** open work with `status-all`, `t-list`, `t-trace N`, and `report`, or in the dashboard alongside context size, hourly tokens and cost.
- **Review a task** by opening its current details, then expand **History** for the sequence of changes.
- **Check the ledger** in the **Ledger** panel. Review revision counts, snapshot activity, and lock timings, or open the active JSONL file in a new tab.
- The **SQLite** panel leaves out the ledger databases (`.smk/db/<id>.sqlite` of the home, the index of the project ledger that the dashboard and question writers read; the JSONL file stays the source).
- **Suggest similar document consolidations** in the **Task Loop** panel is on by default and works while **Semantic search for docs** (off by default) is on. The task loop compares cached local document embeddings daily and sends up to five unseen groups of similar documents to the master’s inbox. Review each match and remove only verified duplicates, preserving unique guidance. The scan never edits documents.
- For a false positive, the master can run `master.py doc-exclude docs/a.md docs/b.md`. Future scans keep these paths out of the same group. Both documents can still match other guides. Use `master.py doc-exclude --undo docs/a.md docs/b.md` to restore the comparison.
- Choose **Run consolidation check now** in the **SQLite** panel to check cached embeddings once without waiting for the daily scan. Matches reach the inbox like scheduled ones, and daily settings stay unchanged.
- Open **SQLite → Consolidation history** to see completed consolidations, newest first. Each entry identifies the master, task, time, document kept, sources of duplicate material and result.
- **Rebuild embeddings** with **Force rebuild embeddings** in the **SQLite** panel (under **Search and maintenance**) to regenerate vectors with the local model. The progress bar tracks Questions first, including archived conversations, then Docs. Search settings stay unchanged.
- **See native agents** in **Context** and with `status-all`. Native agents on Codex, Claude and Antigravity are matched to their registered jobs, so each agent is counted once.
- **Ask and answer** via numbered threads. The master asks with `q-add`, you ask in the dashboard, `q-list` shows pending items, and `q-reply` or `q-reopen` continue the same thread.
- **Edit and automate** tasks, priorities, answers, model tiers, and quota settings in the UI, or read the same data via `dashboard.py --json` and the [REST API](DASHBOARD-API.md).

More in the [dashboard guide](INSTRUCTIONS.md#dashboard).

## Measured savings

<table>
<tr>
<td align="center" width="33%"><h3>33.3 %</h3>fewer input tokens per sub-agent<br><sub>15,614k → 10,410k on average<br>537 and 342 agents</sub></td>
<td align="center" width="33%"><h3>95.8 %</h3>fewer tokens to find a rule in the documents<br><sub>500k → 21k for 20 lookups<br>19 of 20 found</sub></td>
<td align="center" width="33%"><h3>61.1 %</h3>fewer tokens to find code<br><sub>18k → 7k for 20 lookups<br>20 of 20 found</sub></td>
</tr>
</table>

Measured on one multi-module project comparing sub-agents before and after the token rules of version 9.1.0, document search against whole files, and code search against `grep`. Cache reads are included. Your numbers depend on your workload. See the [full report](https://github.com/lsliwko/session-master-kit/blob/v10.2.0/README.md#measured-token-savings), or measure your own project with the [benchmark scripts](benchmark/README.md).

## Supported agents

Different providers share one master lock, ledger, and inbox. The kit detects the active host automatically, and `SESSION_MASTER_PROVIDER` overrides it.

On first install, an unconfigured project enables Claude Code, Codex and Ollama. Delegating work can send briefs and project content to another provider. Review [Providers](INSTRUCTIONS.md#providers-and-quotas) before delegating. If you use another host, enable it there or choose **Settings → Master provider only** to keep delegation with the current host. The kit warns when a provider has 5% of its quota left and skips it at 2%. Upgrades preserve your choices.

In **Providers**, open **Model tiers** for a provider to choose how its agents start. Codex starts fresh native agents by default, Claude Code starts separate processes and the other providers use Auto. A native mode the host does not support falls back to a separate process.

| Agent | Hook template in `session-master-kit/templates/` | Target settings file |
|---|---|---|
| **Claude Code** | `hooks.claude.example.json`, `hooks.claude.windows.example.json` | `.claude/settings.json` |
| **OpenAI Codex** | `hooks.codex.example.json` | `.codex/hooks.json` |
| **Antigravity** (`agy`) | `hooks.antigravity.example.json` | `.agents/hooks.json` |
| **Cursor** | `hooks.cursor.example.json` | `.cursor/hooks.json` |
| **Devin Local in Devin Desktop** | `hooks.devin-desktop.example.json` | `.devin/hooks.v1.json` |
| **Windsurf / Cascade** | `hooks.windsurf.example.json` | `.windsurf/hooks.json` |
| **GitHub Copilot CLI** | `hooks.copilot.example.json` | `.github/hooks/session-master.json` |
| **Kimi Code**, **Cline / Roo Code**, **OpenCode**, **Kiro / Amazon Q**, **Aider**, **Ollama** | None (CLI workflow) | |

For Gemini models install Antigravity CLI, program `agy` (macOS: `brew install --cask antigravity-cli`).

Setup (`installer.py setup`) configures project hooks for hosts with templates. Features such as enforcement checks, context banners, and compaction recovery depend on the hook events each host exposes, and CLI-only hosts run `master.py` directly. Measurement depends on the transcripts or local databases each host writes. `install` creates `handover-session-master` takeover skills (in Aider, load `.aider/handover-session-master.md` with `/read`). See [Hooks](INSTRUCTIONS.md#hooks) and [Providers and quotas](INSTRUCTIONS.md#providers-and-quotas).

**Model tiers.** A brief requests a tier and picks the configured model. Default work uses `mid`, while `top` and `deep` require a written reason.

| Tier | Intended use | Claude | Gemini | GPT |
|---|---|---|---|---|
| `light` | Scans and mechanical lookups | haiku | gemini-helium-low | gpt-6-luna |
| `mid` | Default coding and review | sonnet | gemini-helium-high | gpt-6.2-sol |
| `top` | Master session and complex coding | opus | gemini-4-neon-high | gpt-6.3-astra |
| `deep` | Architecture and design | fable | gemini-4-carbon-high | gpt-6.3-astra |

**Delegation.** `brief JOB --copy` isolates work in a separate copy, and `merge-copies` integrates changes in order. `models` summarizes verdicts recorded with `agent-done --result`, and `results JOB` lists saved outputs. See [briefs](INSTRUCTIONS.md#briefs), [agent results](INSTRUCTIONS.md#agent-results), [saved job results](INSTRUCTIONS.md#saved-job-results), and [parallel working copies](INSTRUCTIONS.md#parallel-working-copies).

## Commands worth knowing

Run each as `python3 -I session-master-kit/master.py COMMAND`. Use `help COMMAND` for flags and examples.

| Command | Purpose |
|---|---|
| `claim NAME` | Claim the master role and show open items and inbox summary |
| `status-all` | Show agents needing attention, blocked tasks, and unhandled answers |
| `workflow [RUN N]` | List workflow runs and name the task of one |
| `t-add`, `t-amend`, `t-done`, `t-list` | Create, extend, close, and list tasks |
| `q-add`, `q-list`, `q-answer`, `q-reply`, `q-reopen` | Open, list, answer, and continue numbered question threads |
| `q-merge`, `q-split`, `q-similar` | Merge questions of one project, split one, find similar ones |
| `brief JOB --task N` | Write a brief template and register its `tN-` agent name |
| `agent-done AGENT --result good` | Close an agent run and record a verdict |
| `copy JOB`, `merge-copies JOB...` | [Parallel working copies](INSTRUCTIONS.md#parallel-working-copies) and three-way merge |
| `next show`, `merge-check TREE PATCH...` | The next version that finished patches are joined to, and a check of joined patches for lost lines |
| `batch add JOB`, `batch run N`, `batch install N` | Finished changes of a project are [joined, tested and reviewed together](INSTRUCTIONS.md#commands) |
| `t-trace N`, `t-history N` | Print task events, agents, decisions, and token usage |
| `post`, `inbox` | Send and read durable messages across sessions and providers |
| `report --weekly --by model`, `t-tokens` | Summarize tokens, duration, and estimated cost |
| `daily-check`, `disk-use`, `outside`, `exclude-check` | Where time and tokens went, disk use of work files, files outside `.smk`, and whether backup and indexes skip `.smk` |
| `context-tune` | Recommend [context limits](INSTRUCTIONS.md#context-limits-and-compaction) for master and sub-agents from recorded sessions |
| `helper status` | Check the [optional local model](INSTRUCTIONS.md#helper-llm-optional-local-model) via `master.py helper status` |

Full list in the [command reference](INSTRUCTIONS.md#command-reference). [General tools](session-master-kit/tools/README.md) (command log, moving files, disk clones, keep-awake, CI logs) come with every install.

## Extend it

Place a Python file in `session-master-kit/plugins/` to add commands, observe events, or block actions. Validate with `master.py plugins --check`. Ready-to-copy examples live in [`examples/plugins/`](examples/plugins/) (`task_progress`, `master_notes`, `rag_index`). With `master_notes`, the verified master appends fixes and improvement notes to the append-only `docs/master-improvement-ledger.jsonl`. Guide in [PLUGINS.md](PLUGINS.md).

For periodic work, register `api.on("loop_tick", callback, interval_seconds=300)` with [plugin API 11](PLUGINS.md#53-periodic-plugin-work). Each callback needs an interval. The dashboard's **Task Loop** panel shows who supplied each row (`user`, `system` or `plugin: <name>`) and lets you change callback intervals or disable individual callbacks.

## Data, privacy, and limits

- **Kit data vs model providers.** Project documents (such as `docs/ledger.jsonl`) and briefs live in the project folder, while runtime state lives under `~/.cache/claude-master/<project>/` by default. The kit sends no telemetry. Your coding host and model providers apply their own data policies when you send prompts through them.
- **Dashboard network access.** The dashboard listens on `127.0.0.1` only and refuses foreign `Host` or `Origin` headers. The page loads libraries from a public CDN. The server checks GitHub’s public `main/VERSION` file and caches successful checks for an hour.
- **Providers and updates.** [Quota refreshes](INSTRUCTIONS.md#providers-and-quotas) can contact providers through signed-in CLIs or APIs, including OpenRouter. The helper LLM can send prompts to its configured backend, including a remote Ollama host. Questions and hybrid docs search use only local Ollama models over loopback for embeddings. [`kit_cli.py update`](INSTRUCTIONS.md#kit-checkout-commands) downloads kit updates.
- **Enforcement and trust.** Written rules rely on model compliance. Hooks guard only protected paths, `master_only_commands`, and brief references, and unusual commands can slip past pattern checks. Plugins run inside `master.py` without sandboxing.
- **Lifecycle and OS limits.** Archiving a session leaves its process and tab open, and newly merged hooks may require restarting the host session. Process inspection and shell defaults vary across macOS, Linux, and Windows. See [Known limits](INSTRUCTIONS.md#known-limits).

## Engineering

- **Standard library only.** Zero runtime package dependencies and no reliance on Git or Node.js.
- **Append-only ledger.** Tasks and questions append to a JSONL ledger, and Markdown files are generated views of it.
- **Atomic state writes.** JSON files replace atomically under file locks, and damaged records are preserved rather than silently overwritten.
- **Modular providers.** One module per host under `session-master-kit/smk/providers/` ([how to add a provider](INSTRUCTIONS.md#how-to-add-a-provider)).
- **Tested updates.** Upgrades test new files in a temporary project and roll back on failure.
- **CI and test packs.** Smoke, default, and integration packs live in `tests/`. GitHub Actions runs smoke checks on Ubuntu (Python 3.12 and 3.15) and Windows (Python 3.12), plus optional `macos-smoke.yml` (Python 3.12). See [test suites](INSTRUCTIONS.md#test-suites).

## Requirements

macOS, Linux, or Windows 10/11 with Python 3.12 or newer and at least one supported agent. On Windows, use `python` or `py -3`. When `python3` is older (macOS `/usr/bin/python3` is 3.9), kit commands and hooks start again with an installed Python 3.12+; older kit versions also ran on 3.8. Full notes in [Python version](INSTRUCTIONS.md#python-version) and [Known limits](INSTRUCTIONS.md#known-limits).

<details>
<summary><b>Repository layout</b></summary>

<br>

| Path | Content |
|---|---|
| `session-master-kit/` | Folder installed into target projects |
| `session-master-kit/master.py`, `dashboard.py` | [Command dispatch](ARCHITECTURE.md#how-a-command-runs) and [dashboard server](ARCHITECTURE.md#dashboard) |
| `session-master-kit/smk/` | [Package layout](ARCHITECTURE.md#layers) |
| `session-master-kit/smk/providers/`, `templates/` | Host integrations and rule, brief, handover, and hook templates |
| `examples/`, `benchmark/`, `tests/` | Example plugins and hooks, benchmark scripts, and test suites |

</details>

## Documentation and licence

[**INSTRUCTIONS.md**](INSTRUCTIONS.md) full manual · [**ARCHITECTURE.md**](ARCHITECTURE.md) code structure · [**PLUGINS.md**](PLUGINS.md) plugin guide · [**DASHBOARD-API.md**](DASHBOARD-API.md) REST API · [**CHANGELOG.md**](CHANGELOG.md) releases · [**benchmark/README.md**](benchmark/README.md) benchmarks · Licence [MIT](LICENSE)
