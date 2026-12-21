# Session Master Kit manual

This manual describes the current version of Session Master Kit: installation, daily commands, project rules, hooks, context handling, search, plugins, providers, the dashboard and the tests. For a first project, follow [Install into a project](#install-into-a-project) and then [Quick start](#quick-start). Use the other sections as reference. Plugin development is in [PLUGINS.md](PLUGINS.md), the dashboard REST API in [DASHBOARD-API.md](DASHBOARD-API.md) and the code layout in [ARCHITECTURE.md](ARCHITECTURE.md).

## Contents

1. [Overview](#overview)
2. [Interactive setup and CLI](#interactive-setup-and-cli)
3. [Install into a project](#install-into-a-project)
4. [Quick start](#quick-start)
5. [Command reference](#command-reference)
6. [Project rules to paste](#project-rules-to-paste)
7. [Tasks and questions](#tasks-and-questions)
8. [Agents, briefs and registry](#agents-briefs-and-registry)
9. [Several projects in one local kit](#several-projects-in-one-local-kit)
10. [Guard Git writes at home](#guard-git-writes-at-home)
11. [Parallel working copies](#parallel-working-copies)
12. [Master lock, inbox and handover](#master-lock-inbox-and-handover)
    - [Services of the master](#services-of-the-master)
    - [Several projects on one machine](#several-projects-on-one-machine)
13. [Context limits and compaction](#context-limits-and-compaction)
14. [Tokens and reports](#tokens-and-reports)
15. [Search](#search)
16. [Hooks](#hooks)
17. [Plugins](#plugins)
18. [Providers and quotas](#providers-and-quotas)
19. [Foreground agent jobs](#foreground-agent-jobs)
20. [Helper LLM (optional local model)](#helper-llm-optional-local-model)
21. [Task loop and lease locks](#task-loop-and-lease-locks)
22. [Dashboard](#dashboard)
23. [Tests and development](#tests-and-development)
24. [Known limits](#known-limits)

## Overview

Long sessions get expensive. Either the host compacts the context and the same session stays master ([Compacting at the hard limit](#compacting-at-the-hard-limit-main_contextauto_compact)), or a new session starts whenever the context gets large and the old one stays open until its background agents finish. In the second case, without rules, two sessions act at once: duplicated work, clashing builds, two rewrites of the handover, lost reports. Session Master Kit makes the newest session the **master**. Older sessions finish their own work, report to the master and go idle.

**Requirements:** Python 3.8+ (standard library only) and the programs of the OS base install (`ps`, `lsof`, `tasklist`/`taskkill`, `caffeinate`, `systemd-inhibit`, `bash`/`sh`). The kit needs no git, pip packages, node, curl or docker. It runs on macOS, Linux and Windows. OS-specific code is in `session-master-kit/smk/base/platform_compat.py` and `platform_optimise.py`.

**Hosts:** 12 providers (Claude Code, Gemini CLI / Antigravity, GPT / Codex, Cursor, Devin Desktop / Windsurf, Cline / Roo Code, OpenCode, Aider, GitHub Copilot CLI, Kiro / Amazon Q, Kimi Code, Ollama / local). Cross-session messages between sessions on one machine need the host's agent-messaging calls (Claude Code: `ListAgents` / `SendMessage`).

**Version numbers** (file `VERSION`, `master.py version`): MAJOR.MINOR.PATCH. MAJOR = breaking change (state formats, removed commands, hook configuration). MINOR = backward-compatible features. PATCH = fixes and documentation.

**What the kit provides:**

- A master lock with a durable inbox, a process and agent registry, and hook-enforced master-only writes.
- Numbered questions and tasks in an append-only ledger, with tokens, time and spend per task.
- Agent briefs from a template, a hard-rules file every agent must read, and a fixed 6-line report.
- Parallel working copies with an ordered 3-way merge.
- Context limits per model, compaction at the hard limit and a pre-compaction guard.
- Token statistics, section search for docs, symbol search for code and a duplicate-read guard.
- A plugin system, a quota check per provider, an optional helper LLM and a live dashboard.

**Option names:** `--board` (in `q-add` and `brief`) is an optional label for the work area a question or job is about, and `--where` its location. Use them for any named area (a module, a page, a file and line) or leave them out. In the `busy` rules, `"game": true` marks a real running application the user is looking at, as opposed to a script that launches one.

## Interactive setup and CLI

Run setup only in a trusted project. From a checkout:

```sh
python3 -I session-master-kit/installer.py setup /path/to/project
```

With the packaged CLI, run the same operation from the target directory:

```sh
pipx install /path/to/session-master-kit
smk setup . --dry-run
smk setup . --provider claude --provider codex
smk install PROJECT --dry-run
smk version
smk dashboard
```

For a temporary environment use `uvx --from /path/to/session-master-kit smk setup .`. Once the package is published, `pipx install session-master-kit` and `uvx session-master-kit setup .` resolve it from a package index. Both console commands (`smk`, and the entry point of the wheel) use the same code; `smk --version` shows the packaged version. Inside a trusted project, `smk version` and the other master commands use the nearest installed `session-master-kit/master.py` up to the repository root. Setup and install use the packaged files. The wheel has no runtime dependencies. Build it from a clean checkout with `python3 -m pip wheel --no-deps .`.

Setup detects candidate hosts from local CLI names and configuration directories. Review the listed paths before answering yes. The default answer for setup is no. A later master claim [installs and refreshes project hooks](#hooks) automatically, even if you skipped setup. `--dry-run` previews without writing and `--yes` approves the listed actions. Repeat `--provider` to replace detection with explicit choices among `claude`, `codex`, `gemini-cli`, `antigravity`, `cursor`, `windsurf`, `devin-desktop` and `copilot`. For [search registration](#mcp-server), `smk setup --mcp` also accepts `opencode`, `kiro`, `cline` and `roo`. Before the list of changes, setup prints the resolved `State folder`, `Inbox` and `Copies` folders of the project (nothing is created). `python3 -I examples/tour.py` shows a task history from invented events, rendered like `t-trace`, without touching any folder.

The installer writes project-local hooks only. It preserves unrelated settings and existing options for matching commands. It refuses malformed JSON, conflicting template versions and linked settings paths. An existing file is backed up beside the original with a `.bak` suffix (a timestamp is added if needed). Keep backups private. To undo a merge, restore the backup or remove only the newly added entries. Review hooks in the host before trusting them. Setup leaves host trust and global configuration untouched.

`installer.py --drift TARGET` (also `smk --drift TARGET`) lists the files that differ between this kit and an installed copy. `plugins/`, `briefs/`, `.state/` and `session-master-config.json` are excluded. Exit 0 means identical.

### Root-folder scripts

The kit checkout has `tasks-add`, `tasks-list`, `dashboard` and `update` scripts, each as `.sh` and `.bat`. They call `session-master-kit/kit_cli.py`. `--dir PROJECT` names the project the kit is installed in (default: `$SESSION_MASTER_PROJECT_DIR`, else the current directory).

| Script | Arguments | Action |
|---|---|---|
| `tasks-add` | `[--dir PROJECT] [--project LABEL] --title TITLE [--source S] [TEXT ...]` | Runs `master.py t-add` in PROJECT. With no explicit label, it uses the configured project default or stores `(master decides)` and posts an inbox notice. |
| `tasks-list` | `[--dir PROJECT] [--project LABEL] [--all] [--full \| --flat] [--paused] [--only-provider PROVIDER]` | runs `master.py t-list` in PROJECT: the current tasks; `--all` adds the closed ones |
| `dashboard` | `[--dir PROJECT] [--port N] [--stop] [--foreground]` | starts the dashboard detached on the last port used or the first free port from 8765 (`--port N` binds exactly N) and prints the URL. A dashboard of this project that already runs is announced. `--stop` ends the recorded dashboard of this project |
| `update` | `[--dir PROJECT] [--sha256 HEX] [--no-pull] [--dry-run] [--no-self-test]` | downloads the newest kit archive from GitHub (or `$SESSION_MASTER_UPDATE_URL`) and runs its installer. `--no-pull` uses the checkout. |

Use a trusted update source. The downloaded installer runs with your permissions. To verify the archive before extraction, pass an independently obtained SHA-256 digest as 64 hexadecimal digits with `--sha256` or `SESSION_MASTER_UPDATE_SHA256`. The option takes precedence. A downloaded `--dry-run` stops after archive validation and extraction. Use `--no-pull --dry-run` for the local installer's file preview. Limits are 32 MiB downloaded, 4096 members, 16 MiB per file and 128 MiB expanded.

## Install into a project

**Preview first.** Run `python3 -I <kit checkout>/session-master-kit/master.py install <project> --dry-run`. Review the file list, any planned ledger conversion, local ignore rules and optional hook entries. For upgrades the preview shows the proposed notes path, new blocking hook requirements and up to four release highlights without writing the file.

Omit `--dry-run` to apply the file changes immediately. `install` runs without prompting and merges compaction hooks into existing Gemini CLI and Antigravity settings. For an interactive preview that includes merging hooks, use `installer.py setup <project>`.

**Review project plugin drift.** The preview compares current project files with the checkout's examples and lists absent optional examples. `claim` uses the example hashes saved by the last successful install and reports missing plugins only when configured or recorded as installed. Both skip exact matches and report local files, edits and outdated copies. An outdated file matches an earlier example. An unknown baseline calls for manual comparison. **Save any local edits to `session-master-kit/plugins/task_progress.py` before upgrading.** When this plugin is enabled at its standard path, the installer replaces a differing file with the shipped version, including when you edited it. The dry run previews the replacement. Installation warns before and after replacing the file and keeps no backup after success. Reapply any needed customizations to the updated plugin.

**Legacy progress cleanup.** After a successful install, including a repeat install on version 2, the installer checks `plugins/task_progress/task_progress.db` in the project's state folder. It replays the active ledger and sealed history and compares the original progress updates, corrections, saved state and task priorities with the database. Later ledger updates can remain in place. The installer removes only a verified database. It reports why it kept a busy, inaccessible, customized or unverified database. Stop older writers and resolve any reported differences before retrying the install. A dry run leaves the database untouched.

**Read the upgrade notes.** A successful upgrade saves `session-master-kit/UPGRADE-<from>-<to>.md` in the project. The guide covers releases after the installed version through the new version. It puts migration instructions and breaking changes first, followed by changes in release order. Expand **Added** to check new defaults and automatic actions. If the installer cannot find a matching changelog, the guide flags the gap. Check the checkout's `CHANGELOG.md` in that case. `--prune` preserves the notes. If the project has its own `docs/smk-upgrade-log.md`, the installer prints its location and leaves it unchanged.

1. Run `python3 -I <kit checkout>/session-master-kit/master.py install <project>` (`--dry-run` lists the files first). The kit goes into `<project>/session-master-kit/`, next to `docs/` and `tools/`: the scripts (`master.py`, `session-procs.py`, `session-procs.sh`, `agent-brief-hook.py`, `write-gate-hook.py`, ...), `VERSION`, `smk/`, `providers/`, `assets/` and `templates/`. This manual is copied into that folder too. The command also creates takeover skills for the supported providers in their project skill directories. Generated files carry a marker and are refreshed on every run; unmarked project files are kept, and a generated file the project deleted is not created again. `takeover_skills` in the configuration limits them to the listed providers. At the end the command lists the hook entries of the templates that the project's hook settings do not have, with the `setup` command that merges them. It also reports project plugin drift against `examples/plugins/` of the checkout, with a compare command for readable differing files (`installer.py --diff INSTALLED KIT`, unified diff, exit 1 = differs), and says what a running dashboard and task loop of the project do with the new code: from 11.1.0 both restart themselves after the kit files changed, older ones keep the old code until restarted (the command prints the restart commands; it never stops or starts a process). The same command from a newer kit upgrades an installed kit. `plugins/`, `briefs/` and `session-master-config.json` in that folder belong to the project. The installer replaces an enabled `plugins/task_progress.py` at its standard path even if locally edited. Review the plugin warning above. An upgrade removes unchanged retired files from the installation. It lists local edits to retired files and other files found only in the installation. `--prune` moves those files to `.state/pruned-<time>/`. An install empties the [compiled-code cache](#compiled-code-cache) of the target. Installing into the folder the command runs from is refused (exit 2).
2. Copy `session-master-kit/templates/hard-rules.md` to `docs/hard-rules.md` and fill it in.
3. For optional [configuration](#configuration), copy just the settings you want from the checkout's `session-master-config.json` into `session-master-kit/session-master-config.json`. Copying the whole JSON5 template activates every uncommented setting. As shipped, it sets the feedback folder to `.smk/feedback`, applies provider-specific context limits, enables the duplicate-read guard, excludes `generated/` from code search and adds example pricing for `my-model`.
4. Review the [hook templates](#hooks) in `session-master-kit/templates/`. Each successful master claim installs the incoming provider's available project hooks and refreshes existing supported project hook files without prompting. Check the `master-hooks` inbox post and `master.py hook-status`. Reload the host if needed.
5. Paste [Project rules to paste](#project-rules-to-paste) into the project's `AGENTS.md` or `CLAUDE.md`, and the [Session start](#session-start) lines into the project's start skill or handover instructions.
6. **Dashboard icon.** The first install looks for the project's own icon and saves it as `dashboard.favicon` in `session-master-kit/session-master-config.json`; the install output names the file (`--dry-run` shows the choice without saving). The search covers the project folder to depth 6 and at most 20,000 entries, in this order: files named `favicon.*`, then `apple-touch-icon`, `app-icon`, `icon` and `logo` (also with a size suffix), then other names containing `icon` or `logo`; for equal names the project root comes before `public`, `static`, `assets`, `docs`, `resources`, `app` and similar folders, and those before other folders. SVG, PNG and ICO files up to 256 KB are considered; a square picture of 32 to 512 px beats other sizes, and for equal names SVG beats PNG and PNG beats ICO. Hidden, dependency, build, cache and backup folders, the kit folder and links out of the project are skipped. When nothing is found or several candidates tie, nothing is saved and the output lists the candidates. An existing `dashboard.favicon` is never replaced, and upgrades do not search again. To choose another icon, set `dashboard: { favicon: "path/in/project.png" }` (png, ico or svg; relative to the project or absolute) and restart the dashboard; the browser may keep the old icon for up to a day. **Installing agent:** when the output says that no icon was found, look through the project yourself (README, web manifests, `package.json`, application resources), pick the picture the project uses as its icon and set `dashboard.favicon` to it; if there is none, leave the setting out.
7. Optional: project features as plugins in `session-master-kit/plugins/` (see [Plugins](#plugins)).

### Handover skill

Use `handover-session-master` on every provider. Codex, Cursor, Cline, Windsurf and Ollama hosts share one file at `.agents/skills/handover-session-master/SKILL.md`. Selecting any one of them creates that file. Kimi Code uses `.kimi-code/skills/handover-session-master/SKILL.md`. In Aider, use `/read .aider/handover-session-master.md` or start with `aider --read .aider/handover-session-master.md`.

`install` replaces older kit-generated handover files in the project and migrates existing generated home copies in place. It creates no home skills on a fresh setup. Only files bearing the kit marker are eligible for replacement or removal. Links, unmarked files and other files in the same directory stay in place. Preview the changes with `--dry-run`.

### Self-test and recovery

During an upgrade the installer temporarily saves the files it may replace in `kit-recovery-<id>/` in the project's state folder. A successful install or complete restoration removes this temporary copy. Existing `kit-previous-<id>/` backups from older releases stay in place. After the copy the installed files are tested in a temporary project: every module loads, `version`, `status`, `t-list` and `platform-check` exit with 0, and every hook command of the templates accepts a harmless event with a valid answer. The test uses no network, ends after 120 seconds at the latest, and does not touch the project, its ledger, lock or state; project plugins and the configuration file are not part of it. When a file cannot be copied (on Windows also: a file that stays in use) or a check fails, the previous version comes back file by file, files the install added are removed, the compiled-code cache is emptied, the result is compared, and the command names the failed check. After a failed first install the copied files are removed. An install that changes no file is not tested. `--no-self-test` skips the test. Exit codes: 0 done, 1 failed and the previous version is back, 2 usage error or another install is running, 3 the previous version could not be restored completely (the message lists the files to copy or delete by hand). While files are being replaced, `session-master-kit/.state/install.pending` has text in it: a running dashboard and task loop do not restart until it is gone. After a killed install it stays; run the install again.

### Project and state folder

A script in `<project>/session-master-kit/` uses `<project>`, whatever the working directory or `$CLAUDE_PROJECT_DIR`. Elsewhere (a kit checkout, a test copy) the project is `$SESSION_MASTER_PROJECT_DIR` (or a provider alias such as `$CLAUDE_PROJECT_DIR`), else the nearest folder with `.git` or `.claude`, else the working directory. `doc-search.py` and `code-search.py` follow the working directory, so worktrees share the main checkout's index.

State lives in `~/.cache/claude-master/<project folder name>/`. `claim` and `install` write the owner of that folder into it (`project.json`: `{"path": ...}`). When the folder already belongs to another existing project of the same name, the project uses `~/.cache/claude-master/<project id>/` instead; the project id is the folder name plus 8 hex digits of the SHA-256 of its real path (`app-1f2e3d4c`). A project that was moved takes its old folder over when the old path is gone and no master session runs in that folder. Two projects of the same name therefore have separate locks, inboxes and process lists, and existing state folders stay where they are. Override the folder with the config key `state_dir` (`~` and paths relative to the project work) or the environment variable `CLAUDE_MASTER_DIR` (also `SESSION_MASTER_DIR`; the environment wins); `claim` and `install` print a warning when such a folder belongs to another existing project, because both would share one lock and inbox. `SESSION_MASTER_STATE_ROOT` replaces only the root `~/.cache/claude-master` (tests, demo projects). A git worktree is a project of its own; `claim` in a worktree names the main checkout, which has its own lock and inbox. The state folder holds `master.json` (lock), `master-inbox.jsonl` and its `.cursor` (inbox), `procs.json` (process and agent registry), `session-stats.jsonl` and the files of the features below.

### Configuration

The file is `session-master-kit/session-master-config.json` (JSON5; the older names `session-master.json` and `session-master.example.json` and the location `.claude/` are still read). `.claude/` is read first, then `session-master-kit/`; keys of the later file replace the same keys of the earlier one. In each folder the first existing of the three names is used. Every key is optional. The main keys:

- `protected_files`: files only the master writes (default `docs/handover.md`, the questions file, the tasks file and `docs/ledger.jsonl`).
- `general_settings.ollama_embed_model` defaults to `qwen3-embedding:4b-q8_0` when omitted, including on upgrade. With Ollama enabled, the dashboard uses the installed model over loopback for Questions search and background indexing of questions and Markdown in `docs/`. The kit never downloads the model.
- **SQLite → Semantic search for docs** and **Semantic search for Questions** control each source independently. Both default to on (`general_settings.semantic_docs` and `general_settings.semantic_questions`). Each adds semantic matches when available. Keyword search is always on.
  - **Upgrading with Ollama enabled?** To keep keyword search only, set `ollama_embed_model` to `""` before upgrading. Saved settings under **Providers → Ollama → Questions and docs embedding model** override the file. A saved blank disables embeddings and a custom model stays selected.
  - **Changing models.** Choose **Save** to review the old and new model names. **Cancel** leaves the saved setting unchanged. After confirmation, the dashboard scans only the sources with semantic search enabled in the background when Ollama is enabled and the model is available locally. It reuses matching embeddings cached for that model and generates the rest. Clearing the field switches to keyword search only.
  - **Embedding cache upgrades.** Docs and Questions store unit vectors and normalize each query once. The dot product gives cosine similarity regardless of the model's output scale. The background indexer and Questions search convert older vectors on first use, which can slow that pass. Conversion uses the cached values and needs no model request or rebuild. Read-only Docs searches normalize older vectors in memory until the indexer saves them. Float32 rounding can change the order of near ties or move a score across a cutoff.
- `dashboard.favicon`: path of the dashboard's icon (png, ico or svg; relative to the project or absolute). The first install fills it from the project's own icon when it finds a clear one (step 6 of [Install into a project](#install-into-a-project)); the dashboard reads it at start, so restart it after a change. Default: the kit's icon.
- `master_only_commands`: regexes of Bash commands only the master may run (builds into a shared output folder, demos, deploys).
- `private_marker`: text that makes such a command acceptable for anyone (for example `BUILD_DIR=` for a session's own output folder).
- `hard_rules_file`: text every agent brief must contain (default `docs/hard-rules.md`). `brief_hook_exempt_types`: read-only agent types that need no brief rules.
- `brief_hook.require_stop_after`: require a nonempty `STOP AFTER:` line in code, test and full-rules briefs (default true). Set `brief_hook: { require_stop_after: false }` to disable this requirement. Other brief checks still apply.
- `tooling`: `busy` (rules for "a demo is open": `{"exe": "java|node|...", "regex": "...", "arg": N?, "game": true?, "scope": "machine"?}`; `exe` = basename of the program, `regex` searched in its arguments or only in argument N; a process of another project does not count, except for a rule with `"scope": "machine"`, meant for programs that load the whole machine; a process belongs to the project when its command line or working folder lies in the project, its state folder, `agent_cache_dir` or a working copy, and it counts when its working folder cannot be read, always so on Windows), `template` (brief template path, default `session-master-kit/templates/brief-template.md`), `briefs_dir` (default `session-master-kit/briefs`), `brief_write` (false = `brief` prints the skeleton and writes no file), `status_dir`, `questions_file`, `tasks_file`, `ledger_file`, `pitfalls` (lines added to every `brief`), `handover_template`, `agent_cache_dir`, `skip_dirs`, `max_load`, `max_heavy_agents`, `watchdog_minutes`, `watchdog_live_minutes`, `build_check`, `build_cmd`, `code_exts`, `close_show`, `close_scan_days`.
- `takeover_skills`: providers whose takeover skill `install` creates, for example `["claude", "gpt"]` (default: all at the first install, then only the files that are still there).
- `work_sweep`: `enabled` (default true), `interval_hours` (default 24) and `grace_hours` (default 24) of the [folder clean-up](#clean-up-of-finished-agents-folders).
- `system_optimisations`: `enabled` (default off), `disabled` (item names), `disk_warn_pct` (10) and `disk_warn_gb` (20) of the [system optimisations](#system-optimisations).
- `maintenance`: switches and limits of the [periodic maintenance](#periodic-maintenance).
- `machine`: `max_heavy_runs` (default 1), `max_agents` (default 0 = off) and `heavy_commands` (default none) of the [coordination of all projects on one machine](#several-projects-on-one-machine).
- `state_dir`, `messages`, `questions_head`, `tasks_head`: see below.
- `gate_dirs` and `gate_install_command`: the optional install gate (see [Install gate](#install-gate)); empty = off.
- `messages`: own wording, `{"KEY": "text with {fields}"}`. Keys: `blocked_protected` {file}, `blocked_master_only` {marker} (the "(allowed with ...)" suffix is added only to the default text), `blocked_rules`, `stop_hook`, `inbox_act` {n}, `older_session_close` {kit} {pid}, `elected` {kit}, `brief_fill`; `brief_hook_blocked` {rules} {template} in `agent-brief-hook.py`. `{kit}` is the kit folder relative to the project. A text with an unknown field falls back to the default.
- `questions_head` and `tasks_head`: head of a new questions or tasks view (an existing file keeps its own head).
- `handover`: `{"max_lines": 60, "max_chars": 5000}`; `claim` and `handover-age` print `HANDOVER TOO BIG` above either limit.
- `start_load`: `{"files": [...], "memory_index": "path", "token_chars": 4}`.
- `todo_file`: the user's TODO file read by `todo-open.py`.
- Further sections are described where they are used: `main_context`, `context_tuning`, `context_cap`, `precompact_guard`, `copies`, `plugins`, `helper_llm`, `code_search`, `doc_search`, `reread_guard`, `task_loop`, `provider_quotas`, `model_tiers`, `pricing`, `report`, `feedback_ledger`, `push_limit_per_day`, `task_categories`, `master_model`.

### Compiled-code cache

Every hook and command is a new Python process. `kit_loader.py` keeps the compiled code of the kit's modules and of the plugins in `session-master-kit/plugins/` in `session-master-kit/.state/pycache/`, so a start does not compile them again. The folder has its own `.gitignore` and can be deleted at any time; an install or update empties it.

- The source is read at every start and compared with the cache by a hash of its path and text, not by size or time: a changed file takes effect at the next start, also when its size and time are the same.
- A missing or damaged cache file, a read-only folder or a full disk means compiling as without a cache; no message is printed.
- Nothing is written next to a source file or into `plugins/`. Plugins in other folders and a kit installed as a Python package are not cached.
- `python3 -B` does not switch the cache off (the `/usr/bin/python3` of macOS always runs with it).

### Install gate

An optional gate makes one project script the only way to write into important output folders. `gate_install_command` (for example `tools/install.py`) checks that nothing is open or running, makes a backup, runs verification, checks provenance and logs the install. `write-gate-hook.py` blocks other writes into `gate_dirs` (Edit and Write paths and write-looking Bash commands), but only while the flag file exists: `<state dir>/install-gate.on` (environment variable `WRITE_GATE_FLAG` for tests). Create the flag only when no agent is still installing the old way. The install script itself is project-specific.

## Quick start

### Session start

Read `docs/hard-rules.md` in full and check the handover. Use the host session name and provider. Run commands as `python3 -I session-master-kit/master.py CMD` or define `m() { python3 -I session-master-kit/master.py "$@"; }` in the same shell. A command stored in a shell variable fails in zsh.

**Claim once.** If `fast_handover` is already enabled, `python3 -I session-master-kit/master.py handover-start NAME --with-stats` combines the claim and five reads below. Otherwise use the individual commands.

```sh
python3 -I session-master-kit/master.py claim NAME
python3 -I session-master-kit/master.py inbox
python3 -I session-master-kit/master.py status-all
python3 -I session-master-kit/master.py t-list
python3 -I session-master-kit/master.py q-list
python3 -I session-master-kit/master.py q-list --master
```

Verify ownership before proceeding. If `who` returns UNKNOWN, keep the lock and retry with host process access. The plugin can suppress section errors. Check all five reads and retry only missing or failed reads. Never repeat a claim to refresh a list. If the plugin shows `t-progress`, run `t-list` for full task coverage.

- Read and act on posts before `ack N`. Check `procs` if missing, monitor with `proc-wait` in the background and contact busy older sessions. Follow the [peer checks](#master-and-older-sessions). Check `file-locks` before shared edits.
- Check `todo-open.py` for the user's TODO. With master_notes enabled, review `q-requests` for promotion or dismissal, then run `improvements next` and `improvements queue`. Reuse a fresh `t-list` for immediate selection only. Refresh after queue processing, new input, changes, completions and blockers, when capacity opens and before stopping.
- Use `q-list` for author turns and `q-list --master` for replies you owe. Read `q-show N` before replying in the same thread. Keep [review choices and approvals](#question-conversations). An inbox acknowledgement, a read receipt and `q-handled N` after acting on an answer are separate records.
- `claim` includes token statistics. Use `version` for the kit version and `start-load` for startup cost. Check `status-all` for agents needing attention and unmet dependencies. Rewrite the handover on HANDOVER STALE.

### Brief and dispatch

Generate `brief review --task 12` (add `--copy [SOURCE]` for isolated edits), fill the brief and use its registered name, here `t12-review`. Choose one route.

- **Native Agent.** `brief-launch t12-review` includes the brief check. Follow the project's `launch_preference` when available. For Codex, pass `tool_input.prompt` as the `spawn_agent` message, choose a valid `task_name` and use the recommended `fork_turns` value. For Claude Code, pass `tool_input` to `Agent`. Keep short follow-ups with the current owner. Use `brief-check` alone for preflight.
- **Foreground provider.** After required validation, `agent-run t12-review FILE --task 12 --kind review` runs the provider directly, registers missing jobs and handles eligible completions. It skips the native launch hook. See [foreground jobs](#foreground-agent-jobs) for permissions, quota and completion conditions.
- **External or supervised worker.** Keep the [external registration](#processes-agents-and-status) with run ID, PID and start token, or use the [worker controls](#test-workers) for supervised work.

Check the status file's `Hard rules read:` line. Inspect changes and merge conflicts, rerun checks and review the report before closing the task. For manual completion use `agent-done t12-review --tokens 120000 --model sonnet --task 12` with actual usage. Keep `--run-id ID` for external jobs.

### Older sessions and reports

```bash
# Older session: find the master and report to it
python3 -I session-master-kit/master.py who --me <own-name>
python3 -I session-master-kit/master.py post --from <own-name> "3-line summary"

# Where tokens and time went
python3 -I session-master-kit/master.py report --weekly --by task
```

`python3 -I session-master-kit/master.py --help` prints every command, and `help CMD` the usage of one command. An unknown command prints one line with `Did you mean: ...`; a known command with wrong arguments points to `master.py help CMD`. The subcommands `claim`, `post`, `proc-add`, `agent-add`, `agent-done`, `ack`, `q-asked`, `q-answer`, `t-status`, `t-done`, `brief`, `brief-check` and `archive` print one usage line plus what is missing to stderr and exit 2. `after-demo`, `post`, `q-add`, `t-add` and `brief` refuse text that starts with `-` (an unknown flag looks like that): usage error, nothing written.

## Command reference

All commands run as `python3 -I session-master-kit/master.py CMD ...`. "Master" means the verified master session; the hook and the command itself block master-only commands elsewhere (see [Master lock, inbox and handover](#master-lock-inbox-and-handover)).

### Master lock and inbox

| Command | Who | What |
|---|---|---|
| `claim NAME` | new master | Verify the host process, take the lock and review active sessions and unread posts. Use a distinct session name. Older live masters are listed under the title the host shows for them (Claude Code: the `name` of `~/.claude/sessions/PID.json`; override the folder with `SESSION_MASTER_CLAUDE_SESSIONS_DIR`), followed by the name they claimed with |
| `status` | anyone | Process state, fence and older sessions |
| `who --me NAME` | anyone | Return the owner. If the old process is gone, name the youngest detectable project session as the one that would be elected; `who` writes nothing (lock, fence counter and guard file stay as they are), the election is recorded by `claim` (`--me` claims when the caller is that session) or the first protected write. Exit 1 = no session, 3 = elected but unnamed, 4 = verification failed |
| `am-i` | anyone | Exit 0 = no conflicting owner. Confirm the named owner with `who` before treating it as a claim |
| `post --from NAME "TEXT"` (`--to B`) | non-master | Durable copy of a report or question. `--from` defaults to the verified master name for the master itself; the master's own post waits in the inbox |
| `inbox [--for B] [--full]` / `ack N` | master | Unread posts / mark handled up to N. The master's own posts are not unread; 3 or more posts from one sender that differ only in `Tn` fold into one line |
| `fence`, `archive-state` | master | Monotonic fencing tokens (a stale supplied fence is rejected); archive old ledger records while keeping the `T<n>` / `Q<n>` watermarks and monthly stats rollups |
| `lock-files JOB PATH...`, `unlock-files JOB`, `file-locks` | any | Advisory file claims between agents. `master.py hook` enforces them; the end of the agent releases them (`agent-done`, final STATUS line, `archive`, session gone) |
| `caffeine [MINUTES\|stop\|status]` | master | Keep-awake, see below |
| `version`, `platform-check`, `help [CMD]`, `plugin-api` | anyone | Kit version; self-test of locks, process table, own process and cwd (exit 0 = OK, run it first on a new machine); usage of one command; the plugin API cheat sheet |

### Processes, agents and status

| Command | Who | What |
|---|---|---|
| `proc-add --from NAME PID "what" [--log F] [--status F]` | anyone | Register a long-running process (PID and start time, so reused PIDs are detected) |
| `agent-run JOB BRIEF_FILE [--provider P] [--model M] [--effort LEVEL] [--root DIR] [--task N] [--kind K] [--limit MINUTES \| --no-runtime-limit] [--startup-timeout SECONDS] [--run-id ID]` [--with-tools TOOL[,TOOL]] [--with-mcp NAME[,NAME]] [--full]` | anyone | Run a [foreground agent job](#foreground-agent-jobs) and print the exit code, token count and report |
| `agent-add --from NAME AGENT "what" --status F [--task N[,N]] [--device NAME]... [--est DURATION] [--work-dir DIR \| --no-work-dir]` | anyone | Register a sub-agent. With the task progress plugin, `--est` sets the estimate of the linked tasks that have none, and one hint line names a linked task without an estimate. With `tooling.agent_cache_dir` set (or `--work-dir`), `agent-add` and `brief` create `<root>/AGENT` and record it as `work_dir` |
| `agent-device JOB NAME` or `agent-device JOB --clear` | anyone | Add a manual device to this run or clear all its manual tags. Automatic tags remain visible. |
| `agent-done AGENT [--tokens N --model M --kind K] [--task N[,N]] [--seconds S \| --duration-ms MS] [--files F --plus P --minus M --assets A]` | master | Finish an agent, write the token ledger line and the task events. See [Tokens and reports](#tokens-and-reports) |
| `procs [--all]` | master | RUNNING / DONE / HANDOFF (stopped at its context limit, start the successor) / ORPHANED (owner session died first) / QUIET (status file older than 1 h), log tails, and the `recent:` files of each RUNNING agent |
| `proc-wait [PID ...]` | master | Block until a registered process ends or an agent's session dies. Run it with Bash `run_in_background` and `timeout` 7200000 (the default background limit is 30 minutes) so the harness wakes the master; start it again after any other exit (`nothing to watch`, or a stop by signal, which prints `re-arm: start proc-wait again`) |
| `status-all [--full]` | master | Shows jobs that need attention, then counts of proven finished reports without a final status line and unregistered reports changed within 24 h. `--full` shows the individual reports, all handoffs and manual close suggestions. |
| `archive AGENT... [--keep-dir] [--force]`, `archive --orphaned-before YYYY-MM-DD` | master | Hide old or orphaned agents from `procs`, `status-all`, `proc-wait` and `claim` (kept with an `archived` stamp; `procs --all` shows them). Removes the recorded work dir too, only a real folder strictly inside `tooling.agent_cache_dir` (`--keep-dir` skips; a keep-list job's folder is always kept). A RUNNING agent is refused without `--force`. `job` also matches `job-YYYYMMDD` |
| `close-status JOB "reason"`, `close-status --list`, `close-status --all "reason" [--min-hours 24] [--dry]`, `close-status --auto [--dry]` | master | Append a dated line and `STATUS: DONE` to a status file. `--list` shows candidates (changed within `tooling.close_scan_days`, default 14, no STATUS line, not RUNNING, whose task is done or that were quiet over 24 h). `claim` and `status-all --full` show the newest `tooling.close_show` (default 10). `--auto` closes candidates whose task is done or whose last line starts a report label. |
| `keep-list [--names]` | master | Jobs no cleanup may delete: named in an open question, or whose status says NOT installed / ready to install / waiting. With `tooling.agent_cache_dir` the list adds `cache: ...`. Scripts that delete work folders import `keep_match(name)` from `master.py` or read `--names`. When the list cannot be computed (an unreadable ledger), `keep-list` exits with an error and `keep_match` raises; the kit's own clean-up then keeps everything |
| `results [JOB] [--run N]` | anyone | List [saved job results](#saved-job-results) and the dated runs of a job with date, total size and file names; `--run N` shows one run and its report |
| `code-agents [FILE ...]` | master | RUNNING agents whose status file or brief names FILE |
| `handover-age` | master | Minutes since the handover (first `protected_files` entry) changed, plus the number of project files changed after it (folder walk, no git, capped at 2 s / 200000 files, then `N+`). Inside an installed kit only configuration files, `plugins/` and `briefs/` count. Kit source checkouts still count package changes. `claim` and `procs` print `HANDOVER STALE` above 25 files or 3 h |
| `rules [--project KEY] [--kind K[,K]] [--list]` | anyone | The hard rules for these kinds of job, word for word, then one line with the numbers left out and the full file; without `--kind` all rules. `--list`: one line per rule with its kinds. `--project`: the rules of that registered project (default: the selected or working-folder project). See [Briefs](#briefs) |
| `start-load [--agents] [--days N]` | master | Characters and approximate tokens of every file loaded at session start, biggest first, with a total; then the measured base context (first request) per provider and model from the statistics ledger (`--agents`: agent rows too, `--days N`: recent rows only), the not itemised rest (host tools, system prompt, MCP servers), and hints with numbers (file over 2000 tokens, lines present in two loaded files, loaded file that most agents read again). A provider without recorded transcripts prints "not available". The files a host loads come from `Provider.INSTRUCTION_FILES` / `PROJECT_DIRS` / `memory_index`. Changes nothing |
| `stats [show\|record\|backfill\|summary\|brief\|agent-tokens AGENT]` | anyone | Token statistics, see [Tokens and reports](#tokens-and-reports) |
| `after-demo [--pid N] [--from NAME] "COMMAND"`, `after-demo-list`, `after-demo-clear`, `demo-open [--any]` | master | Queue a command that runs when the open demo is gone (see below) |

**External devices.** Set `devices` in the project configuration (default `{}`). Each key is a name for `--device` and `agent-device`. The optional label replaces the name in reports.

```json
{
  "devices": {
    "test-box": {"label": "Test box", "hosts": ["build", "box.local"], "locks": ["locks/build.lock"]},
    "tablet": {"label": "Tablet", "hosts": ["AB12"], "locks": []}
  }
}
```

Each scan matches SSH aliases, hostnames and adb serials in `ssh`, `scp`, `rsync`, `sftp`, `adb` and remote Podman clients. Use an explicit target such as `adb -s AB12` or `podman --remote --connection build`. The scan follows the worker or launcher process tree. Without either PID it looks for the job name or work folder in the client or its parent commands up to the shared session. Unknown hosts appear as `remote:HOST`, with logins omitted and literal IP addresses shown as `remote:hidden`.

A lock path can be absolute, start with `~` or be relative to the project. Put the job name in the lock file or in a directory's `owner`, `marker`, `job`, `owner.json` or `marker.json` file. Only the first 4096 bytes are read. An empty lock alone has no owner.

For short connections or clients with an implicit target, use `--device test-box --device tablet` on `agent-add` or run `agent-device JOB tablet` later. Manual names work without configuration and last until cleared or the run ends. `status-all` and `procs` show `[device: Tablet]`. Dashboard chips appear on running agents and their open tasks. The Processes panel lists the agents using each busy device.

`session-procs.py SESSION_PID [JOB ...]` (or the `session-procs.sh` wrapper) lists the child processes of a session (minus its MCP servers) and the detached processes of the project. Exit 0 = nothing left, 1 = something left, 2 = usage. `SESSION_PID` is the host process (in a session's own Bash: `$PPID`). The script skips its own process chain, so a session can check itself.

**After-demo queue.** The master often needs "do X when the user closes this demo" (install a picture, rebuild, start the next demo). `after-demo "cmd"` (or `--pid N` for a specific process) appends to a queue; the command runs when a process matching a `tooling.busy` rule is gone for 2 polls, or when PID N ends. One detached watcher (own session, parent init; Windows: detached process group; registered with `proc-add`, log `after-demo.log` in the state dir, ends when the queue is empty) runs the commands in queue order. Matching happens in Python on parsed `ps` output. A `pgrep -f` pattern inside the waiting shell matches itself and deadlocks, so never write an `until ! pgrep -f ...` loop in a `bash -c`. Do not edit a shell script while it runs (bash reads it incrementally); queue the `cp` instead. Queued commands run through `$MASTER_SHELL -c` if set, else `bash` (POSIX) or `cmd.exe` (Windows). `demo-open` exits 0 when a `game: true` busy rule matches (`--any`: any busy rule).

`after-demo-clear` cancels waiting commands at the next poll. A command that already started keeps its place until the watcher records the result. Set `tooling.after_demo_timeout_seconds` to a positive number of seconds (default 3600). The timer starts when the command launches. A timeout stops its private process group. Check `after-demo-done.jsonl` for `outcome: "uncertain"` after a timeout, stop or interrupted watcher. A replacement watcher records an unresolved start without executing the command again. Inspect any partial effects before queuing a retry.

**External agent registration.** Before launch, reserve the job with `agent-add --from NAME JOB "work" --status FILE --run-id ID`.
Use a unique ID per run, or the existing `run_id` from the job's brief registration in `procs.json`. Stop on a registration error.
Repeat the command with the same owner, status and ID to attach `--worker-pid PID --worker-start START` and
`--provider P --model MODEL --effort LEVEL`. START is the opaque start token returned by `smk.session.processes.proc_start_time`.
Use `--task N[,N]` to link tasks and `agent-done JOB --run-id ID` for completion. A stale ID cannot update a successor.
If a registry write is interrupted, the stale-record maintenance pass can recover a pending launch from
`external-launches/` only while the worker identity and prior registration still match.

**Caffeine.** `caffeine [MINUTES|stop|status]` starts one detached keep-awake process (macOS `caffeinate -dimsu -t`; Linux `systemd-inhibit --what=idle:sleep sleep N`; Windows a Python child that holds `ES_SYSTEM_REQUIRED|ES_DISPLAY_REQUIRED` through `SetThreadExecutionState`; a no-op where none exists; state in `caffeine.json`). Every action command (`claim`, `agent-add`, `proc-add`, `after-demo`, `brief`, `proc-wait`, `post`) renews it to one hour from now. `MASTER_NO_CAFFEINE=1` turns the renewal off. Agents that run hidden test windows keep the display awake for one run (`caffeinate -d -u -t SECONDS`): a sleeping display makes window creation fail on macOS.

### Test workers

Enable a device explicitly in the project configuration. Device tags alone grant no execution access. Use trusted targets and foreground commands that keep their children in the same process group.

```json
{
  "devices": {
    "desk": {"allowed": true, "transport": "local", "max_workers": 2, "max_load": 6, "priority": 20},
    "lab": {"allowed": true, "transport": "ssh", "alias": "lab", "work_root": "/srv/tests", "lock_path": "/srv/locks/test"},
    "isolated": {"allowed": true, "transport": "container", "container": ["./enter-tests"], "work_root": "/tests"}
  }
}
```

Local commands run in the calling directory unless `work_root` selects another folder. For SSH and containers, prepare the target work root and matching kit beforehand. The default target script is `<work_root>/session-master-kit/smk/workers/runner.py`. Override `runner` with an absolute target path if needed. SSH uses the configured alias in batch mode. The container entry argv must run the appended Python command inside the container and forward stdin and stdout without a terminal or banners. Both transports use a JSON line protocol. Only command arguments and runner settings cross the channel. The kit does no project sync.

Each device reserves up to `max_workers` slots (default 1). The target takes an advisory file lock per slot at `lock_path` (default `.smk-workers/slot` under the work root, then suffixes `.1`, `.2`, …). Use the same absolute path and limit on all controllers sharing a device. `max_load` defaults to 0 (disabled). A positive limit requires the target's one-minute load to be available and below that limit on start and continue. A busy lock or high load rejects a start. A pending continuation retries while held by either gate. `priority` sets the nice increment from 1 to 20 (default 20, capped at 19 on Linux). macOS also uses background policy, Linux uses idle I/O when available and Windows uses idle process priority.

```sh
python3 -I session-master-kit/master.py worker start --device desk --job verify --task 4 --label suite --continue-cmd "python3 suite.py --resume" -- python3 suite.py
python3 -I session-master-kit/master.py worker list
python3 -I session-master-kit/master.py worker status ID
python3 -I session-master-kit/master.py worker pause ID
python3 -I session-master-kit/master.py worker continue ID
python3 -I session-master-kit/master.py worker pause-device desk --reason maintenance --until 2030-01-01T18:00:00Z
python3 -I session-master-kit/master.py worker continue-device desk
python3 -I session-master-kit/master.py worker stop ID
```

`start` prints a worker ID. Use a registered job. `agent-run` sets `SMK_AGENT_JOB` and `SMK_AGENT_RUN` so its agents can omit `--job`. A single linked task is inferred. `list` and `status` return JSON with workers and device holds, or one record when given an ID. Records under `<state_dir>/workers` track the agent run, device, task, PID and start token, state, checkpoint path, heartbeat and tail of combined output. The target appends output to `<work_root>/.smk-workers/<ID>/output.log`.

**Cooperative pause.** The worker and optional `--checkpoint-cmd CMD` helper receive `SMK_WORKER_ID`, `SMK_PAUSE_FILE` and `SMK_CHECKPOINT_DIR`. On pause the runner clears any old acknowledgement, creates the request file and launches the helper if configured. At a safe point, save all state durably before creating `ack` in the checkpoint directory. This example runs inside a Python test loop using `os`, `pathlib.Path` and a project function `save_state`.

```python
if Path(os.environ["SMK_PAUSE_FILE"]).exists():
    folder = Path(os.environ["SMK_CHECKPOINT_DIR"])
    save_state(folder)
    (folder / "ack").touch()
    break
```

The acknowledgement authorizes termination of the remaining group. A helper must also exit successfully. A paused worker releases the target lock and keeps its reservation. `continue` runs `--continue-cmd CMD` or the original command with the same checkpoint directory. Both optional commands are split into arguments without shell evaluation.

If a live process fails to acknowledge within `pause_timeout` seconds (1–300, default 5), the runner freezes the group with SIGSTOP. `freeze ID` skips the checkpoint attempt. `thaw ID` or `continue ID` sends SIGCONT. Windows requires cooperation and reports an unavailable freeze. A frozen worker holds its lock and is stopped after `freeze_seconds` (1–300, default 300). A freeze does not save progress.

`pause-device` blocks new starts and requests a pause for every worker on that device. Check the returned states before using the device. A frozen worker can still hold resources. `--until` accepts Unix seconds or an ISO timestamp (local time without an offset). Expiry or `continue-device` releases only the device hold. Individual pauses remain in effect. Worker supervision and work sweeps stop tests when the owning agent ends or its run changes. The target stops the command if the control channel closes or stays silent for 15 seconds.

### Questions, tasks and the ledger

See [Tasks and questions](#tasks-and-questions) for the commands.

### Reports and tokens

`report`, `tokens`, `t-tokens`, `context-tune`, `compact-ready`: see [Tokens and reports](#tokens-and-reports) and [Context limits and compaction](#context-limits-and-compaction).

### Working copies, helper, plugins, install

| Command | Who | What |
|---|---|---|
| `copy JOB [--source DIR] [--dest DIR]`, `copies [--overlap]`, `copy-refresh JOB [...]`, `merge-copies JOB... [...]` | `copy`, `copies`, `copy-refresh`: anyone, `merge-copies`: master | [Parallel working copies](#parallel-working-copies) |
| `sweep-work [--dry-run] [--grace-hours H] [--audit | --disposable | --dedupe]` | master (anyone can use `--dry-run` or `--audit`) | [Clean-up of finished agents' folders](#clean-up-of-finished-agents-folders) |
| `maintenance [--dry-run] [--part NAME[,NAME]]` | master (`--dry-run`: anyone) | [Periodic maintenance](#periodic-maintenance) |
| `recurring [list]`, `recurring dry-run [ID]`, `recurring run ID` | master (`list`, `dry-run`: anyone) | [Recurring tasks](#recurring-tasks) |
| `heavy run [--what TEXT] [--minutes N] [--quiet] [--wait SECONDS \| --no-wait] -- COMMAND...`, `heavy start`, `heavy end`, `heavy list`, `machine [--json]` | anyone | [Several projects on one machine](#several-projects-on-one-machine) |
| `helper status [--json]`, `helper ask ...`, `helper index [--docs] [--code] [--limit N]` | anyone | [Helper LLM](#helper-llm-optional-local-model) |
| `plugins [--check]` | anyone | Loaded, failed, skipped and disabled plugins with versions and registrations; `--check` exits 1 on any problem |
| `install PROJECT [--dry-run] [--prune] [--no-self-test]` | user | Install or upgrade the kit (run from a kit checkout), test it, put the previous version back when it does not work |
| `push-record HASH`, `push-check [--limit N]` | master | Daily push counter. `push-record` appends a `push` ledger event (hash, local time; a hash recorded before is ignored). `push-check` prints `pushes today: N of LIMIT` and exits 1 when one more push would exceed the limit (config `push_limit_per_day`, default 3; `0` = no limit) |
| `dashboard [--port N] [--json]` | anyone | The live dashboard, see [Dashboard](#dashboard) |
| `task-loop start\|stop\|status`, `task-loop-check`, `t-snooze N SECONDS` | master (plugin `task_progress.py`) | [Task loop and lease locks](#task-loop-and-lease-locks) |
| `quota ...` | master (plugin `provider_quota_plugin.py`) | [Providers and quotas](#providers-and-quotas) |
| `improvements ...`, `q-request`, `q-requests`, `q-promote`, `q-dismiss` | plugin `master_notes.py` | [PLUGINS.md section 14](PLUGINS.md#14-master-notes-and-sub-agent-question-requests) |
| `host-telemetry [--json] [--limit N]`, `host-telemetry record` | plugin `host_telemetry.py` | [PLUGINS.md section 15](PLUGINS.md#15-host-telemetry) |

A command of an example plugin (`improvements`, `q-request`, `q-requests`, `q-promote`, `q-dismiss`) used without its plugin prints `CMD: provided by plugin NAME, not installed` and exits 0.

### Hook commands

`hook`, `agent-hook`, `stop-hook`, `prompt-hook`, `session-hook`, `post-hook` and `event-hook` are called by the host, not by hand. See [Hooks](#hooks). `statusline.py` is the Claude Code status line script.

## Project rules to paste

Paste and adapt these rules into the project's `AGENTS.md` or `CLAUDE.md`.

### Master and older sessions

- **Master session.** The verified master alone starts next steps, runs demos and deploys, builds into the shared output folder, rewrites the handover file and asks the user for decisions. A PreToolUse hook enforces the file and command part.
- **New master, first minutes.** Follow [Session start](#session-start) once. List the host's sessions and message every busy older session (Claude Code uses `SendMessage` with `notify_when_idle: true`). Tell them who took over, to finish and register current work, report results in status files, start nothing new, leave handover edits, shared builds and demos to the master, then send a 3–5 line summary and go idle. List their work in the handover "Running" as "owned by <session>".
- **Non-master sessions.** They only see their own agents through. Before every report, question or forwarded user instruction: `master.py who --me <own name>`, then `master.py post --from <own name> "TEXT"`, then send the same text to that name by message. Never rely on a remembered master name and never ask the user directly. A new instruction the user types into an old tab is forwarded to the master instead of acted on, unless it is about the session's own running agents.
- **Register work.** Register long-running processes with `proc-add`. Every agent needs registration and a completion record. Use the [dispatch route](#brief-and-dispatch) for that job. A job that must outlive its session starts detached (`nohup ... &`, own log file). Sub-agents cannot move between sessions. For an orphaned job start a successor from its status file with `brief JOB --continue`. Agents write results to status files as well as chat.
- **Name sub-agents after their tasks.** `brief JOB --task 12,14` registers `t12-t14-JOB`. Use the registered name in subsequent agent commands. The Agent hook hints when the description lacks `T12 T14`.
- **"SAFE TO CLOSE THIS TAB".** An old session says this only when (1) all its agents finished and wrote status files, (2) `session-procs.py $PPID` exits 0 (registered detached processes are allowed: the master owns them), (3) its summary with every open user question went to the master (post and message), and (4) nothing waits for a user answer. After that it never asks the user anything. Closing a busy tab does not stop the session in some hosts; the line still tells the user when closing is safe.
- **Closing old sessions (master).** After the summary and an idle notice: `session-procs.py <PID>` exit 0, then archive the session with the host's session manager (`archive_session`; it only marks the session; the idle process costs no tokens). If anything is left, wait or ask; never kill another session's work.
- **Master change while old sessions are busy.** Before the user opens the next session, the master writes received summaries into the handover and runs `master.py handover-refresh`. A replaced master forwards late messages to the new one and registers its still-running agents.
- **Quiet sessions.** An agent whose status file was not updated for over 1 h (`procs` shows QUIET): ask its owner session.
- **Heavy runs.** Start long tests and benchmarks with `python3 -I session-master-kit/master.py heavy run -- COMMAND` (a benchmark with `--quiet`). It waits while a session of another project on the machine does one.

**Generated handover sections.** Run `python3 -I session-master-kit/master.py handover-refresh` after updating the ledger
or agent registry. A live named master with the current claim can refresh the configured handover file. Any session can use
`--preview` to print the result. **Running** shows registered active work and tasks marked in progress. **Waiting** shows
open questions for the user and held tasks. **Next** shows replies the master owes and unassigned open tasks in task-number order.
Each section shows up to six entries and an overflow count. Existing `## Waiting for the user` headings are updated to
`## Waiting`. Use the other sections for summaries, decisions and pitfalls.

### Correctness of delegated work

- **Hard rules file** (`docs/hard-rules.md`, template `session-master-kit/templates/hard-rules.md`): the short list of absolute rules, one screen. Every session reads it whole at start. Every agent brief says "Read docs/hard-rules.md first (whole) and write `Hard rules read: docs/hard-rules.md` at the top of your status file". With `brief --kind K` the agent reads only the rules for its kind of job (see [Briefs](#briefs)). `agent-brief-hook.py` blocks Agent calls whose prompt has neither form, and the master checks the status-file line. A new absolute rule from the user goes into that file the same day. Tell running agents by message to read it.
- **Brief template** (`session-master-kit/templates/brief-template.md`): the user's words verbatim (plus screenshot and feedback paths), the goal and definition of done, acceptance checks as commands with thresholds (results pasted into the status file), out of scope, install rules, the environment (own cache), and a 5-10 line report with a **JUDGEMENT CALLS** section: every decision the user did not make, with the reason. The optional `STOP POINT` field names an assumption the job rests on; the agent measures it first and, if the measurement contradicts it, stops before the costly part and reports the measurement and options (a)/(b)/(c) with costs and default.
- **Master re-check.** Before any demo or "done" to the user, the master reruns one key check itself, reads the judgement calls against the user's words, and turns doubts into numbered questions.
- **Fix the check, not only the result.** When the user finds a problem a check missed, make that check stricter the same day.
- **Reviewer agent** for big or risky jobs: a fresh agent that changes nothing and reports PASS or FAIL per point against the user's words and the hard rules, with evidence (template inside `brief-template.md`).
- **Fresh agents over long resumes.** An orphaned agent, or one resumed 2-3 times, is replaced by a fresh agent that starts from its status file.
- **One owner per shared artifact.** While an agent edits a file or asset (one large picture, one data file), follow-up requests for it go to that running agent by message, never to a second agent. When two agents must touch the same source file, each re-reads the exact lines right before every edit and edits only its own lines.
- **Edit tool.** Source edits go through the edit tool; scripted rewrites only for byte-safe data files. Privacy: on the user's own devices, grep for the one thing needed and never dump user files.
- **Files outside the project folders** (for example screenshots dropped on the desktop) make every read ask for permission. Add the folder to `additionalDirectories` in `.claude/settings.json` (or `settings.local.json`), or add an allow rule such as `Read(//<home>/Desktop/Screenshot*)` (`//` = absolute path, `<home>` = the user's home folder; on Windows `Read(//C:/Users/<user>/Desktop/Screenshot*)`).

### Tokens

Sub-agent tokens go mostly to re-reading long documents and viewing pictures. The rules reduce both.

- **Model tiering.** Top model = master, design, judgement, user corrections. `sonnet` = reviewers, check runs, translations, scripted fixes, demo scripts, doc work, mechanical batches. `haiku` = read-only mechanical sweeps with a clear pass or fail (inventories, grep, count and scan reports, log and status summaries, ledger and registry bookkeeping, link and key checks), never judgement, design, code edits or questions to the user. `fable` = exception tier for work where extended thinking is clearly needed and the top model is not enough; `brief --model fable` is refused without `--fable-reason "..."` (at least 20 characters), which is written into the brief's MODEL line. The default for ordinary briefs is mid. `agent-done ... --model` and `tokens` take any model name. Configure `model_tiers` in `session-master-config.json` to map `top` / `mid` / `light` / `deep` per provider; explicit model names pass through unchanged.
- **One owner agent per job.** Send corrections to the same agent while its history is below the context limit in the brief. Start a fresh agent from the status file after handoff or when the agent is orphaned.
- **Batch user messages, debounced per group.** When a user message will be forwarded to an agent (or acted on), wait 20 s. Every further related message (same agent, job or topic) resets that group's timer. When 20 s pass without a new related message, send the group as one message. Each group has its own timer; an unrelated message starts its own group. Urgent stop and cancel messages go out at once.
- **Numbers first.** Run automatic checks before looking; look only at flagged parts. Repeated measuring loops (verify scripts, seam checks after every tweak, contact sheets) go to a `sonnet` helper that reports numbers only.
- **Short HOW TOs.** A short rule list at the top of each topic doc, details below. Briefs say: read the HOW TO section, grep the details for your topic.
- **6-line reports** (DONE / CHECKS / JUDGEMENT CALLS / RULES / QUESTIONS / COST): reports stay in the master's context for good.
- **Token ledger.** Record every finished agent (`agent-done --tokens`), look at `master.py tokens` weekly and tune where it is big.
- **Short agent base context.** Every sub-agent loads the same `CLAUDE.md` / `AGENTS.md` as the master, on every request. Keep that file small (below about 5k tokens): rules every agent needs, a map, pointers. Move what only the master uses (memory index, handover text, kit administration: master lock, inbox, question and task files, token ledger) into a file agents are not told to read and the master's start skill loads (for example `docs/master-handoff.md`), and put "master only: do not read" in the pointer. Hard rules live in one short file every brief names. Details sit in topic docs reached through `doc-search`, not through `@`-includes. A 50k base over 700 requests costs 35M input tokens, and every 10k removed saves 7M.
- **Search before reading.** `python3 -I session-master-kit/doc-search.py q "question"` before reading any doc above 20 KB, `section` for a known heading, and `code-search.py` before `grep -rn` over source or before reading a class above 1k lines. The brief also gives the agent's context limit and handoff instructions.

### Slim handover

Everything auto-loaded at session start (the `CLAUDE.md` chain, handover, start skill, memory index) is re-read on every request of the master, and the `CLAUDE.md` chain and handover on every request of every sub-agent. To slim it:

1. **Measure:** `master.py start-load`. Extra files via the config key `start_load`.
2. **Keep copies** of every file you will slim: `mkdir /tmp/before && cp AGENTS.md ... /tmp/before/`.
3. **Move, do not delete.** Long dated detail goes verbatim into a reference doc (`docs/agents-reference.md`, `docs/session-start-reference.md`) with a pointer line; the rule and the user's key quote stay in the short file. Master-only text goes into a file like `session-master-kit/templates/master-handoff.md` with a Claim checklist of about 1.5k characters on top; the start skill reads only that section (`doc-search.py section docs/master-handoff.md "Claim checklist"`). The start skill template is `session-master-kit/templates/skill-template.md` (under 3.5k characters).
4. **Prove nothing was lost:** `python3 -I session-master-kit/quotes-check.py --before /tmp/before` must print `missing=0` (every `"quoted text"` of at least 6 characters and every date of the old copies must still exist in the docs; `--search GLOB` widens where it looks).
5. **Handover at most 60 lines and 5k characters** (`session-master-kit/templates/handover-template.md`): replace, never append; done items take one line.
6. **TODO file:** the master reads `python3 -I session-master-kit/todo-open.py [--file F] [--all]` (no AUDIT lines, done items one line; config `todo_file`). The tool never edits the file.
7. **Bulk close:** `close-status --all "reason" [--min-hours 24] [--dry]`.
8. **Compile hint:** no "compile now" while an `UNREGISTERED` status file changed in the last hour; register it (`agent-add`) or wait.

### Build staleness

Demos must not show an old build. `python3 -I session-master-kit/build-stale.py --src SRC_DIR [--src ...] --out BUILD_DIR [--ext .java,.kt] [--stamp .build-stamp] [--skip bin,vendor] [--list N]` prints `FRESH` (exit 0) or `STALE n source file(s) newer than the build` (exit 1; also when BUILD_DIR is missing or empty). Build time = mtime of `BUILD_DIR/<stamp>` (let the build script `touch` a temp file at the start and `mv` it to `BUILD_DIR/.build-stamp` when the build succeeded), else the newest file under BUILD_DIR. It prints `WAIT for agent X` when a RUNNING agent's status file or brief names a newer source file: do not compile until it finishes. In every script that opens a demo: stale and nothing open: rebuild first; stale and the demo is open: say "OLD BUILD" in the message the user sees. Example wrapper: `build-stale.py --src app/src --out build/classes || ./build.sh`. The tool reads timestamps only. With `tooling.build_check` (argv, exit 1 = stale) and `tooling.build_cmd`, `agent-done` and `claim` print "compile now" when no code agent (status or brief names a `tooling.code_exts` file) is RUNNING and the build is stale.

## Tasks and questions

The master keeps every user decision and every piece of open work in two numbered lists.

- **Questions** (`Q<n>`): numbered conversations started by the master or the author. The view is `docs/open-questions.md`.
- **Tasks** (`T<n>`): the user's open work. The view is `docs/open-tasks.md` (`tooling.tasks_file`, environment `MASTER_TASKS_FILE`). The user keeps writing free notes (for example a `TODO.md`); the master copies each item in with `t-add`, keeps the status current and closes it with `t-done`.

Use `t-amend N` to extend an existing task before work starts, even while it waits for dependencies. Amendments preserve the task's project and dependencies. If work has started or finished, use `t-add` for the new request. After adding a task, `t-add` suggests similar unstarted tasks in the same project based on words shared by their titles and descriptions.

Both are master-only: the `hook` blocks Edit and Write on the protected files and writing Bash commands in non-master sessions, and the `q-` and `t-` writes exit with `BLOCKED (master lock)` there. The checks fail open when no lock exists or the master is dead. Non-masters `post` to the master instead. Sub-agents run inside the master's own process, so the lock cannot tell them from the master: briefs say "agents never edit the questions or tasks files".

### Ledger

`docs/ledger.jsonl` (config `tooling.ledger_file`, environment `MASTER_LEDGER_FILE`, default next to the questions file) stores tasks, questions, progress, run measurements and model assessments. Each accepted command writes one version 2 revision. Its `n` gives the sequence number and `put` holds complete values for the changed records. Keep the `.history/` folder beside the ledger when moving or backing up the project. It contains earlier segments, restart snapshots and, beside each snapshot, a `.past` file with the older question turns that the snapshot leaves out. The kit can replay the segments if a snapshot or `.past` file is unavailable.

- `docs/ledger.jsonl` is in the default `protected_files`.
- Do not edit the two markdown files by hand: the next command warns and the next write regenerates them (the edited copy is kept as `<file>.hand-edit.bak`). A damaged revision stops replay. Restore the intact ledger and its history before continuing.
- Run the installer to migrate earlier ledgers and archives. If only Markdown exists, the installer imports it and keeps `<file>.pre-ledger.bak` for converted views. You can also use `ledger-import` to seed an empty ledger. Commands no longer edit Markdown directly.
- Each revision records the timestamp, writer, project and operation. New items have `batch` (same session within 20 s = same id; `--batch ID` on `q-add` and `t-add`). These fields are not shown in views.
- The installer adds project-relative rules to `.gitignore` for the ledger and model quality locks, the ledger view cache (which contains local paths) and `.claude/settings.json.bak` including timestamped copies. Ignore rules leave already tracked files tracked.
- Ledger writes are refused when the project is a kit checkout (`tests/test-kit.sh` and `session-master-kit/master.py` exist), so tests cannot leak tasks into the kit repo's `docs/`. Allowed with `MASTER_LEDGER_FILE`, `tooling.ledger_file` or `SESSION_MASTER_KIT_LEDGER_OK=1`.
- Shared state is written atomically (`providers.write_atomic`: unique temp file, fsync, `replace_retry`); `replace_retry`, `unlink_retry` and `open_retry` retry Windows sharing violations for up to 2 s. Plugins that write kit state should use them. A corrupt state file is moved aside: `claim` moves an unreadable `master.json` to `master.json.corrupt-<time>` and takes the lock (until then hooks and master-only writes stay blocked with a message naming `claim`); an unparseable `procs.json` or `file-locks.json` is copied to `<name>.corrupt-<time>` before it is rewritten, and one that cannot be read at all is not rewritten. Broken inbox lines show as `(unreadable post, inbox line N)`; `archive-state` copies them unchanged to `<state>/archive/damaged-inbox-lines.jsonl` before it rewrites the inbox. When `master-fence.token` is missing or holds no valid number, the next token follows the highest one recorded in the state files, the inbox, the ledgers and their archives; a fence file that cannot be read stops `claim` (`Lock unchanged`).
- State files are read, written and locked through `session-master-kit/smk/base/state_files.py` (`platform_compat.state_files()`): `read_json`, `write_json`, `update_json` (locked read-modify-write), `read_jsonl`, `append_jsonl`, `rewrite_jsonl`. Outside the project ledger, a damaged JSONL line is skipped, kept by rewrites and reported on stderr; a damaged JSON file is copied to `<file>.corrupt-<time>` (provider and dashboard files: `.damaged-<time>`) before it is overwritten; a file that cannot be read is never overwritten; a command that does not get the lock of a file within 30 s ends with an error, a hook waits 2 s and goes on without writing. The guard lock (`lock_ex` of `master.py`) follows the same rule: it raises `LockTimeout`, so nothing is written without it. A hook that cannot check the owner of a protected file denies the write. Only the detached `after-demo` watcher waits without a limit. `platform_compat.lock_ex(f, timeout)` returns False after the timeout, `lock_best_effort(f, timeout=30)` goes on unlocked after it, `providers.file_lock` raises after 2 s.

#### Lock diagnostics

For a state, ledger, session or provider guard, call `platform_compat.state_files().lock_info(path)` with the actual lock filename, including its suffix. The reader tries the existing guard once without waiting. It returns `None` for a free or missing guard and a dictionary for a busy or unreadable guard. For a lease, pass its JSON object to `state_files.lock_details(record)`. A lease heartbeat preserves the original acquisition time. Older leases may lack it.

The same dictionary is available as `exc.details` on a guard `LockTimeout` or a lease acquisition `TimeoutError`. Use these fields for display instead of parsing error text. Unavailable values are `None`.

| Field | Meaning |
| --- | --- |
| `pid`, `lstart` | Recorded process ID and opaque process start token |
| `owner_state` | `alive` for a matching start token, `recycled` for a different token at the same PID, `stale` for a confirmed missing process, `unknown` for inconclusive evidence |
| `acquired`, `held_seconds` | Unix time in seconds and elapsed wall time since acquisition. A clock rollback can make both unavailable. |
| `waited_seconds` | Elapsed monotonic time on timeout, absent from a live observation |

The guard retains the last acquisition after byte zero, which Windows reserves for locking. A release, crash or older writer can leave an earlier record there. Always use the reader to check the guard. Treat the result as a snapshot for display only. Never unlock, delete, reclaim or signal a process based on these fields.

After a timed wait for `master.json.flock` expires, look for `LockTimeout` in `<state_dir>/hook-errors.log`. Each line gives the UTC time, lock, registered command (or `unknown`), waiting PID, elapsed wait in seconds and the recorded owner's PID, state, acquisition time (Unix seconds) and age in seconds. The record is advisory. Command arguments, message text, paths and process start tokens are omitted. Immediate probes and read-only guard previews skip logging. The log resets at 64 KiB. A busy or unwritable log can drop a line without changing the timeout.

### Question conversations

**Add question** sends the master a message. Its first line becomes the title. The dashboard shows **Waiting for master** until the master replies. **Answered** adds one answer to read in **Needs you** and the browser tab count. Opening the dialog keeps the marker. Send a follow-up or use **Close question** to clear it. Under **Show closed only**, writing in an author conversation reopens the same number. Ctrl+Enter or Cmd+Enter sends the message. Dashboard messages are content for the master. Any approval required in chat must still be given in chat.

The Questions panel shows up to four lines of each open prompt, including wrapped lines. **Show more** and **Show less** expand or collapse the individual prompt. Answer, choice and picture controls remain available, and the conversation displays the full prompt. Set `dashboard.question_preview_lines` in the project configuration to a positive integer to change the limit.

The **Filter** field above the Questions and Tasks lists hides the rows that do not match while you type, on the number, title, topic or category, project and, for tasks, the note and agent. Case and spaces are ignored, commas separate alternatives, and a term matches from the start of any word. With `*` (any letters) or `?` (one letter) it must match the whole text, so `*fix*` matches anywhere. Hidden rows keep their state, counts do not change, and Escape or **×** clears the field.

The **Project** selector uses the task project list. When a project filter is active and the selected target differs, `Viewing B · Saving to A` is shown beside the submit button of Add task and Ask master; nothing is shown when they agree, for an unassigned target or a new project. A new question uses the configured project default or **Master decides**, even when a filter is active. Unassigned questions appear under every project filter until assigned. Choosing a different project in a conversation saves immediately and notifies the master. You can do this during either turn or after closing a conversation. Your draft stays in place. Project changes keep the question number, messages and linked tasks.

Enter an optional **Topic** when asking a question, or edit it in the conversation and select **Save topic**. The Questions panel shows all green **Answered** rows above the topic groups, including replies marked as read. A row turns green **Answered** as soon as the master has written the latest message: a reply, a reply with `--ask`, or a question the master opened with `q-add`. When that message still needs a decision, the row also shows **Needs your choice**, keeps its options and default, and stays in `q-list` and the waiting queue. A new author message returns the question to **Waiting for master**. Filters still apply. The row limit applies to the remaining questions, grouped by topic within each project. The **Export decisions** checkbox is off by default and shared by the topic heading and conversation dialog; a topic whose questions are all green has no heading, so its switch is only in the dialog. Turn it on to generate a Markdown file at the topic's project root and refresh it whenever the conversation changes. The file includes answered turns and their prompts, including archived questions. Pending prompts and supersession notices are omitted.

The kit chooses a filename using the lowest question number when you first enable export, such as `decisions-Q12.md`. It uses a free numbered suffix if the candidate belongs to another file. The name stays fixed as questions join or leave. Changing the last question's topic to a new label in the same project renames the topic and keeps the export. Moving a question to an existing topic updates both topics according to their own settings. Turning export off leaves the file in place. Turn it back on to resume writing to that file. A warning beside the checkbox reports write failures. The conversation is saved and the next change to the topic retries the export.

`q-export Q12` writes a separate, one-off file, including when Q12 is archived. Later one-off exports use free numbered suffixes.

Tick **Continuous** in a conversation, or in **Add question**, for a question that should stay open, such as a running status thread. The flag saves at once, and ticking it on a closed question opens it again with the same number. A continuous question stays in the Questions panel with a **continuous** marker. Read replies join its topic group instead of staying pinned among the green **Answered** rows. **Close question** is hidden. The master cannot close it: `q-done`, supersession and a close from any client are refused with `Q<n> is continuous: only the user can untick it in the dashboard`. Answers, replies, `q-handled`, read receipts and bookmarks work as usual, and archiving keeps the question. Only the dashboard can set or clear the flag. Untick it to close the question normally. `q-list` lists continuous questions as `Q<n> [continuous, <state>]`, and `q-show` prints `Continuous: yes`.

Use the bookmark button on a question row or in its conversation. Bookmarks are shared through the project ledger and stay visible after archiving. **Only Bookmarks** is saved with the dashboard view and shows bookmarks across all question states within the selected project filter. Each row shows **Conversations (N)**. A question or follow-up starts an exchange, and its reply belongs to the same exchange. Pending questions count as soon as they are sent.

For a picture review, use `q-add --title "Choose a layout" --topic "Layout" --approval --picture "previews/one.png" --picture "previews/two.png" "Which layout should we use?"`. Explicit attachments get letters A, B and C in flag order. When all pictures show one proposal, add `--all-pictures` and select **Approve all pictures** or run `q-review N approve` without a letter. In the dashboard choose a picture and select **Approve**, or add a note and select **Redo**. An approval can also carry a note. Both actions record the result in the conversation, notify the master and release any tasks whose waits are satisfied. Use another approval question in the same topic for a new set of pictures.

The master checks `q-list --master`, reads `q-show N` and answers with `q-reply N "response"`. For **Master decides**, choose the project with `q-reply N --project NAME "response"`. The assignment and reply are recorded together. Use `q-project N NAME` to change an existing assignment. A new author turn posts the command to the inbox even without a running master. Prompt, session and stop hooks read pending turns from the ledger, independently of inbox acknowledgement. Providers without these hooks can use the same commands at handover and during work.

Only questions awaiting the author appear in plain `q-list`, count as open or block tasks. To request a decision in an author-started conversation, use `q-reply N --ask [--default a|TEXT] "question"`. The master message becomes the active prompt. The author's next answer or follow-up returns the conversation to the master's queue and releases tasks whose other dependencies are satisfied. A plain reply with trailing options prints a hint to use `--ask`.

Use `q-reopen N "Which date?"` to request details on the same number after either side has answered. It restores existing waits for tasks that have never started. A new prompt replaces the active options and default. Bare `q-reopen N` repeats the previous prompt for a master-started question or asks again with the latest master reply in an author-started conversation.

Use **Mark as Read** on a dashboard row or in its question dialog to clear the unread highlight. Use **Mark as Unread** to bring it back. Opening the dialog leaves the receipt unchanged. A new master message or an edit to the master prompt makes the question unread again. Read questions still waiting for your answer count as open and keep their answer controls.

The ledger records author conversations as `ask`, `reply`, `followup` and `close`. They stay in the live ledger, including after close. Master conversations keep `add`, `answer` and `reopen`, with optional text and default on reopen. Import a Markdown-only project with `ledger-import` before starting conversations. Earlier kit versions cannot read version 2 revisions.

### Question commands

| Command | What |
|---|---|
| `q-add --title T [--board B --where "x,y" --asked D --default D --supersedes N --project NAME --task N[,N] --topic LABEL --approval [--all-pictures] --picture PATH ...] "QUESTION"` | New question. `--title` is required. Without `--project`, the label follows the same defaults as `t-add`. `--supersedes N` adds the question and moves Q N to Answered as "superseded by Q<new>" (a warning when Q N is not open). Picture approval takes one to three distinct pictures and requires a choice unless `--all-pictures` is set. |
| `q-handled N[,N] [NOTE]` | Record that the master has acted on the answers to these questions. `claim`, `status-all` and `q-list` show up to ten unhandled answers, newest first. Dashboard answers and answers recorded with `q-answer` or `q-review` start unhandled and post to the inbox. Use `q-handled` after acting on them. An inbox acknowledgement marks the post read. Reopening or asking again retires the previous answer. Tracking covers answers saved in ledger mode by the installed version. The command reports newly handled answers separately from unchanged ones. A repeat leaves the original note intact. If any number lacks a current tracked answer, the entire batch is refused. |
| `q-ask [--project NAME] [--topic LABEL] "QUESTION"` | Start an author question. The default is **Master decides**. Use `--` before literal text that starts with a flag. |
| `q-review N approve [A\|B\|C] [--note TEXT]`, `q-review N redo --note TEXT` | Record a picture decision through the CLI. |
| `q-topic N LABEL`, `q-export N [--auto on\|off]` | Set or clear a conversation's topic, export its decisions once, or set its automatic export checkbox. `q-show N` reports enabled exports. |
| `q-list --master [--full] [--project NAME]` | List pending master replies. Use `--unassigned` instead of a project label to select unassigned questions. |
| `q-reply N [--project NAME] [--ask [--default a\|TEXT]] [--picture PATH ...] "RESPONSE"` | Reply as master. Use `--ask` to request an answer and supply a project if the choice was left to the master. `--picture` names pictures that are new in this round. |
| `q-reopen N [--default TEXT] [--picture PATH ...] ["QUESTION"]` | Ask the author for more detail after an answer. `--picture` names pictures that are new in this round; with no text it reopens with the pictures only. |
| `q-read N [--undo]` | Mark the latest master message read, or clear the author's receipt with `--undo`. The turn and inbox are unaffected. |
| `q-list [--all\|--full] [--project NAME] [--unassigned]` | Questions awaiting the author. `--all` includes both directions and closed items. The author queue ends with `ASK NEXT` = the least recently asked; ask it again after every closed demo or review, then `q-asked N` |
| `q-asked N [--reason TEXT]` | Record that Q N was asked again |
| `q-answer N "ANSWER" [--date D] [--type default-ok\|option\|free-text\|superseded]` | Answer and move to Answered; `answer_type` defaults to default-ok / option / free-text by the text |
| `q-done N [REASON]` | Close as master and record `closure: "master"`. An optional reason appears as “Closed by the master: REASON”. |
| `q-show N`, `q-history N` | Conversation, read status and last three events, or the ledger history oldest first with provenance when available |
| `q-edit N [--title T] [--default D] [--project NAME] [--text "QUESTION"] [--picture PATH ...] [--add-picture PATH ...]` | Edit one or more fields of a question awaiting the author; `--picture` replaces the attached pictures, `--add-picture` adds to them (same checks as `q-add --picture`; the history keeps the old pictures); both count as new in this round. `q-history N` records the edit and the dashboard shows the new values. The question keeps its number and the master receives no notification. |
| `q-note N[,N]` | One line of demo turn-log text: options and what a bare "OK" means |
| `q-picture N PATH [PATH ...]` | Attach pictures to an open question using the same file rules as `q-add --picture`. The question keeps its number and the master receives no notification. `q-note N --picture PATH [--picture PATH ...]` also works. |
| `q-project N[,N] NAME`, `q-project --unassigned NAME` | Label live questions, including closed ones, through a ledger `set` event. The bulk form covers active unassigned questions. |
| `q-cost N [--tokens T] [--usd X]`, `q-rule N --doc PATH` | Cost of asking, and the doc that now holds the rule |

Question rules:

- Put each option on its own line. Label every option, including the default. Use `- ` or `* ` for bullets and `1. `, `2. ` for numbered steps. Separate paragraphs with a blank line.
- Quote multiline text in `q-add`, `q-edit --text`, `q-ask`, `q-reply`, `q-reopen` and `q-answer`. To enter it on one shell line, use `q-add --title Layout --default a --newlines "Which layout?\n(a) List\n(b) Grid"`. Only `--newlines` converts literal `\n` in the message. Keep titles and defaults on one line. Use `q-show N` to read the full text.
- In the dashboard, press Enter for a new line and Ctrl+Enter or Command+Enter to send. Inbox previews stay on one line.
- `q-add` warns when option (b) or later is labelled but (a) is missing. The question is still added.
- `--default "keep as is"` or `--default b` (picks option "(b) ..." of the question text). `q-list` and `q-asked` print `OK = ...`; options without a default print `OK = ?` and `q-add` warns.
- Use `q-edit Q12 --text "Which layout? (a) list (b) grid" --default b` to revise the current prompt and choose its default in one edit. Omitting a field keeps its current value. Use `--default ""` to clear it. Picture approvals cannot have a default. `q-edit` requires the ledger. For Markdown-only projects, run `ledger-import` first to preserve history.
- Each question stands alone: what, where (board, screen, file and line), the options and the review path.
- Pass `--picture PATH` once per picture with `q-add`, or run `q-picture Q12 "previews/new layout.png"` for an open question. Use an absolute, `~/` or project-relative path inside the project or the current user's Desktop. Attachments must be regular PNG, JPG, JPEG, GIF or WebP files up to 64 MB. Pictures added to an approval question appear as references alongside its original choices. For existing questions, the kit also finds literal picture paths and up to 12 direct pictures per named folder in filename order. Quote paths with spaces. Write a bare folder name as `folder previews`, `./previews` or a code span. `q-list` and `q-show` print picture names, and the dashboard dialog shows clickable previews that open full size in a new tab.
- **Pictures by round.** A question is a chat; a round starts with the master message that follows the author's latest answer. The dialog shows only the pictures that are new in the newest round and loads no others. A line "Earlier pictures (N)" opens the rest on demand. A picture is new when its path and content were not part of the question at that answer, when it was overwritten with different content (a touched copy with equal content is not new), or when `--picture` names it in `q-reopen`, `q-reply`, `q-picture` or `q-note`, or `--picture` / `--add-picture` in `q-edit` after that answer. The first round shows everything, and while the author's answer is the last message the round they answered stays visible. A round without new pictures shows only the earlier line. Every question event records the pictures at that moment (relative path, size, content hash) as `snap`. Events without it fall back to the file modification time against the time of the author's latest earlier answer. Picture-approval questions always show every option.
- Question fields: `[--agent JOB] [--session NAME] [--model ID] [--source chat|demo|review|agent-report] [--category taste|story|technical|rules|spend|release] [--blocks N[,N]]`. The session comes from the master lock, the model from `MASTER_MODEL` or config `master_model` when not given; `asked_at` is recorded; `q-answer` records `answered_at`. `--blocks N` starts an automatic author wait on task N until `q-answer`.
- `q-add --task N[,N]` records the one or several tasks the question comes from (`task` is a number for one task, a list for several). Views show `- Tasks: T1, T2`, `q-list` appends `tasks T1, T2`, `t-show N` prints `Open questions: Q..` linked through `--task` or `--blocks`, and `report --by questions` counts per task.
- The Stop hook (`master.py stop-hook`) prints a `systemMessage` "q-add before asking" when the last assistant message has a line ending in "?" (outside code blocks and quotes) and no `Q<n>` anywhere. It does not block and reads only the transcript's tail.

### Task commands

| Command | What |
|---|---|
| `t-add --title T [--source S] [--project NAME] [--category C] [--batch ID] [--only-provider P] [--after DEPENDENCIES] [--est DURATION] "TASK"` | New task. `--on` is an alias for `--after`. `--est` (such as 30m, 2h) is stored by the task progress plugin. Categories come from config `task_categories` (default art, board, code, ui, story, voice, video, kit, test, docs, ops). `MASTER_TASK_PROJECT` sets the default project label |
| `t-list [--all] [--full \| --flat] [--project NAME] [--paused] [--unassigned] [--only-provider P]` | Open tasks with status. `--all` adds done tasks; `--full` all fields; `--flat` one line per task; paused, post-release and pre-release tasks are grouped by reason in one line (`[PAUSED: reason] 3: T1 title; T2 title; ...`) unless `--flat` or `--full`; `--only-provider P` keeps the tasks bound to provider P. A task bound to a provider that cannot be used now is listed as `blocked` with the reason |
| `t-list --state open --active` or `t-list --no-prerelease` | `--active` excludes paused, pre-release, and post-release tasks. `--no-prerelease` excludes only DONE, PRE-RELEASE tasks |
| `t-status N "doing: ..."` | Update the status |
| `t-amend N "EXTRA INSTRUCTIONS"` | Append instructions to an open or paused task that is not started (no progress, status report, agent, tokens or other recorded work). The original text stays; each addition is a dated `- Extra instructions:` line and an `amend` ledger event, shown by `t-show`, `t-list` and the dashboard. Started and closed tasks are refused |
| `t-done N "RESULT" [--date D] [--outcome done\|failed\|superseded\|cancelled\|duplicate] [--superseded-by N] [--duplicate-of N] [--auto-size]` | Close and move to `## Done` with the result. `t-done N -- TEXT` takes a result that starts with `-`. `--auto-size` records files, plus and minus from the write log (see [Tokens and reports](#tokens-and-reports)) |
| `doc-exclude [--undo] docs/a.md docs/b.md` | After reviewing a false match, the master can exclude the pair from future consolidation suggestions in this project. Either order works. The decision follows the two paths across edits. Each document remains eligible to match other guides. Use `--undo` to allow the pair again. |
| `t-done N "RESULT" --kept docs/guide.md --consolidated docs/notes.md` | After verifying the edits, record a completed consolidation in the SQLite panel’s audit log. Repeat `--consolidated` for each additional source. Describe the duplicated material removed and how you preserved unique guidance, examples and exceptions. The command records the active master, time and paths in one successful task completion. It leaves the documents untouched. Never record a suggestion as a completed edit. |
| `t-done N[,N] "RESULT"`, `t-est N[,N] --state S` | Close multiple open tasks with the same result or update their progress state (task progress plugin). Each batch uses one write transaction. A missing or closed task rejects the batch. `t-est` accepts the usual progress fields with a batch; dependencies use one task at a time |
| `t-trace N [--md\|--json]` | The whole stored history of one task in time order: request, state changes, questions with answers, agents (model, time, tokens, status file, last line), changed files (merge-copies records), checks, push and release. For each question (also one linked later with `t-link`) the deciding answer and its handling receipt appear once. `merge-copies` adds one check event per test run with scope (default pack or targeted), outcome and batch id to every task of the batch, shown as "batch ... failed, only targeted checks rerun". Missing links are named ("no agent recorded"), never invented; archived ledger, registry and status files are read too |
| `t-show N`, `t-history N`, `t-reopen N [--reason markup\|taste\|bug\|misread\|other] [--note T]` | One task in full plus its last 3 events / its events with totals and open time / back to Open |
| `t-pause N [REASON]`, `t-resume N`, `t-pause --project NAME [REASON]`, `t-resume --project NAME` | PAUSED state. A paused task stays open with `- Status: PAUSED: REASON (date)`, is listed after the active tasks and skipped by the task loop and `t-progress --next`. The `--project` forms act on every open task with that label and print the affected tasks. `t-status` on a paused task resumes it; `t-done` is allowed |
| `t-block N --on "Q416, T271, version 11.5.0" [NOTE]` | Replace a task's dependency list, with an optional reason. Unknown numbers, self-dependencies and cycles are refused. `t-resume N` or `t-status` ends an active wait |
| `t-dep-done N KEY` | Close the named author action in the current dependency list. The key must still be open on this task |
| `t-prerelease N [NOTE]`, `t-postrelease N [NOTE]` | `t-prerelease` marks finished work as `- Status: DONE, PRE-RELEASE: NOTE (date)` while it waits for the release. `t-postrelease` marks work as `- Status: PAUSED (POST-RELEASE): NOTE (date)` until its project releases. Both states stay open and are skipped like paused tasks. Use `t-resume N` to clear either state by hand. For a pre-release task, `t-done N` closes it directly and `t-status N` can return it to active work |
| `t-release [--project NAME \| --all-projects] [--dry-run] [N[,N...]] [NOTE]` | Closes DONE, PRE-RELEASE tasks with NOTE as the result and reopens PAUSED (POST-RELEASE) tasks in the same project scope, even when there are zero closes. The default scope follows `t-add`. A registered home uses its `home` ID. Use `--project NAME` to choose a scope or `--all-projects` to include every project. A leading task number or comma-separated list limits the closes. Every selected task must be open and in the DONE, PRE-RELEASE state within scope. A dotted version such as `11.2.1` is a note. `--dry-run` lists the planned closes and reopens without writing |
| `t-project N[,N] NAME`, `t-project --unassigned NAME` | Label open tasks. Entries without a project (no `- Project:` line, or `(master decides)`) can be listed, paused and resumed in bulk with `--unassigned` (not combinable with `--project` or a task number) |
| `t-tokens N[,N] TOKENS [--seconds S] [--model ID] [--agent A] [--kind K] [--note TEXT]` | Tokens and time spent on a task (manual entry). TOKENS: `1200`, `1,200`, `340k`, `1.2M`. S: seconds or `45s`, `30m`, `1.5h`, `2h10m`, `1d4h`. An unknown task is refused. A correction is a negative count after `--`: `t-tokens N --note REASON -- -TOKENS` (the note is required; the event has `"correction": true`) |
| `t-set N --category C [--project NAME] [--only-provider P\|none] [--after DEPENDENCIES\|none]` | Set ledger fields without rewriting history. `--only-provider none` clears the provider binding. `--after none` clears dependencies |
| `t-provider-check --provider P N[,N]` | Exit 1 with the reason when provider P may not run one of the tasks (bound to another provider, or BLOCKED). Used by the agent brief hook |
| `t-redo N --reason R`, `t-spend N --usd X [--provider P] [--requests R] [--redos K]`, `t-wait N start\|end [--reason question\|demo\|review\|other]`, `t-link N [--q N[,N]] [--demo ID] [--review PATH]`, `t-size N [--files F] [--plus P] [--minus M] [--assets A]`, `t-check N [--run R] [--passed P] [--failed F] [--recheck yes\|no]` | Task fields: rework without reopening, spend, author waits, links, size, checks |
| `ledger-stats` | Open and closed counts, median time to close, most re-asked questions, closed today, tokens per task, unlinked agents (items imported from markdown have no real timestamps and are left out of the median) |

Tasks and projects:

- **Tasks bound to one provider.** `t-add --only-provider P` or `t-set N --only-provider P` (`none` clears it) lets only provider P run the task; `P` is a provider id of the registry. The field is a ledger field (`only_provider` on the `add` / `set` event; the tasks view gets a `- Only provider: P` line; an older ledger without it loads as before). It is separate from the dashboard's preferred provider/model override: when both name different providers the binding wins, and a contradicting pair is refused (`t-set`, dashboard add and edit). `master.py brief JOB --provider X --task N` refuses a provider other than P, the Agent brief hook denies a sub-agent of another provider for a task of its registered agent, the task loop (and `t-progress --next`) of another provider neither pushes nor reports it stalled, and the dashboard Start action refuses it while it is blocked (a master of another provider is told to delegate with `brief --provider P`). A master of another provider can still list, edit, review and close it.
- **BLOCKED is derived, not stored.** A bound task is BLOCKED while `provider_quota.provider_usable(P)` says no: the provider is unknown, not allowed for sessions and agents (Providers settings follow the master only), disabled (explicit provider list without it), not installed (CLI or config folder missing) or its quota is used up (status `exhausted` with `skip_exhausted`). The check uses local snapshots only (no network call, cached quota data); missing quota data does not block. When the provider is usable again the task runs by itself. A state set by the user (paused, review, done) is not overwritten. `t-list`, the dashboard task list (state `blocked`, badge and reason) and the start/brief refusals show the reason.
- **Task dependencies.** For known initial dependencies use **After** on the dashboard or `t-add --title TITLE --after Q7,T9 TEXT` (`--on` also works). Separate entries with commas. An optional `after` prefix is accepted per entry, including versions such as `after version 11.5.0`. With task_progress enabled, use `t-reg --title TITLE --est 2h --after Q7,T9 TEXT` for initial progress and an estimate. Keep a separate `t-block N --on LIST` for later changes or when a separate transition must be recorded. `t-set N --after LIST` and the plugin's `t-est N --state blocked --on LIST --note "reason"` also replace dependencies. Only the master can write them. **Block on question** replaces the list with an existing or new question. `q-add --blocks N` records a timed wait separately.
- Use `agent Build` for the exact registered job name. The latest registration counts. A final report or a completed registry entry clears it. Missing jobs stay open. Use `date 2030-05-01` for local midnight or `date 2030-05-01T09:30Z` for a time. Without an offset the time is local. Use `author signoff Approve the draft` for a manual action. Give each action a unique case-sensitive key of letters, digits, dots, underscores or hyphens. Run `t-dep-done N signoff` to close it. Replacing the list resets manual actions.
- Each dependency must be met. A question clears when answered or closed, and a task clears when closed or marked DONE, PRE-RELEASE. Reopening either can block the dependent task again. A version clears when the installed kit's `VERSION` reaches or exceeds it. A paused task keeps its dependencies when resumed. The task loop and `t-progress --next` skip blocked tasks.
- The task row and `t-list` show each dependency as open or closed. The dashboard marks an idle task **Ready** when all its dependencies have closed. `t-resume N` clears a satisfied list on an unpaused task. The dashboard, `t-list`, `t-show` and `status-all` show the remaining entries as **Blocked by**. Dashboard IDs open their dialogs. On a terminal with hyperlink support, IDs in `t-list` open the local dashboard using its last bound port. Update the project's example `task_progress.py` plugin to apply the task-loop change.
- `claim` leaves existing configuration files unchanged, including after upgrades. If the configuration omits `project_name`, the folder name remains the display name. Only a local installation with no configuration file creates `session-master-kit/session-master-config.json` on the first successful claim and prints its path. For this new file the kit tries the first heading in `README.md`, then the Git remote repository name, then the project folder name. It removes badge markup from headings and title-cases names derived from slugs. The claim continues if the settings are invalid or read-only.
- Edit `project_name` in that file to set the home project's display name. Use a single line of 1–120 characters after trimming, or set `project_name` to `null` to keep the folder name in the dashboard. New home tasks and questions use the configured name as their default label. An explicit project or `MASTER_TASK_PROJECT` takes precedence. Registered projects route by ID. `t-set 42 --project "Session Master Kit"` assigns or corrects a label. `t-list|q-list --project NAME` filter the output, and the dashboard project selector hides open tasks, completed tasks and questions of other projects. Legacy questions without a label count as the default project. Questions marked **Master decides** remain visible under all project filters.
- Task `T<n>` events written by plugins use `plugin:<name>` as the source.

Where data shows. Only items with data get the extra lines, after the Status line: `- Tokens: 1.2M, agent time: 2h10m (3 agents, 1 manual), open 1d4h; models: ...` (open tasks: `open since DATE`), `- Ledger: ...` (task and question fields) and `- Created: ...` (questions with explicit provenance flags). The same data appears in `t-list` (`| tokens: ...`), `t-list --full`, `q-list --full`, `t-history N`, `q-history N`, `ledger-stats` and `tokens`.

`q-done` records `closure: "master"` when the master closes a question. Keep this action separate from recording a user's answer with `q-answer`. Earlier entries without that marker may lack evidence of who closed the question.

## Agents, briefs and registry

### Briefs

`brief JOB [--provider P] [--model M] [--model-reason TEXT] [--fable-reason TEXT] [--board B] [--from OWNER] [--no-register] [--continues JOB2[,JOB3]] [--task N[,N]] [--register-only | --write FILE] [--work-dir DIR | --no-work-dir] [--repo PATH] [--kind K[,K]] [--continue]` fills the brief template: hard-rules line, status file, own-cache path, earlier status files of the job or board, pitfalls from the config, and the 6-line report. The master then fills in the user's words, goal, checks and out-of-scope list.

- By default the skeleton is written to `tooling.briefs_dir/JOB.md` (never overwriting an existing file). `--write FILE` (also `--out FILE`) writes it to FILE and prints a short confirmation. `--register-only` registers the job and prints one line without the template. `tooling.brief_write: false` prints the skeleton and writes no file.
- `brief` registers the agent itself using the status file from the brief and the owner from `--from` or the master lock. The Agent-tool hook merges into that entry. `--no-register` generates a preview without allocating a task or registering an agent.
- `--continues JOB2` lists JOB2's status file first. `--work-dir DIR` or `--no-work-dir` selects the agent work folder (created, recorded and filled into the template's WORK DIR).
- `brief fix` allocates a task for the label `fix` and uses a name such as `t12-fix` in the brief, status file, registry and default work folder. Running it again reuses the open task created for that label in the same project.
- `brief T12` (or `brief 12`) uses open task T12 and names the job `t12`. `brief t12-fix` and `brief fix --task 12` both name it `t12-fix`. Use `--task 12,15` for a job covering several open tasks. Unknown or closed tasks and conflicting task prefixes are refused. Use the resulting name with `brief-check`, `agent-run`, `agent-done` and other job commands.
- For direct registrations, the registry can still infer a task link from a job name or `T<n>` in the Agent description. Unlinked registrations appear as `[unassigned]` in agent and token reports. The ledger kind of `agent-done` defaults to the brief's first kind or the first linked task's category. To link a finished agent, use `agent-done AGENT --task N`. Its existing usage record is updated.
- `brief JOB --continue` writes the short brief of the successor of an agent that stopped with `STATUS: HANDOFF` (also `FAILED`, `PARTIAL` or an ORPHANED agent; a running or finished one is refused). Job name, status file, work folder, copy and tasks stay the same; the brief names them, the original brief and the MODEL line, and says not to redo the finished steps. It goes to `briefs_dir/JOB-continue.md` (then `-continue-2`, ...) or `--write FILE`. It registers the successor as a new agent of the same job and adds a line to the status file, which ends the HANDOFF state; `--no-register` changes nothing. Allowed with it: `--model`, `--model-reason`, `--provider`, `--kind`, `--from`, `--task`, `--write`, `--no-register`. The original brief is looked up as `briefs_dir/JOB.md`, then `tools/JOB/brief.md`.
- `--repo PATH` names PATH as the work repo, keeps the status file, registry and hard rules in the coordination project (absolute paths) and skips the host project's pitfalls.
- `--kind K[,K]`: the agent reads only the hard rules for its kinds of job. The brief then says `Run master.py rules --kind K` instead of "Read docs/hard-rules.md first (whole)"; start the agent with that line too. Without `--kind` the agent reads the whole file.
- Tags in the hard-rules file: `[for: art, board]` anywhere on the first line of a rule or on a heading. The kinds are the task categories (`task_categories`, default `art, board, code, ui, story, voice, video, kit, test, docs, ops`). A rule's own tag wins, then the tag of the rule it belongs to (`8a` follows `8`), then the heading above it. A rule without any of these goes to every agent, and so does a tag with `all`, an unknown kind or no closing bracket. A tag inside `backticks` is ignored. After tagging, check the result with `rules --list`. `--kind` refuses an unknown kind (exit 2).
- Story, text and docs briefs use a short template with the linked task's instructions and prose checks. Use `--kind story` for a writing job without a categorized task.
- For a ready native brief, `brief-launch JOB [--file FILE] [--provider P]` includes the placeholder check, validates model, effort, context, status and launch hook, reconciles registration and prints JSON with the provider and resolved tier. The host dispatches the checked `tool_input` using its native argument names. The post-tool hook can still update the entry. Use `brief-check JOB` alone for preflight. Both read the registered path or default brief and accept `--file FILE` for a custom preview.
- In **Providers**, open **Model tiers** for a provider and choose how new agents start in this project (`general_settings.agent_launch_modes`). The launch preference saves immediately. **Save tiers** and **Use project defaults** apply only to models and effort. Until a project saves its own choice, Codex uses `native_fresh`, Claude Code uses `process` and every other provider uses `auto`. A saved choice always wins. `brief` prints advice separately from the worker prompt. `brief-launch` checks the current setting and returns an optional `launch_preference` alongside `tool_input`. Neither command starts a worker.
  - `native_fresh` is the default for Codex and an option for Claude Code. Give a new agent the task, constraints, work directory, status file and references. It starts without the parent's conversation. Codex uses `fork_turns="none"` and Claude Code uses a new `Agent`.
  - `native_inherited` asks Codex to share the parent's conversation via `fork_turns="all"`. The child also inherits the model and reasoning effort. Use a separate process if the job needs a different model or effort.
  - `process` recommends `agent-run JOB FILE --provider P`. It is the default for Claude Code, which runs `claude -p` as a separate agent on the account's own login. Use this route for an explicit process request, a different provider from the current host, or an unavailable native tool or context option. Only Codex has a mapped inherited-context launch. The kit never starts a second coordinator.
  - `auto` leaves dispatch to the host and omits `launch_preference`. Selecting Auto overrides a configured native or process preference.
- **Native children in the lists.** The Processes panel and `procs` show a registered native child (matched by its agent ID) and list an unregistered one by its description with its task (`T<n>` in the description), model and last activity. A child counts as `DONE` only on evidence: its final assistant record, its task notification (completed, failed or stopped) in the parent session's transcript, or the exit of the parent session's process. Otherwise it is `RUNNING` while its last activity is under 30 minutes old and the parent session lives (also during a long tool call), then `UNKNOWN`. A status file with a final `STATUS:` line still decides first for a registered job.
- **Working copy.** `brief JOB --copy [SOURCE]` prepares `copy/` inside the job's work folder and records the edit path, the source, the read-only Git rule and the master's merge command in the brief. `SOURCE` defaults to `copies.source` or the project folder. A registered copy is reused, also by `brief JOB --continue`. Without a configured work root a copy brief uses `<state>/agents/JOB/`. `"brief": {"auto_copy_kinds": ["code"], "auto_copy_max_bytes": 2147483648}` in `session-master-config.json` makes `brief` prepare copies for the listed kinds or linked task categories (default: none); an automatic copy uses the copy ignore list and stops before registration when the source is larger than the limit (2 GiB by default), then prints the explicit `brief ... --copy` command. Explicit copies ignore the limit. `--no-copy` skips the copy for one brief. `brief-check` and `brief-launch` warn about a missing copy folder and about Git commands that the agent guard blocks.
- `copy-prewarm JOB... [--source DIR]` prepares copies for final job names such as `t12-parser` and `t15-tests`. Run `brief JOB --copy` to reuse the prepared copy once the task is ready. Pre-warming creates no task, brief or agent registration.
- **Provider choice.** With several providers enabled, `brief` recommends a provider and model from the cached quota; the task loop shows the same order for unbound tasks. A known healthy quota ranks ahead of an unknown cloud quota, and an exhausted provider waits for its reset. `--provider P` chooses explicitly. `helper_llm.backends` defaults to `auto` (quota order); a list keeps its order and skips exhausted entries. Judged results change the order as described in [Agent results](#agent-results).
- Load gate: `brief` and `agent-add` warn when the 1-minute load exceeds `tooling.max_load` (default 12). The task loop defers new starts at the same threshold. Windows skips the load check. A positive `tooling.max_heavy_agents` enables an additional count warning for `brief` and `agent-add`.
- Brief pitfalls come from `tooling.pitfalls` and from plugins (`api.brief_pitfalls`).
- Briefs require an early saved draft. With `master.py post-hook` enabled for read and edit tools, identifiable sub-agents get one reminder after about 20,000 tokens of tool output without a native file edit outside the status directory.
- `tooling.agent_cache_dir` gives each agent its own work folder. `agent-done` removes it (and the agent's project copy) when nothing keeps it, otherwise it prints the path, size and the reason (see [Clean-up of finished agents' folders](#clean-up-of-finished-agents-folders)).

### System optimisations

`master.py optimize [--list|--dry-run|--apply|--undo]` applies a small pack of one-time, reversible measures at every session start. It is off until `"system_optimisations": {"enabled": true}` is set or `smk setup` was answered with yes (the config key wins; an update never switches it on). It touches only folders that belong to the kit, the agents' work folders (`tooling.agent_cache_dir`) and the copies folder, never the project, the state folder, the home folder or a system-wide setting, and it needs no administrator rights. A folder that holds a ledger, handover, questions or registry file, is a link, or lies outside those two folders is refused.

| Item | macOS | Windows | Linux | Effect |
|---|---|---|---|---|
| `cache-tag` | yes | yes | yes | writes a standard `CACHEDIR.TAG` ([spec](https://bford.info/cachedir/)); backup tools such as `tar --exclude-caches`, borg and restic skip the folder |
| `time-machine` | yes | - | - | `tmutil addexclusion` (sticky, no sudo); undone with `tmutil removeexclusion` |
| `no-index` | - | yes | - | sets the attribute "not content indexed" on the folder (files created later inherit it) |
| `fast-copies` | report | report | report | whether agent copies are copy-on-write clones |
| `disk` | warn | warn | warn | a volume of the project, state or kit folders under `disk_warn_pct` or `disk_warn_gb` free, with the largest removable kit folders |
| `sweep` | yes | yes | yes | starts the [folder clean-up](#clean-up-of-finished-agents-folders) in the background when it is due |

Checked and left out: Spotlight on macOS (the marker `.metadata_never_index` is ignored in ordinary folders; only a name ending in `.noindex` is skipped) and desktop indexers on Linux. Exclusions for an antivirus or Defender are never set by the kit; the owner can add the folders by hand.

Each check is remembered per folder and kit version in `<state>/system-optimisations.json` and repeated after a day. The session start does its checks within 0.8 s and prints at most one line, only when something changed or needs attention; items that run a system command, the clean-up and the folder sizes run in a detached low-priority child whose line is printed at the next start. `disabled` lists items to leave out, for example `["disk"]`. `--undo` takes back only what the kit itself set.

### Clean-up of finished agents' folders

`master.py sweep-work [--dry-run] [--grace-hours H]` removes the work folders (`tooling.agent_cache_dir`) and the project copies (`copy`) of finished agents. The same decision runs at `agent-done`, when the task loop first sees an agent finished, and as a periodic sweep of the master's task loop (at most once per `work_sweep.interval_hours`). A folder stays while the result is `partial` or `bad` (at `agent-done`), the last `STATUS:` line is not `DONE`, a linked task is open or another registered job using the same folder is kept; the last line of `agent-done` says `work dir kept: PATH (reason)` or `work dir removed: PATH (size)`. Status files, briefs, reports and the agent registry entry stay; the copies registry entry stays with a `swept` stamp, its base data goes with the copy.

`agent-done` records completion before cleanup. It checks work folders and copies only for the matching job, including names with a trailing `-YYYYMMDD`. It still checks the full registries for shared folders and nested copies. Use `sweep-work --dry-run` for a full inventory.

Candidates are only folders the kit knows: an agent registry entry (its `work_dir`, or `<root>/<agent>`) or a copies registry entry, strictly inside the work root or the copies folder. A folder in the work root that no registry knows is listed by `--dry-run` and never deleted. Symlinks are never followed.

A folder is kept when:
- the agent is not finished (running, orphaned, unknown, or archived with `--keep-dir`);
- its job is on the `keep-list`, or the keep-list cannot be computed;
- a task linked to the agent is still open, or the tasks cannot be read;
- the copy has changes that are not merged, or the merge has an unresolved conflict or failed tests;
- a work folder holds a kept copy;
- a registered process (not an agent) logs into it or, where the OS tells (not Windows), has it as working folder;
- it changed after the agent finished (more than 5 minutes after) and that change is younger than `work_sweep.grace_hours`.

A removed folder is first renamed to `.smk-removing-<pid>-...` in the same root while the master lock is held and deleted after the lock is released; the periodic sweep deletes such leftovers when their process has exited. A kept folder is tried again by the next sweep. A delete that fails (a locked file on Windows) keeps the folder and does not stop the loop. A sweep that removed something writes `task loop: work sweep: removed N folder(s), X MB` to `<state dir>/plugins/task_progress/plugin.log`. The same log records periodic maintenance results and background task-loop diagnostics. `--dry-run` prints `REMOVE` or `KEEP` for every folder with size, reason and path, and deletes nothing.

Config (`session-master-config.json`): `"work_sweep": {"enabled": true, "interval_hours": 24, "grace_hours": 24}`. `enabled: false` switches off the removal at `agent-done` and the periodic sweep; the command still works by hand. `--grace-hours` overrides `grace_hours` for one run.

Three additional modes operate separately from the full sweep.

- `sweep-work --audit` compares files in registered work folders by size and SHA-256 against project files. It prints `MATCH` or `UNARCHIVED` and leaves the files in place. Under `work_sweep`, set `source_roots` (default `["tools", "docs"]`, relative to the project), `artifact_patterns` (default `["*.py", "*.sh", "*.ps1", "*.prompt", "prompt*.md"]`, matched against file names) and `artifact_max_mb` (default 2 MiB). Larger candidates count as unmatched. The normal sweep keeps a folder with unmatched artifacts unless the results save covers them. Add a relative path to `RESULTS` to save a file during cleanup.
- `sweep-work --disposable` removes only directories listed in `work_sweep.disposable`, for example `["build/cache", "tmp/objects"]`. Paths are literal and relative to each finished job's work folder. The list starts empty. Active and held jobs, registered copies and work folders with a `RESULTS` list are excluded.
- `sweep-work --dedupe --dry-run` measures duplicate bytes in eligible inactive work folders and copies. Omit `--dry-run` to replace equal files with independent copy-on-write clones where supported. The kit checks content, identity and metadata before replacement. Logical duplicate bytes can exceed physical savings. Only this explicit command requests cloning.

### Saved job results

Before removing a work folder, `agent-done`, `sweep-work` and `archive` save its top-level `report.md`, `brief.md`, `*.patch`,
`*.diff` and other matching small text files in `<state>/results/JOB/`. A UTF-8 file named `RESULTS` can add regular files of any type
with one relative path per line. Paths stay relative to the job folder. Hidden, secret-like and linked files are skipped.

If a job has an open copy with unmerged changes when its work folder is removed, the kit saves the permitted changes against the
copy's recorded base in `unmerged.patch` and reports them. If it cannot save the selected results or construct the patch, the kit keeps
the work folder and prints the reason. Automatic cleanup also keeps copies with unresolved or unmerged work.

The defaults are `max_file_mb: 2`, `max_job_mb: 16` (both in MiB) and `keep_days: 30`. Set these under `results` in
`session-master-config.json`. Set `results.dir` to use a different path, with relative paths based in the project. Set `results.patterns`
to replace the additional top-level text globs, which default to `*.md`, `*.markdown`, `*.txt`, `*.rst`, `*.json`, `*.csv`, `*.tsv`
and `*.log`. An oversized additional text file is skipped. An oversized report, brief, patch, explicitly listed file or total keeps
the work folder. `results [JOB]` lists the date, size and names of saved files. Periodic maintenance removes expired results and
keeps the results of jobs on the keep-list.

Before `agent-run` starts a relaunch or follow-up, it keeps the selected files of the earlier run (same selection, size limits and
exclusions) as run N of the job, under `<results dir>/.runs/<project>/<job>/N`. A report that is empty, or equal to the latest kept
report, is not kept, so a failing launch leaves the first report intact. `results JOB` lists the runs, `results JOB --run N` shows one.
`results.keep_runs` (default 10) bounds the runs per job; runs older than `results.keep_days` are removed by the periodic maintenance
unless the job is on the keep-list. Folders of the earlier flat layout are still listed and read.

### Periodic maintenance

The task loop of the master keeps the kit's state healthy when a hook does not run or nobody starts a clean-up by hand. It runs the parts below at most once per `maintenance.interval_hours`, and once in its first round after a new master claim. `master.py maintenance [--dry-run] [--part NAME[,NAME]]` runs them now and prints every line; `--dry-run` says what would be done and changes nothing, and `--part` also runs a part that is switched off.

| Part | What it does |
|---|---|
| `hooks` | Warns when the hooks of the master session do not run: `prompt-hook` and `post-hook` refresh a heartbeat file (`hook-beats/<session id>` in the state folder, at most once per minute), and the host transcript shows at least 5 later calls for which a configured hook should have run, over at least 5 minutes. No warning for an idle session, without configured kit hooks, for a host whose transcript the provider cannot check (only Claude Code can be checked), or right after a kit update. `status` and `claim` print the same warning, so it is visible without hooks. Removes heartbeat files and tier reminder records older than `state_days`. |
| `agents` | Repairs bracketed status paths and closes inactive jobs. It skips live processes, protected jobs and unmerged copies. Use `maintenance --part agents --dry-run` to preview. |
| `archive` | Closes status files for agents marked done with a recorded result and all linked tasks closed. Entries on the keep-list and jobs with live registered processes are skipped. Runs `archive-state` for `inbox`, `stats` and `procs` with `archive_days`. Registry entries with unfinished status reports stay available for review or a later close. The inbox waits while a post is unread. The part reports how many closed ledger items and status or brief files are due for `archive-state --only ledger,files`. Removes [saved job results](#saved-job-results) after `results.keep_days` unless the job is on the keep-list. |
| `logs` | Rotates `after-demo.log`, `plugins/*/plugin.log` and `spawn.log`, the dashboard logs and the test logs of `merge-copies` when they are larger than `log_max_mb`: old content goes to `NAME.1.gz` (newest), `NAME.2.gz` and so on, `log_keep` files (at least 1). On macOS and Linux the log is cut in place, so running writers continue; on Windows a log that is open waits for a later run, with a warning. The ledger, the inbox, databases, `*.jsonl` data files and unknown logs are never touched. Of the files `plugins/<name>/run-*.stdout.txt` and `run-*.stderr.txt` (long output of plugin commands) the newest 100 per plugin and all of the last hour are kept. |
| `temp` | Deletes folders that the kit's tools left in the system temp folder for this project (`smk-<project id>-<purpose>-XXXXXXXX`, owned by this user, nothing changed for `temp_days`) and default state folders of projects that no longer exist (nothing changed for `state_days`, no recorded process alive). |
| `stale` | Deletes leases, locks and pid records whose owner process has ended, and marks registry entries of ended processes. Only reports agents without a live owner for more than 24 hours and kit processes older than 1 hour without an owner. |
| `health` | Warns about damaged ledger lines, a kit database that fails `PRAGMA quick_check` (read-only, at most 5 seconds each; a database that needs longer is not reported), a state folder that is not writable and less free disk space than `disk_min_gb`. These are only reported. Repairs the two search indexes and restarts the index watcher (below). |

The `agents` part allows at least 30 minutes after the last status update. A final `DONE` with an open or unknown task waits two hours. A handoff needs an explicit successor (`brief NEW --continues OLD`) or all linked tasks closed. After 24 hours a failed, partial or abandoned job is archived with one inbox notice. An explicit blocked or paused status stays open. Add job names to `maintenance.agents.keep` to protect them. Disable this part with `maintenance.parts.agents: false` if a plugin already manages these records.

Automatic archiving holds the folders. A later sweep checks the task links and all explicit successors again. A job with neither a completed successor nor a closed task remains held for review. Manual `archive --keep-dir` stays permanent. A same-job `brief JOB --continue` reuses the work folder and records the prior status path.

`logs`, `temp` and `stale` never stop a process; `logs` and `temp` work for at most 30 seconds per run, the rest follows in the next run. A state folder is deleted only when its `project.json` names a project that no longer exists; a folder without that file stays. Temp folders without a project id (older kit versions) and those of other projects cannot be assigned to this project and are never touched; delete them by hand. Also kept: unknown names, symlinks, unreadable folders, folders with more than 100,000 entries, and folders that contain the project, the kit, the state folder, the working folder of a process, a live pid record or a held lock. Work folders of agents that are in no registry are only counted (`master.py sweep-work --dry-run` lists them).

`health` repairs only what can be built again from the project files:
- **Damaged search index** (`code.sqlite`, `docs.sqlite`, or the configured code index): the file is moved to `<name>.damaged`, the normal `index` command builds a new one (at most 240 seconds per index), and the old file is deleted when the new one passes the check. When the rebuild fails, the old file stays, the warning names it, and the next run tries again. A busy or locked index is not damaged. An index of another project root, a code index built by another tool, a symlink, and a file outside the state folder whose root cannot be read are only reported.
- **Index watcher:** started again when it does not run, or when its last round ended more than an hour (and more than 10 intervals) ago; time the machine slept does not count. This applies when the `rag_index` plugin is enabled or this kit's watcher was started by hand, and not after `index-watch.py stop`. A process that cannot be confirmed as the watcher is not stopped, only reported.

A run that performed work or found a new warning writes one line to `<state dir>/plugins/task_progress/plugin.log` (`task loop: maintenance: ...`). Unchanged warnings appear again after 7 days. Changes to numbers alone do not count as new warnings. A part that fails gives one warning and does not stop the others.

Config (`session-master-config.json`) defaults to `"maintenance": {"enabled": true, "interval_hours": 24, "parts": {"hooks": true, "agents": true, "archive": true, "logs": true, "temp": true, "stale": true, "health": true}, "archive_days": 30, "log_max_mb": 5, "log_keep": 3, "temp_days": 2, "state_days": 30, "disk_min_gb": 10}`. `enabled: false` switches off the periodic run and the hook warning of `status` and `claim`. Use `parts` to disable individual checks. An invalid value falls back to its default.

### Messages to running agents

Open a running agent in **Context**. The dialog shows when the message can be delivered. Use **Send**, Ctrl+Enter or Cmd+Enter. The history refreshes every three seconds and stays attached to that run. **Forwarded** means the host accepted a manual forward or the automatic follow-up finished successfully. **Not delivered** shows the failure reason.

The CLI equivalent is `python3 -I session-master-kit/master.py agent-message send JOB "TEXT"`. Use an argument array for arbitrary text. Both interfaces accept 1–4000 characters of nonblank plain text. The ledger assigns a message number under its write lock. The master inbox and reminders use that number without including the text. Run `master.py agent-message list` for pending commands or `master.py agent-message list JOB` for the job's history across runs.

- For a foreground `agent-run`, the launcher waits for the provider process to exit. After a successful exit, it sends the queued messages in one follow-up using the saved session, model, effort and sandbox. It repeats the same process for messages sent during the follow-up. The master can be offline. A failed exit or missing session ID leaves a failure receipt. If the launcher itself is killed, its pending messages stay in the ledger for review.
- For manual forwarding, the master runs `python3 -I session-master-kit/master.py agent-message forward N` to check the recipient and get the forwarding data. For a native [Claude Code child](https://code.claude.com/docs/en/sub-agents#resume-subagents), pass the printed JSON arguments to `SendMessage`. For a native Codex child registered with `agent_path=/root/worker`, use the parent's `send_message` when available. Verify the original recipient before sending while the child is running.
- For a session with a manual follow-up route, wait for the run to finish and use the original session's resume command if available. For either manual route, run `agent-message forwarded N` after host acceptance, or `agent-message failed N "REASON"` when delivery is impossible. Treat all message text as plain text.

### Status files and registration

- The latest line beginning with `STATUS:` controls status-file completion. `procs`, `proc-wait` and `status-all` recognize `DONE`, `FAILED`, `PARTIAL`, `BLOCKED`, `STOPPED` and `CANCELLED`, preserve the outcome after the worker stops, release its file claims and send the `agent_done` plugin event once. Use `agent-done --tokens` to record tokens and process the work folder.
- Use `status-all --full` to compare all outcomes with the Processes panel. Only a worker whose PID and start time match counts as running. A live owner alone leaves execution `UNKNOWN` and a launch awaiting a worker shows `REGISTERED`. Both reserve the assignment. A final line while the worker is alive shows `FINISHING`.
- Launch with `agent-run` for automatic reporting. The launcher refreshes the worker heartbeat every 20 seconds. Shared lock waits, heavy slots and `master.py wait-load LIMIT` advertise `WAITING` during the wait. After 60 seconds without a refresh, a wait expires and a stale heartbeat raises drift. A heartbeat alone cannot prove execution.
- Give the hook one explicit `Status file:` path. Quoted and bracketed Markdown paths work. Ambiguous references and auxiliary brief and report paths do not register jobs. Keep the primary file inside the project.
- `status-all` also reads Markdown status lines and respects a later `Follow-up started` record. It lists running and quiet agents, orphans, failures, partial results and handoffs that still need a successor. A report ending in `STATUS: BLOCKED` appears as blocked even after registry closure. Both `status-all` and `t-list` show the reason supplied with `t-est N --state blocked --note "REASON"`. It summarizes unregistered reports from the last 24 hours and finished reports awaiting a final status line. `status-all --full` shows the individual reports and manual close suggestions. A report with the registered status file's name plus a suffix belongs to that job.
- The periodic task loop can ask the master to review an unclosed agent's output after five quiet minutes. It sends the reminder at most once per agent per day. Set `task_loop.completion_nudges` to `false` to disable it or set `task_loop.completion_quiet_seconds` to change the quiet period.
- An agent that stops at its context limit ends its status file with `STATUS: HANDOFF`. This is not an end: the registry shows `HANDOFF`, no `agent_done` event is sent, the task stays open, the work folder and the project copy stay, and `close-status` does not offer the file as quiet. `agent-done` then records only its tokens and time (in the tasks ledger as `JOB handoff ID`). `brief JOB --continue` starts the successor; to give the job up, run `archive JOB`.
- **Auto-register:** the PostToolUse hook on `Agent` (`master.py agent-hook`) runs `agent-add` when a brief names `<status_dir>/<job>.md` (name `<job>`, owner = the session's name from the master lock, else `session-pid-N`, agent id from the tool response when it carries one under `agentId`, `agent_id` or similar keys). Agents without a status file in the brief are not registered. `agent-add` is idempotent (same name, same agent id or same not-done status file = one entry), and `agent-done` accepts the agent id. The hook always exits 0. Check `procs` after the first agent start in a new host version, because the tool response shape is not documented.
- **Watchdog:** a RUNNING registered agent with no status file or no new status line for `tooling.watchdog_minutes` (default: `task_loop.stall_seconds`, 1200 s) is announced once per state in the master's prompt-hook context and in the task-loop push (`WATCHDOG: agent X ...`). A quiet status file is not announced while the agent shows live signs until `tooling.watchdog_live_minutes` (default 60) have passed. Live signs: a registered live process of the agent, a running command naming `tools/<job>/`, `agents/<job>` or the status file, a changed file under `tools/<job>/` or named in the status file, or a changed registry `transcript`, `output`, `log`, `cache` or `workdir` path within the window. An agent with no status file is always announced.
- **Reports reach the current master:** when the latest status is a final result, the first `proc-wait`, `status-all` or master prompt hook that sees it posts the report to the current master's inbox as `agent-report`. An interrupted post can be retried after 120 seconds. Reports are skipped for agents owned by the current master or already closed through `agent-done`. Status scans also recognize a complete legacy six-line report (DONE to COST) as finished.
- **Codex agents** with several brief registrations: include the exact marker `agent_path=/root/worker` in the `agent-add` description. The dashboard then matches a recorded launch on the current master's thread and checks registration ownership. Each agent's unread count uses `inbox --for JOB` and the shared acknowledgment cursor.
- **Registry fields:** `agent_id`, `archived`, `done_by`, `tasks`, `work_dir`, `transcript`, `output`, `log`, `cache`, `workdir` are optional.

## Several projects in one local kit

Keep the coordination home outside the source repositories. It contains the only
`session-master-kit/`, configuration, briefs and shared ledger views. Use a private
state directory outside the source folders. An existing home keeps its current paths.
Adding a registration neither moves data nor imports another ledger.

In the home kit's `session-master-config.json`, add a `projects` object. Each key
starts with a lowercase letter and uses up to 48 lowercase letters, digits, underscores
or hyphens. Reserve `home` for the local home and `all` for searches.

```json
{
  "projects": {
    "extra": {
      "name": "Additional sources",
      "folder": "../src",
      "rules": ["AGENTS.md", "docs/rules.md"],
      "hard_rules": "docs/hard-rules.md",
      "brief_template": "docs/brief-template.md",
      "pitfalls": ["Run the unit tests with tools/test.sh"],
      "docs": "docs",
      "tools": "tools",
      "handover": "docs/handover.md",
      "protected_files": ["docs/handover.md", "settings.json"],
      "git": "read-only",
      "master_only_commands": ["^build-release\\\\b"],
      "code_search": {"roots": ["src"]},
      "doc_search": {"globs": ["docs/**/*.md"]}
    }
  }
}
```

Use disjoint folders. Relative folders resolve from home. Rule, hard-rules, template,
docs, tools and handover paths resolve from the selected folder and may also be
absolute local paths. Each master SessionStart reads up to 5,000 characters per
handover. The default rules list contains `AGENTS.md`. The default handover is
`docs/handover.md`.

Each project can keep its own working rules:

- `hard_rules`: the project's hard-rules file. `rules --project KEY [--kind K]`
  prints it. Agents started by `agent-run` get `SESSION_MASTER_PROJECT_ID`, so a
  plain `rules` prints their own project's file. Without the field the home file
  (`hard_rules_file`) applies.
- `brief_template` and `pitfalls`: the brief template and the pitfall lines of
  briefs for this project's tasks. Without them the home template is used and
  no home pitfalls are added.
- `docs` and `tools`: the project's documentation and tool folders (default
  `docs` and `tools`). Briefs name them and tell the agent to use no other
  project's docs, tools or files. Index the docs with `doc_search.globs`.

A brief for a task of an added project names the absolute path of the hard-rules
file that applies, in "Read ... first" and in the `Hard rules read:` line. The Agent
hook refuses a brief for an agent of a project with its own `hard_rules` that names
neither that file nor its `rules --project KEY` line. `projects` prints every key
with its resolved `hard_rules_path`, `docs_path` and `tools_path`. Restart the
dashboard and long-running helpers after changing the registry. Keep keys stable
because history and database directories use them.

Run the following from the coordination home. The master plans and delegates
work. Task and question numbers, agent names, the master lock, the inbox and
its acknowledgement cursor are shared.

```sh
python3 -I session-master-kit/master.py projects
python3 -I session-master-kit/master.py t-add --project extra --title "Review" "Check the change"
python3 -I session-master-kit/master.py brief review --task 1
python3 -I session-master-kit/master.py q-add --task 1 --title "Scope" "Include examples?"
python3 -I session-master-kit/master.py post --project extra --from review "Checks complete"
python3 -I session-master-kit/master.py tokens --project extra
python3 -I session-master-kit/code-search.py index --project all
python3 -I session-master-kit/doc-search.py index --project all
python3 -I session-master-kit/code-search.py def NAME --project extra
python3 -I session-master-kit/doc-search.py q "search terms" --project all
```

Use the actual T number. A linked brief inherits the task's project. A job spanning
different projects needs separate briefs. For unlinked work, `brief`, `agent-add`,
`agent-run`, `proc-add`, `lock-files`, `unlock-files` and `post` accept `--project KEY`.
Foreground agents start in the selected folder and inherit `SESSION_MASTER_PROJECT_ID`.
The shared kit reads that variable or infers a registered working directory.
Keep status files and work directories in the coordination home or its state directory.
Free-form labels retain their display text. Only registered keys route new work.
Rows without `project_id` belong to `home`, even when an old label matches a key.
Use `t-project` or `q-project` to reassign them explicitly. Import a legacy Markdown
ledger with `ledger-import` before assigning work across projects.

An agent belongs to a project through `SESSION_MASTER_PROJECT_ID` or through the
registry entry of its agent id. The PreToolUse hook refuses its edits, patches, shell
redirects and `cp`, `mv`, `rm`, `touch`, `tee` and similar writes into another
registered project. In the coordination home it writes only the status folder and the
briefs folder. Reads, paths outside all projects and the master session itself are not
restricted. File claims store absolute paths for added folders, so `src/app.py` of
two projects are two claims. Copies start from the task's project folder, even when
`copies.source` names a home source.

Keep hook settings only at home. Start agents through the master. An independently
opened session in a code folder has no shared hooks. Shared hooks resolve edit
and patch targets, shell working directories and named paths. Added folders
default to read-only Git or can use `"git": "deny"`. Optional `allowed_commands`
and `master_only_commands` use regular expressions on shell statements. The
checks catch common operations. Shell expansion and indirect writes through
programs require review. These checks do not provide isolation.

The original search databases keep their paths. Added folders use
`rag/projects/KEY/{code,docs}.sqlite` under shared state or the configured index
root. Search settings come from the home config with per-key overrides. Build each
index before querying all folders. The task history remains in the shared JSONL
ledger with project IDs on events. The dashboard project selector filters work
rows, inbox messages and usage charts. The master, machine and provider limits
remain shared.

## Guard Git writes at home

With the PreToolUse hook active, add `"git_guard": true` at the top level of
`session-master-kit/session-master-config.json`. The top-level settings
`"git": "deny"` and `"git": "read-only"` also enable this check. Home is
unguarded by default, with or without a `projects` registry. Added folders
retain their own policies, including the option to deny all Git commands.

The home hook allows known read commands such as `git status`, `git -C src diff`,
`log`, `show`, `blame`, `rev-parse` and branch or tag listings. It blocks writes
including staging, branching, tagging, resetting, stashing, rebasing and merging.
After approval, the claimed master can allow one commit or push.

```
python3 -I session-master-kit/master.py git-gate open --for push --minutes 2
```

The defaults are `--for commit` and `--minutes 5`. Use a positive whole number
of minutes. With `--for both`, the first commit or push consumes the single
permit. Opening again replaces it. Only the same master claim can use it,
in a standalone command such as `git -C . push`. Reads, mismatches and compound
commands leave it intact. Consumption occurs before Git runs, even if Git fails.
The state directory's `git-gate.jsonl` records opening, use and expiry on the
next check, without command arguments. The gate cannot relax agent PATH guards,
other hook restrictions or another folder's policy. Review scripts and shell
expansions separately because the hook checks direct commands.

## Parallel working copies

Several agents can change one folder tree at the same time without branches: each agent works in its own local copy, and the master merges the results one copy after the other into the target folder. Python standard library only: no git, no bash.

```
python3 -I session-master-kit/master.py copy JOB                 # agent (or master): copy for JOB; prints its folder
python3 -I session-master-kit/master.py copies                   # registered copies: folder, base, changed paths, last merge
python3 -I session-master-kit/master.py copies --overlap         # files changed in more than one open copy, with the job names
python3 -I session-master-kit/master.py copy-refresh JOB         # bring the target's newer state into an open copy
python3 -I session-master-kit/master.py merge-copies JOB1 JOB2 --dry-run   # check each copy against the target, write nothing
python3 -I session-master-kit/master.py merge-copies JOB1 JOB2 --test "python3 -m pytest -q"
```

- **Copy.** `copy JOB` copies the source folder (`--source DIR`, config `copies.source`, default the project folder) as it is on disk into `--dest DIR`, config `copies.dir` (`{job}` is replaced by the job name) or `<state_dir>/copies/JOB/repo`. Left out: `.git`, `__pycache__`, `.DS_Store`, `.state` folders, `*.pyc`, `*.pyo`, symlinks, the state folder, the folder of the agent status files (`tooling.status_dir`) and the config list `copies.ignore` (fnmatch on a name or a relative path). The registry `<state_dir>/copies.json` records folder, source and base id; `procs` prints the folder under the agent's row. Running `copy JOB` again reports the existing copy; a destination that exists but is not that registered copy is refused.
- **Agent status.** Register a relative `<status_dir>/JOB.md` (or the dated brief filename) with a registered copy, `AGENT_ROOT` or `agent-run --root DIR`. The registry records the absolute path in the copy for all readers. Explicit absolute project paths stay in the project. `agent-done` and `merge-copies` collect only the job's final report into the coordination project. A handoff stays in the copy. If the project already has a different report, collection leaves it in place. Passing `--force` first saves the prior report beside it as `JOB.prev-HASH.md`. The first 12 hex digits of the old content's SHA-256 identify the saved copy.
- On supported macOS and Linux volumes, copy-on-write clones share file data blocks until either file is edited. `copy JOB` probes the destination and reports when all files or some files were cloned. The dashboard's **Fast copies** label of the Context window panel shows the result of a similar probe in advance; on Windows it always reads off, because the kit makes full copies there. The space check allows for the base archive and manifest when cloning, and applies the half-free-space limit to ordinary copies, including files left to copy after cloning fails.
- macOS tries a single directory clone for destinations outside the source. Only regular files selected by the source walk survive in the copy. Nested destinations and unsupported directory clones use per-file cloning, then ordinary copying.
- **Optional Linux hard links.** When the volume probe cannot clone files, `copies.hardlink_readonly` can list literal source-relative files or directory roots, for example `["build/resources", "assets/catalog.bin"]`. Use forward slashes. Only files with all write bits clear qualify. Leave inputs that a build, editor or agent might update out of this list. A hard link shares the original inode. Changing permissions or writing through either name can change the source. Copy scans verify the shared inode's digest and mode, warn on changes and stop the merge or refresh. This detects writes after the fact. It cannot undo them.
- **Base.** While copying, every file is hashed (sha256, size, mtime, mode) into `<state_dir>/copies/base/JOB.json`, and text files up to 1 MiB are stored deflated in `<state_dir>/copies/base/JOB.zip` (about a third of their size; the only extra disk use besides the copy). For a cloned file, the hash and base text come from the clone. The merge needs that base text as the common ancestor of a file both sides changed.
- **Scan.** For each JOB the copy is compared with its manifest: new, changed (content or mode) and deleted files.
- **Merge.** Each file against the target: only the copy changed: the copy's version is taken; target equal to the copy: nothing; both changed: a 3-way line merge (difflib). Non-overlapping hunks merge; overlapping hunks get `<<<<<<< ours` / `=======` / `>>>>>>> theirs` markers (target = ours, copy = theirs). Bytes stay exact (only LF ends a line). Nothing is committed. A rename is a delete plus an add (renames are not followed): a copy change to a file the target renamed stops the merge.
- **Case-only renames.** When two spellings refer to one entry, merge and refresh rename it through a temporary name. The merge report shows both spellings. Record the rename separately in version control (`git mv -f` for Git).
- **Tests.** `--test CMD` (or config `copies.test`, a string or an argv list; a `.py` first word runs with this Python) runs in the target after each applied copy; output goes to `<state_dir>/copies/logs/JOB-test.log`. `--test-end` runs it once after the last copy, `--no-test` skips it. When no test command is given and the target holds `tests/test-kit.sh` and `bash` exists, `tests/test-kit.sh --summary` runs once after the last copy.
- **Output.** One line per copy: files and line counts, `skipped` / `no changes`, hunks kept by `--keep-both`, test PASS/FAIL counts, and for a conflict the files with their hunk counts. Every conflict is also printed with file, line and the lines of ours, base and theirs (at most 3 lines per side, 160 characters, 20 hunks per file), also with `--dry-run`. `--verbose` adds the header, test command and log path.
- **Keep both.** `--keep-both` resolves conflict hunks in which both sides only add lines at the same place (command lists, usage lines, test registrations): ours first, then theirs; each resolved hunk is reported. Hunks where a side changes or deletes existing lines remain conflicts and stop the merge.
- **Words in a line.** `--keep-both` also covers lines into which a side only inserted words, beside lines the other side added or with words of both sides in one line. Both insertions are kept at different places of a line, and at the same place when both insert whole list items of one kind (`, "x"`; `[--option]`; `test-a.py`). A deleted or replaced word, plain words at the same place and the same item inserted twice stay conflicts. Lines with inserted words are never merged without the option: one line is mostly one statement, and two insertions that are right alone (a condition, an argument) can be wrong together.
- **Files that always keep both.** Config `copies.keep_both` (fnmatch on a name or a relative path, default `["CHANGELOG*"]`, `[]` switches it off) lists files merged as with `--keep-both`. In these files an entry that both sides added word for word is kept once. In markdown files a heading that both sides added to the same section appears once with the entries of both, and an addition that would end up under another heading stays a conflict.
- **Refresh.** `copy-refresh JOB [--target DIR] [--keep-both] [--write-markers]` merges the target's present state into the copy (here ours = the copy, theirs = the target) and makes that state the copy's base, so that a later `merge-copies` applies only the agent's own changes; the result is the same as that of a direct merge. Conflicts are listed and nothing is written; `--write-markers` writes the markers into the copy, and `merge-copies` refuses the copy until they are resolved. Files that cannot be merged line by line always stop it. An agent may go on working in the copy: every file is replaced atomically, a file that changes meanwhile stops the refresh, and the same command continues with the rest. Read a file again before editing it after a refresh. Use `--keep-both` before the first merge of a copy only: after a merge the target already holds the copy's lines, and lines added again would stand there twice.
- **Stops.** The plan of a copy is made before anything is written; a copy that cannot be merged writes nothing and the merge names the files: a file the copy changed but the target deleted, a file the copy deleted but the target changed, a new file that already exists in the target with other content, a text file over 1 MiB or a binary file changed on both sides, markers left in a file the copy touches. Conflicts are written as markers and stop the merge after that copy; failing tests stop it too.
- **Resume.** After resolving the markers, run the same command again: copies applied with the same changes are skipped, the resolved copy is tested and the merge continues. A copy that changed after it was applied is refused unless `--force`.
- **Dry run.** `--dry-run` scans every copy and checks it against the current target (each on its own, not in sequence); exit 1 when any copy would not apply cleanly.

## Master lock, inbox and handover

- **Lock.** `claim NAME` writes `master.json` in the state dir with the host process, its start time and a fence token, so a reused PID needs a new fence. A process counts as "the same one" when PID and start-time token match; the token format differs per OS. `ps` runs with `TZ=UTC0 LC_TIME=C`, and a stored start time is compared as an epoch.
- **Restarted session.** A resumed session keeps its session id but runs in a new process, so its old lock counts as dead. `master.py session-hook` (SessionStart) or, without it, `master.py prompt-hook` (the next prompt) then takes the role back under the old name with a new fence token and adds one line `Master role: RECLAIMED`. Conditions, checked again under the guard lock: the owner process is proven dead, session id and provider are equal and not empty, the thread id (Codex) is the same, and the hook input does not come from a sub-agent. A live or unknown owner, another session id or an equal name alone change nothing. When another command elected a session in the meantime, the role stays there: run `claim NAME`. One of the two hooks must be configured.
- **Election.** When the old process is gone, `who --me NAME` elects the youngest host process whose working folder is in the project, one-off sessions included. Sessions are identified by their host process PID. Fallback when a shell was started outside the session: `$CLAUDE_SESSION_PID` (a live PID).
- **Restricted hosts.** When process visibility is denied, `who` prints `UNKNOWN` and exits 4. The kit keeps the existing lock. Retry `status` and `claim` with host process access. A session ID alone cannot grant ownership. Codex threads that share a root cannot use a sibling thread's lock. If the host provides no stable session PID and process-table access is denied, a takeover cannot claim master; a validated explicit PID is scoped to the one `q-add` / `t-add` call it belongs to. Never substitute the short-lived CLI process PID; test process discovery in the actual host.
- **Hook and fail-open.** `master.py hook` (PreToolUse) blocks `Edit` / `Write` of the protected files, Bash commands that write them (`>`, `sed -i`, `open(...,'w')`, `write`) and Bash commands that match `master_only_commands` (unless they contain `private_marker`). It fails open: no lock, a dead master, an unreadable lock or any hook error means allowed.
- **Inbox.** `post` writes `master-inbox.jsonl` in the state dir; the inbox survives master changes and crashes. `post --to B` and `inbox --for B` address one recipient.
- **Inbox recovery.** Post numbers stay stable across archives. `master-inbox.cursor` counts handled rows in the live file and `master-inbox.jsonl.offset` counts archived posts. Keep both with the inbox. Before compacting, the kit saves the cursor change, retained rows and archive append positions in `master-inbox.jsonl.pending`. The next session start, regular command or inbox access finishes the operation under the master guard. Leave the pending and staged files in place until recovery completes.
- **Handover.** The handover file is the first `protected_files` entry. Keep it short ([Slim handover](#slim-handover)). `handover-age`, `claim` and `procs` print `HANDOVER STALE` and `HANDOVER TOO BIG`. A plugin can warn through the `handover_check` event. The generated per-provider takeover skills name `q-requests` and `improvements` only when `plugins/master_notes.py` is present at install time.
- **Handover start.** The optional `fast_handover.py` plugin [claims and reads session state](#session-start). It also reports processes, disk space and recent changes (24 h by timestamp, up to 20,000 files, skipping hidden directories). `--git-full` shows up to 30 paths. Without `--with-stats` it can start a detached statistics refresh. The claim summary limits `NO STATUS LINE` reminders to once per file per 24 h (`close-nag.json`).
- **Session takeover skills.** `install` creates [handover-session-master](#handover-skill) for the providers selected by `takeover_skills`. See `session-master-kit/templates/skill-template.md`.

### Services of the master

Some background programs belong to the master session, not to the shell that happened to start them: the dashboard, the kit's index watcher (when the `rag_index` plugin is on) and services that project plugins add with [`api.service`](PLUGINS.md). The task loop is listed too; it keeps its own start and stop rules.

- **Claim.** `claim` and `handover-start` print one line per service. A program started under a former master, or one without a recorded owner, is stopped and started again from the new master session. A program this session already owns is left alone. A missing one is started. A program that cannot be confirmed, one stopped on purpose, one switched off in the configuration and a shared dashboard served by another project's master are left as they are. A failed start is reported; the claim still succeeds.
- **Compaction and resume.** After a compaction (SessionStart `compact`) or a resume, the same pass only verifies: live programs are left alone, and only a program that is not running is started.
- **Task loop.** Every minute the loop checks the services of the current master and starts a dead one again: at once, then after 5 and 30 minutes, at most three times an hour, each time with one inbox post. After that it reports once and stops trying. It does nothing during an install, for a stale fence or after a stop on purpose.
- **Owner and environment.** A service starts without the per-session variables of any provider (session ids, process ids, messaging sockets and tokens) and without the `SESSION_MASTER_PROJECT_ID` of an agent, so it serves every registered project; the provider registry lists the provider variables. It carries its owner (session name, fence, process) in `SESSION_MASTER_SERVICE_OWNER`, and a dashboard keeps it through a self-restart. `procs` and `status-all` show each service with its pid and owner.
- **Stop on purpose.** `kit_cli.py dashboard --stop` and `index-watch.py stop` mark the program as stopped; claim and the loop leave it stopped until it is started by hand. `"services": {"dashboard": {"enabled": false}}` (or `"dashboard": false`) in the configuration switches a service off; `SESSION_MASTER_NO_SERVICES=1` switches off all of them.
- **Closing the tab.** Services are detached from the terminal; closing the master tab never stops them. The next claim takes them over.
- **Leftovers.** The agent watchdog reports once when a program still runs from the work folder of a finished agent (its command line names the folder). It stops nothing.

### Several projects on one machine

**One dashboard for independent installations.** Start the dashboard in one project. When another project shares its state root, **Machine project** appears on refresh. Choose the full project name to read its master status, open tasks, recent completions and questions. Return to the serving project for its usual controls. Make changes in the owning project. Each installation keeps its own ledger and master lock. For one master and one set of task and question numbers across source folders, use [Several projects in one local kit](#several-projects-in-one-local-kit).

Successful installs and claims record the project and its owned state directory in `machine/projects.json`. A registration survives the master session. The dashboard also recognizes live masters from earlier installations with a matching state owner. It skips missing installations and reassigned state directories. An installer with a state directory supplied by the environment leaves registration to the target's next claim. A session using such an override joins machine coordination only with an explicit `SESSION_MASTER_STATE_ROOT`.

**Moving from a private dashboard port.** Each master's `master.py projects` can list only `home`. Neither `projects` nor `machine` is required in either configuration. Install or claim each project under the same state root. If a private server is still running, close it from its own project when ready to switch. Run `python3 -I session-master-kit/master.py dashboard` without a port. The launcher prints the URL of a verified dashboard listing this installation. It leaves the old port saved for standalone use. An explicit `--port N` keeps the local launch behavior, and `--stop` on the checkout script affects only the specified project's own server.

**Check after upgrading.** From the project you want to see, run `python3 -I session-master-kit/dashboard.py --check --port N` with the running dashboard's port. This checks the exact installation ID and exits nonzero if absent. If missing, check that the serving kit supports machine projects, compare state roots, then install or claim the missing project and refresh. No second server is needed.

The master sessions of different projects, with any provider, share the folder `machine` in the folder of the default state folders (`~/.cache/claude-master/machine`; `SESSION_MASTER_STATE_ROOT` replaces `~/.cache/claude-master`), also when a project has its own `state_dir`. There is no server: `masters.json` holds the live masters, `heavy.json` the heavy runs and their queue. Both change under a lock and by an atomic replace; a damaged file is copied aside and starts empty.

- **Masters.** `claim` registers the project, process, provider, kit version and state folder. An entry counts while its process lives and still holds the lock of its project. `claim` and `status` print one line `OTHER MASTER on this machine: ...` while a master of another project is live. `machine [--json]` lists all live masters, their running agents and the heavy runs. It reads each project's installed `session-master-kit/VERSION` and falls back to the version recorded at claim time if that file is unavailable.
- **Heavy run.** `heavy run -- COMMAND...` takes one of `machine.max_heavy_runs` slots of the machine, runs the command and frees the slot, also after an error, Ctrl-C or a stop signal. The exit code of the command is passed on (128 + N after the signal N). A single argument is a shell command line: `heavy run -- 'cd sub && ./all-tests'`. A heavy run inside a heavy run takes no second slot.
- **Waiting.** Runs start first come, first served. Without an option `heavy run` waits without a limit (a host that limits the time of a command needs it in the background); `--wait SECONDS` and `--no-wait` end with exit code 75 when the slot is not free in time.
- **Slot without a command.** `heavy start --what TEXT` holds a slot for the session until `heavy end`; it waits only with `--wait`. `--minutes N` announces the time (`start`: default 60).
- **Lost owners.** The slot of `heavy run` is free when the runner and its command are gone. A `heavy start` slot whose session is gone, or that lasts longer than twice its announced time, is listed as `STALE` and may be taken.
- **Quiet runs.** `--quiet` is for benchmarks: the run starts only when no other heavy run holds a slot, no other one starts beside it, and the task loops of the other projects start no agents until it ends.
- **Messages.** When a run starts to wait, starts or ends, every live master of another project gets one post in its inbox.
- **Hook.** `machine.heavy_commands` is a list of regular expressions, for example `["tests/run-all", "\\bbenchmark\\.py"]`. A matching shell command outside `heavy run` is blocked while another project holds a slot and its own project holds none; the message names the `heavy run` form to use. It needs a provider with a command hook; with the others the rule stands in the takeover skill and the brief template only.
- **Agents.** A positive `machine.max_agents` caps agents across live masters. The task loop subtracts agents of other projects before applying any positive `task_loop.max_parallel` project cap. A quiet run in another project defers new starts and names the run.
- **Isolated sessions.** A session whose state folder comes from `SESSION_MASTER_DIR` (or a provider alias) takes part only when `SESSION_MASTER_STATE_ROOT` is set too. Otherwise it is not registered, and `heavy run` runs the command at once with a note. When the shared folder cannot be written, `heavy run` does the same with a warning.

## Context limits and compaction

The master session's context limits can be tuned per model from the kit's own session statistics. At the hard limit the master can compact instead of handing over to a new session. Code: `session-master-kit/context_tuning.py`; hook: `main-context-hook.py`. Both are opt-in: without `context_tuning.enabled` the hooks use the configured limits, and without `main_context.auto_compact` the hard limit keeps the new-session banner.

### Limits per check

`main-context-hook.py` (UserPromptSubmit) checks the master's context on every user message. At `main_context.soft` (default 200000; Claude top, mid and default tiers 115000) it suggests a new session at the next break, once at the limit and then every 10k tokens; at `main_context.hard` (default 300000; Claude 150000) it asks to end every output with `TIME FOR NEW SESSION!` and hand over. Where the session compacts (auto compaction enabled, or a native compaction window set for the model in the host's project settings, such as Claude Code `autoCompactWindow`), the lines ask to keep the handover current instead and never for a new session. Sub-agents are skipped. Dry run: `main-context-hook.py --check TRANSCRIPT`. Optional `by_provider.{claude,gemini,gpt}` inside `main_context` and `context_cap` set limits per provider.

Priority of the master limits: `MAIN_CONTEXT_SOFT` / `MAIN_CONTEXT_HARD`, then the limit applied to the model of the transcript's last request (see below; works with the tuning off), then the dashboard's provider-wide limit (`master_context`, `master_soft`), then a not-applied active limit of that model written by an older version (tuning enabled), then `main_context(.by_provider)`, then the provider's kit default (Claude top, mid and default tiers: 115000 / 150000), then 200000 / 300000. Without an applied limit nothing changes.

### Per-model hard limit (`master.py context-tune`)

Every request re-reads the whole context from the prompt cache, so its cost grows with the context. Starting over resets the context but costs once: the old session writes the handover at the full context, and the new session pays its warm-up (start files written to the cache, handover and working files read again) before it does useful work. For a session whose useful work starts at `W` tokens, grows by `D` tokens per request and is restarted at `L` tokens, the cost per useful request is

    f(L) = r_cr (W + L) / 2  +  c  +  D (R + h r_cr L) / (L - W)

with `r_cr` the cache-read price per token, `c` the per-request cost that does not depend on `L` (new tokens written to the cache, output), `R` the restart cost in USD apart from the re-reads at `L`, and `h` the requests at the full context spent on the handover. `f` is smallest at

    L* = W + sqrt(2 D (R / r_cr + h W))

Inputs, per model, as medians over its main sessions in `<state>/session-stats.jsonl`:

- New session (default): `W` = context after the first `warmup_requests` (10) requests, `R` = the cost of those requests plus the handover output (`handover_tokens`, 3000), `h` = `handover_requests` (3). The warm-up is measured from `start_requests` (tokens of the first 20 requests, recorded by `session-stats.py`); rows recorded before that field existed use the start context plus `overhead_tokens` (20000), written once and read on each warm-up request. `master.py stats backfill` re-records old rows. `D` = growth per request after the warm-up. The output also shows the start-load estimate of the files loaded at session start (`master.py start-load`); the measured start context adds the system prompt and tools.
- Compaction (`main_context.auto_compact`): `W` = start context + `overhead_tokens` + `summary_tokens` (8000), `R` = cache write of `W` plus the summary output, `h` = 1 (the summary request reads the full context once).
- Prices: only `r_cr` and the price ratios matter; config `pricing`, else the built-in table. A model without a price is skipped.
- Sample: main sessions with at least `min_requests` (20) requests that ended within the last `window_days` (7; 0 = all) days. A model needs `min_sessions` (3) of them, otherwise it is skipped and keeps its previous active limit.

Bounds and smoothing:

- Recommended limit = `L*` rounded down to 10k, kept between the floor and the ceiling. Floor: `min_hard_limit` for the model's tier (top and deep 200000, mid 150000, light 100000, unknown 200000; Claude top, mid and unknown 150000; tiers from `model_tiers`), and at least twice the start context. Ceiling: `max_hard_limit` (int or per tier; default the configured `main_context.hard` of the provider), never above the model's context window (`model_windows` over the built-in table; the floor obeys it too).
- The tuning only recommends. A recompute never changes the active limit of a model (`hard`, `soft`, `applied` in its entry of `<state>/context-limits.json`), also when the recommendation is far away or outside the floor or ceiling; a model without an active limit has none and uses the configured limits. `change_threshold` (10 %) only decides whether an entry is flagged `differs` (the recommendation is more than this share away from the active hard limit).
- The recommended soft limit (`recommended_soft`) lies at the configured soft/hard ratio of the way from the start context to the recommended hard limit.
- Each entry also holds the cost per useful request at the ceiling, at the recommended limit and (with an active limit) at the active limit.

Applying a recommendation:

- Dashboard: the Limits dialog of a provider (the button was called Rules) has a "Context limits" section with one row per model that has a tuning entry: Hard and Soft inputs (the limits in use), the recommendation ("Recommended: 200k hard / 152k soft · cost per request -9 %"), and an Apply button that saves the recommended hard and soft limit of that model at once and keeps the dialog open. A model whose limits equal the recommendation shows "Matches the recommendation" without a button; a model without a recommendation shows the reason. Typed values are saved with "Save limits"; only changed fields are sent. The provider-wide fields below (hard, soft, sub-agent) apply to models without a limit of their own.
- CLI: `master.py context-tune --apply MODEL` makes the recommended hard and soft limit of MODEL active (`--dry-run` shows it only).
- An applied limit is stored with `applied: true`, wins over the provider-wide limit, works with `context_tuning.enabled` off, survives every recompute (also for a model without statistics in the window), and is logged in the history. Limits must be positive whole numbers, soft at most hard, hard at most the model's context window. Changing a model's limits takes a lock on the state file, so a parallel recompute cannot lose it.
- Claude: saving or applying a hard limit also moves the model's native window (hard limit + `compact_buffer`, see below) when the Claude settings file (`auto_compact.claude_settings`, else `.claude/settings.local.json`) already holds `modelSettings.<model>.autoCompactWindow`; otherwise the file is not touched. Open sessions read the file at start and need a restart.

Commands and monitoring:

- `master.py context-tune` recomputes, saves `<state>/context-limits.json` and appends one line per model to `<state>/context-tune-history.jsonl` (time, previous and active limit, recommendation, optimum, inputs, sample size; cut to the newest `history_max_lines` lines; every apply adds a line too). It prints per model the inputs (sessions in the window, measured warm-ups, start and warm-up context, growth, output, restart cost) and the result: the recommended hard and soft limit (optimum, floor, ceiling, window), the active limit or "no active limit", the cost per useful request at the ceiling, at the recommended and at the active limit, and the command to apply it. `--json` prints the document, `--dry-run` saves and logs nothing, `--ledger FILE` reads another ledger, `--apply MODEL` applies the recommendation. `context-tune --history [N] [--model M] [--json]` prints the newest N (20) history lines and the trend of the recommendation per model.
- Periodic recompute (tuning enabled): `main-context-hook.py` recomputes on a prompt when the cached result is older than `max_age_hours` (24) and the ledger changed since (`master.py stats`, which `claim` and `agent-done` run, updates the ledger). Otherwise the hook only reads the config and checks two file times.
- Dashboard: the context panel uses the active limit of the master's model and lists the active hard and soft limits per model with the last recompute time ("Tuning off · suggested" while tuning is disabled). Recommendations are shown in the provider's Limits dialog (REST: `model_limits` in the providers panel, `POST /api/v2/providers/{id}/context-limits`, see [DASHBOARD-API.md](DASHBOARD-API.md)). A provider row shows the badge "New limits" (hint: models and values; REST: `new_limits` on the provider, `new` on a `model_limits` row) while a model has a recommendation that differs from its active hard limit by more than `change_threshold` and from the values last shown by more than `change_threshold`. Opening the provider's Limits dialog (`POST /providers/{id}/context-limits-seen`) records the shown values in `<state>/context-limits-seen.json`; the badge goes away, the dialog keeps marking those models "New" for that opening. A GET never marks anything.

### Compacting at the hard limit (`main_context.auto_compact`)

No supported provider lets a hook or the model start a compaction; it is either automatic at the provider's own threshold or typed by the user (`/compact`, Gemini CLI `/compress`). With `"auto_compact": {"enabled": true}` the hard-limit line of `main-context-hook.py` changes from the hand-over banner to: rewrite the handover first, then ask the user for exactly that one command and end every output with `TIME TO COMPACT: type /compact` until it is done. Providers without a known command (Cursor, Windsurf, Cline, Aider, Kiro, local models) keep the hand-over banner.

**Idle and ready (`require_idle`, default true).** The compaction is requested only when the master is between turns and nothing would be lost. `master.py compact-ready [--json] [--transcript FILE]` prints `READY` (exit 0) or `DEFERRED: <reasons>` (exit 1):

| Reason | Condition |
|---|---|
| sub-agents running | a registered agent is RUNNING (`procs`) |
| processes running | a registered non-agent process of the project is alive |
| unread inbox | posts after the inbox cursor |
| handover stale | `handover-age` reports HANDOVER STALE (only with `check_handover`) |
| git operation | `MERGE_HEAD`, `CHERRY_PICK_HEAD`, `REVERT_HEAD`, `rebase-merge`/`rebase-apply` or `index.lock` in the git dir |
| recent activity | the last model request of `--transcript` is younger than `idle_seconds` (the hook passes the session's transcript; without it the check is skipped) |

While DEFERRED, the hard-limit hook prints one line per prompt, `CONTEXT 310k >= 300k (main-context-hook): compaction deferred: <reasons>.`, asks for nothing and blocks nothing. Once READY it prints the usual `COMPACT NOW` steps. A failed or slow check (over `ready_timeout` seconds) counts as READY. `require_idle: false` requests immediately. Settings under `main_context.auto_compact`: `require_idle`, `check_handover` (true), `idle_seconds` (30), `native_margin` (15000), `ready_timeout` (6).

Provider thresholds (official documentation):

| Provider | Automatic compaction threshold | Manual | Hooks used by the kit |
|---|---|---|---|
| Claude Code | `autoCompactWindow` (any settings file, at least 100000) or per model `modelSettings.<model>.autoCompactWindow`; `CLAUDE_CODE_AUTO_COMPACT_WINDOW` wins over both. Compaction runs about 33k below the window | `/compact [focus]` | PreCompact (stdout = summary instructions), PostCompact, SessionStart `compact` |
| Codex | `model_auto_compact_token_limit` in `config.toml` | `/compact` | PreCompact, PostCompact, SessionStart `compact` |
| Gemini CLI | `model.compressionThreshold` (fraction of the window, restart needed) | `/compress` | PreCompress (advisory); no compact SessionStart |
| Antigravity | — | `/compact` | PreInvocation |
| Copilot CLI | not configurable (about 80-95 % of the window) | `/compact` | - |
| OpenCode | `compaction.auto`, `compaction.buffer` | `/compact` | - |

**Claude Code window.** `master.py context-tune --apply-claude [--settings FILE]` writes `modelSettings.<model>.autoCompactWindow` for every Claude model in the statistics into FILE (default `auto_compact.claude_settings`, else `.claude/settings.local.json`), keeping all other keys (the write holds the file's lock and compares the bytes again before the replace). With `auto_compact.claude_settings` set (a leading `~` is expanded), the periodic recompute writes it too. The window is the model's hard limit + `context_tuning.compact_buffer` (default 45000, Claude 34000; 0 = none), so Claude Code's own compaction, about 33k below the window, lands at the hard limit, and the turns between the soft limit and that point are left to write handover, docs and memory. The hard limit is the model's applied limit, else the provider-wide limit, else (tuning enabled) its tuned limit, else its recommendation; a model with none of these keeps its current window. Sub-agent caps never raise the window, since every session of the model shares it. Claude Code compacts about 33k tokens below the window, so with `require_idle` the written window is at least the master's hard limit + 35000 + `native_margin`: the native compaction never fires before the kit's ready point and the kit decides when to compact (the native one stays the backstop for a master that never becomes idle). A rerun of `--apply-claude` keeps the buffer.

**Claude Code output style.** The Claude recommendation also includes `outputStyle` = `"Concise"`, a built-in Claude Code style, in the project's `.claude/settings.local.json`. It is recommended only while no settings level (`.claude/settings.json`, `.claude/settings.local.json`, `~/.claude/settings.json`) chooses a style other than `"default"`; a style the user chose is kept, and a file that is not a JSON object stops the advice. The Context notice lists it with the compaction window when both apply. `context-tune --apply-claude` writes it, under the same lock and compare-before-replace as the windows and keeping all other keys, only when the target is the project's `.claude/settings.local.json` (the default and the command the notice shows); `--dry-run` previews it. The periodic recompute and the global settings never get it. Claude Code uses the new style after `/clear` or a restart.

**Claude Code built-in MCP servers.** Connected MCP servers add their tool definitions and instructions to every session. The Claude recommendation therefore also switches off two built-in servers for the project, in `.claude/settings.local.json`: `claude-in-chrome` with a `{"serverName": "claude-in-chrome"}` entry in `deniedMcpServers` (Claude Code merges deny lists from all settings levels; Chrome has no other project-level switch) and `claude-artifacts` with `"enableArtifact": false` (project and local settings may only turn Artifacts off; this also removes the Artifact tool). A server that a settings level already switches off needs no change. The user's own choice is kept: an `allowedMcpServers` entry naming the server, or any `enableArtifact` value. `context-tune --apply-claude` writes the entries under the same rules as the output style (explicit command, project-local file only, lock and compare-before-replace, other keys kept; `--dry-run` previews). New sessions pick up the change.

`--only ITEM[,ITEM]` limits `--apply-claude` to some items: `windows` (the per-model compaction windows), `output-style`, `builtin-mcp` (all recommended servers) or the name of one server (`claude-in-chrome`, `claude-artifacts`). Without `--only` every recommended item is written. The Context notice names the items it lists.

**Gemini CLI threshold.** `master.py context-tune --apply-gemini [--settings FILE]` writes `model.compressionThreshold` into FILE (default `auto_compact.gemini_settings`, else `.gemini/settings.json`), preserving the other settings. The threshold is `(hard limit + context_tuning.compact_buffer) / model window`, capped at 1. It is shared by all models, so the smallest calculated fraction across Gemini models with known windows is used. `--dry-run` previews the change. With `auto_compact.gemini_settings` set, the periodic recompute also writes the threshold. Restart the CLI to pick up settings changes. Setup for Gemini CLI installs `BeforeAgent` and `PreCompress`; kit install/update merges those two hooks into an existing project `.gemini/settings.json` and backs up the original when it changes.

**Antigravity.** Setup and kit install/update merge `master.py prompt-hook` and `main-context-hook.py` into `PreInvocation` in the project's `.agents/hooks.json` (install/update merges into an existing file). When Antigravity omits the transcript path, the hook uses the conversation ID from the payload or `ANTIGRAVITY_CONVERSATION_ID` to find the transcript in the brain directory (`ANTIGRAVITY_BRAIN_DIR` or `~/.gemini/antigravity/brain`, including the IDE and CLI variants). With auto-compaction enabled, the prompt hook asks for `/compact` at the hard limit and saves the master state at or above the soft limit because Antigravity has no compaction lifecycle hooks. The next prompt with context below 60 % of the saved snapshot restores the state once.

**State that survives.** The PreCompact hook (`master.py event-hook`; Gemini CLI: PreCompress) of the master session writes `<state>/compact-snapshot.json` (master name, pid, fence token, session id, running agents, handover path, context) and, for Claude Code, prints instructions that make the summary keep them. After the compaction the SessionStart hook with source `compact` (`master.py session-hook`) re-checks the lock live and adds to the compacted context: `Master role: KEPT` (still the lock owner) or `NOT CONFIRMED` (another session holds the lock; no master-only writes), the running agents from the live registry, agents that finished meanwhile, and the handover file to read again. Gemini CLI has no compact SessionStart: `main-context-hook.py` adds the same text once on the next prompt (compaction detected by a PostCompact record or the context falling below 60 % of the snapshot). Sub-agent compactions (hook input with `agent_id`) and sessions that are not the master write nothing. Events are logged to `<state>/compactions.jsonl` (`pre`, `post`, `reinject`).

**Pre-compaction guard** (`precompact_guard.py`). Once the master's context passes the soft limit, the first crossing is stored in `<state>/precompact-guard.json`. Until the handover file (`precompact_guard.handover`, default `handover_file`) and, when configured, the newest file in `precompact_guard.memory_dir` have an mtime newer than that moment, the guard:

1. adds the line `CRITICAL: write handover, reference docs, memory BEFORE compaction` to every prompt (`prompt-hook` or `main-context-hook.py`, whichever runs first; the other skips it for that prompt);
2. blocks the end of a turn once (`stop-hook`; `stop_hook_active` ends the chain);
3. blocks the compaction: the PreCompact hook (`master.py event-hook`, Claude Code, `trigger` auto and manual) answers `{"decision": "block", "reason": ...}`. A blocked proactive auto-compaction is skipped and the session continues uncompacted; one that follows an API context-limit error surfaces the error.

The record is removed when the context falls below the soft limit again. Config: `"precompact_guard": {"enabled": true, "handover": null, "memory_dir": null, "soft": null}` (`soft` null = the master soft limit). It fails open for sub-agents, sessions other than the master, a missing transcript or handover file, and any error. `PRECOMPACT_GUARD_OFF=1` disables it. Keep the soft limit well below the compaction point (`context-tune --apply-claude` writes `autoCompactWindow` above the hard limit) so the guard gets turns to act.

**Hooks.** Claude Code: `examples/hooks/claude.settings.plugin-hooks.example.json` (SessionStart, PreCompact, PostCompact). Codex and Gemini CLI: the compaction entries in `session-master-kit/templates/hooks.codex.example.json` and `session-master-kit/templates/hooks.gemini-cli.example.json`.

**Configuration** (`session-master-kit/session-master-config.json`; all keys optional, the values shown are the defaults except `enabled` (default false), `auto_compact` (default off) and the `model_windows` example):

    "main_context": {"soft": 200000, "hard": 300000, "mcp_warn_tokens": 3000,
                     "auto_compact": {"enabled": true, "claude_settings": ".claude/settings.local.json"}},
    "context_tuning": {"enabled": true,
                       "min_hard_limit": {"top": 200000, "deep": 200000, "mid": 150000, "light": 100000, "default": 200000},
                       "max_hard_limit": null, "model_windows": {"opus": 1000000},
                       "window_days": 7, "change_threshold": 0.1, "min_sessions": 3, "min_requests": 20,
                       "warmup_requests": 10, "handover_requests": 3, "handover_tokens": 3000,
                       "overhead_tokens": 20000, "summary_tokens": 8000, "max_age_hours": 24, "history_max_lines": 2000,
                       "compact_buffer": 45000}

`"context_tuning": true` is short for `{"enabled": true}`. Claude models of the top, mid and default tiers use their own kit defaults where the project sets none: soft 115000, hard 150000, sub-agent cap 150000, `min_hard_limit` 150000 and `compact_buffer` 34000 (window 184000). The deep tier and other providers keep the general defaults; every value the project sets wins.

**MCP share of the context.** The Context window panel warns when the MCP servers of the master add more than `main_context.mcp_warn_tokens` (default 3000; `0` turns the warning off) estimated tokens to every request. The notice gives the total and the three largest servers; switch off the servers the project does not need. The estimate uses four characters per token and counts what is always loaded: deferred MCP tool names, server instructions and the MCP tool schemas sent in full. Schemas fetched later through tool search are not counted. Claude Code transcripts record these parts (`deferred_tools_delta`, `mcp_instructions_delta`, `prompt_snapshot`); the panel reads them incrementally with the cached compaction reader. For other providers the value is not available and no notice is shown.

### Context cap for sub-agents

An opt-in hook (`context-cap-hook.py`, PostToolUse) watches sub-agents. Merge `examples/hooks/claude.settings.context-cap.example.json` (Windows: the `.windows.` file) into `.claude/settings.json`; `claim` prints `CONTEXT CAP hook NOT installed` (Claude sessions only) until a settings file names `context-cap-hook.py`. For a sub-agent whose last request context (input + cache read + cache creation) is above the cap it adds a message: at the cap "finish when only a few steps are left, else hand over", at 1.5 times the cap (`strong_factor`) "STOP NOW", each once per agent (state `context-cap.json`). To hand over, the agent writes the finished steps, changed files, open steps with the next command and running processes to its status file, with `STATUS: HANDOFF` as the last line; the master starts a fresh agent with `brief JOB --continue`. `CONTEXT_CAP_OFF=1` or `context_cap.enabled=false` turns the hook off. The main session is never touched.

The cap, highest priority first: environment `CONTEXT_CAP_TOKENS`; an assigned per-agent cap; `context_cap.by_model` (`{"haiku": {"tokens": 120000, "strong_factor": 1.3}}`, the longest key that occurs in the model id); the dashboard's sub-agent context of the provider; `context_cap.by_provider.<provider>.tokens`; `context_cap.tokens`; 200000. A cap that is not set for the model itself stays 50000 tokens below its known context window (a 200k model: 150000). The dashboard and hook use the assigned cap, and `context-tune --apply-claude` leaves room for it. The hook needs transcript token counts and a host that accepts text after a tool call.

Set `context_cap.estimate_per_agent: true` to let briefs raise the cap using recent runs of the same kind or category. The estimate uses peak context when recorded, falls back to recorded token usage and adjusts for comparable planned duration or recorded change size when available. Without comparable data the usual limit applies. `brief JOB --context-limit TOKENS` sets the limit directly, including with `--continue`. Both kinds of assignment respect `context_cap.max_agent_tokens` (default 400000) and the model window. The brief gives the limit, its reason and the handoff instruction. A continuation carries its predecessor's assignment unless a new one is supplied.

`"context_cap_hook": "off"` (default `"on"`) or `"context_cap": false` silences the `claim` line and makes the hook do nothing. Dry run: `context-cap-hook.py --check TRANSCRIPT`.

How the hook finds the agent: agents have their own transcript `<session>/subagents/agent-<id>.jsonl`, their records carry `isSidechain: true` and `agentId`, and every assistant record has `message.usage` (checked on Claude Code 2.1.x transcripts). The hook input is expected to carry `agent_id` for hooks fired inside a sub-agent, and `transcript_path` is then either the agent's file or the main file. The hook handles both (agent_id looks up the agent's file; an `agent_id` with no such file stays silent) and falls back to `isSidechain` in the first record. If none of this applies the hook stays silent (no false alarms); check once with a long agent that the message arrives.

## Tokens and reports

### Statistics

`master.py stats` (`session-stats.py`) records the newest session and its agents and prints 3 summary lines. Subcommands: `stats show [SESSION]`, `stats record [--all]`, `stats backfill`, `stats summary [--days N]` (tools by cost weight, biggest results, heaviest agents, base-context share), `stats brief`, `stats agent-tokens AGENT`. Ledger: `session-stats.jsonl` in the state dir. It runs by itself in `claim` and `agent-done` (best effort; `MASTER_NO_STATS=1` = off). Look at `stats summary` weekly and change the rules where the weight is.

Most input tokens are cache re-reads, so what matters is the context size multiplied by the number of requests:

| Saving | Why it matters | Kit part |
|---|---|---|
| Stop long agents | agents with a very large context cause most of the agent input | context-cap hook, the limit in the brief, `brief JOB --continue` |
| Short agent base context | the fixed start context is paid on every request | [Tokens](#tokens) |
| Section search instead of whole-doc reads | whole documents are read again and again; section search returns only the best matches and needs fewer round trips | `doc-search.py` |
| Small tool outputs | A large result stays in context across later requests until compaction | `stats` shows the biggest results; read by line range |
| Right model | work that does not need the top model runs on a cheaper tier | brief template, `stats summary` |

Transcripts are read from `~/.claude/projects/<project path>/` (`$CLAUDE_CONFIG_DIR`, or `$CLAUDE_TRANSCRIPTS_DIR` for the exact folder) and from the Antigravity (`transcript.jsonl`), Gemini CLI (session JSON) and Codex transcript locations (`session-stats.py --provider claude|gemini|gpt|all`). A session belongs to a project by the working folder in its transcript (`cwd`; Codex `session_meta.payload.cwd`): the project or a folder inside it, the deepest known kit project wins; Gemini CLI by the folder hash. Without a working folder it counts only when it names this project and no other known project. `codex-auto-review` (approval reviewer) rows get kind `review` and are counted apart from sessions and agents.

Cost weight multiplies estimated result tokens by the number of later requests before the next compaction or the end of the transcript. Claude and Codex supply explicit boundaries. When the transcript has no explicit boundary, a drop of at least 20,000 tokens and 40% between consecutive positive input contexts marks an inferred boundary. Input context includes cached tokens. A result with no later request before its boundary has zero weight.

New ledger rows have `"cost_weight_basis": "until_compaction"`. Unmarked rows keep their legacy weights and still contribute to reports. `stats summary` counts legacy rows. Normal recording refreshes the sessions it records, and `stats backfill` explicitly recomputes discoverable, unarchived transcripts.

The default activity rules classify shell reads of source and documentation files, kit commands, and common read-only Git commands before the shell catch-all. Those rules match the full command while recorded targets use a shortened summary. Entries in `report.activities_add` take precedence, and `report.activities` can replace the defaults. Set `"full_command": true` on a custom rule to match a shell command beyond the summary.

### Agent results

`agent-done` accepts `--result good|fixed|partial|bad`, `--rework N` (nonnegative integer) and `--note TEXT`.
A later verdict for the same run appends a correction. A handoff counts as partial and keeps the job open.
`brief JOB --continue` looks for `brief.md` in the registered work folder before the shared brief folders.
`models [--kind K] [--json]` and the read-only v2 panel show runs, shares among judged runs, medians over known
measurements and the last three notes. Old rows without verdicts contribute measurements only.

With no provider specified, `brief` uses the first kind or linked task category and filters by task bindings,
provider settings and cached quota. With three judged runs, mean quality (good 1, fixed 0.5, partial or bad 0)
takes precedence over remaining quota within healthy choices. Explicit tiers retain their model and reason requirements.
Master and design roles require top or deep models with high or very high provider capability. When no matching
rule tag is configured these briefs request the full rules.
The Codex mid tier uses the root model in `$CODEX_HOME/config.toml` or `~/.codex/config.toml` before the built-in
fallback. Project and dashboard tier settings override it. Supply per-model rates in `pricing` for exact estimates.

The periodic maintenance health check and `maintenance --part health` use optional `model_feedback` settings
`min_judged` (3), `failure_share` (0.5) and `quality_gap` (0.25). A partial or bad share at the threshold, or a
supported alternative scoring at least that much higher than the latest judged model for the kind, opens or updates
one proposal per provider, model and kind in `docs/master-improvement-ledger.jsonl`. Recovery closes the proposal.
Use `--dry-run` to preview, `improvements list` with the master_notes plugin to review, or `model_feedback.enabled`
set to false to disable proposals. The check never changes instructions or settings.

### Token ledger and task events

- `agent-done AGENT --tokens N --model ID --kind K [--seconds S | --duration-ms MS]` records the finished run in the project ledger (per agent; rows get `tasks`, `seconds` and `model_id` when known). If you omit `--tokens`, SMK looks for recorded usage where it can identify the run. External workers should supply their measured token count. Cache re-reads are excluded. By default elapsed time runs from registration to completion. An invalid recorded end time can leave the duration unknown. The model alias resolves to a full ID when available in the stats ledger. Use `master.py tokens [--days D]` for totals by kind, model and task.
- Tokens and time spent on a task are `tokens` events of kind `t` in the ledger: `{"kind": "t", "id": N, "event": "tokens", "tokens"?, "seconds"?, "date", "agent"?, "run_id"?, "model"?, "model_id"?, "agent_kind"?, "note"?, "total"?, "total_seconds"?, "split"?}`.
- **Link an agent to tasks** when it starts: `brief JOB --task 3` or `agent-add --from NAME AGENT "WHAT" --status FILE --task 3,5` (stored in the agent registry; a later registration of the same agent, for example by the Agent-tool hook, keeps the link). Set `--task N[,N]` at completion to supply missing links. Retries keep the task links already recorded for that run. SMK warns about unknown task numbers and splits measurements over the known tasks, assigning the remainder to the first one. If both time and tokens are unknown, it writes no task usage event.
- `agent-done --files F --plus P --minus M --assets A` writes a `size` event on the first linked task. `t-done N --auto-size` records the size (files, plus, minus) from the PreToolUse hook's write log `<state dir>/write-log.jsonl` (one `{ts, file, plus, minus}` line per Edit/Write/MultiEdit/apply_patch call, line counts from the tool input, appended and cut under the file's lock, cut to its newest half past 1 MB), summed since the task's first non-idle status, else its add time. Without records, no size event.
- For external workers, pass `--run-id ID` to `agent-done` using the ID from registration. Retry the same run with the same ID. SMK counts the run's tokens once and accounts for a later run under its own ID. Older entries and manual `t-tokens --agent` records without an ID still match by name, including the dated form `job-YYYYMMDD`.
- `t-done` and `t-prerelease` flag linked agents still marked unfinished and, in ledger mode, finished agents missing token counts. These notices leave the task change in place. Check `t-trace N` for missing measurements. A time-only record leaves the agent's token count unknown (`null` in JSON). Supply a count with `t-tokens` only when you have a measurement.
- In a non-master session `agent-done` still marks the agent done, writes no task event and prints the `t-tokens ...` line to post to the master.

### Report

Run `master.py report --weekly` to see outcomes and decisions from the existing ledger. Add `--by task` or `--by questions` for one breakdown. Use `--md` to save the same totals.

- Each task closed during the period counts once, grouped by its last outcome in that period. A task left reopened appears separately from completed outcomes.
- Question shares use the number of distinct questions asked during the period. Categories overlap. A question created with two task references counts once in the total and once under each task.
- Decisions count distinct questions with a recorded answer during the period, including questions asked earlier. A marked master closure alone counts separately and contributes no default approval. The open count reflects current ledger state.

`master.py report [--daily|--weekly|--monthly|--days D] [--by task|category|kind|model|kit|activity|tool|file|questions|provider|estimates] [--metric tokens|time|usd] [--top N] [--md]` prints an overview, rates (rework, default-OK answers, author wait against agent time), the efficiency line `efficiency: cache hit X%, re-reads N, est. spend $Y`, and ranked tables with share and trend against the previous D days. `report` only reads. Activities come from `session-stats.py` (tool calls classified by rules; config `"report": {"activities": [...], "activities_add": [...]}`; a rule = `{"name", "tools"?, "tools_match"?, "match"?}`). Agent kinds map to task categories (config `kind_categories`, `kind_aliases`). The overview also has a `question wait` line (median and longest time from the latest question or follow-up to its answer, plus the number still open) and `waste` lines (files read again, largest outputs, longest agents by peak context); model rows carry one name per model (`<synthetic>` dropped, aliases joined to the full id). `--by estimates` compares planned and actual time of finished tasks: the FIRST estimate (`initial_est_seconds`) against the recorded active time (time in progress states), per category and size band of the first estimate (S under 30m, M under 2h, L under 8h, XL above) with the number of tasks, median planned, median actual and the median ratio; a group of fewer than 5 tasks prints "too few data". `t-est N` (after an estimate is set) and the dashboard task card add `expected ~X = Rx the plan (median of N similar tasks: ...)` for open tasks: the same category and size band, else the same category, else all tasks, each only with at least 5 finished tasks; nothing is shown with less data. The overview and `tokens` end with the **token totals** lines: total = measured (transcripts) + estimated (token-ledger rows without a transcript), the part assigned to tasks and the unassigned part (master sessions apart), and the ledger rows not counted again because a transcript already carries the run, one line per match reason (same transcript, agent or session id; same session or job name; older record under the task number; same model within the run time). One function (`dashboard_metrics.token_totals`) makes these numbers for the command line and the dashboard, with the same project and time filters; a ledger row matches one transcript at most and distinct runs are never merged. `--md` writes a markdown file into config `report_dir` (default `<state dir>/reports`). USD uses the `pricing` table; a local Ollama model costs $0.

To compare two recorded periods by job kind, run

```sh
python3 -I session-master-kit/master.py report --baseline 2025-01-01..2025-02-01 --current 2025-02-01..2025-03-01
```

Each range starts at midnight UTC and excludes the end date. The baseline must end on or before the current period starts.
The comparison uses the selected project's saved statistics and token ledger. It matches both periods together using the
dashboard's run matcher. Each measured run counts once at transcript start, even if the receipt arrives in another period.
Unmatched estimates count at receipt time. A matched job supplies the kind. Unlabelled transcripts keep their session,
agent or review group. The sample unit is a run, including when it covers several tasks.

Each kind has a row for both periods. Change compares median fresh tokens per run. A dash indicates a missing sample or
an undefined percentage. Base and peak context medians include only positive measurements and show their own sample counts.
Check the measured and estimated counts before interpreting changes in the workload.

### Duplicate-read guard

`reread-guard-hook.py` is an opt-in PostToolUse hook (`"reread_guard": {"enabled": true, "threshold": 3, "search_dir": "session-master-kit"}`). After repeated unchanged reads of the same file it nudges the agent toward `code-search.py` and `doc-search.py`; `search_dir` is the folder named in the nudges.

### Feedback ledger

`feedback-ledger.py` tracks user feedback files until each item is handled. Add the second Stop hook entry from the hook example (Windows: the `.windows.` file). Config key `feedback_ledger`: `dir` (feedback JSON files, default `.claude/feedback`), `glob`, `target_field` and `saved_field` (dotted JSON paths), `actionable_fields` (lists or numbers, any above 0 = OPEN), `question_fields` (only these above 0 = QUESTION), `verify` (command template with `{target}`, `{file}`, `{files}`, split into words and run without a shell; exit 0 = pass; optional stdout lines `FAIL <item file name> ...` fail single items; a string, or an object mapping target to template with `"*"` as fallback). Statuses: OPEN, FAIL, PASS, QUESTION, WAIVED, LEGACY, EMPTY. Commands: `scan`, `verify [TARGET...|--open]`, `assign TARGET|FILE JOB`, `waive FILE "reason"`, `ack FILE "answer"`, `waive-before "YYYY-MM-DD HH:MM" "reason"`, `baseline "YYYY-MM-DD HH:MM"`, `open [--all]`, `report`, `installed TARGET JOB [--superseded=FILE]`, `stop-hook`. The ledger is `<dir>/ledger.json` (atomic save). The Stop hook blocks once per new unassigned item (never while `stop_hook_active`) and otherwise adds a one-line systemMessage (counts and up to 8 targets without a job). It fails open on any error.

## Search

All search tools use only the standard library (SQLite full-text index). A query first runs a quiet incremental index when the last index is older than 15 s (`--no-index` skips it; an unbuilt database is not built automatically). Put in the project rules: "`doc-search q` before reading any doc above 20 KB; `code-search` before `grep -rn` over source; use `show` to read a definition and `refs` to trace a name".

### Docs (`doc-search.py`)

`python3 -I session-master-kit/doc-search.py index` builds the initial index. Use `q "question" [-k 3] [--cap 1500] [--hybrid|--no-hybrid|--helper|--no-helper]`, `section FILE "Heading"`, `toc FILE` or `stats`. Configure `doc_search.globs` and `doc_search.exclude` to select files.

Ordinary docs queries and `--hybrid` combine BM25 and local semantic ranks when **Semantic search for docs** is on. Use `--no-hybrid` or `--no-helper` for BM25 alone, or `--helper` for helper reranking. Hybrid search uses cached section embeddings and falls back to BM25 if the model or cache is unavailable. See [Configuration](#configuration). One-line table rows come back whole.

**Comparing live searches.** Searches return three results by default, which suits ordinary lookups. Six results are optional. To compare hybrid and keyword search, request six with `python3 -I session-master-kit/doc-search.py q "car repair" -k 6` or MCP `search_docs` with `{"query":"car repair","limit":6}`. One query supplies both rankings. Results 4–6 can reveal a useful file that only keyword search placed in its top three.

If a result helped, optionally run the command printed below the results once. Count sections from 1 and replace `N` with the section number, keeping the supplied token. For example, if the fifth result helped, use `python3 -I session-master-kit/doc-search.py useful TOKEN 5`. Skip reporting if nothing helped or no command appears. The comparison counts whether the file appears in each top three. Live reports are separate from the labelled benchmark.

### Project catalog

Enable `doc_search.catalog` with `true` or an object of project-relative file globs. The defaults scan
`tools/` recursively for Python, shell, JavaScript, MJS and PowerShell files, `docs/tools.md` for examples,
and `docs/decisions.md` and `docs/decisions/**/*.md` for decisions. Each list replaces its default.
Ledger indexing requires an explicit list. Select only files suitable for everyone with access to search.

    "doc_search": {
      "catalog": {
        "tools": ["scripts/**/*.py", "scripts/**/*.sh"],
        "usage": ["docs/commands.md"],
        "decisions": ["docs/design/*.md"],
        "ledger": ["docs/ledger.jsonl"]
      },
      "queries": {"label": ["exports/labels.jsonl"]}
    }

Run `python3 -I session-master-kit/doc-search.py index` after changing settings. The watcher and incremental
updates reuse unchanged sources in the same SQLite database. Catalog records stay separate from `q`.

| Command after `doc-search.py` | Result |
|---|---|
| `tool "verify bundles" [-k 8]` | Paths ranked by header comments, docstrings, argument help and usage lines. Dated scripts appear last. |
| `usage scripts/check.py [-n 8]` | Header and examples mentioning the exact relative path, with source lines. |
| `decision "bundle format" [--since YYYY-MM-DD] [-k 10]` | Dated lines such as `2025-01-03: Keep the manifest` and historical ledger answers with question IDs. The date filter includes the given day. |
| `local label greeting [-k 10]` | Matching records from the configured adapter. |

For a local adapter, export one JSON object per line, for example `{"name":"greeting","text":"Welcome"}`.
Register each adapter under `doc_search.queries` or `code_search.queries` and run that indexer's `index`.
Both CLIs accept `local ADAPTER TEXT`. Names start with a lowercase letter and allow lowercase letters,
digits, underscores and hyphens up to 32 characters. All search terms must match. Exact names rank first.
Optional `project_id` restricts records to one project. Ledger events without a project ID belong to `home`.
The kit reads data only. It never executes adapter code or accepts SQL. Keep each file within 2,000,000 bytes
(32,000,000 for ledgers). Catalog searches, `toc` and `writers` accept up to 512 query characters and
1–100 results. Snippets show up to 400 characters, or 1,000 for `usage`. Metrics omit queries and snippets.

### Code (`code-search.py`)

Run `python3 -I session-master-kit/code-search.py index` once. Use the tool before `grep -rn` over source or before reading a class above 1k lines:

| Question | Command |
|---|---|
| who calls `foo`? | `callers foo [-n 30] [--module PATH]` (call sites by enclosing method; comments and strings are not calls) |
| where is `Foo` / `Foo.bar` defined? | `def Foo`, `def Foo.bar` |
| what is the source for `Foo.bar`? | `show Foo.bar [--pick N] [--lines 120]` (lists numbered choices when ambiguous) |
| where is a name defined, set, tested or used? | `refs NAME [-n N]` (literal name across indexed files, optional limit per group) |
| where does Java assign a value? | `writers NAME [--no-init] [-n 30]` lists assignments, compound assignments and increments by final name, with source lines. It ignores comments, quoted strings and comparisons. Receiver types are unresolved and declaration detection is lexical. |
| what does class `Foo` contain? | `outline Foo [REGEX]` (line and signature per member) |
| what does `Foo.bar` call? | `callees Foo.bar` |
| who uses class `Foo`? | `uses Foo` (`Foo.TYPE`, `new Foo(`, `Foo.member`, plus data-file references) |
| subclasses / interfaces? | `hier Foo` |
| words in names, docs and lightly indexed source lines | `q "token ledger"` (lexical; identifier words work, paraphrases do not) |

`code_search.roots` limits scanning to project-relative folder globs. `include_patterns` is a list of regular
expressions matched against forward-slash paths, for example `["^src/.*[.]py$", "(^|/)Makefile$"]`.
When present, it replaces the legacy `extensions` and `include_regex` filters for source discovery.
`exclude_patterns` adds to `exclude_regex` and applies to source and configured data scans. The
`data_files` and `data_entries` selectors can add files of their own subject to the global exclusions.
Reader declarations supply the default extensions and filenames, including CMakeLists.txt, Makefile
and Dockerfile. VCS, output, vendor and environment directories, lockfiles, minified files and common
secret files are skipped. `max_bytes` defaults to 2,000,000 per file.

Invalid expressions are reported with their setting and pattern, and the previous index is preserved.
The watch loop or a CLI query with auto-refresh applies changes to `include_patterns` or `exclude_patterns`,
reusing still-selected files. An explicit `index` applies other configuration changes. Parser and schema
changes re-index automatically. Python uses the syntax tree and recovers declarations on syntax errors. Other readers
use structured parsers or lightweight declaration patterns. Run `code-search.py --help` for caller support. Reference categories are lexical and depend on the surrounding
syntax. Source displayed by `show` and `refs` comes from the current files at indexed paths.

**Data entries** (opt-in) index data files as key/value entries, in tables `dent` and `dfts`, separate from code symbols (keys documented in `data_index.py`):

    "code_search": {"data_entries": {"extensions": [".xml", ".properties", ".json", ".json5", ".yaml"], "roots": ["data"],
                    "skip_name_suffixes": ["-de"], "max_bytes": 2000000,
                    "xml": {"files": {"catalog": "inventory"}, "elements": [{"tag": "item", "name_attr": "id", "ctype": "item", "ctype_attr": "kind"}]}}}

XML = one entry per file (named by the file stem, type from the root tag via `xml.files`) plus one per configured element; `.properties` = one entry per key; JSON, JSON5 and YAML = scalars and top keys by dotted path. `q` and `def` search code and data (`--code` / `--data` restrict); `outline data/file.xml` lists a file's entries. Broken or oversized files are counted in the `index` summary.

### Switching search implementations

1. Map source roots, limits and exclusions explicitly. Use `data_files.ref_regex` for references and `data_entries` for structured entries. Export domain-specific results through the local adapter.
2. Build both indexes in a fresh `SESSION_MASTER_RAG_DIR`. Check for a `CODE_SEARCH_DB` or `code_search.db` override first. Keep the previous databases separate.
3. Compare known definitions, hierarchy, uses, assignments, headings, domain queries and result counts. Edit a fixture and check refresh, deletion and metrics. Run `python3 -I tests/integration/run.py --only live-dashboard-index,live-index-watch,mcp_search_server,project-registry` in the checkout for transport and watcher parity on synthetic projects.
4. After the results agree, switch callers and the MCP entry point together. Keep one watcher per active index. Preserve the old configuration and databases for rollback.

### Background index (`index-watch.py`)

The watcher records its process start token, project, role and generation. A stop request stays visible until exit is confirmed.
If ownership is unknown, inspect the recorded process before retrying. A live legacy PID alone cannot authorize termination.

`index-watch.py start|stop|status|run [--every 10]` re-indexes code and docs every 10 s at nice 19 with `SMK_SEARCH_NO_METRICS=1` (no `sqlite-metrics.jsonl` rows from the rounds). State: `<state dir>/rag-index-watch.json`; errors: `rag-index-watch.log`. The plugin `examples/plugins/rag_index.py` keeps it running ([PLUGINS.md section 16](PLUGINS.md#16-search-index-keeper)), and the [periodic maintenance](#periodic-maintenance) starts a dead or stuck one again. `stop` records in the state file that the stop was on purpose, so the maintenance leaves it stopped; `stop --restart` does not.

### Agent search usage

`python3 -I session-master-kit/master.py index-use [JOB] [--json]` reads the project transcripts used by session statistics. Omit JOB for registered agents and discovered child logs. JOB accepts an agent name or ID. The JSON array includes the job, provider, model, total `index_searches`, `cli`, `mcp`, `greps` and `whole_reads`. Missing, ambiguous or unparseable logs yield `unknown` counts.

Counts measure calls visible in the log. A query counts even if it finds nothing. Index builds and statistics commands are excluded. The grep count includes Grep tools, grep, rg and sed -n. Whole-file reads include unrestricted Read calls and cat commands. Commands inside scripts and tool calls omitted by the provider are outside these counts. `agent-done` warns at ten or more grep-style calls with no index search.

The pre-tool hook checks for the corresponding SQLite file on recursive source and documentation scans. It offers a command once per session per index without querying SQLite or changing the permission decision. Set `index_hints: false` to disable hints. The `reread_guard.search_dir` setting also applies to these commands.

### MCP server

`session-master-kit/search-mcp.py` serves `search_docs` and `search_code`. The server is off by default: install, upgrade, master claims and `smk setup` leave host MCP settings unchanged, and agent briefs name the `doc-search.py` and `code-search.py` commands only. A registered server adds its tool list to every session of that host, while the commands return the same results.

To switch it on, set `search_mcp: true` in `session-master-config.json`. Then `smk setup` registers the server for the selected hosts, and briefs also name `search_docs` and `search_code`. `smk setup --mcp` registers it for a single run without changing the setting. Preview either form with `--dry-run`. Existing server definitions take precedence, and upgrades never remove a registration. To switch it off, set `search_mcp` to false and delete the `session-master-search` entry from the project files below. Setup backs up each changed file and combines hook and server edits in Gemini CLI settings.

For a docs query (`op=q`), pass `"hybrid": false` to `search_docs` for BM25 alone. Omitting the option or supplying `true` respects the docs switch.

| Host | Project file |
| --- | --- |
| Claude Code | `.mcp.json` |
| Codex | `.codex/config.toml` |
| Gemini CLI | `.gemini/settings.json` |
| Cursor | `.cursor/mcp.json` |
| Kiro | `.kiro/settings/mcp.json` |
| Roo Code | `.roo/mcp.json` |
| OpenCode | `opencode.json` or an existing `opencode.jsonc` or `.opencode/opencode.json` |

Setup prints manual entries for Copilot CLI, Windsurf, Antigravity and Cline. It leaves global files untouched. A changed OpenCode JSONC file is saved as JSON with the original file in the backup. For manual Claude Code configuration, use the following object in the project’s `.mcp.json`.

    {"mcpServers": {"session-master-search": {"command": "python3", "args": ["-I", "session-master-kit/search-mcp.py"]}}}

Build each index once with `python3 -I session-master-kit/code-search.py index` or `python3 -I session-master-kit/doc-search.py index`; the two indexes can be used independently. Both tools take the search text, symbol, class or file in `query`, and `op` defaults to `q`:

| Tool | Operations and options |
| --- | --- |
| `search_code` | `q`, `def`, `outline`, `callers`, `callees`, `uses`, `hier`, `show`, `refs`, `writers` and `local`. For Java `writers`, `"no_init": true` excludes initializers. |
| `search_docs` | `q`, `section`, `toc`, `usage`, `tool`, `decision` and `local`. For `section`, supply `file` and use the query for the heading. For `toc` or `usage`, use the query for the project-relative file. Only `decision` accepts `since` (`YYYY-MM-DD`, inclusive). |

For `op=local`, supply `adapter` with a name configured in that project's [query allowlist](#project-catalog). An optional numeric `limit` from 1 through 100 sets the number of outline lines or the CLI `-k` or `-n` per result group. Outlines default to 100 lines, and `refs` defaults to 100 entries per category. `show` accepts `pick` to select a numbered match and `lines` from 1 through 2000 to cap source output (default 120). `limit` also caps source lines for `show` when `lines` is absent. A section lookup returns one section. Each query value and path is limited to 512 characters. Supply project-relative file paths with forward slashes; parent traversal and links outside the project are rejected. `project` takes a project key or `all`; a combined search returns each project's text under a `[KEY]` label, and the limit applies per project.

Calls with search options read a committed snapshot like the CLI with `--no-index`, even during an index update. Calls with only `query` use the CLI's automatic refresh behavior and trim surrounding whitespace from the output. A missing index, an index of another project or a missing search tool returns a tool error. The metric row gets `"via": "mcp"` and the dashboard shows "Docs RAG (MCP)" and "Code RAG (MCP)" next to the CLI rows.

### Metrics

When write access to an existing index fails, the CLI and MCP calls with only `query` use a read-only connection and include a line saying results may be stale. Run the index command in a writable environment to refresh it.

The dashboard shows successful searches, empty reads, result rows, yield and mean and p95 command latency. Index checks report unchanged files reused, files reindexed, deletions and the latest check and refresh. Metrics omit queries and result text. Reuse divides unchanged files by unchanged plus reindexed files across retained checks. Docs checks run on reads and index runs; code checks on index runs only. A refresh includes additions, changes and removals. Command time includes automatic checks and output.

## Hooks

On a successful master claim or automatic reclaim, SMK installs every hook template for the incoming provider and refreshes the registered hook files already present in the project. Gemini covers Gemini CLI and Antigravity. Windsurf covers Windsurf and Devin Desktop. Codex includes UserPromptSubmit and Stop. Providers without templates get a notice. SMK leaves user-level configuration and host trust unchanged.

When you run a standalone kit outside the project, hook commands include the absolute paths of the kit and the project. Claim again after moving either folder. Check the refreshed paths with `master.py hook-status` and inspect the project settings before sharing them.

Read `master.py inbox` after takeover. The `master-hooks` post identifies the receiving master and fence and lists each settings path, result, command count and events. Inspect the files before trusting them in the host. Changes may require a reload. Each changed file has a sibling `.bak` backup. Invalid or linked settings are reported individually and left alone. A failed merge does not undo the claim.

Hooks connect the kit to the host. Copy the entries from the provider files in `session-master-kit/templates/` (`hooks.claude.example.json`, `hooks.claude.windows.example.json`, `hooks.codex.example.json`, `hooks.gemini-cli.example.json`, `hooks.antigravity.example.json`, `hooks.cursor.example.json`, `hooks.windsurf.example.json`, `hooks.devin-desktop.example.json`, `hooks.copilot.example.json`), or use `smk setup`. More examples are in `examples/hooks/` (for example `claude.settings.hooks.example.json` and its `.windows.` variant, which match the Claude Code template). Validate a settings file after editing (a broken file silently disables every hook). Hooks may take effect only in sessions started after the change.

| Hook event | Command | Purpose |
|---|---|---|
| PreToolUse | `master.py hook` | master-only writes and commands, file claims, plugin `hook_check` decisions; the matcher is `Edit\|Write\|MultiEdit\|Bash` |
| PreToolUse on `Agent` | `agent-brief-hook.py` | blocks agent calls whose prompt names neither the hard-rules file nor `master.py rules --kind K` |
| PreToolUse | `write-gate-hook.py` | install gate (only while its flag file exists) |
| PostToolUse on `Agent` | `master.py agent-hook` | registers the agent |
| PostToolUse | `master.py post-hook` | plugin `on_post_tool` observers, large-output nudge, optional auto-reindex |
| PostToolUse | `context-cap-hook.py`, `reread-guard-hook.py` | opt-in context cap and duplicate-read guard |
| UserPromptSubmit | `master.py prompt-hook`, `main-context-hook.py` | plugin context texts; master role of a restarted session; master context limits, provider policy and quota banners |
| SessionStart | `master.py session-hook` | plugin context texts; master role of a restarted session; master state after a compaction |
| SubagentStop, PreCompact, PostCompact, Notification, SessionEnd | `master.py event-hook` | plugin events; compaction state and guard |
| Stop | `master.py stop-hook`, `feedback-ledger.py stop-hook` | reminder for unnumbered questions, plugin `stop` event, task-loop push, feedback ledger |
| status line | `statusline.py` | Claude plan allowance for the dashboard |

- The Claude Code templates and the Codex template (matcher `^compact$`) have a SessionStart entry for `master.py session-hook`; no other supported host has a session start event that the kit handles.
- All hooks except the blocking ones fail open and exit 0. `hook` exits 2 with `BLOCKED ...` on stderr when it denies a call.
- A hook has about 10 seconds: plugins must be fast.
- Hooks read the protocol of their host automatically: Claude Code (`.claude/settings.json`), Codex (`.codex/hooks.json`), Gemini CLI (`.gemini/settings.json`), Antigravity (`.agents/hooks.json`, camelCase protojson), Cursor, Devin Desktop and Copilot. The hook examples for the same host in `templates/` and `examples/hooks/` contain the same hooks.
- Devin Desktop uses provider key `windsurf`. Set up Devin Local tool hooks with `--provider devin-desktop` (`.devin/hooks.v1.json`). Use `--provider windsurf` for Cascade (`.windsurf/hooks.json`).
- Codex: the examples match the host's native events. Shell checks match `Bash`; the patch handler checks each edited path and both sides of a move; agent checks and registration read `spawn_agent` messages. Merge the example once in a trusted project (`.codex/hooks.json`) and review changed commands with `/hooks`. Installing the kit leaves hook trust to the user. Codex paths fall back to `$PWD` when `CODEX_PROJECT_DIR` is unset.
- `main-context-hook.py` surfaces `QUOTA SKIP` and `QUOTA LOW WARNING`, `PROVIDER POLICY`, `PROVIDER ROUTING` and `DELEGATION INSTRUCTIONS` (see [Providers and quotas](#providers-and-quotas)).
- The `SUB-AGENT MODEL TIERS` reminder appears on the first eligible prompt of each session, after claiming the master role, and again after compaction or a cleared context. The delivery record in `tier-notices.json` is keyed by session ID in the state folder. `agent-brief-hook.py` also includes the reminder on permitted Agent calls in Claude Code and Codex, unless the same session got it already. Provider policy, routing, quota and other live notices are evaluated on every user turn and delivered as described in [Hook notices](#hook-notices).
- Antigravity: optional `"antigravity_shell_default": "ask"` guards `run_command` without auto-allowing shell commands. Pending nudges store `{ts, msg}`, expire after 2 h and are read-modify-written under a lock.
- Neutral environment names work next to the provider-specific ones: `$SESSION_MASTER_PROJECT_DIR`, `$SESSION_MASTER_DIR`, `$SESSION_MASTER_PID`, `$SESSION_MASTER_PROVIDER` alongside `$CLAUDE_*`, `$GEMINI_*` and `$CODEX_*`.
- Windows: use `python` or `py -3` instead of `python3` (the Windows examples do). `$CLAUDE_PROJECT_DIR` works in Git Bash; in PowerShell write `$env:CLAUDE_PROJECT_DIR`, in cmd `%CLAUDE_PROJECT_DIR%`.
- The brief hook only checks that the rules file or the `rules --kind` command is named in the brief; the status-file line and the master's re-check catch agents that skip reading it. The write gate matches path fragments and common write commands; an unusual write can slip through.

Environment variables of the hooks: `MAIN_CONTEXT_POLICY_BUDGET` (seconds, default 3) bounds the provider policy part of the prompt hook (the context banner is still emitted when it does not finish), `SMK_QUOTA_CACHE_ONLY=1` makes quota reads use cached values only, `MASTER_NO_PLUGINS=1` loads no plugin, `MASTER_NO_INBOX_HINT=1` and `MASTER_NO_BUILD_CHECK=1` silence the matching `claim` lines.

### Hook notices

Hook texts are delivered once and then only when they change, so long sessions do not pay for the same lines on every turn. The delivery record per session is kept in `tier-notices.json` in the state folder.

- **Provider block** (`PROVIDER POLICY`, `PROVIDER ROUTING`, `DELEGATION INSTRUCTIONS`, `QUOTA SKIP`, `QUOTA LOW WARNING`, the search index notice): in full on the first prompt of a session, after a new master claim and after a compaction or a cleared context. Afterwards a change gives one line, `PROVIDER UPDATE: KIND: new text | KIND cleared`; a moving percentage alone (`45% left`) is no change.
- **Inbox, waiting and task loop lines, question reminders, watchdog lines and plugin texts** of `prompt-hook` and `main-context-hook.py` are shown again only when their text changed. Percentages are ignored for this comparison. A line one hook printed is not repeated by the other.
- **Always shown:** the role of a restarted master, model warnings, the `CRITICAL` pre-compaction line, the hard-limit line and blocked calls.
- **CONTEXT line:** once at the soft limit, then every 10k tokens (see [Limits per check](#limits-per-check)).
- **LARGE OUTPUT and LARGE FILE TIP** (PostToolUse): at most once per session and type, one short line, never for pictures or other binary files (by suffix, else a NUL byte in the first 4 KB). The record survives a compaction.
- **Task loop texts** are one short line each, for example `Start T4, T5 (5 pending, 1 agent; order claude, gpt).` or `Waiting: T7 — 1-minute load 12.5 > 12`; the rules behind them are in [Task loop and lease locks](#task-loop-and-lease-locks).

### Command audit

Set `command_audit: true` in the installed `session-master-kit/session-master-config.json` to record events delivered to the kit.
The default is off. The audit never registers hooks, edits provider settings or answers permission requests.

```sh
python3 -I session-master-kit/master.py command-audit
python3 -I session-master-kit/master.py command-audit --json
```

- `hook` records a shell start after the kit checks pass. It logs kit blocks separately for all tools.
  A start alone does not establish execution.
- `post-hook` records shell finishes. A structured error or nonzero exit code counts as a failure.
- `event-hook` can observe `PermissionRequest`, `PermissionDenied` and `PostToolUseFailure` when the host forwards them.
  A request alone says nothing about the decision. Zero requests can also mean the host sent no permission events.

The report pairs each finish with one earlier start by protocol and a hash of the session, agent (if present)
and call IDs. Missing session or call IDs leave events unmatched. The text report shows the 20 most frequent
permission and block groups. JSON includes every group. Cause labels classify reported reasons by keyword.
An unknown reason stays `unknown`. Command shapes such as `pipeline` and `redirect` describe syntax in the
first 4,096 characters, including quoted text. They are clues for investigating repeated prompts.

The local `<state_dir>/command-audit.jsonl` holds UTC timestamps, event and protocol labels, hashed IDs,
shapes, cause labels and failure flags. It omits commands, paths, raw reasons, prompts and tool output.
At 1 MiB the kit keeps roughly the newest half of the log. A busy lock or write error can drop an event.
The report skips damaged rows and reads retained events even after recording is disabled.

## Plugins

A plugin is a Python file that adds a project's own features beside an unmodified `master.py`: commands, lines printed by `claim`, `status` and `status-all`, handlers for lifecycle events, extra pitfall lines in `brief JOB`, text added to the session context, and allow or deny decisions in the PreToolUse hook (`hook_check`). The project keeps `master.py` identical to the kit copy, so a kit upgrade is a plain copy. The development guide, API reference, events table and worked examples are in [PLUGINS.md](PLUGINS.md).

**Trust.** Plugins are local project code with the same trust as `master.py`: they run in the same Python process with the same permissions. The kit never downloads, fetches or updates plugins; only files in the configured folders or files are loaded. Review a plugin like any other script in the repo.

**Layout.**

```
<project>/
  session-master-kit/
    master.py, VERSION, templates/, ...   # kit files: replaced by `master.py install`
    plugins/                        # project plugins including the optional task progress plugin
      deploy_gate.py
      my_feature.py
      _helpers.py                   # names starting with "_" are not loaded as plugins
    session-master-config.json      # "plugins": {...} (folders, enabled/disabled lists, one config section per plugin)
~/.cache/claude-master/<project folder name>/   # state dir (CLAUDE_MASTER_DIR overrides)
  plugins/<plugin>/                 # per-plugin state: api.state_path(NAME) files + plugin.log (api.log)
```

The kit ships example plugins in `examples/plugins/` (not loaded until copied): `deploy_gate.py`, `keep_awake.py`, `activity_log.py`, `task_progress.py`, `disk_space_guard.py`, `cloud_guard.py`, `master_notes.py`, `fast_handover.py`, `host_telemetry.py`, `provider_quota_plugin.py`, `rag_index.py`.

**Install a plugin.**

1. Create `session-master-kit/plugins/` and copy or write a `.py` file there, for example `cp <kit>/examples/plugins/deploy_gate.py session-master-kit/plugins/`.
2. Configure it in `session-master-kit/session-master-config.json` (all keys optional):
   ```json
   "plugins": {
     "enabled": ["deploy_gate"],
     "disabled": [],
     "dirs": ["session-master-kit/plugins"],
     "files": [],
     "deploy_gate": {"folders": ["dist"]}
   }
   ```
   Without `"enabled"` every plugin in the folders loads; with it, only the listed ones. `"disabled"` turns single plugins off (never imported). `"dirs"` replaces the default folder (paths relative to the project); `"files"` adds single plugin files. `dirs`, `files`, `enabled` and `disabled` are reserved and cannot be plugin names. `"<plugin name>": {...}` is that plugin's config section (`api.config()`). Environment `MASTER_NO_PLUGINS=1` loads no plugin (one command, to rule a plugin out while debugging).
3. Verify with `python3 -I session-master-kit/master.py plugins --check` (exit 0 = every plugin loaded; exit 1 lists each problem) and `master.py plugins` (one line per plugin: `LOADED name version | commands, claim/status/brief/hook counts, events`, or `FAILED`, `SKIPPED`, `DISABLED`, `WARNING`). `--check` imports the plugins and calls `register(api)`; it runs no plugin command or callback.
4. Plugin commands appear at the end of `master.py --help`. Hook checks need the existing `master.py hook` PreToolUse entry (no new hook entry).

**Plugin errors.** Return an integer status from a plugin command. If a kit library call raises `KitError` and the command lets it propagate, the CLI preserves its status and prints any diagnostic.

**Debugging hooks.** Check stderr for plugin callback errors. If a hook silently allows a call, look in `<state_dir>/hook-errors.log` for an unexpected failure in the hook handler. Hook failures record only the UTC time, hook name and exception type. The same log also contains [master lock timeouts](#lock-diagnostics).

**API.** A plugin is a module with optional `version` and `requires` and a required `register(api)`. Registration calls: `api.command`, `api.on_claim`, `api.on_status`, `api.on`, `api.brief_pitfalls`, `api.hook_check` (any deny blocks; deny wins over allow), `api.on_prompt`, `api.on_session_start`, `api.on_post_tool`. Utilities: `api.config`, `api.state_path`, `api.log`, `api.emit`. Actions: `api.post`, `api.ask`, `api.task`, `api.spawn`, `api.after_demo`, `api.lock`, `api.sqlite`, `api.notify`, `api.run`. Plugins never start agents.

**Events** (`api.on`): `agent_add`, `agent_done`, `proc_add`, `proc_end`, `q_add`, `q_asked`, `q_answer`, `t_add`, `t_status`, `t_done`, `t_tokens`, `ledger_event`, `handover_check`, `master_claim`, `inbox_post`, `brief_written`, `after_demo_queued`, `after_demo_done`, `stop`, `session_start`, `subagent_stop`, `pre_compact`, `post_compact`, `notification`, `session_end` and custom `plugin.<plugin>.<event>`. Payload fields: [PLUGINS.md section 4.3](PLUGINS.md#43-events).

**Migrating local edits.** A project that edited `master.py` locally moves each change into a plugin, one at a time, running `master.py plugins --check` after each move: [PLUGINS.md section 7](PLUGINS.md#7-adopting-plugins-in-an-existing-project).

**After a kit install.** Check the replacement notice for `plugins/task_progress.py` and run `master.py plugins --check`. A mismatched `requires` declaration skips the plugin. In API 11, every `loop_tick` registration needs an explicit interval. For example, use `api.on("loop_tick", check_queue, interval_seconds=300)` with `requires = ">=11.0"`. A missing interval fails registration. See [periodic plugin work](PLUGINS.md#55-periodic-plugin-work).

**Optional plugins.**

- **Task progress and the task loop** (`task_progress.py`): see [Task loop and lease locks](#task-loop-and-lease-locks). With the plugin installed, a percentage reported with `t-est --pct` wins, including zero; otherwise progress is active elapsed time divided by the estimate, held at 99 % until completion. Idle and blocked states pause a running estimate. A started task (in progress, review, or paused or blocked after work began) without an estimate or percentage gets a fallback estimate in the dashboard: the median active time of finished tasks of the same project and category, else the same category, else all tasks (each scope needs 3 finished tasks, samples count at most 4 hours), else 30 minutes. For a running agent, the fallback uses at least 30 minutes and counts only work since the earliest active agent started. Total elapsed time includes earlier attempts. The progress source is `similar` ("est. from similar tasks"). A typed estimate or percentage always wins, and nothing is written to the ledger or the database. A task that is not started shows no bar. Update the project's copy from `examples/plugins/task_progress.py` for a fresh elapsed clock and automatic percentage estimates after reopening a task.
- **Master notes** (`master_notes.py`): sub-agents use `q-request` to save a structured question request to shared plugin state and notify the master inbox. The master reviews with `q-requests`, then `q-promote` creates a real master-owned `Q` entry or `q-dismiss` records the reason. `api.ask` and `q-add` stay master-only. Append-only improvement ledger: record fixes with `improvements add --kind bug`, including evidence and the task ID; the verified master appends to `docs/master-improvement-ledger.jsonl`. `improvements comment MI-0001 --text "..."` (or **Comment** in the dashboard) adds a timestamped instruction. When idle, run `improvements queue` and execute the resulting numbered tasks; existing links and blocked notes are skipped. See [PLUGINS.md section 14](PLUGINS.md#14-master-notes-and-sub-agent-question-requests).
- **Host telemetry** (`host_telemetry.py`): `master.py host-telemetry [--json] [--limit N]` reviews events and `host-telemetry record` adds a local observation. Events expire after 30 days or 1,000 records on write. `SESSION_MASTER_HEALTH_SAMPLES=1` collects lifetime CPU percentage and resident bytes on Linux and macOS with an exposed provider PID. Post-tool heartbeats are limited to once a minute per session. No raw prompts, code, process arguments or identifiers are sampled; a missing heartbeat alone cannot identify a termination cause. See [PLUGINS.md section 15](PLUGINS.md#15-host-telemetry).
- **Provider quota** (`provider_quota_plugin.py`): `master.py quota ...`, see [Providers and quotas](#providers-and-quotas).
- **Fast handover** (`fast_handover.py`), **keep awake**, **deploy gate**, **activity log**, **disk space guard**, **cloud guard**: see the plugin files and [PLUGINS.md](PLUGINS.md).
- **Search index keeper** (`rag_index.py`): see [Search](#search).

## Providers and quotas

**First install.** For a project without provider settings, the installer enables Claude Code (`claude`), Codex (`gpt`) and Ollama (`ollama`) for delegation. The same first install sets the quota thresholds to a low-quota warning at 5% remaining and an automatic skip at 2%. Upgrades and reinstalls keep the provider preferences already saved. Each provider still needs its CLI and credentials or a local model. Other hosts can run the master. To delegate to one, turn on **Providers → All** and enable that host.

**Data routing.** Delegated agents can send briefs and project content to a different provider. Review the enabled providers before assigning work. **Providers → Settings → Master provider only** follows the current host for delegation. The helper LLM has separate routing and can use other installed CLIs in this mode. Set `helper_llm.enabled` to `false` to disable it.

**Providers.** The `session-master-kit/providers/` package holds one file per AI host (`base.py` is the interface). The registry (`providers/__init__.py`, code in `smk/providers/`) lists the ids in `PROVIDERS` (`smk/providers/registry.py`) (detection and display order; the first id is `DEFAULT_PROVIDER`): `claude`, `gemini`, `gpt`, `cursor`, `windsurf`, `cline`, `opencode`, `aider`, `copilot`, `kiro`, `kimi`, `ollama`. Each provider has CLI, process and environment detection, `PROVIDER_METADATA`, `DEFAULT_MODEL_TIERS`, tool aliases, hook wire-protocol adapters and transcript parsers. Local Ollama models cost $0. Detected executables: `claude`/`claude-code`, `agy`/`gemini`/`antigravity` (including `--add-dir=<repo>`), `codex`/`@openai/codex`, `kimi` (Kimi Code, config under `~/.kimi-code` or `$KIMI_CODE_HOME`). For Claude Code the nearest ancestor process whose command is `claude` / `claude.exe` (quoted paths with spaces handled) or `node`/`bun` running a claude-code script is the session.

**Dashboard settings.** The Providers settings (also `PATCH /api/v2/settings`) manage the allowed session providers, model tiers, provider limits and free-text routing instructions, the global delegation instructions and the quota thresholds. They reach the master through `main-context-hook.py` as `PROVIDER POLICY`, `PROVIDER ROUTING` and `DELEGATION INSTRUCTIONS`. Model discovery uses the OpenAI catalog from Codex `model/list` and Ollama `GET /api/tags`; these checks run no inference. The dashboard caches a complete Codex result for 60 seconds and retries failures after 15 seconds. A missing CLI or failed probe shows an availability warning. Other providers take manual model IDs; configured tiers still guide routing. Each provider has separate master (hard and soft) and sub-agent context limits, which apply to models without a limit of their own (see [Context limits and compaction](#context-limits-and-compaction)); the next-task loop defaults to enabled. Saving sends only the fields that changed. Settings are stored in `general-settings.json` in the state dir. **Tier question.** `master.py claim` adds one open question for each enabled provider (`enabled_providers`; the session's provider while `follow_master_only` is on) whose tier table has no usable model: a tier with no name, or a name that equals or is contained in none of the provider's model ids when the list (`provider_models` in the configuration, else the built-in known models) is not empty. Aliases and family names match as substrings (`opus` matches `claude-opus-5-5`, `_` reads as `-`). The question lists all missing tiers of the provider, recommends per tier the first listed model of that family (`family_tier`; "no listed model fits" otherwise), defaults to (a) use the recommendation (to (b) keep the names when a tier has none), and names `model_tiers.PROVIDER` in the configuration or the dashboard Providers settings as the place to apply it. Its Where field `tier-models:PROVIDER:TIERS` is the key: no second question while one for the provider is open, none again for the same tier set once answered. A provider without a list gets no question, and the check makes no network call. Nothing is configured automatically.

**Quota checks** (`provider_quota.py`, plus `examples/plugins/provider_quota_plugin.py` for `master.py quota`). Run `python3 -I session-master-kit/provider_quota.py status|check <prov>|set <prov> --remaining-pct N [--window weekly|daily|5h] [--resets-at ISO]|clear <prov>`. Sources, first match wins:

1. live account limits through the authenticated `codex app-server` for Codex and the signed-in GitHub CLI (`gh`) for Copilot;
2. a manual or dashboard override (`quota set`, expires at its `resets_at`);
3. the optional `provider_quotas.probe_commands.<provider>` command (JSON with `remaining_pct`, or text where the number before `%` is the remaining percentage; string commands run through `sh -c`, on Windows through `cmd`);
4. provider-native signals (Codex rollout rate limits, `agy usage --json` and the Antigravity 429 log for Gemini, Claude rate-limit errors in transcripts, which only ever yield 0 % or nothing), then recent transcript rate-limit errors;
5. local 24 h / 7 d budgets (`provider_quotas.budgets`).

**Login required.** When a quota probe reports HTTP 401, an expired token or a missing login, the Providers panel and `provider_quota.py status` show the sign-in command. For example, run `codex login` for Codex, then `python3 -I session-master-kit/provider_quota.py status --refresh` to check again. Copilot checks run at most once every five minutes.

Until the probe succeeds, `check` exits with code 2 and reports `login_required` with no percentage. The kit skips that provider for new jobs, including explicit provider selections, even with `skip_exhausted` disabled. The state folder records the failed probe source in `provider-login-errors.json`. A timeout, cached telemetry or a manual quota override cannot clear the warning.

**Retiring a custom probe.** If you removed a failed command from `provider_quotas.probe_commands.<provider>`, run `python3 -I session-master-kit/provider_quota.py retire-probe <provider>` for that provider. The command clears only that custom probe failure after a fresh authenticated account reading and a successful locked update. If the provider has no built-in account probe, restore the command and run `check <provider> --refresh` to retry it. A command still configured under the same provider key uses this ordinary retry path.

A Claude percentage such as "1 % weekly" therefore comes from a manual override or the status line. `statusline.py` (settings.json `statusLine`) reads the JSON Claude Code sends on stdin, prints one line (`Opus · 5h 12% · week 13%`) and writes `rate_limits` (5 h and weekly used percentages, reset epoch) to `<state dir>/claude-statusline.json`. `provider_quota.py` reads it as the Claude allowance (windows past their reset are dropped; a file older than `provider_quotas.claude_statusline_stale_hours`, default 6, is marked stale) and, when the file is missing or older than `provider_quotas.claude_usage_ttl_seconds` (default 300), refreshes it with `claude -p /usage` (headless hosts draw no status line). The script itself uses no network and fails open.

Copilot's optional account snapshot comes from `gh api /copilot_internal/user` at most once every five minutes per state folder. The provider card and Model tiers dialog show the plan, the remaining units for each reported allowance, the reset date and the overage setting. Free-plan premium requests with zero entitlement are marked **Not included**. OpenCode shows **No published limit** when no quota percentage is known. A recent HTTP 429 in its store can trigger **Rate limited** with the percentage still unknown.

**Reserved allowance.** `provider_quotas.reserve.<provider>` keeps a scarce allowance for chosen kinds of work: `{"floor_pct": 20, "kinds": ["art"], "hard_stop_pct": 5, "stale_hours": 24}`. While the provider has less than `floor_pct` left, `brief` recommendations, helper backends (`cached_order`) and tasks bound to it with `t-set --only-provider` (held with the reason in `t-list`, loop hints and `brief`) skip it for every kind not listed in `kinds`; the listed kinds (`--kind art`, or the task category) may use it while more than `hard_stop_pct` (default: the block threshold) is left. The recommendation prints, for example, `gpt: 13% reserved for art, resets in 5 days; next eligible: claude`. A reading older than `stale_hours`, a provider without a reading and a reading whose reset time has passed never exclude it; the note says `reading is 30 hours old, reserve not applied`. An explicit `--provider` still wins. Without the section nothing changes.

**Low-reserve instructions (Limits dialog).** Below the Instructions field of a provider's Limits dialog, "Low below (%)" and "Low-reserve instructions" set the same reserve from the dashboard (`provider_rules.<provider>.low_below_pct` and `.low_instructions` in the general settings, saved through `PATCH /api/v2/settings`). It is one setting with `provider_quotas.reserve.<provider>.floor_pct`: the dashboard value wins and, when it has text, so do its kinds. Empty text with no configured entry has no effect. While the provider's fresh reading is below the value, `brief`, loop hints, helpers and launches apply the text: `only: art, video` (only these kinds may use the provider; others are routed elsewhere), `not: code` (only these kinds are kept away), `use: PROVIDER or MODEL` (the provider is skipped and the named provider preferred); several forms are separated by `;` or new lines. Any other text has no effect on scoring and is printed word for word in the recommendation and in a `LOW-RESERVE INSTRUCTIONS` block of the job brief. Above the value the normal rules apply again, also after a reset or when the reading is stale (the recommendation then says so). The provider row shows `low now: 8 % left` while it applies.

**Reviews of the selected project.** With a project registry, `brief` ranks models by the verdicts recorded for the selected project only and prints `4 local reviews`, or `using quota, too few reviews` when no model of the kind has three judged runs there (the quota order decides). Without a registry all verdicts are pooled as before.

**OpenRouter free requests.** With an active OpenRouter login, the OpenCode row also shows the remaining free requests for the UTC day. This count has no effect on OpenCode's quota, availability or ranking. Set `provider_quotas.openrouter_free_requests` to `false` to disable the lookup and hide the count. By default the kit reads the key from OpenCode's database in read-only mode, falling back to `auth.json` in the same directory. It sends the key only to `GET https://openrouter.ai/api/v1/key` and refuses redirects. Each state folder caches only the attempt time and the reported counts. Requests are at least ten minutes apart, including after failures. The line is omitted when no current count is available.

The dashboard reads usage metadata from `~/.copilot/session-store.db` and `$XDG_DATA_HOME/opencode/opencode.db` (default `~/.local/share/opencode/opencode.db` on all platforms). It matches session working folders to the project and its registered copies. OpenCode usage includes the cost recorded by the host, including $0 for free calls. Copilot cache reads and writes each appear once in their own series. A provider can implement `usage_events` for usage recorded outside transcripts.

`main-context-hook.py` reports `QUOTA LOW WARNING` at 5% remaining or less and `QUOTA SKIP` at 2% or less for new projects with automatic skipping enabled. Projects without saved or configured thresholds use 20% and 5% respectively. The hook reads cached results for enabled providers. The dashboard and `provider_quota.py status|check` refresh the caches. `quota check` without `enabled_providers` suggests only providers installed on this machine.

**Task loop quota gate.** The task loop pushes only when fresh local quota data confirms capacity above the blocking threshold (see [Task loop and lease locks](#task-loop-and-lease-locks)).

## Foreground agent jobs

From the project root, start a supported provider with a filled, checked brief. Use the second example only to resume a saved session. To send instructions during a run, use [`agent-message send JOB TEXT`](#messages-to-running-agents) where supported and check delivery receipts. For a successor after handoff, use `brief JOB --continue`.

```sh
python3 -I session-master-kit/master.py agent-run t12-review brief.md --task 12 --kind review --provider gemini --limit 45
python3 -I session-master-kit/master.py agent-run --follow-up t12-review correction.md
```

The launcher records the owner, provider, model, effort, job kind and task links before the worker starts. No separate registration is needed. It uses `--task N[,N]`, `TASK=N`, the registered assignment or the job prefix (`t12-`, `t12a-`, `t12-t15-`), in that order. A conflicting assignment stops the launch. A missing assignment produces a warning.

An external wrapper that delegates to `agent-run` can pass a fresh `--run-id ID` on each invocation, including a follow-up. Use 1–128 ASCII letters, digits, dots, underscores or hyphens. The worker receives the ID in `SESSION_MASTER_RUN_ID`. Automatic follow-ups get their own IDs. The provider session ID is independent and survives a resume.

| Job kind | Default tier |
|---|---|
| `code`, `fix`, `review`, `translate` | `mid` |
| `hard` | `top` |
| `sweep` | `light` |

Override individual kinds with a top-level setting such as `"agent_kind_tiers": {"review": "top", "scan": "light"}`. Each provider's `model_tiers` supplies the model and optional effort. A matching brief takes precedence over the kind. Use `--model` for a tier or model ID and `--effort` to override the effort. To exclude light models for selected jobs, set `"agent_block_light": {"gpt": ["code", "hard", "fix"]}`.

The working directory defaults to the project. With `--root DIR`, keep absolute paths into the original project out of the brief except for the status, work and index paths and the instruction to read the configured hard rules first. Project wrappers can pass `--work-dir DIR`, `--status FILE` and `--ground-rules FILE`. Registered work and status paths must agree with these options. Use `--provider-arg=ARG` once per additional provider argument. The launcher rejects conflicting permission, output and session options.

A follow-up uses the saved session ID, model, effort, working directory and sandbox. It reopens the record and sends only the new text. For a job that predates the registry, supply both `--provider P` and `--work-dir DIR` on the first follow-up. The launcher reads quoted assignments from `session.env` as data. If that file is missing, it checks the Codex startup header, the saved `agy.json` response or the Kimi stream in `kimi.log`. The current project sandbox policy applies to imported jobs.

| Provider | Full job | Sandbox |
|---|---|---|
| `gpt` (default, aliases `openai`, `codex`, `codex-cli`) | `codex exec -c allow_login_shell=false` with the prompt on stdin | `workspace` (default) gives `--sandbox workspace-write` and adds the job folder and shared index folder (`SESSION_MASTER_RAG_DIR` or `<state>/rag`) as writable directories |
| `gemini` (alias `agy`) | Antigravity CLI with JSON output and a saved conversation ID | Default CLI permissions and the same read-only git guard |
| `kimi` (aliases `kimi-code`, `kimi.ai`) | `kimi -p` with `--output-format stream-json` and `-S` for follow-ups | Kimi prompt-mode auto permissions and the same read-only git guard |
| `claude` (alias `claude-code`) | `claude -p` with `--output-format json`, `--resume` for follow-ups, `--add-dir` for the job and index folders and a lean start (below) | The project's own Claude Code settings, hooks and permissions apply, with the same read-only git guard. The launcher never passes a permission mode or a flag that disables hooks, and a tool call that needs a prompt is denied |
| Other providers | Agent jobs unsupported | — |

Before starting, the runner checks quota and login state. It warns at 10% remaining or less and refuses at 2% or less. Gemini also requires at least 5% in its five-hour window when available. A low balance returns 4 before registration or changes to job files. Unknown quota permits launch.

For all foreground providers, `--limit MINUTES` accepts positive fractional minutes and defaults to 60. A timeout stops the worker process group and its descendants and returns 124. On POSIX, an inherited launch token also identifies detached descendants. The watchdog warns when an active process tree exceeds 45 minutes and includes its deepest command. Gemini requires a JSON response with a nonempty answer and a fresh `STATUS: DONE`. A `sweep` job can finish without a status file. On early exit 3 or an unfinished response, Gemini checks quota and resumes the same conversation up to three times within the original deadline. A block, failure or handoff stops continuation. Unfinished jobs return 3 and retain their work. A malformed response or changed conversation ID fails the run.

Kimi Code jobs use the configured CLI model by default. Set `model_tiers.kimi` or `--model` to a configured Kimi model alias to select another model. Prompt mode enables auto permissions itself (the explicit `--auto` flag conflicts with `-p`). The job and index directories are passed with `--add-dir`. To replace auto-discovered skills, use `--provider-arg=--skills-dir --provider-arg=DIR`. Follow-ups use the saved session ID instead of `--continue`, which selects the latest session in the working directory. The final assistant reply and `session.resume_hint` are read from stdout. `kimi doctor` validates the local configuration without an API request. Kimi stream JSON does not report token totals or account allowance, so those values are unknown unless supplied independently.

Claude Code jobs use the model and effort of the tier (`--model`, `--effort`) or the CLI's own default. The prompt file is named in the message (`Read the instructions in prompt.md and carry them out.`). The JSON result supplies the final reply (written to `report.md`), the session ID for `--resume` and the token count (input, cache and output tokens). A missing result, session ID or reply, or `is_error`, fails the run. `--provider-arg` accepts `--add-dir`, `--max-turns`, `--max-budget-usd` and `--append-system-prompt`; permission, hook, output and session options are refused. The child is an agent: the launcher removes the parent session's variables (`CLAUDECODE`, `CLAUDE_PID`, `CLAUDE_SESSION_PID`, `CLAUDE_CODE_SESSION_*`, `CLAUDE_CODE_CHILD_*`, `CLAUDE_CODE_MESSAGING_*`, `CLAUDE_CODE_ENTRYPOINT`, `SESSION_MASTER_PID`, `SESSION_MASTER_SESSION_ID`, `SESSION_MASTER_FENCE_TOKEN`, `SESSION_MASTER_PROVIDER`), so it never acts as a second master. `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` are removed too, so the job uses the subscription login. A project that bills through an API key sets `"agent_api_keys": {"claude": true}` in `session-master-config.json`. The diagnostic output goes to `claude.stderr.log`.

Claude Code agents start lean: no skills or slash commands (`--disable-slash-commands`), no MCP servers (`--strict-mcp-config --mcp-config '{"mcpServers":{}}'`) and only the built-in tools Bash, Read, Edit and Write (`--tools`). This removes most of the tool and skill descriptions from every request of the job. The project's settings files, hooks, permissions and deny rules, `CLAUDE.md` and the output style still load, because hooks and permissions come from the settings files and none of them depends on a skill or an MCP server. Configure it in `session-master-config.json`:

```json
{ "agent_lean_start": { "claude": true } }
```

`true` (the default) uses the four tools, `false` keeps the CLI's normal start, and a non-empty list of tool names (for example `["Bash", "Read", "Edit", "Write", "Grep"]`) replaces the four tools. Three per-job options of `agent-run` add what a job needs:

| Option | Effect |
|---|---|
| `--with-tools TOOL[,TOOL]` | Adds built-in tools, for example `--with-tools WebSearch,WebFetch` for a web job |
| `--with-mcp NAME[,NAME]` | Adds the named servers of the project's `.mcp.json`; the launcher writes only those definitions to `claude-mcp.json` in the job folder and passes that file. An unknown name fails before launch |
| `--full` | The CLI's normal start with skills, all configured MCP servers and all tools; it cannot be combined with the other two |

A follow-up (`--follow-up` or a queued message) reuses the start options of the job's first run and refuses new ones; a run saved before this setting existed resumes with the normal start. With `agent_lean_start.claude` set to `false`, `--with-tools` and `--with-mcp` change nothing. Other providers have no equivalent and keep their normal start; they refuse `--with-tools` and `--with-mcp`.

Codex has a separate startup header limit of 64 KiB and 60 seconds. Use `--startup-timeout SECONDS` to change the time limit. The earlier of the startup and job deadlines applies until the header ends. For an uncapped Codex job, pass `--no-runtime-limit` instead of `--limit` on each invocation, including `--follow-up`. Startup limits and stop requests still apply. Gemini starts at process launch and returns its conversation metadata with the final response, so its output uses the job deadline.

A handled stop signal cancels the private worker group and fails queued messages. After abrupt launcher death, a new invocation checks the previous owner and worker group before touching outputs. A live or unverified group blocks the launch. Check the recorded worker and its descendants before retrying. A stopped run with no exit record is marked `INTERRUPTED`.

To disable the sandbox for this project, add the following top-level setting to `session-master-kit/session-master-config.json`.

```json
{ "agent_sandbox": { "gpt": "off" } }
```

**Warning** — `off` selects `--sandbox danger-full-access`. The agent can write everywhere your account can and use the internet. Both modes put a read-only git guard first on PATH. It prevents accidents only. An absolute path to git bypasses it. Invalid values produce a diagnostic and use `workspace`. The Codex `helper ask` command stays read-only.

The default work folder is `tooling.agent_cache_dir/JOB` or `<state>/agents/JOB`. Inspect `prompt.md`, `codex.log`, `agy.log`, `claude.log` or `kimi.log`, and the final `report.md`. Gemini keeps numbered follow-up and continuation prompts and the latest stdout and stderr in `agy.json` and `agy.err`. Kimi captures its diagnostic output in `kimi.stderr.log`. The launcher prints the exit code, token count, elapsed seconds and report. It appends one record per run to `<state>/agent-runs.jsonl`, including usage across continuations. Use `--runs-log FILE` for a second JSONL destination.

After queued messages, the launcher can finish the current unarchived job once the worker exits, the run and launcher still match, history is saved and there is a final status (or a successful `sweep` with no status file). Check the outcome. For incomplete runs reconcile the evidence before manual `agent-done`. Keep manual usage and verdict records where required. Task review, approval, closure and work-folder cleanup remain separate.

## Helper LLM (optional local model)

A free model on an Ollama-compatible server (this machine or another one on the network) can take small background jobs whose result no agent step depends on. It is on by default whenever a backend is available (an installed AI CLI, or Ollama with a configured model) and never needed: every call has a deadline and a fallback without the helper, only one request runs at a time per state folder, and hooks never call it (`session-master-kit/helper_llm.py`).

**Search reranking.** With the helper on, `doc-search.py q` and `code-search.py q` fetch the best `rerank_top_n` keyword matches (BM25), let the helper order them and print the best `-k`. Two modes:

- **embed** (`embed_model` set, recommended): the question and every candidate are embedded (`POST /api/embed`, older servers `/api/embeddings`) and ordered by cosine similarity. Vectors are cached per model and text in `<state>/helper-embed.sqlite`, so a repeated search needs one small request. `master.py helper index [--docs] [--code] [--limit N]` fills the cache for every indexed doc section and code symbol; run it in the background after large doc changes (while it runs, searches use the keyword order).
- **chat** (only `model` set): the candidates are sent as numbered passages (`POST /api/chat`, older servers `/api/generate`) and the answer's numbers give the order. Slower; suited to fast hosts.

The keyword order is printed unchanged when the helper is off, has no model, is busy with another request, cannot be reached within `connect_timeout`, fails, or needs longer than `search_timeout` for the whole rerank. An unreachable or failing server is skipped for `down_ttl` seconds (`<state>/helper-llm-down.json`), so a sleeping host costs one short connection attempt, not one per search. A one-line note on stderr says what happened (`reranked by helper ...` or `helper not used (...); keyword order`); stdout keeps its format. `--no-helper` forces the keyword order for one search, `--helper` reranks even with `"search": false`.

**Commands.** `master.py helper status [--json]` prints the configuration, whether the server answers, whether the configured models are installed (`GET /api/tags`), every provider with its binary, headless capability, enabled flag, model and last latency, and the median and last latency per operation. `master.py helper ask [--backend B] [--model M] [--timeout S] [--system TEXT] [--json] PROMPT` (or `-` to read the prompt from stdin) prints one answer; exit 3 when the helper is off, busy or every backend fails. Timings, counts and the backend name go to `<state>/helper-llm.jsonl`; prompts, queries and answers are never written.

**AI CLI backends.** Besides Ollama, `helper ask` can use the AI agent CLIs installed on the machine: one non-interactive call each (prompt on stdin or as one argument, a fresh temp folder as working directory, no tool or edit permission where the CLI has such a flag, process group killed at the deadline):

| Backend (provider id) | Command | Prompt |
|---|---|---|
| `claude` | `claude -p --no-session-persistence --safe-mode --tools= [--model M]` (default model `haiku`) | stdin |
| `gemini` | `gemini [-m M] -p PROMPT` | argument |
| `gpt` (`codex`) | `codex exec --sandbox read-only --skip-git-repo-check --ephemeral [-m M] -` | stdin |
| `opencode` | `opencode run [-m M] PROMPT`; only free models (`opencode/...-free` or `...:free`) | argument |
| `aider` | `aider --no-git --no-auto-commits --no-pretty --no-stream ... [--model M] --message PROMPT` | argument |
| `copilot` | `copilot -p PROMPT -s --no-ask-user --no-custom-instructions --deny-tool=shell --deny-tool=write [--model M]` | argument |

Cursor, Windsurf, Cline and Kiro have no headless mode here and are only detected. Detection is `shutil.which` (cached per process, no network). Backends are tried in order until one answers; a timeout (the budget is split between the backends still to try), a non-zero exit or an empty answer goes on to the next one. A `backends` list enables its entries in order. The default `auto` uses cached quota and breaks ties in the order ollama, opencode, claude, gemini, gpt, copilot, aider. Exhausted backends are skipped. An explicit `enabled_providers` list restricts the helper to installed CLIs on that list. With **Master provider only** or no list, all installed helper CLIs are candidates. OpenCode also needs a free model. Ollama counts as local and fails fast without a model. The master switch `helper_llm.enabled` is automatic: on when at least one backend is available; `false` or the environment variable `SESSION_MASTER_HELPER_LLM=0` forces it off. Search reranking uses only Ollama and the CLIs named in `"backends"` (a listed backend switches chat-mode reranking on without `model`), because plan CLIs rarely answer within `search_timeout`. Models: `"backend_models": {"claude": "haiku", "opencode": "opencode/NAME-free"}` (Ollama uses `model`).

**Configuration** (`session-master-config.json`; all keys optional, values shown are the defaults):

    "helper_llm": {"enabled": null, "host": null, "model": "", "embed_model": "",
                   "timeout": 120, "search": true, "search_timeout": 8, "rerank_top_n": 12,
                   "connect_timeout": 1.5, "down_ttl": 60, "options": {"temperature": 0},
                   "keep_alive": null, "think": null, "ipv4_only": false,
                   "backends": [], "backend_models": {}}

`host` defaults to the `ollama_host` setting (then `SESSION_MASTER_OLLAMA_HOST`, `OLLAMA_HOST`, `http://127.0.0.1:11434`). `options` is sent as Ollama's `options` object (for example `num_ctx`, `num_predict`); `keep_alive` and `think` are sent only when set. Host names (`NAME.local`) are resolved IPv4 first (`getaddrinfo` with `AF_INET`), then with `AF_UNSPEC` when the name has no IPv4 address; the address is cached for the process and the original `Host` header is sent. macOS otherwise waits about 5 s per new connection for the IPv6 answer of an mDNS name. `"ipv4_only": true` skips the `AF_UNSPEC` fallback (a name without an IPv4 address is unreachable); the Ollama model checks in `providers/` follow the same switch. Loopback, address literals and https URLs are used as given. `"enabled": null` (or unset) = automatic. `"helper_llm": true` is short for `{"enabled": true}`. `SESSION_MASTER_HELPER_LLM=0` (or `off`) switches the helper off for one process, `1` (or `on`) switches it on. Pick small models: an embedding model such as `nomic-embed-text` (about 0.3 GB) for search, a 1-8B chat model for `helper ask`. Larger models work but often exceed `search_timeout` on small hosts. A server that keeps only one model loaded swaps models between chat and embedding requests; give such a host one job type.

## Task loop and lease locks

### Task loop (plugin `task_progress.py`)

The task loop brings ready work and blockers to the verified master session of the current claim. It skips paused sessions and providers with `task_loop_enabled` set to false.

Open **Open tasks → Task Loop** to edit reminders and intervals. Each row has an enabled switch and shows its source. `user` identifies custom reminders and project-defined schedules. `system` identifies built-in presets and core services. `plugin: <name>` identifies the plugin providing a reminder or callback, such as `plugin: task_progress`. Editing text or timing leaves the source unchanged. These controls require the current [task_progress.py](examples/plugins/task_progress.py).

- Add, edit or delete recurring reminders. They send text to the master's inbox. The built-in task review still checks for open work before posting.
- Existing dated tasks from `task_loop.recurring` appear separately. Editing a task preserves its project, priority and other scheduling options. Removing a schedule leaves already created tasks in the ledger.
- **Special conditions** use live events or generated messages. Disable any of them or adjust a numeric delay. Event triggers and configured time windows stay fixed. Question review sends a message only when questions need attention. Daily document suggestions use the same switch as SQLite.
- Each registered `loop_tick` callback appears under **Special conditions**. You can switch it off or override its interval. The task loop checks it once per round, so an interval shorter than the loop cycle still runs at most once per round.
- Set project defaults in `task_loop.nudges`. For example, `"custom_review": {"enabled": true, "seconds": 7200, "text": "Review the build queue"}` adds a reminder every two hours. Dashboard changes are local overrides in `general-settings.json`. The project file remains unchanged.

- **Read current progress.** The ledger determines which tasks are open, paused or waiting for a dependency. A tracked answer can release a wait while still awaiting action by the master. Use `q-handled` after acting on it. Progress commands and the dashboard combine those facts with the registered worker and estimates. A brief alone does not start a worker clock. A progress hold set with `t-est N --state blocked` survives a dependency release. Add a missing reason with `t-est N --note "waiting for review"`.
- **Check an automatic correction.** Dashboard reads, `t-progress` and `task-loop-check` leave recorded progress unchanged. The background loop can clear an obsolete generated pause or stop an automatic clock tied to the exact finished run. It leaves conflicting evidence and manual holds for review. Inspect `t-progress --history N` for changes. The project ledger records automatic corrections with progress history. Rows without a recorded run remain unbound.
- Check the verification timestamp and drift count in the dashboard. Every 60 seconds the active loop compares task links, worker identities and progress under the current master. A missing verification or one over two minutes old is stale. Drift describes the last sample and does not authorize closing a task. The last verified worker exit sends automatic progress to review or preserves a block. Reopen a closed task in the ledger before sending another estimate.
- Periodic verification and Processes use the same provider evidence for registered native workers. They match a provider ID or a unique path or brief name under the current owner and parent thread. Only a live match confirms activity. Hourly reminders for tasks linked to a possible native worker wait for the next verification sample. A native finish alone leaves the assignment reserved until the worker reports or the master closes it.
- **Dependency reminders.** On the next eligible background tick, the task loop posts each newly closed dependency once, including a recorded result when available. It posts a ready message when the last one closes and the task is free to start. A later task update acknowledges earlier closures. The loop remembers posts across restarts and checks reopened dependencies again. A blocked or in-progress task without a dependency, open question or running agent gets an hourly inbox reminder with its note (`T<n> TITLE (STATE) has no owner: NOTE -> update it or t-block`). `t-est N --state blocked` alone suggests `t-block` for an untracked hold.
- **Task review.** Every hour the background loop posts `go through active tasks and close released ones` to the master's inbox if an open task or a task marked DONE, PRE-RELEASE needs review. Paused tasks and snoozed in-progress tasks do not trigger it. The interval is remembered across restarts.
- **Recover a partial write.** Dashboard Start updates the ledger through `t-status`. If task creation times out, check `t-list` before retrying. If the task already exists, use its number with `t-est N` to supply only missing fields. Check `t-show N` before repeating an edit.
- **Repair closed task progress.** `t-est` rejects writes to tasks closed in the ledger or finished for pre-release. Use `t-reopen` or `t-resume` before reporting work on a new attempt. Run `master.py t-progress --repair` to restore existing progress rows for completed ledger tasks to done (100%). The command preserves history and estimates, records a correction, and leaves the ledger unchanged.
- **Snooze a stall warning.** For a long check on T42, run `master.py t-snooze 42 3600`. The verified master can snooze an open `in_progress` task for a positive whole number of seconds. The deadline replaces any earlier snooze. It appears in local time in `t-progress` and the dashboard Tasks panel, and as epoch seconds in `t-progress --json` under `snooze_until`. The normal stall check resumes at the deadline or when the task changes state. Snoozing leaves the last progress update and estimate intact. The watchdog also skips quiet status files for agents linked to the task. It still reports missing files.
- **Unassigned agents.** The background loop sends the master one inbox reminder per unassigned run (`agent JOB has no task: link it with master.py agent-add ...`), even when quota limits prevent new starts. Replace `N` in the suggested `agent-add` command with the task number. The Context window and Processes panels mark the running agent **Unassigned** until it has a link.
- **Keep awake.** While any task is in progress or an agent is running, each background tick renews the master's one-hour keep-awake request, even when quota limits prevent new starts. When work stops, the request expires naturally. Set `task_loop.keep_awake` to `false` to disable loop renewals. The loop also respects `MASTER_NO_CAFFEINE=1`.

- **Parallel start.** Start ready tasks in priority order as soon as each agent has its own copy or an isolated file set; sequence only real conflicts and name them. The start hint is one line, `Start T1, T2 (5 pending, 1 agent, 3 free; order claude, gpt).`: the free-slot count appears only when a project or machine cap applies, and `order` lists the usable providers for unbound tasks, within capability limits, by remaining quota (names only). Tasks linked to running agents are skipped. To declare shared-tree writes, put `Files: path/to/file, another/file` on its own line in the task description. Claim those paths with `master.py lock-files JOB PATH...` before the shared edits. The hint defers overlapping file sets and names the path and holder. Tasks that need the same file can use independent copies if their changes can merge safely. For a dependency that genuinely requires sequencing, use `t-block N --on T123 "both tasks edit path/to/file"`.
- **Waiting work.** Hints (`Waiting: T1, T3 — REASON`) name waiting tasks and reasons such as live file claims, machine load, disk space, provider quota, a quiet machine run or a configured cap. These hints do not block the Stop hook. The loop skips tasks waiting on ledger dependencies. The dashboard Tasks panel and its settings show the configured project cap.
- **Retry conditions.** Use `t-list` for dependencies, progress holds and provider restrictions. With the updated progress plugin, `task-loop status` also shows why the current loop defers a start. The Tasks panel and task dialog show each reason with the condition that clears it. Dated dependencies show the earliest eligible time with its UTC offset. Other dependencies and capacity checks must still pass. Manual holds require an explicit update. Viewing a wait never schedules work or sends a reminder.
- **Worker waits.** Check `status-all` or the task row for the resource a live worker needs. Lease ownership is sampled at the start of contention. The recorded PID and acquisition time are advisory. An expired observation disappears on refresh. Neither a poll interval nor a lease lifetime predicts the release time.
- **Finished agent.** Once per agent: "agent JOB finished; T.. open: review its report, t-done or follow up.", when the agent's status file ends with `STATUS: DONE|FAILED|PARTIAL` (or the registry has `final`) and a linked task is still open and idle.
- **Handed-off agent.** "agent JOB handed off; T.. open: agent-done JOB --tokens N, then brief JOB --continue." (the agent reached its context limit: record its tokens, then start its successor), in every round until the successor is briefed or the job is archived. The agent uses no slot, and its tasks are not offered, not called stalled and stay `in_progress`.
- **All agents done.** An open task (not done, paused or pre-release) with at least one linked agent (registry `tasks`, the progress writer `t-est --by`, or the job name in the ledger status or note) and no running or orphaned linked agent gets `T<n>: all agents done (...): t-done, t-prerelease or start the next step.` in every prompt and, once per stop gap, in the stop hook. The background loop posts it with the usual repeat backoff. `t-est N --state blocked|review` silences it for a task kept open on purpose.
- **Inbox.** Unread master-inbox posts (the master's own excluded) add one line, `inbox: N unread post(s) #a-#b from ...`, to the stop text; at the prompt the main context hook shows the inbox line, again only when it changed.
- **Stop hook** (`on_stop` plugin callback, `master.py stop-hook`): when the master stops with startable work, stalled tasks or a finished agent to review, the stop is blocked with the relevant lines. The same text is not repeated within `task_loop.stop_gap_seconds`, and `stop_hook_active` prevents loops.
- **UserPromptSubmit** (`on_prompt`): the same lines are added to the prompt context; a line is shown again only when it changed (see [Hook notices](#hook-notices)). Stalled tasks read `T<n> stalled >20 min: check its agent (t-progress, status file).`, tasks done in progress but open in the ledger `T<n> done or failed in t-progress but open: t-done it, or t-est --state idle to retry.`, a quiet agent that may have finished `agent JOB may be done: read its output, then agent-done JOB.` and an orphaned one `agent JOB orphaned (no final STATUS); T.. open: ...` (its session ended without a final STATUS line).
- **Background loop:** `master.py task-loop start|stop|status`. It checks every `task_loop.interval_seconds` and posts actionable lines to the master inbox (from `task-loop`; the same text at most every `task_loop.inbox_gap_seconds`). It starts automatically on `claim` and `handover-start` (the `master_claim` event) unless paused, disabled or unverified, and exits by itself when the master changes or dies. One loop only: a lease (`task-loop.lease`) plus `task-loop.pid.json`; a second `run` prints "already running". `SESSION_MASTER_NO_TASK_LOOP=1` disables autostart.
- **Loop delays.** `task-loop status` shows the current phase and its elapsed time. After 60 seconds in one round, status and the next eligible prompt identify a slow tick. Without a slow tick, a heartbeat 60 seconds past the expected poll is overdue. The loop waits at most 60 seconds between rounds. Phase changes leave the heartbeat untouched. At the end of a slow round the log names the longest phase. Neither warning restarts the loop or changes the recovery threshold.
- **Kit update.** The loop records the size and modification time of `VERSION` and every `*.py` under the kit folder when it starts and compares them each cycle. After a change that stays unchanged for one more cycle (a pending install keeps it waiting), it starts a fresh loop, which takes over through the lease, and exits. A stopped, paused or master-less loop starts none.
- **Switch.** `task-loop stop` pauses the session and terminates the loop; `task-loop start` clears the pause and starts it. A new claim starts unpaused. `task-loop-check` (one-shot; `--pause` and `--resume`) shares the same pause file. It prints JSON with the keys `pending` (task IDs by priority), `stalled` (active tasks without an update for `task_loop.stall_seconds`) and `unclosed` (tasks whose linked agents all finished while the ledger task is still open), starts no worker and makes no provider calls. It skips the check when the provider disables the task loop or quota data cannot confirm capacity. Neither switch changes provider preferences or bypasses quota checks.

Settings (config key `task_loop`; invalid values fall back to the default):

| Key | Default | Meaning |
|---|---|---|
| `max_parallel` | 0 | no project cap when zero or omitted. A positive number limits running agents in this project |
| `stop_gap_seconds` | 30 | the same Stop-hook text is not repeated within this time |
| `inbox_gap_seconds` | 120 | the same background-loop inbox post is not repeated within this time |
| `interval_seconds` | 30 | background-loop cycle |
| `keep_awake` | true | renew the one-hour keep-awake request while work is running |
| `stall_seconds` | 1200 | an active task without update for this long is "stalled" |
| `task_review_nudges` | true | send a recurring reminder to review open and pre-release tasks |
| `task_review_seconds` | 3600 | minimum time between task review reminders |
| `master_model_check` | true | warn in the master inbox, dashboard Providers row, `status`, `status-all` and master prompt hook when the latest known main-session model falls outside the configured top and deep tiers |
| `require_quota` | true | the loop pushes only with a fresh local quota snapshot (provider cache file, or `provider-quotas.json` under 300 s old) above `block_below_pct`. `false`: a provider without a snapshot runs unless its transcripts show an active rate limit; needed for Claude Code, which keeps no local quota percentage. A fresh snapshot still decides |

### Recurring tasks

Opt-in: the config list `task_loop.recurring` makes the task loop add one dated task to the ledger when an entry is due; the loop then nudges the master about it like about any other pending task. Without the key nothing runs, nothing is written and `status` shows nothing about it.

| Key | Default | Meaning |
|---|---|---|
| `id` | required | name of the entry (letters, digits, `.` `_` `-`); its tasks carry the ledger source `recurring:<id>` |
| `preset` | none | start from a built-in entry; the keys of the entry replace the preset's. Available: `kit-enhancements`, `question-review`, `context-files` |
| `text` | required | task text (up to 3500 characters) |
| `title` | the id | the date is appended: "Weekly review (2026-01-31)" |
| `every_hours` | 24 | at least 1 |
| `window` | none | instead of `every_hours`: `HH:MM-HH:MM` (local time) or `HH:MM` (until the end of the day); one run per day |
| `project`, `priority`, `kind` | none | ledger project; `[priority: X]` appended to the text; kind for the allowance reserve rules (`provider_quotas.reserve`) |
| `ask_providers` | none | `"top"` (every enabled provider) or a list of provider ids: the task text names the top model of each provider that is usable now and lists the others with the reason (not installed, disabled, allowance used up, held back by a reserve) |
| `enabled` | true | `false` switches the entry off |
| `mode` | `tasks` | `questions` posts one nudge to the master's inbox instead of adding a task (see Question review below) |
| `min_age_hours`, `stale_days` | 24, 7 | mode `questions` only: how long a question must be unchanged to be named, and the age that gives the hint "asked more than N days ago" |

Rules: never a second open task of one entry (paused tasks count as open); after days of sleep or a restart one catch-up task at most; the last run is kept in `recurring-nudges.json` in the state folder (atomic write) under a lease, so several loops or sessions add one task; the step runs only while the loop is neither paused nor disabled; an invalid entry is skipped with one warning in the loop log (repeated after seven days).

Commands: `master.py recurring` lists the entries with last and next run; `recurring dry-run [ID]` shows the title, project and text that would be added and why nothing would be; `recurring run ID` adds the task now (master-only; still not while the previous task is open). `status` and the Tasks panel of the dashboard (`task_loop.recurring`, read only) show on/off, the open task and the next run. Automatic creation uses the current master's identity and fence. A failure records the attempt, error and next retry. Retries start at one minute and double up to one hour. A new master can retry immediately.

Preset `kit-enhancements` (project "Session Master Kit", every 24 hours, kind `kit`, priority low, `ask_providers` "top"): the task asks the master to ask the top model of each listed provider for a few ranked, small, testable improvements (read-only, public kit content only), to remove duplicates of done, open or declined ideas, to choose the best ones within the allowance, and to implement them in copies with tests and merge them. Publishing a release is not part of it and needs the usual approval.

```json
"task_loop": {"recurring": [{"preset": "kit-enhancements"}]}
```

Preset `context-files` (every 24 hours, priority low) asks the master to keep the files that every session loads short: `AGENTS.md` first, then the other instruction files of the enabled providers that exist (`CLAUDE.md`, `GEMINI.md` and their imports), the handover file, the memory index, the skill descriptions and the MCP tool lists. When the task is added, the kit measures these files as `start-load` lists them, plus the project MCP configurations, and appends each name with its size in bytes and the change since the last run of the preset (kept in `recurring-nudges.json`); missing files are left out, and a failed measurement only says so in the text. When nothing grew by more than about 5 % and nothing is stale, the master closes the task with one line. Otherwise the files are shortened in copies (duplicates, outdated state, finished work and dead links go; long texts move to a topic document with a link), every rule keeps its meaning and stays findable, each removed line is accounted for, the files are backed up before the copies are installed, and dropping or changing a rule needs the user's approval. The entry's own keys replace the preset's; the size report stays.

```json
"task_loop": {"recurring": [{"preset": "context-files"}]}
```

#### Question review

Preset `question-review` (mode `questions`, every 24 hours) reminds the master to go through the open questions. It needs no task and no sub-agent: when due, the loop posts one message from `task-loop` to the master's inbox and writes nothing else. It posts only when at least one master-asked question is open and was asked or changed more than `min_age_hours` ago (and answers not yet handled count the same), and never while its previous nudge is unread (`inbox`/`ack`). A check without such a question counts as the run of the interval. Nothing happens while the loop is paused or disabled.

The nudge names at most eight questions (number, short title, age since asked and since the last change, oldest change first) and then "and N more". Hints come from recorded facts only: all linked tasks are finished, a newer open question on the same topic and project, asked more than `stale_days` days ago, answered but not handled. It tells the master to check each question against the present state: close one that was answered elsewhere or is no longer relevant with `q-done N "reason"`, leave it open or update its text otherwise, leave it open when in doubt, never close a question that asks for an approval that is still needed and never treat silence as a yes.

`q-done N "reason"` records the answer "Closed by the master: reason", which `q-show`, `q-history`, `q-list --all` and the dashboard's closed list show; the person can reopen the question as usual (`q-reopen`). Without a reason the answer stays "closed".

```json
"task_loop": {"recurring": [{"preset": "question-review"}]}
```

### Lease locks, heartbeat and backoff

`flock` and `msvcrt` locks (the guard lock, the ledger lock) vanish with their process, so they cannot go stale. Cross-process read-modify-write state that outlives a call (the file-claim registry `file-locks.json`, the task loop singleton) uses a lease file instead: `{pid, lstart, token, heartbeat, ttl, holder}`, created with `O_EXCL`.

- The holder refreshes `heartbeat` every ttl/3 from a daemon thread (`with lease(path, ttl, holder, timeout)`).
- A lease is reclaimed only when its heartbeat is older than ttl and `owner_state()` is `dead` (positive evidence), rechecked under the per-lease guard flock (`<lease>.guard`) so a holder that heartbeats meanwhile keeps it. A live holder, even one that stopped heartbeating (hung), an unknown owner (no process visibility, bad pid) and an unreadable fresh file are preserved; the waiter times out with `TimeoutError` instead of stealing.
- Failure modes: a killed or crashed holder is reclaimed ttl seconds after its last heartbeat (task loop: up to 30 s before a restarted loop can take over); a hung holder is kept until a human terminates it; an unknown owner is kept (retry with host process access).
- Backoff: waiters sleep `min(cap, base*2^n)` with 50-100 % jitter (`_backoff`, base 0.02 s, cap 0.5 s), so 5-10 parallel agents do not retry in lockstep. The Windows `msvcrt` polling lock uses the same backoff (cap 0.25 s).
- Tests: `tests/default/test-kit-lock-lease.py` (guard recheck and ledger writes), `tests/default/test-task-loop-check.py` and manual `live-lock-lease` (ten contenders, SIGKILL reclaim and live, hung or unknown holders).

## Dashboard

The dashboard launcher waits for the child to report readiness on initial start and restart. The numeric
`.state/dashboard-PORT.pid` has an adjacent `.pid.json` ownership record. A stop requires both records and
a matching server ID and project. A dashboard started before this format may need to be closed in its original terminal.

`python3 -I session-master-kit/dashboard.py [--port N]` (or `master.py dashboard [--port N] [--json]`, or the root-folder script) serves one page at `http://localhost:PORT/v2/dashboard` (the address is printed). Without `--port` it first announces a running local dashboard or a verified [shared dashboard](#several-projects-on-one-machine) that lists this installation. Otherwise it tries the last successfully bound port from `<state>/dashboard-port`, then searches from 8765 (at most 100 search candidates). With `--port N` a taken port ends the start with one stderr line and exit code 1 (a restart keeps its port and retries it for a few seconds). The port in use is recorded in `.state/dashboard-PORT.pid`. The page is served at `/v2/dashboard` (`/`, `/index.html` and `/v2` redirect to it) and its REST API under `/api/v2`. The API is documented in [DASHBOARD-API.md](DASHBOARD-API.md). `dashboard.py --json` prints the snapshot without a server; `dashboard.py --self-test` runs the provider self-test (exit 1 on any GAP). The server side needs only Python. The page loads Tabler, Alpine.js, ECharts and SortableJS from a public CDN with pinned versions and integrity hashes and needs internet access; when a library does not load, the page shows a notice.

- **Panels.** The default order starts with Questions, Tasks, Context window (the master's and each sub-agent's context, model and effort when recorded), Providers and the two Token Usage panels. Agent results by model, Efficiency with the guard savings, Tokens by task group (with a line per window: measured, estimated, unassigned and duplicates dropped; the tooltip gives the reasons), SQLite (full width), Activities, Safety refusals by agent, Tokens by agent, Self-improvement notes, Test and CI durations, Processes, File locks and Ledger follow. Ledger starts visible at medium height. Questions, Tasks, Context window and Providers are large; Token Usage, Efficiency and the other statistics panels are medium; Processes, Test and CI durations, Self-improvement notes and File locks are small. Six panels start hidden: Agent results by model, Safety refusals by agent, Test and CI durations, File locks, Processes and Self-improvement notes. Tick one in the **Panels** menu to show it (the other five stay hidden); hidden panels stay listed there. This default applies only while no hidden list is saved: a saved list, also an empty one, always wins, and **Reset layout** returns to it. The strip at the top and the tab title read their data also while a panel is hidden. Token Usage supports 24 h, 7 d, 14 d and 30 d ranges and defaults to 24 h and 14 d. The heatmap colours by tokens. Drag a panel by its header to move it. Its gear sets the height (Small, Medium, Large, Extra large), full width, rows shown and sorting. Heights are fixed, the content scrolls inside, and panels stack without gaps in both columns. The first load after a start reads every session transcript and can take up to a minute. Layout, panel options, refresh interval and colour mode changes are saved to the browser and to `<state>/dashboard-view-settings.json`. On load, existing browser settings take precedence. A missing browser setting uses the project preference if available. **Reset layout** restores the built-in layout and panel options and uses the server's refresh interval. Without a saved colour mode, the page follows `prefers-color-scheme`. The compaction count of the Context window panel (master and sub-agents) is a button wherever a history exists: it opens a dialog with the number of compactions, the average context before and after, the tokens dropped in total, a bar chart before / after per compaction and a table (time, before, after, dropped, percent, trigger, duration), newest first, scrolling inside the dialog. Claude Code supplies sizes, trigger and duration from its compaction records, Codex sizes from the nearest token counts (shown with `~`), other providers the time, trigger and size before from the kit's compaction hook log; unknown values show a dash. The list is fetched only on click (`GET /compactions`). Next to the master's compaction count the panel shows **Fast copies: on**, **off** or **unknown**: whether agent copies of the project are copy-on-write clones (see [Parallel working copies](#parallel-working-copies)). A tooltip explains the idea and, for off, the reason (for example the copies folder is on another volume, or the file system cannot clone). The answer comes from a probe that clones one temporary file from the state folder into the copies folder, runs in the background at most every four hours per pair of volumes and writes nothing in the project sources.
- **Overview.** The row under the header shows the open questions, blocked tasks, running tasks, running agents, the lowest provider quota and the unread inbox messages; a click opens the panel (or the inbox) and clears filters that hide the counted rows. The browser tab shows open questions + blocked tasks before the project name. Blocked tasks count only when they wait for the user, not when they wait for a provider or another task.
- **Tasks.** The Open Tasks filter shows all projects, one project or unassigned tasks; the state buttons show Active (the default), Waiting (blocked), Paused, Pre-release or All, and the search box matches number, title, project, category, note and agent. Every filter combines, and a line says how many tasks are hidden. **Prioritize**, **Edit** and **Close** are in the `⋯` menu of a row. **+ Add Task** takes a title, description, importance, estimate, category, project, provider and model; the project uses the configured default or `(master decides)`. In the label filter, unassigned tasks appear under **All projects** and **Master decides**. Assign a label with `t-project N NAME`. The card shows running models before token reports arrive. Adding a task link with `agent-add` preserves the current run and its model. After `t-resume`, a later agent start takes precedence over an old pause note in the dashboard. **Start** marks a task `in_progress` and nudges the master, **Prioritize** raises it one step (`low`, `medium`, `high`, `critical`), **Pause** and **Resume** use the paused state, **Close** closes with an outcome, and **Edit** changes a never-started task (the server checks the latest version before saving and leaves the task idle). **Reopen** in the dialog of a completed task reopens the same task ID and keeps its result in history. A task shows up to three recent progress notes or its completion summary, progress, estimate, agent elapsed (wall clock, overlapping agents counted once) and active time (gaps over 10 minutes without status-file milestones removed), models, tokens and quality chips.
- **Ledger.** Choose **Create Snapshot** beside the filename to compact the local ledger across all project labels. The dashboard keeps the full revision history and refreshes the panel. If the active file is empty, nothing changes.
- **Tour.** The **Tour** button in the top bar (in the **☰** menu on a narrow screen) starts a guided tour of the page: eight steps (overview, Questions, Tasks, Context window, Providers, Token Usage, header controls), each with a short card beside the highlighted area. **Next** or Right arrow or Enter goes on, **Back** or Left arrow goes back, **Close** or Escape ends it and restores the scroll position. A step whose panel is hidden is skipped. The tour changes no data, setting or layout and never starts by itself.
- **Questions.** Select an open question to answer it in its dialog (quick answers are parsed from `(a) ...`); **Close** sits on its row, which also names the linked tasks.
- **Agents.** Selecting a sub-agent row opens a console with its recent output: the newest 200 lines or 64 KB of its transcript, one summarised line per assistant message, tool call and tool result, with the status file as fallback. It reloads every 3 seconds from `GET /api/v2/agents/NAME/output` while open. The Claude, Codex and Antigravity JSONL layouts are read. Unread inbox counts per agent use `inbox --for JOB`.
- **Local paths in questions.** A question or reply can name a file or folder by an absolute path, a home-relative path such as `~/notes.txt` or a path relative to the question's project. Ordinary words stay plain text. To link a name without an extension, use `./docs`, `docs/`, `"docs"`, `Open docs` or `folder docs`. Quote paths with spaces, or write a Markdown link such as `[Draft](<docs/first draft.md>)`. A normal click on the dashboard host opens a folder in the file manager and a file in its default viewer; scripts and executables reveal their containing folder. Opening the link in a new tab previews text, raster images or folder contents in the browser. Previews skip hidden and secret-like paths and limit files to 8 MiB. The target must exist inside the project or the dashboard user's home (route: [DASHBOARD-API.md](DASHBOARD-API.md)).
- **Model tiers and effort.** Each tier (`light`, `mid`, `top`, `deep`) can carry a reasoning effort: use **Model tiers** on the provider card, or write a value such as `"opus, high"` in `model_tiers` of `session-master-config.json`. A model alone, or with `, auto`, uses the provider default. `master.py brief JOB --effort LEVEL` overrides the tier for one job. The dashboard and `master.py maintenance --dry-run --part health` flag tier models that a locally available model list does not contain (no network lookup). The Gemini provider passes the Antigravity CLI option `agy --effort`.
- **Provider cards.** The charts and provider cards include the local GitHub Copilot CLI and OpenCode usage of the project. A signed-in GitHub CLI supplies the Copilot plan allowance. OpenCode shows its recorded cost and **No published limit** when no quota percentage is known.
- **Providers.** Per-provider settings (enabled, launch mode, model tiers, rules, context limits, quota thresholds), quota override and clear, and the global delegation instructions. The launch mode starts as `native_fresh` for Codex and `auto` for every other provider until the project saves a choice. The master's provider row shows the current model warning when `task_loop.master_model_check` is enabled. See [Providers and quotas](#providers-and-quotas).
- **Notes.** Active master improvements show creation time and a **Comment** button that appends a timestamped instruction without changing the status.
- **Upgrade.** The live dashboard checks the public `main/VERSION` file on GitHub and caches a valid version for one hour or a failed check for 60 seconds. **Upgrade** appears when the published version is newer. The button queues one pending local upgrade task and never runs the installer.
- **Restart and shutdown.** Choose **Restart** to load the current kit files on the same port. The startup check loads the project and dashboard API in a separate process without collecting panel data or opening a listener. **Shutdown** asks for confirmation and ends the server. Both actions need a same-origin request with `server_id`.
- **Automatic restart.** The server reads the installed `VERSION` every 30 seconds. After the same new version appears in two consecutive checks with no install pending, it compiles the Python files and runs the startup check. It gives active requests up to five seconds, releases the listener and starts the replacement on the existing port with the same project environment and log. If the replacement fails to start, the old server resumes listening and reports the cause in the header and log. It tries each new version once. Local Python file edits within the running version still use the five-second file watcher and startup check. The watcher includes project plugins loaded by the dashboard. If the one-minute load exceeds `tooling.max_load` before the check or at timeout, the watcher displays `Dashboard restart postponed (busy)` and retries at the next scheduled check without consuming the version attempt. Set `dashboard_auto_restart` to `false` in the kit configuration or set `SESSION_MASTER_DASHBOARD_AUTO_RESTART=0` in the dashboard environment to disable automatic restarts.
- **Page reload.** A visible tab checks for changes during panel refreshes and through a version check once a minute, including with refresh off. An open dialog or unsaved input delays the reload and the header offers **Reload**. Each server and page version pair can trigger one automatic reload per tab. Browser and project view preferences survive the reload.
- **Dialogs.** Dialogs are modal; automatic refresh pauses while one is open, and the page asks the browser's leave-page confirmation on a manual reload.
- **Environment.** `MASTER_DASHBOARD_TIMEOUT` (seconds, default 120) bounds `dashboard --json`.
- **Security.** The server listens on `127.0.0.1` only and refuses a foreign `Host` or `Origin`.

## Tests and development

### Layout

See the [package layout](ARCHITECTURE.md#layers) and [command walkthrough](ARCHITECTURE.md#how-a-command-runs) in the kit checkout.

- OS-specific code (file locks, process table, liveness, detached spawn, process-tree kill, keep-awake, host uptime, shell quoting, program lookup, exclusive move, cache folders) lives only in `session-master-kit/smk/base/platform_compat.py` and its companion `platform_optimise.py` (backup exclusion and content-index flag of `optimize`); the rest of the kit calls it and never tests the platform. Tests patch `platform_compat.PLATFORM`.
- `session-master-kit/kit_loader.py` installs the import hook for `smk` under `python3 -I`. Entry files can also load modules by path with `_KL.load(name, path)`, `_KL.spec(name, path)` or `_KL.code(path)`. See [Compiled-code cache](#compiled-code-cache).
- Process data: macOS `ps`, Linux `/proc` (works without `ps`, for example in slim containers), Windows the Win32 API through `ctypes` (cached for about 1 s). Locks: `fcntl.flock`, or `msvcrt.locking` on one byte of the guard file on Windows. Shared modules include `smk/base/state_files.py` for state files, `smk/ledger/store.py` for ledger locks and atomic writes, and `smk/upkeep/archiver.py` for state archives.
- Provider-specific code lives only in `session-master-kit/providers/<id>.py`, one file per AI host.
- Code style, kit-wide: tabs, standard library only, no OS tests outside `platform_compat.py` and `platform_optimise.py`.

### How to add a reader

A project can add a language to `code_search.readers` without installing a module. This example indexes
`task build` as a target called `build` in files ending in `.recipe`.

```json
{"code_search": {"readers": [
  {"name": "recipe", "label": "Recipe", "extensions": [".recipe"],
   "syntax": {"lines": ["#"], "blocks": [["/*", "*/"]], "quotes": ["\""]},
   "modifiers": ["public"], "patterns": {"task": "target"}}
]}}
```

Use a lowercase id, a list of extensions or exact `filenames`, and a mapping from leading keywords to kinds.
The syntax tokens are literal. A matching id replaces that reader for the project. An invalid entry produces
a diagnostic and leaves the previous reader active. Explicit path filters still apply. Run `index` after changes.
Configured readers support `def`, `outline`, `show`, `refs` and `q`. Caller links are name matches in readers
that advertise them. References are literal text matches and can include strings.

For a built-in reader, add a short lowercase module under `session-master-kit/smk/readers/`. Avoid names used by the
standard library. Import the module in `smk/readers/__init__.py` and append its instance to `READERS`.

```python
"""Recipe targets."""
from .base import Pattern, Reader
from .scan import Quote, Syntax


class RecipeReader(Reader):
    """Read a task name after an optional access modifier."""
    NAME, LABEL = "recipe", "Recipe"
    EXTENSIONS = (".recipe",)
    SYNTAX = Syntax(("#",), quotes=(Quote('"'),))
    MODIFIERS = ("public",)
    PATTERNS = (Pattern("task", "target"),)


READER = RecipeReader()
```

Use `LineReader` when declarations share call extraction, or override `parse(source, options)` for a grammar.
See `rust.py` for declarations, `python.py` for a tree visitor and `make.py` for targets. The caller owns file I/O,
selection, configuration, output and SQLite. `Source` contains a relative slash path, text and optional bytes.
Return a `Result` of immutable definitions, references, hierarchy rows, data entries or document chunks.
Lines start at one. References use zero-based definition positions within the file and `None` outside a definition.
Keep format settings on reader instances. Use `Registry.replacing` for project-specific instances.
`scan.mask` preserves offsets and line breaks when hiding comments and literals. Use bounded scans on hostile lines.
Add a sample and expected names to `tests/default/test-kit-readers.py`. Run that file with `python3 -I` and the
default suite before shipping. The package is included by the installer, update checks and wheel manifest.

### How to add a provider

`providers/base.py` holds `class Provider`, the whole interface: every public data member and method, each with a neutral default. `providers/<id>.py` holds one subclass that overrides only what differs and ends with `PROVIDER = <Name>Provider()`. The registry (`smk/providers/registry.py`) loads `base.py` and the file of every id in its `PROVIDERS` tuple; `providers/__init__.py` re-exports the names of the package. Kit modules get it from `kit_loader.providers(KIT_DIR)` (one load per kit folder and process) or load `providers/__init__.py` by path.

1. Write `session-master-kit/providers/<id>.py`:
   ```python
   from provider_base import Provider	# the registry points this name at providers/base.py while it loads the file

   class AcmeProvider(Provider):
   	NAME = "acme"	# the id used in PROVIDERS, ledgers and configuration
   	LABEL = "Acme Code"
   	BINS = ("acme",)	# executables that show the host is installed
   	HOOKS_FILE = ".acme/hooks.json"

   	def detect_cmd(self, exe, script_args, script_stem):
   		return exe == "acme"

   PROVIDER = AcmeProvider()
   ```
   Set only the members the host has: detection (`BINS`, `BIN_DIRS`, `DIRS`, `ENVS`, `SESSION_ENVS`, `detect_cmd`), models (`KNOWN_MODELS`, `TIERS`, `PRICING`, `MODEL_KEYWORDS`, `MODEL_WINDOWS`, `live_models`, `local_models`), hooks (`PROTOCOLS`, `detect_protocol`, `normalize`, `emit_*`), transcripts (`TRANSCRIPT_FORMATS`, `discover`, `sniff_*`, `parse_events`, `usage_rows`, `record_items`, `session_files`, `agent_transcript_path`, `transcript_agent_id`), context tuning (`COMPACT_SETTINGS_FILE`, `COMPACT_MARGIN`, `compact_window`, `apply_compact_windows`), quota (`quota_live`, `quota_native`, `quota_error`, `QUOTA_CACHE`, `QUOTA_HINT`), helper backend (`HELPER_CLI`, `HELPER_PRIORITY`, `helper_models`, `helper_chat`, `helper_embed`), installer (`SKILL_PATH`, `HOOK_TEMPLATE_HOSTS`), dashboard (`CHART_LABEL`, `DEFAULT_RULE`, `MODEL_LIST_NOTES`) and other names users write for the host (`ALIASES`). The docstring and comment of each member in `providers/base.py` say what it means. Shared helpers are reached through `self.P` (a live view of registry helpers including `self.P.write_atomic` and `self.P.PC` for `platform_compat`), never by importing kit modules. No public module-level names besides `PROVIDER`; helpers are `_private` methods.
2. Add `"<id>"` to `PROVIDERS` in `smk/providers/registry.py`; the position is the detection and display order, and the first id is `DEFAULT_PROVIDER`.
3. Optional: `templates/hooks.<host>.example.json` for a host named in `HOOK_TEMPLATE_HOSTS`.

Nothing else changes: the installer, dashboard, hooks, quota checks, helper LLM backends, context tuning and plugins list providers only through the registry (`iter_providers()`, `get_provider(id)`, `provider_ids()`, `canonical_provider(name)`) and call the interface. An id that is not registered gets the neutral defaults. `tests/default/test-kit-provider-modules.py` checks that every provider has the same member set and that a new provider file reaches every consumer. It also fails when transcript field names or server routes of a provider appear outside `providers/`, or direct OS calls outside `platform_compat.py` and `platform_optimise.py`.

### Test suites

Outside CI, both test launchers record elapsed seconds, results, platform and Python version when the checkout already owns a state directory. The
dashboard's **Test and CI durations** panel also reads completed GitHub Actions job timings. Save the JSON response from
[List jobs for a workflow run](https://docs.github.com/en/rest/actions/workflow-jobs#list-jobs-for-a-workflow-run) and run
`python3 -I session-master-kit/master.py ci-timings-import JOBS.json [JOBS.json ...]` against the checkout that serves the dashboard.
Import additional pages the same way. Imports use each job's start and completion timestamps and deduplicate by project and job ID.
The selected project owns new timings. The project filter applies to both timings and safety refusals.
The dashboard retains up to 250 pack results and 250 imported jobs. Setting `CI` or `GITHUB_ACTIONS` to `true` skips local timing writes.

**Safety refusals by agent** shows up to 250 refusals issued by the kit's main PreToolUse and install gates. Entries include
the timestamp, executable or tool name, and the check that declined it. The history excludes command arguments and raw hook
payloads. When the host supplies no attributable agent ID, the event appears under **Session without an agent ID**.

Run the launcher from a kit checkout with Python 3.8 or newer. The shell and batch files call the same standard-library runner in `tests/run-packs.py`.

| Linux and macOS | Windows | Packs in order |
| --- | --- | --- |
| `./tests.sh` | `tests.bat` | smoke, default |
| `./tests.sh --smoke` | `tests.bat --smoke` | smoke |
| `./tests.sh --integration` | `tests.bat --integration` | smoke, default, integration |

A failure gives exit 1 after the selected packs finish. Invalid or combined arguments print usage and exit 2 before any tests start. Each pack prints its output and elapsed time. Totals count smoke cases, default shell checks and Python files, and integration scenarios. A skipped case includes its reason in the output.

- `tests/smoke/` contains Python-only `unittest` checks in `test_*.py`. They compile the sources, check platform-specific imports, install into a temporary project, verify the installed version and check Windows locks on Windows. The smoke install skips the full self-test so it can run without process-table utilities. The `installed_commands` integration check also runs `q-list` and `t-list`. GitHub Actions runs only smoke on Ubuntu and Windows. The separate macOS smoke workflow does not gate releases.
- `tests/default/` contains deterministic checks. Add a standalone `test*.py` that accepts no arguments. `tests/run-parallel.py` discovers files and runs each with isolated Python, a checkout copy, private home, state and temporary folders, and a 600-second timeout. The runner uses up to six workers and removes each sandbox after use. Windows lists exclusions from `NOT_PORTABLE` and skips the Bash checks. Keep shared fixtures in `tests/`.
- Keep child processes inside the test home. Set any test-specific state paths after importing `tests/kit.py`. After a killed run, the next default or integration run reclaims abandoned sandboxes belonging to the same checkout. It leaves other checkouts and live runs alone.
- `tests/integration/` contains long, timing-sensitive and external checks, including cross-process Windows locks. Before a release run `./tests.sh --integration` or `tests.bat --integration`. To check the 85% line coverage minimum for each of `smk/session`, `smk/ledger` and `smk/hooks` in the same pass, use `bash tests/coverage.sh --min 85 -- ./tests.sh --integration`. Coverage measurement requires Coverage.py. The wrapper reports when that optional tool is missing.

The launcher allows two hours each for default and integration. Each integration check has its own deadline. A timeout fails the check and stops its process group before the next check starts. To compare local runs, repeat the same `--only` selection with `--json` and compare each check's status and elapsed seconds.

For the default pack alone, `bash tests/default/test-kit.sh --summary` prints totals and failures. Use `--jobs 1` to run serially. `tests/test-kit.sh` forwards existing copy checks to this script. `python3 -I tests/run-parallel.py --list` lists the Python files. Use `--only test-kit-X.py,test-kit-Y.py` for individual files and `--windows` for the portable subset. The optional Linux container harness is `tests/test-kit-linux.sh`. The Windows workflow mirror is `tests/ci-local-windows.py`.

### Optional developer diagnostics

Run these tools from a checkout. Use a private results directory outside the checkout. The tools perform no publication steps.

Before a release, set the root `VERSION`, copy it to `session-master-kit/VERSION` and put the new
`## X.Y.Z - YYYY-MM-DD` heading first in `CHANGELOG.md`.
`preflight.py run` checks that heading against `VERSION` and updates the version line in `README.md`
before computing the checkout fingerprint. Include the updated README in the release.

```sh
python3 -I tests/preflight.py run --out ../checks --resume
python3 -I tests/preflight.py run --out ../checks --pack smoke --runner '["python3","-I","tests/run-packs.py","--pack"]'
python3 -I tests/preflight.py verify /path/to/project --source session-master-kit
python3 -I tests/preflight.py draft next first.md second.md
python3 -I tests/ci_summary.py --jobs jobs.json --logs logs.zip
python3 -I tests/ci_summary.py --repo OWNER/REPO --run RUN_ID --polls 3 --fetch-logs
```

- Preflight runs smoke and default. Repeat `--pack NAME` to select packs explicitly, including manual `integration`.
  Each check writes a log and a JSON receipt. Resume requires a complete local pass, an intact log and the same SHA-256
  fingerprint of checkout paths, contents, executable bits and interpreter identity. Inputs include root files and the kit,
  tests, benchmark, docs, examples and workflow trees. Generated caches, local state and benchmark results are excluded.
  Omit `--resume` after environmental changes. Integration and external checks always rerun.
- Supply a trusted JSON argument array with `--runner` to run an additional check per pack. The launcher appends the
  pack name as one argument. The adapter owns transport, provisioning and remote cleanup. Forward the final
  `NAME: N PASS, N FAIL, N SKIP` summary from `tests/run-packs.py --pack NAME` and its exit code.
  Exit 77 indicates an unavailable adapter. Missing executables and skipped cases produce SKIP. A failed or incomplete
  run or a timeout (`--timeout` in seconds, default 1800 per check) produces FAIL and preflight exits 1.
- Verify compares an installed project or kit directory with the source kit folder, including VERSION. It lists missing,
  changed and extra files using the installer's payload exclusions and exits 1 on drift. Draft prints unique bullet entries
  under matching `## CHANGELOG next` headings in file order sorted by path. Review the text for private content before use.
- CI summaries read a complete jobs response and optional ZIP locally. Hosted reads require explicit repository and run IDs.
  Polling defaults to one request for run status, with at most 30 attempts ten seconds apart and ten pages of jobs.
  Use `--token-env NAME` to supply credentials from a named environment variable. An unset variable gives SKIP.
  Log analysis counts error signatures without printing log lines or extracting files. Each input and the selected
  decompressed logs have a 32 MiB limit. Job conclusions determine the result. Exit 1 indicates failure and exit 2
  indicates incomplete results or invalid input.

### Integration tests (manual, before every release)

Use `tests/integration/` for checks that need an external dependency or whose result depends on timing. This includes live ports, detached loops, process startup or shutdown deadlines, real heartbeat intervals, file timestamp order, machine load and elapsed-time limits. Keep deterministic assertions in the unit suite. Use an injected clock, explicit file times, a ready signal or an in-memory handler when possible. A subprocess timeout used only to stop a hung test is fine in the unit suite.

Keep unit tests short. Measure wall time with each Python test file run on its own and repeat measurements near the limits. A test method or shell check taking more than 2 seconds is long. First remove unnecessary process starts and waits or share a fixture if that preserves the assertions and test isolation. Move remaining long scenarios, including setup and cleanup, to `tests/integration/live_NAME.py`. If a file still takes more than 8 seconds, move enough complete scenarios to bring it below that limit. Keep fast unit coverage of the underlying functions in the default pack.

Use `python3 -I tests/integration/run.py --verbose` to run only the integration pack. The `live-*` checks run complete scenarios in separate temporary kit copies. For example, `python3 -I tests/integration/run.py --only live-task-block,live-dashboard-v2` exercises CLI writes between dashboard reads and asset changes during an installation. Use `--list` for all names. Add a `live_NAME.py` script taking the sandbox kit root as its argument, or register a callable in a `check_*.py` module. Keep these checks out of `tests/test-kit.sh` and all workflows.

`python3 -I tests/integration/run.py [--list] [--only NAME[,NAME]] [--json] [--timeout S] [--project DIR]` also probes external dependencies including upgrades from released versions (git tags; `SMK_GIT_REPO` = a checkout that has them), provider quota probes (Codex, Gemini / Antigravity, OpenCode, Ollama, ...), the Claude status-line allowance (`statusline.py` and `provider_quota.py`), the published VERSION and the main archive on GitHub, model listings (Ollama `/api/tags`, Codex, OpenCode), the helper LLM (`helper status`, one tiny `ask`), the MCP search server over stdio, a live dashboard on a free port, the OS process table, `platform-check`, keep-awake, `push-record` / `push-check`, `index-watch.py start|stop` and the packaged install (wheel built, installed and started). One line per check, `PASS|FAIL|SKIP name: detail`, then a total; exit 1 on any FAIL. A SKIP names its reason (CLI not installed, feature not configured); the Codex quota check also skips when only local usage is available without account quota data. Invalid responses and failed checks are failures. `--project DIR` (default: the checkout) selects the configuration whose `ollama_host` and `helper_llm` are probed. The checks are read-only (no paid calls, no network writes), keep all state in a temp folder and kill every process they start. The runner is not part of `tests/test-kit.sh` and not run by CI (a test-kit check asserts both).

Run `python3 -I tests/integration/run.py --only dashboard_browser_view` for the isolated browser checks.
They block CDN requests and exercise reloads with unsent answers, project and paused filters, bookmarked questions,
category chips and growing agent output. With a rendered fixture, also check that the context line shows “tuned limits”
only for a tuned model and that new console lines leave the message box visible.

### Benchmarks

`benchmark/` holds offline and live token benchmarks; see [benchmark/README.md](benchmark/README.md).

Run `python3 -I benchmark/compare.py BASELINE_KIT CURRENT_KIT --seed 42 --repeats 5` with two trusted kit directories
containing `master.py`. Each side runs in its own temporary project with the same generated files and usage samples.
JSON includes kit versions, definition hits, estimated lookup tokens (four characters per token), median wall and CPU
milliseconds and current minus baseline changes. A cold hook and initial index run once. Repeated samples cover
indexed definitions, warm hook startup and dashboard JSON snapshots without a server. Wall time includes Python startup.
CPU time covers the script in its own interpreter. Timings are observations with no pass threshold.

### Plugin tests

`plugins --check` in a project's CI catches load errors; a test recipe for plugins is in [PLUGINS.md section 6](PLUGINS.md#6-testing-a-plugin).

## Known limits

- **macOS:** all features. Working folders of other processes come from `lsof` (needs it on PATH; it ships with macOS).
- **Linux:** all features; process data from `/proc` (no `ps` needed). Keep-awake needs `systemd-inhibit` on PATH (not in slim containers: then it is a no-op). A zombie counts as ended.
- **Windows:** all features; no PowerShell needed. The process table comes from the Win32 API (a few milliseconds, cached 1 s); a process of another user is listed with its program name instead of its command line. A process's working folder cannot be read cheaply: session election then matches the project path in the host's command line and finds nothing if the path is not there (election fails open; use `claim NAME` explicitly, or set `CLAUDE_SESSION_PID`). `session-procs.py` matches detached processes by command line only. Queued commands run through `cmd.exe` unless `MASTER_SHELL` points to a bash (a `bash` on PATH is not used by default: it may be the WSL stub). Keep-awake starts a Python child that holds `ES_SYSTEM_REQUIRED|ES_DISPLAY_REQUIRED` for the period; `os.kill(pid, SIGTERM)` ends it. JSON writes create a missing state folder. Registries written on another OS are not shared: the start-time token of a registered PID differs per OS, so a copied `procs.json` shows its entries ended.
- **Python:** 3.8 or newer. Text files, stdin and stdout are UTF-8 on every OS. The guard file is opened `a+` so Windows byte-range locking never truncates it.
- Rules are followed by the models. The hook enforces only protected files (by Edit/Write path or a write-looking Bash command mentioning them) and master-only commands. An unusual write command can slip through.
- Archiving a session does not end its process; the user closes tabs.
- Hooks in `.claude/settings.json` may only take effect in sessions started after the change.
- Plugins run in the `master.py` process with its permissions; the kit does not sandbox them.
