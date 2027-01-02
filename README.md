<div align="center">

<img src="docs/banner.svg" alt="Session Master Kit: one master session, many coding agents, one shared plan, mixed providers" width="100%">

[![tests](https://github.com/lsliwko/session-master-kit/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/lsliwko/session-master-kit/actions/workflows/tests.yml)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776ab)
![Dependencies: none](https://img.shields.io/badge/dependencies-none-16a34a)
![Platforms: macOS, Linux, Windows](https://img.shields.io/badge/platforms-macOS%20%7C%20Linux%20%7C%20Windows-64748b)
[![Licence: MIT](https://img.shields.io/badge/licence-MIT-4f46e5)](LICENSE)

**Version 15.20.0** · [Technical Report (arXiv)](https://arxiv.org/abs/2612.39690) · [Features](#features) · [Quick start](#quick-start) · [How it works](#how-it-works) · [Results](#measured-results) · [Manual](INSTRUCTIONS.md)

</div>

Zero-dependency orchestrator for multi-agent coding with Claude Code, Codex, Gemini, Cursor, Copilot and Ollama. Runs your local CLIs on subscription allowances, not paid API calls. Master-session lock, agent registry, task/question ledger, local code/doc search, token/cost dashboard, project rules via hooks. macOS, Linux, Windows. Python 3.12+

<img src="docs/dashboard-overview.png" alt="Dashboard: open questions, open tasks, context window with sub-agents, and token usage" width="100%">

<p align="center"><sub>demo data</sub></p>

## Features

- **Subscription allowances first.** Agents run through your installed command-line tools, such as Claude Code or Codex, and use your subscription allowance instead of paid API calls. For heavy use this is the main cost saver.
- **Workload orchestration.** Give each agent a written brief, project rules and a separate working copy.
- **Joint reviews.** Combine changes in a shared copy and test how they work together.
- **Decision tracking.** Link a task to a question and hold it until you answer, on the dashboard or in chat.
- **Session handover.** Pass the next session a handover note, unread messages and unfinished jobs.
- **Hybrid search.** Find documents and past questions by keyword or by meaning, and code by symbol. Indexes are local (SQLite). Semantic matches use an optional local model.
- **Usage tracking.** Compare tokens, time and estimated cost across tasks and models.

## Quick start

Ask your agent to install from [https://github.com/lsliwko/session-master-kit](https://github.com/lsliwko/session-master-kit)

To set up the kit yourself, use Python 3.12 or later on macOS, Linux or Windows and a supported coding agent. If you download the [source ZIP](https://github.com/lsliwko/session-master-kit/archive/refs/heads/main.zip), extract it and run the setup command below from the extracted folder. To set up [Copilot CLI on Windows](INSTRUCTIONS.md#copilot-cli-on-windows-without-admin-rights), run `py -3 -I session-master-kit/installer.py setup "PROJECT" --provider copilot` in Command Prompt. Replace `PROJECT` with the path to your project.

Start outside your project. Replace `/path/to/project` with the path to an existing project you trust. Hooks can run its code.

```sh
git clone https://github.com/lsliwko/session-master-kit.git
cd session-master-kit
python3 -I session-master-kit/installer.py setup /path/to/project
```

On Windows, use `py -3` in place of `python3`. If `py` is unavailable, use `python` for either setup command. Setup lists the files and hook settings it would change. Review the preview before you approve. Pressing Enter cancels.

When you first install the kit in a project with a `docs/` folder, [Docs first](INSTRUCTIONS.md#docs-first) requires agents you delegate to in Copilot to use `doc-search.py` or `code-search.py`, or read a guide from `docs/` in the shell, before their first code edit.

Open the target project in your coding agent. Add your constraints to `docs/hard-rules.md` and copy the [project rules](INSTRUCTIONS.md#project-rules-to-paste) into `AGENTS.md` or `CLAUDE.md`. Ask the agent to follow the [session start steps](INSTRUCTIONS.md#session-start) and run `python3 -I session-master-kit/dashboard.py`. Open the local address it prints.

## How it works

```mermaid
flowchart LR
    You([You]) <-->|requests, decisions| M[Master session]
    M -->|briefs| A[Agents]
    A -->|reports| M
    M <-->|tasks, questions, handover| S[(Project files)]
    A -.->|search| I[(Local indexes)]
    S --> D[Dashboard]
```

Suppose you want to add CSV export to a report.

1. **Plan.** The coordinating session, called the master, claims the project and records the request. It prepares separate briefs for the exporter and its tests.
2. **Decide.** An agent asks whether to include hidden columns. The master puts the question on the dashboard. Your answer stays with the task so both agents can use it.
3. **Review.** The master reviews both changes, combines the copies with `merge-copies`, checks the test results and closes the task. The task history keeps the decision and the result.

## Measured results

| Input tokens | Before | After | Saved |
|---|---:|---:|---:|
| Average per sub-agent, before and after the kit's token rules | 15.6 M | 10.4 M | 33 % |
| 20 lookups in the documents, whole files and `doc-search.py` | 500k | 21k | 96 % |
| 20 lookups in the code, `grep` and `code-search.py` | 18k | 7k | 61 % |

Measured on one large project, with 537 agents before version 9.1.0 and 342 after, cache reads included. Document search found 19 of 20 rules, code search 20 of 20 places ([full table](https://github.com/lsliwko/session-master-kit/blob/v10.2.0/README.md#measured-token-savings)).

In one measured week the master session used about 13 % of the new tokens, or 21 % with cache reads. Sub-agents used the rest.

Use the [benchmark scripts](benchmark/README.md) to measure token use on your own workload.

## Supported agents

| Integration | Hosts |
|---|---|
| [Run agents and review changes through the kit](INSTRUCTIONS.md#foreground-agent-jobs) | Claude Code, OpenAI Codex, Antigravity, Kimi Code, GitHub Copilot CLI ([enable in Providers](INSTRUCTIONS.md#github-copilot-cli)) |
| Project hooks | Claude Code, OpenAI Codex, Antigravity, Cursor, Devin Local in Devin Desktop, Windsurf, GitHub Copilot CLI ([Windows setup](INSTRUCTIONS.md#copilot-cli-on-windows-without-admin-rights)) |
| Command line | Aider, Cline / Roo Code, Kimi Code, Kiro / Amazon Q, Ollama, OpenCode |

[Adapters](session-master-kit/smk/providers/) read the session data each host provides. Available usage figures and [hook events](INSTRUCTIONS.md#hooks) vary by host.

## Privacy and limits

The kit stores task history and briefs on disk. Delegation can send code and instructions to other providers. On an unconfigured first install, setup enables Claude Code, Codex and Ollama. It also enables Antigravity when it configures its hooks. Check [provider settings](INSTRUCTIONS.md#providers-and-quotas) before starting agents. Choose **Master provider only** to limit delegation to the current provider.

The dashboard listens on loopback. It loads browser libraries from a CDN and checks GitHub for updates. If GitHub CLI (`gh`) is available, the kit uses it to check whether a repository on GitHub is archived when you view **Projects** or use `master.py git-commit`. Quota checks and the optional helper model may contact external services. Hooks cover selected actions. Plugins run with your permissions.

## Stop and recover

Use this when you need to stop the kit and its jobs at once. From the folder where you installed the kit, run the three commands for your system one at a time.

```text
macOS or Linux
sh session-master-kit/emergency.sh stop
sh session-master-kit/emergency.sh check
sh session-master-kit/emergency.sh resume

Windows Command Prompt
session-master-kit\emergency.cmd stop
session-master-kit\emergency.cmd check
session-master-kit\emergency.cmd resume
```

Waiting jobs stay on hold after `resume`. The kit tries to stop its running agents and jobs and reports any stops it cannot confirm. Review interrupted work before restarting it.

If `check` shows red, fix the problems and check again before you run `resume`. For a quiet takeover while stopped, follow the [emergency handover instructions](INSTRUCTIONS.md#job-queue-for-several-machines).

[Emergency cleanup](EMERGENCY.md) · [Job queue recovery](INSTRUCTIONS.md#job-queue-for-several-machines)

## Further reading

- [Installation](INSTRUCTIONS.md#install-into-a-project) covers unattended setup with `master.py install`.
- [Usage reports](INSTRUCTIONS.md#command-reference) cover `master.py report`, manual token entries with `t-tokens` and context recommendations with `context-tune`.
- [The local model guide](INSTRUCTIONS.md#helper-llm-optional-local-model) explains how to check availability with `master.py helper status`.
- [Plugins](INSTRUCTIONS.md#plugins) live in `session-master-kit/plugins/`. Check them with `master.py plugins --check`. The [master notes example](examples/plugins/master_notes.py) records improvements in `master-improvement-ledger.jsonl`.

[Manual](INSTRUCTIONS.md) · [Plugin guide](PLUGINS.md) · [Dashboard API](DASHBOARD-API.md) · [Changelog](CHANGELOG.md) · [MIT licence](LICENSE)
