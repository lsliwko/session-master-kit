# Session Master Kit manual

Keywords: master.py, claim, install, hooks, settings, configuration, dashboard, doc-search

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
10. [When a safety check cannot run](#when-a-safety-check-cannot-run)
11. [Read access for other people](#read-access-for-other-people-ssh)
12. [Guard Git writes at home](#guard-git-writes-at-home)
13. [Parallel working copies](#parallel-working-copies)
14. [Master lock, inbox and handover](#master-lock-inbox-and-handover)
    - [Services of the master](#services-of-the-master)
    - [Several projects on one machine](#several-projects-on-one-machine)
    - [Job queue for several machines](#job-queue-for-several-machines)
    - [Start queue for agent jobs](#start-queue-for-agent-jobs)
15. [Context limits and compaction](#context-limits-and-compaction)
16. [Tokens and reports](#tokens-and-reports)
17. [Search](#search)
18. [Hooks](#hooks)
19. [Plugins](#plugins)
20. [Providers and quotas](#providers-and-quotas)
21. [Foreground agent jobs](#foreground-agent-jobs)
22. [Helper LLM (optional local model)](#helper-llm-optional-local-model)
23. [Task loop and lease locks](#task-loop-and-lease-locks)
24. [Dashboard](#dashboard)
25. [Tests and development](#tests-and-development)
26. [Known limits](#known-limits)

## Overview

Long sessions get expensive. Either the host compacts the context and the same session stays master ([Compacting at the hard limit](#compacting-at-the-hard-limit-main_contextauto_compact)), or a new session starts whenever the context gets large and the old one stays open until its background agents finish. In the second case, without rules, two sessions act at once: duplicated work, clashing builds, two rewrites of the handover, lost reports. Session Master Kit makes the newest session the **master**. Older sessions finish their own work, report to the master and go idle.

**Requirements:** Python 3.12+ (standard library only; see [Python version](#python-version)) and the programs of the OS base install (`ps`, `lsof`, `tasklist`/`taskkill`, `caffeinate`, `systemd-inhibit`, `bash`/`sh`). The kit needs no git, pip packages, node, curl or docker: the hook scripts use `curl` when it is there and fall back to Python without it. It runs on macOS, Linux and Windows. OS-specific code is in `session-master-kit/smk/base/platform_compat.py` and `session-master-kit/smk/base/platform_optimise.py`.

**Hosts:** 12 providers (Claude Code, Antigravity `agy`, GPT / Codex, Cursor, Devin Desktop / Windsurf, Cline / Roo Code, OpenCode, Aider, GitHub Copilot CLI, Kiro / Amazon Q, Kimi Code, Ollama / local). Cross-session messages between sessions on one machine need the host's agent-messaging calls (Claude Code: `ListAgents` / `SendMessage`).

**Version numbers** (file `VERSION`, `master.py version`): MAJOR.MINOR.PATCH. MAJOR = breaking change (state formats, removed commands, hook configuration). MINOR = backward-compatible features. PATCH = fixes and documentation.

**What the kit provides:**

- A master lock with a durable inbox, a process and agent registry, and hook-enforced master-only writes.
- Numbered questions and tasks in an append-only ledger, with tokens, time and spend per task.
- Agent briefs from a template, a hard-rules file every agent must read, and a fixed 6-line report.
- Parallel working copies with an ordered 3-way merge.
- One context limit per provider for the master and one for sub-agents, compaction at that limit and a pre-compaction guard.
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

Setup detects candidate hosts from local CLI names and configuration directories. Review the listed paths before answering yes. The default answer for setup is no. A later master claim [installs and refreshes project hooks](#hooks) automatically, even if you skipped setup. `--dry-run` previews without writing and `--yes` approves the listed actions. Repeat `--provider` to replace detection with explicit choices among `claude`, `codex`, `antigravity`, `cursor`, `windsurf`, `devin-desktop` and `copilot`. Before the list of changes, setup prints the resolved `State folder`, `Inbox` and `Copies` folders of the project (nothing is created). `python3 -I examples/tour.py` shows a task history from invented events, rendered like `t-trace`, without touching any folder.

The installer writes project-local hooks only. It preserves unrelated settings and existing options for matching commands. It refuses malformed JSON, conflicting template versions and linked settings paths. An existing file is backed up as `<file>.old-<time>.bak` in the [side folder](#side-files) of its folder, with the same access rights. Keep backups private. To undo a merge, restore the backup or remove only the newly added entries. Review hooks in the host before trusting them. Setup leaves host trust and global configuration untouched.

`installer.py --drift TARGET` (also `smk --drift TARGET`) lists the files that differ between this kit and an installed copy. `plugins/`, `briefs/` and `session-master-config.json` are excluded. Exit 0 means identical.

### Copilot CLI on Windows without admin rights

Extract the ZIP locally. In cmd.exe, check `py -3 --version` or `python --version` for Python 3.12+. From the extracted folder run `python -I session-master-kit/installer.py setup "C:\Work\My project" --provider copilot` (or use `py -3`). Choose a short, writable project path. A normal upgrade refreshes existing kit hooks.

Check `copilot --version`. Native `exec` hooks require CLI 1.0.52 or later. Earlier versions skip these guards. Windows setup writes `cmd.exe /d /c` entries that run `hook.cmd` without Bash, PowerShell, Git, winget or a script policy change. Review `.github/hooks/session-master.json` before trusting the folder. After switching operating systems, rerun setup. Start Copilot at the project root and check `/env`.

To run [managed Copilot jobs](#github-copilot-cli), enable Copilot in **Providers** and turn off **Master provider only**. The setup option selects project hooks only.

### Removing the kit

1. Stop kit jobs and services. Back up the ledger, configuration, project plugins and state folder.
2. Remove only kit commands from host hook files, including `.github/hooks/session-master.json`. Remove the kit-generated handover skills and self-compaction extensions. Reload the hosts.
3. Remove the installed `session-master-kit` folder. Keep project documents and records. Remove cached data only after checking that no other project uses it.

Starter documents and placeholders under `docs/` and `tools/` can remain, along with `.smk/.gitignore`, `.smk/db/` and `.smk/tmp/`. Compare them with the pre-install project before removing anything. Keep any local edits.

### Kit checkout commands

`session-master-kit/kit_cli.py` in the kit checkout has three commands: `python3 -I session-master-kit/kit_cli.py dashboard|server|update [OPTIONS]`; the root scripts `smk-server.sh` and `smk-server.bat` run `server`. `--dir PROJECT` names the project the kit is installed in (default: `$SESSION_MASTER_PROJECT_DIR`, else the current directory).

| Command | Arguments | Action |
|---|---|---|
| `dashboard` | `[--dir PROJECT] [--port N] [--stop [--all]] [--foreground]` | starts the dashboard detached on the last port used or the first free port from 8765 (`--port N` binds exactly N) and prints the URL. A dashboard of this project that already runs is announced. `--stop` ends the recorded dashboard of this project (the one in the server record when several run; the others are listed with their port), `--stop --all` every one |
| `server` (`smk-server.sh`, `.bat`) | `[--dir PROJECT] [--port N] [--stop [--all] \| --status]` | starts the SMK server of PROJECT (the dashboard process, the one writer of master.py commands) or prints `SMK server running at URL (pid N)`, exit 0. A failed start prints what failed, what to do and the start log path, exit 1. `--stop` works as for `dashboard`. A running server publishes its record and hook config again when they are missing or name a server that is gone (at once on `server`, else within seconds), Who may write them follows the owner of the state folder (its owner file): the record of a server that runs and answers is taken only by the owner's server from another project's one; a missing, dead or silent record is written by the owner's server, or by any server while nobody owns the folder. A server without the record asks again every few seconds. `--status` only reports: exit 0 when the server runs, 1 when not; it never starts one. See [SMK server](#smk-server) |
| `update` | `[--dir PROJECT] [--sha256 HEX] [--no-pull] [--dry-run] [--no-self-test]` | downloads the newest kit archive from GitHub (or `$SESSION_MASTER_UPDATE_URL`) and runs its installer. `--no-pull` uses the checkout. |

Use a trusted update source. The downloaded installer runs with your permissions. To verify the archive before extraction, pass an independently obtained SHA-256 digest as 64 hexadecimal digits with `--sha256` or `SESSION_MASTER_UPDATE_SHA256`. The option takes precedence. A downloaded `--dry-run` stops after archive validation and extraction. Use `--no-pull --dry-run` for the local installer's file preview. Limits are 32 MiB downloaded, 4096 members, 16 MiB per file and 128 MiB expanded.

## Install into a project

**Preview first.** Run `python3 -I <kit checkout>/session-master-kit/master.py install <project> --dry-run`. Review the file list, any planned ledger conversion, local ignore rules and optional hook entries. For upgrades the preview shows the proposed notes path, new blocking hook requirements and up to four release highlights without writing the file.

Omit `--dry-run` to apply the file changes immediately. `install` runs without prompting and refreshes existing Antigravity settings and Copilot hook files that contain kit commands. For an interactive preview that includes merging hooks, use `installer.py setup <project>`.

**Review project plugin drift.** The preview compares current project files with the checkout's examples and lists absent optional examples. `claim` uses the example hashes saved by the last successful install and reports missing plugins only when configured or recorded as installed. Both skip exact matches and report local files, edits and outdated copies. An outdated file matches an earlier example. An unknown baseline calls for manual comparison. **Save any local edits to `session-master-kit/plugins/task_progress.py` before upgrading.** When this plugin is enabled at its standard path, the installer replaces a differing file with the shipped version, including when you edited it. The dry run previews the replacement. Installation warns before and after replacing the file and keeps no backup after success. Reapply any needed customizations to the updated plugin.

**Legacy progress cleanup.** After a successful install, including a repeat install on version 2, the installer checks `plugins/task_progress/task_progress.db` in the project's state folder. It replays the active ledger and sealed history and compares the original progress updates, corrections, saved state and task priorities with the database. Later ledger updates can remain in place. The installer removes only a verified database. It reports why it kept a busy, inaccessible, customized or unverified database. Stop older writers and resolve any reported differences before retrying the install. A dry run leaves the database untouched.

**Read the upgrade notes.** A successful upgrade saves `session-master-kit/UPGRADE-<from>-<to>.md` in the project. The guide covers releases after the installed version through the new version. It puts migration instructions and breaking changes first, followed by changes in release order. Expand **Added** to check new defaults and automatic actions. If the installer cannot find a matching changelog, the guide flags the gap. Check the checkout's `CHANGELOG.md` in that case. `--prune` preserves the notes. If the project has its own `docs/smk-upgrade-log.md`, the installer prints its location and leaves it unchanged.

1. Run `python3 -I <kit checkout>/session-master-kit/master.py install <project>` (`--dry-run` lists the files first). The kit goes into `<project>/session-master-kit/`, next to `docs/` and `tools/`: the scripts (`master.py`, `session-procs.py`, `agent-brief-hook.py`, `write-gate-hook.py`, ...), `VERSION`, `smk/`, `providers/`, `assets/` and `templates/`. This manual is copied into that folder too. The command also creates takeover skills for the supported providers in their project skill directories. Generated files carry a marker and are refreshed on every run; unmarked project files are kept, and a generated file the project deleted is not created again. `takeover_skills` in the configuration limits them to the listed providers. At the end the command lists the hook entries of the templates that the project's hook settings do not have, with the `setup` command that merges them. It also reports project plugin drift against `examples/plugins/` of the checkout, with a compare command for readable differing files (`installer.py --diff INSTALLED KIT`, unified diff, exit 1 = differs), and says what a running dashboard and task loop of the project do with the new code: from 11.1.0 both restart themselves after the kit files changed, older ones keep the old code until restarted (the command prints the restart commands; it never stops or starts a process). The same command from a newer kit upgrades an installed kit. `plugins/`, `briefs/` and `session-master-config.json` in that folder belong to the project. The installer replaces an enabled `plugins/task_progress.py` at its standard path even if locally edited. Review the plugin warning above. An upgrade removes unchanged retired files from the installation. It lists local edits to retired files and other files found only in the installation. `--prune` moves those files to `pruned-<time>/` in the kit's [side folder](#side-files). An install empties the [compiled-code cache](#compiled-code-cache) of the target. Installing into the folder the command runs from is refused (exit 2).
2. Fill in your own rules at the end of `docs/hard-rules.md`. The install creates the file from `session-master-kit/templates/starter/docs/hard-rules.md` when the project has none; a file that exists is never changed. A new install also switches `git_guard` on (agents only read Git) and the checks `links`, `loose_files`, `large_files`, `line_ends`, `rule_checks` and `demo_install` of the plugin [`project_checks`](PLUGINS.md#442-project_checks-checks-of-common-rules).
3. For optional [configuration](#configuration), copy just the settings you want from the checkout's `session-master-config.json` into `session-master-kit/session-master-config.json`. Copying the whole JSON5 template activates every uncommented setting. As shipped, it sets the feedback folder to `.smk/feedback`, applies provider-specific context limits, enables the duplicate-read guard, excludes `generated/` from code search and adds example pricing for `my-model`.
4. Review the [hook templates](#hooks) in `session-master-kit/templates/`. Each successful master claim installs the incoming provider's available project hooks and refreshes existing supported project hook files without prompting. Check the `master-hooks` inbox post and `master.py hook-status`. Reload the host if needed.
5. Paste [Project rules to paste](#project-rules-to-paste) into the project's `AGENTS.md` or `CLAUDE.md`, and the [Session start](#session-start) lines into the project's start skill or handover instructions.
6. **Dashboard icon.** The first install looks for the project's own icon and saves it as `dashboard.favicon` in `session-master-kit/session-master-config.json`; the install output names the file (`--dry-run` shows the choice without saving). The search covers the project folder to depth 6 and at most 20,000 entries, in this order: files named `favicon.*`, then `apple-touch-icon`, `app-icon`, `icon` and `logo` (also with a size suffix), then other names containing `icon` or `logo`; for equal names the project root comes before `public`, `static`, `assets`, `docs`, `resources`, `app` and similar folders, and those before other folders. SVG, PNG and ICO files up to 256 KB are considered; a square picture of 32 to 512 px beats other sizes, and for equal names SVG beats PNG and PNG beats ICO. Hidden, dependency, build, cache and backup folders, the kit folder and links out of the project are skipped. When nothing is found or several candidates tie, nothing is saved and the output lists the candidates. An existing `dashboard.favicon` is never replaced, and upgrades do not search again. To choose another icon, set `dashboard: { favicon: "path/in/project.png" }` (png, ico or svg; relative to the project or absolute) and restart the dashboard; the browser may keep the old icon for up to a day. **Installing agent:** when the output says that no icon was found, look through the project yourself (README, web manifests, `package.json`, application resources), pick the picture the project uses as its icon and set `dashboard.favicon` to it; if there is none, leave the setting out.
7. Optional: project features as plugins in `session-master-kit/plugins/` (see [Plugins](#plugins)).
8. General tools come with the install in `session-master-kit/tools/` (command log, moving files with their references, cloning identical files, keep-awake, CI logs); [their README](session-master-kit/tools/README.md) names the settings. Do not edit them: an upgrade installs the kit's version again, and own behaviour goes into a plugin.

### Handover skill

Use `handover-session-master` on every provider. Codex, Cursor, Cline, Windsurf and Ollama hosts share one file at `.agents/skills/handover-session-master/SKILL.md`. Selecting any one of them creates that file. Kimi Code uses `.kimi-code/skills/handover-session-master/SKILL.md`. In Aider, use `/read .aider/handover-session-master.md` or start with `aider --read .aider/handover-session-master.md`.

`install` replaces older kit-generated handover files in the project and migrates existing generated home copies in place. It creates no home skills on a fresh setup. Only files bearing the kit marker are eligible for replacement or removal. Links, unmarked files and other files in the same directory stay in place. Preview the changes with `--dry-run`.

### Self-test and recovery

If the 120-second limit expires without a failed check, the files stay installed. The installer lists the unfinished checks. Run `python -I session-master-kit/master.py kit-check --self-test` from the project folder to repeat the checks with a ten-minute limit.

During an upgrade the installer temporarily saves the files it may replace in `kit-recovery-<id>/` in the project's state folder. A successful install or complete restoration removes this temporary copy. Existing `kit-previous-<id>/` backups from older releases stay in place. After the copy the installed files are tested in a temporary project: every module loads, `version`, `status`, `t-list` and `platform-check` exit with 0, and every hook command of the templates accepts a harmless event with a valid answer. The test uses no network, ends after 120 seconds at the latest, and does not touch the project, its ledger, lock or state; project plugins and the configuration file are not part of it. When a file cannot be copied (on Windows also: a file that stays in use) or a check fails, the previous version comes back file by file, files the install added are removed, the compiled-code cache is emptied, the result is compared, and the command names the failed check. After a failed first install the copied files are removed. An install that changes no file is not tested. `--no-self-test` skips the test. Exit codes: 0 done, 1 failed and the previous version is back, 2 usage error or another install is running, 3 the previous version could not be restored completely (the message lists the files to copy or delete by hand). While files are being replaced, `install.pending` in the kit's [side folder](#side-files) has text in it: a running dashboard and task loop do not restart until it is gone. After a killed install it stays; run the install again.

### Project and state folder

A script in `<project>/session-master-kit/` uses `<project>`, whatever the working directory or `$CLAUDE_PROJECT_DIR`. Elsewhere (a kit checkout, a test copy) the project is `$SESSION_MASTER_PROJECT_DIR` (or a provider alias such as `$CLAUDE_PROJECT_DIR`), else the nearest folder with `.git` or `.claude`, else the working directory. `doc-search.py` and `code-search.py` follow the working directory, so worktrees share the main checkout's index.

State lives in `~/.cache/claude-master/<project folder name>/`. `claim` and `install` write the owner of that folder into it (`project.json`: `{"path": ...}`). When the folder already belongs to another existing project of the same name, the project uses `~/.cache/claude-master/<project id>/` instead; the project id is the folder name plus 8 hex digits of the SHA-256 of its real path (`app-1f2e3d4c`). A project that was moved takes its old folder over when the old path is gone and no master session runs in that folder. Two projects of the same name therefore have separate locks, inboxes and process lists, and existing state folders stay where they are. Override the folder with the config key `state_dir` (`~` and paths relative to the project work) or the environment variable `CLAUDE_MASTER_DIR` (also `SESSION_MASTER_DIR`; the environment wins); `claim` and `install` print a warning when such a folder belongs to another existing project, because both would share one lock and inbox. `SESSION_MASTER_STATE_ROOT` replaces only the root `~/.cache/claude-master` (tests, demo projects). A git worktree is a project of its own; `claim` in a worktree names the main checkout, which has its own lock and inbox. The state folder holds `master.json` (lock), `master-inbox.jsonl` and its `.cursor` (inbox), `procs.json` (process and agent registry), `session-stats.jsonl` and the files of the features below.

### Configuration

The file is `session-master-kit/session-master-config.json` (JSON5; the older names `session-master.json` and `session-master.example.json` and the location `.claude/` are still read). `.claude/` is read first, then `session-master-kit/`; keys of the later file replace the same keys of the earlier one. In each folder the first existing of the three names is used. Every key is optional. The main keys:

- `protected_files`: files only the master writes (default `docs/handover.md`, the questions file, the tasks file and `docs/ledger.jsonl`), under any spelling of their path (letter case on a case-insensitive disk, links, a second mount point).
- `general_settings.ollama_embed_model` defaults to `qwen3-embedding:4b-q8_0` when omitted, including on upgrade. With Ollama enabled, the dashboard uses the installed model over loopback for Questions search and background indexing of questions. With semantic search for docs on, it also indexes the Markdown in `docs/`. The kit never downloads the model. Background indexing runs only while a dashboard page is open and shown; changes made meanwhile are indexed when a page is back. Each embedding request asks the server to keep the model loaded for `general_settings.ollama_embed_keep_alive` (default `"30s"`, `""` = the server's default).
- **SQLite → Semantic search for docs** and **Semantic search for Questions** control each source independently (`general_settings.semantic_docs` and `general_settings.semantic_questions`). Questions default to on, docs to off. Each adds semantic matches when available. Keyword search is always on.
  - **Why docs are off.** Speed: on a real project a docs search took 0.36 s with semantic matches and 0.10 s without. With docs off nothing embeds docs in the background and the daily document consolidation finds nothing to compare. Vectors already cached stay, and `doc-search.py q "question" --hybrid` uses them for one search.
  - **Upgrading with Ollama enabled?** To keep keyword search only, set `ollama_embed_model` to `""` before upgrading. Saved settings under **Providers → Ollama → Questions and docs embedding model** override the file. A saved blank disables embeddings and a custom model stays selected. A `true` or `false` set for either switch is kept. Where `semantic_docs` was never set, docs search uses keywords only.
  - **Changing models.** Choose **Save** to review the old and new model names. **Cancel** leaves the saved setting unchanged. After confirmation, the dashboard scans only the sources with semantic search enabled in the background when Ollama is enabled and the model is available locally. It reuses matching embeddings cached for that model and generates the rest. Clearing the field switches to keyword search only.
  - **Embedding cache upgrades.** Docs and Questions store unit vectors and normalize each query once. The dot product gives cosine similarity regardless of the model's output scale. The background indexer and Questions search convert older vectors on first use, which can slow that pass. Conversion uses the cached values and needs no model request or rebuild. Read-only Docs searches normalize older vectors in memory until the indexer saves them. Float32 rounding can change the order of near ties or move a score across a cutoff.
- `dashboard.favicon`: path of the dashboard's icon (png, ico or svg; relative to the project or absolute). The first install fills it from the project's own icon when it finds a clear one (step 6 of [Install into a project](#install-into-a-project)); the dashboard reads it at start, so restart it after a change. Default: the kit's icon.
- `master_only_commands`: regexes of Bash commands only the master may run (builds into a shared output folder, demos, deploys). A command that names such a file passes only when it is one line of `cat`, `head`, `tail`, `grep`, `wc`, `cut`, `ls` and `stat`, joined by `|`, `&&` or `;`, with no redirect but `2>/dev/null` and `2>&1` and, outside single quotes, none of ``$ ` { } \ * ? [ ] ~ ( ) < > &`` otherwise.
- `guard_whitelist`: regexes of whole shell commands the claimed master may run although a check of the kit refuses them (default none), see [Commands the user allows](#commands-the-user-allows).
- `private_marker`: text that makes such a command acceptable for anyone (for example `BUILD_DIR=` for a session's own output folder).
- `hard_rules_file`: text every agent brief must contain (default `docs/hard-rules.md`). `brief_hook_exempt_types`: read-only agent types that need no brief rules.
- `brief_hook.require_stop_after`: require a nonempty `STOP AFTER:` line in code, test and full-rules briefs (default true). Set `brief_hook: { require_stop_after: false }` to disable this requirement. Other brief checks still apply.
- `tooling`: `busy` (rules for "a demo is open": `{"exe": "java|node|...", "regex": "...", "arg": N?, "game": true?, "scope": "machine"?}`; `exe` = basename of the program, `regex` searched in its arguments or only in argument N; a process of another project does not count, except for a rule with `"scope": "machine"`, meant for programs that load the whole machine; a process belongs to the project when its command line or working folder lies in the project, its state folder, `agent_cache_dir` or a working copy, and it counts when its working folder cannot be read, always so on Windows), `template` (brief template path, default `session-master-kit/templates/brief-template.md`), `briefs_dir` (default `session-master-kit/briefs`), `brief_write` (false = `brief` prints the skeleton and writes no file), `status_dir`, `questions_file`, `tasks_file`, `ledger_file`, `pitfalls` (lines added to every `brief`), `handover_template`, `agent_cache_dir`, `skip_dirs`, `max_load`, `max_heavy_agents`, `watchdog_minutes`, `watchdog_live_minutes`, `build_check`, `build_cmd`, `code_exts`, `close_show`, `close_scan_days`, `project_history` (default false: [ledger copies in the project folders](#ledger-copies-in-the-project-folders)).
- `folders`: places of single kinds of files, see [Folders of a project](#folders-of-a-project).
- `takeover_skills`: providers whose takeover skill `install` creates, for example `["claude", "gpt"]` (default: all at the first install, then only the files that are still there).
- `system_optimisations`: `enabled` (default off), `disabled` (item names), `disk_warn_pct` (10) and `disk_warn_gb` (20) of the [system optimisations](#system-optimisations).
- `maintenance`: switches and limits of the [periodic maintenance](#periodic-maintenance).
- `compression` (macOS): the [daily compression of old work files](#compression-of-old-work-files), on by default. `{"enabled": false}` switches it off. The defaults are

  ```json
  "compression": {"schema": 1, "enabled": true, "folders": [".smk"], "older_than_days": 3, "max_minutes": 60, "at": "03:00"}
  ```

  `folders` holds `.smk` for every project, or the absolute paths of the `.smk` folders of single projects. `older_than_days` is at least 3, `max_minutes` at least 1. `at` is local time. With an unknown field, a wrong value or a settings file that cannot be read nothing is compressed, and a message in the inbox says so.
- `machine`: `max_heavy_runs` (default 1), `max_agents` (default 0 = off) and `heavy_commands` (default none) of the [coordination of all projects on one machine](#several-projects-on-one-machine).
- `state_dir`, `messages`, `questions_head`, `tasks_head`: see below.
- `gate_dirs` and `gate_install_command`: the optional install gate (see [Install gate](#install-gate)); empty = off.
- `messages`: own wording, `{"KEY": "text with {fields}"}`. Keys: `blocked_protected` {file}, `blocked_master_only` {marker} (the "(allowed with ...)" suffix is added only to the default text), `blocked_rules`, `stop_hook`, `inbox_act` {n}, `older_session_close` {kit} {pid}, `elected` {kit}, `brief_fill`; `brief_hook_blocked` {rules} {template} in `agent-brief-hook.py`. `{kit}` is the kit folder relative to the project. A text with an unknown field falls back to the default.
- `questions_head` and `tasks_head`: head of a new questions or tasks view (an existing file keeps its own head).
- `handover`: `{"max_lines": 60, "max_chars": 5000}`; `claim` prints `HANDOVER TOO BIG` above either limit.
- `start_load`: `{"files": [...], "memory_index": "path", "token_chars": 4}`.
- `todo_file`: the user's TODO file read by `todo-open.py`.
- Further sections are described where they are used: `main_context`, `context_tuning`, `context_cap`, `precompact_guard`, `copies`, `plugins`, `helper_llm`, `code_search`, `doc_search`, `reread_guard`, `task_loop`, `write_folders`, `end_by_name_check`, `provider_quotas`, `model_tiers`, `pricing`, `report`, `feedback_ledger`, `push_limit_per_day`, `task_categories`, `master_model`.

### Files which searches skip: `.smk-ignore`

A file `.smk-ignore` in the top folder of a project names folders and files which searches skip, written like a `.gitignore` (`#`, `!`, `/`, `*`, `?`, `[...]` with classes like `[[:digit:]]`, `**`; as in `rg`, `?` is one byte; nothing below a skipped folder is taken back). A line which cannot be read is skipped by the indexes and named by `rg`; without the file nothing changes.

- **Indexes** (`code-search`, `doc-search`, the Markdown files which the dashboard embeds for its question search): skipped files are not read; the next `index` drops what was indexed before. Naming such a file, also with a saved `--glob`, does not add it. Questions and tasks are records of the ledger and are found whatever the file says.
- **`rg` of a started agent:** `RIPGREP_CONFIG_PATH` names a configuration with `--ignore-file` of the agent's project, after the lines of your own configuration (a relative path to yours is read from the agent's working folder).
- **`rg` in the shell of a Claude session:** the session hook defines a `rg` function (where `rg` is installed) which takes the nearest `.smk-ignore` at or above the working folder. Your alias `rg` stays, and your function `rg` is called with the file. A new or resumed session gets it. Sessions of other hosts are not covered.
- **Limits:** `rg` reads a pattern with a slash in front or inside from the folder it runs in; a plain name (`build/`, `*.zip`) works from every folder. A folder or file named on the `rg` command line is searched. Claude Code's Grep tool does not read the file.

### Side files

The kit leaves no lock, backup, log or other side file in a project. They lie in one folder per project folder:

`~/.cache/claude-master/machine/files/<real path of the folder, "/" replaced by "+">/` (`SESSION_MASTER_STATE_ROOT` replaces `~/.cache/claude-master`)

A path that contains a `+` or is longer than 200 bytes gets its last 40 characters and a hash as name. The name depends on the path alone, not on the state folder of a session, so every process finds the same lock. All sessions that write one ledger need write access to that folder; without access a write stops with a message and changes nothing.

| File | Side folder of | Meaning |
|---|---|---|
| `ledger.jsonl.flock`, `*.lock` | the ledger's folder, the hook settings' folder | locks |
| `ledger.jsonl.views.json` | the ledger's folder | hashes of the generated markdown files, to notice hand edits |
| `ledger.jsonl.decision-exports.json` | the ledger's folder | which decision exports belong to which question |
| `<file>.hand-edit-<time>.bak`, `<file>.pre-ledger-<time>.bak` | the markdown files' folder | hand-edited or converted views |
| `settings.json.old-<time>.bak` | the hook settings' folder | the hook settings before `setup` changed them |
| `pycache/`, `python/`, `dashboard*`, `install.pending`, `pruned-<time>/`, `ledger-upgrade/` | the kit folder | running files of the kit |

- **Upgrade from a kit before 15.1.0.** `install` and the daily maintenance move the old side files out of the project once. An old lock file stays while a process of an older kit may use it: both kits take it. The first write after its last recorded owner has ended and it was unused for an hour moves it to the side folder. When both places hold a settings file (`*.views.json`, `*.decision-exports.json`), the newer one counts and the other is kept as `.bak`. A dashboard that runs during the upgrade keeps its record in `session-master-kit/.state/` until it restarts itself with the new version.
- **Return to a kit before 15.1.0.** Stop the dashboard and all sessions, install the older kit, then copy `ledger.jsonl.views.json` and `ledger.jsonl.decision-exports.json` from the side folder back next to the ledger. Without the first file the older kit reports hand edits once and keeps a backup. Locks need no step. An upgrade that was interrupted and is taken back later keeps what was written in between: a ledger with newer entries stays, and the recovery folder is renamed to `ledger-upgrade.kept-<time>`.
- **Atomic writes** put `<file>.tmp.<pid>.<time>.<n>` next to the file for the moment of the rename. If the process is killed in that moment, `install` or the daily maintenance removes the file: after a minute when the process has ended, else after an hour. `merge-copies` and `merge-patches` that were killed are cleaned the same way; what they had set aside of the project's files is moved to the side folder, not deleted.
- **Backups are kept** until you delete them. Maintenance deletes a side folder when its project folder is gone, it was unused for 30 days and it holds only files the kit makes again (locks, caches, process records).
- **Lock beside the file.** While the kit writes a file it also holds `<file>.flock` or `<file>.lock` next to it and removes it after the write, so that a process of an older kit, or one with another state root, waits. On a file system where the state root and the project cannot share a hard link, this lock file stays. Not covered: two processes of an older kit, one waiting and one starting at the moment of the release.
- **Renamed or moved project.** The next write of the ledger finds the side files again by the ledger's oldest entry and moves them to the new folder's side folder. A copy of a project starts without side files as long as the original exists.
- **Another `HOME` or state root.** Processes that work on one project need the same `SESSION_MASTER_STATE_ROOT`. With different ones the locks still exclude each other, but each has its own hashes and export settings: writes of the other are reported as hand edits (with a backup).
- **State folder inside the kit** (`session-master-kit/.state` as the configured state folder) stays where it is.

### Compiled-code cache

Every hook and command is a new Python process. `kit_loader.py` keeps the compiled code of the kit's modules and of the plugins in `session-master-kit/plugins/` in `pycache/` of the kit's [side folder](#side-files), so a start does not compile them again. The folder can be deleted at any time; an install or update empties it.

- The source is read at every start and compared with the cache by a hash of its path and text, not by size or time: a changed file takes effect at the next start, also when its size and time are the same.
- A missing or damaged cache file, a read-only folder or a full disk means compiling as without a cache; no message is printed.
- Nothing is written next to a source file or into `plugins/`. Plugins in other folders and a kit installed as a Python package are not cached.
- `python3 -B` does not switch the cache off (the `/usr/bin/python3` of macOS always runs with it).

### Python version

The kit needs Python 3.12 or newer; versions up to 14.2.0 also ran on 3.8. Hook commands and launchers keep calling `python3` (Windows: `py -3`), so an upgrade needs no change to hook settings. `kit_loader.py` and the entry scripts still parse on Python 3.8. When they run on an older Python, the same command starts again with a 3.12+ interpreter and its exit code is passed through. The kit looks for the interpreter in this order:

1. `SESSION_MASTER_PYTHON` (an absolute path).
2. `python/interpreter.txt` in the kit's [side folder](#side-files): the interpreter that ran the last `install` or upgrade.
3. On Windows, the newest 3.12+ entry of `py -0p`.
4. `python3.N` (N 12 and newer) on `PATH` and in `/opt/homebrew/bin`, `/usr/local/bin`, `/usr/bin` and the python.org framework folders on macOS.

If no 3.12+ interpreter is found, a command prints one line naming the version it found and exits 1. A hook prints the same line with `hook skipped` and exits 1, which hosts show as a hook error without blocking the session; a hook never exits 2 because of the Python version. The status line prints `SMK: Python 3.12+ needed`. Each such run is recorded in `python/old-run.txt` of the kit's side folder. `install` writes `interpreter.txt` and prints a `python:` line about the interpreter the hooks get from `python3`. `master.py platform-check` shows the same lines: `OK` when that interpreter is 3.12+, `INFO` when kit scripts start again with a newer one, and `WARN` when hooks are skipped or a run was recorded in `old-run.txt`. Fix a `WARN` by installing Python 3.12+ or setting `SESSION_MASTER_PYTHON`, then run `platform-check` again. macOS ships `/usr/bin/python3` 3.9. With a python.org or Homebrew 3.12+ first on `PATH`, nothing starts twice.

### Install gate

An optional gate makes one project script the only way to write into important output folders. `gate_install_command` (for example `tools/install.py`) checks that nothing is open or running, makes a backup, runs verification, checks provenance and logs the install. `write-gate-hook.py` blocks other writes into `gate_dirs` (Edit and Write paths, and the files that a shell line writes, also with `touch`, `rm`, `sed -i` or a redirect; a folder that is only named in a text or as a source does not count, unless the line writes to a place that its text does not tell), but only while the flag file exists: `<state dir>/install-gate.on` (environment variable `WRITE_GATE_FLAG` for tests). Create the flag only when no agent is still installing the old way. The install script itself is project-specific.

## Quick start

### Session start

Read `docs/hard-rules.md` in full and check the handover. Use the host session name and provider. Run commands as `python3 -I session-master-kit/master.py CMD` or define `m() { python3 -I session-master-kit/master.py "$@"; }` in the same shell. A command stored in a shell variable fails in zsh.

**Claim once**, then run the five reads below.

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
- **External or supervised worker.** Keep the [external registration](#processes-agents-and-status) with run ID, PID and start token.

`agent-done` refuses a finished job whose brief asks for a `Hard rules read:` line that is not with that path among the first five lines of the status file (in the first one when the brief says "first line"), for a report heading without text, or for a named report file that does not exist. Check the status file's `Hard rules read:` line. Inspect changes and merge conflicts, rerun checks and review the report before closing the task. For manual completion use `agent-done t12-review --tokens 120000 --model sonnet --task 12` with actual usage. Keep `--run-id ID` for external jobs.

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
| `status` | anyone | Process state, fence, older sessions and open Antigravity / agy chats with their sub-agents |
| `who --me NAME` | anyone | Return the owner. If the old process is gone, name the youngest detectable project session as the one that would be elected; `who` writes nothing (lock, fence counter and guard file stay as they are), the election is recorded by `claim` (`--me` claims when the caller is that session) or the first protected write. Exit 1 = no session, 3 = elected but unnamed, 4 = verification failed. Without `--me`, open Antigravity / agy chats are listed on stderr |
| `am-i` | anyone | Exit 0 = no conflicting owner. Confirm the named owner with `who` before treating it as a claim |
| `post --from NAME "TEXT"` (`--to B`) | non-master | Durable copy of a report or question. `--from` defaults to the verified master name for the master itself; the master's own post waits in the inbox |
| `inbox [--for B] [--full]` / `ack N` | master | Unread posts / mark handled up to N, never a post above N. The master's own posts are not unread; 3 or more posts from one sender that differ only in `Tn` fold into one line |
| `listen [--quiet SECONDS] [inbox-wait options]` | master | The listener: `inbox-wait` that also reports agents. See [The listener](#the-listener). |
| `agent-tell JOB "TEXT"` \| `--file F` \| `--list` | master | A message (at most 8000 characters) to a running `agent-run` job; `--list` shows when it arrived. |
| `agent-mail` | agent | Print the messages of the master not read yet. |
| `inbox-wait [--pid N] [--hours 2] [--other-after S] [--every 5]` | master | Wait in a background shell until the session PID (default: the master lock's) is idle and has posts to deliver, then print all unread ones: dashboard posts, STOP, service failures and allowance or disk alarms count at once, other posts `--other-after` seconds after the first unread one (default: `task_loop.wake_batch_seconds`, see [Collected wake-ups](#collected-wake-ups); 600 when that is 0). A post that was delivered and is still unread comes again after 600 seconds. When `--hours` ends, unread posts not delivered yet are printed at once. Exit 0 posts, 3 nothing within `--hours`, 4 the session ended; start it again after each wake. |
| `fence`, `archive-state` | master | Monotonic fencing tokens (a stale supplied fence is rejected); archive old ledger records while keeping the `T<n>` / `Q<n>` watermarks and monthly stats rollups |
| `lock-files JOB PATH...`, `unlock-files JOB`, `file-locks` | any | Advisory file claims between agents. `master.py hook` enforces them; the end of the agent releases them (`agent-done`, final STATUS line, `archive`, session gone) |
| `caffeine [MINUTES\|stop\|status]` | master | Keep-awake, see below |
| `version`, `platform-check`, `help [CMD]`, `plugin-api` | anyone | Kit version; self-test of locks, process table, own process and cwd (exit 0 = OK, run it first on a new machine); usage of one command; the plugin API cheat sheet |

### Processes, agents and status

| Command | Who | What |
|---|---|---|
| `proc-add --from NAME PID "what" [--log F] [--status F]` | anyone | Register a long-running process (PID and start time, so reused PIDs are detected) |
| `agent-run JOB BRIEF_FILE [--provider P] [--model M] [--effort LEVEL] [--root DIR] [--task N] [--kind K] [--context-limit N\|research\|max\|max-window] [--model-reason TEXT] [--limit MINUTES \| --no-runtime-limit] [--startup-timeout SECONDS] [--run-id ID]` [--with-tools TOOL[,TOOL]] [--with-mcp NAME[,NAME]] [--full] [--detach]` | anyone | Run a [foreground agent job](#foreground-agent-jobs) and print the exit code, token count and report |
| `agent-add --from NAME AGENT "what" --status F [--task N[,N]] [--device NAME]... [--est DURATION] [--context-limit N\|research\|max\|max-window] [--work-dir DIR \| --no-work-dir]` | anyone | Register a sub-agent. `--context-limit` is required with a top or deep `--model` (see [Context cap for sub-agents](#context-cap-for-sub-agents)). With the task progress plugin, `--est` sets the estimate of the linked tasks that have none, and one hint line names a linked task without an estimate. A task number that does not exist gives a warning, not a refusal. With `tooling.agent_cache_dir` set (or `--work-dir`), `agent-add` and `brief` create `<root>/AGENT` and record it as `work_dir` |
| `agent-device JOB NAME` or `agent-device JOB --clear` | anyone | Add a manual device to this run or clear all its manual tags. Automatic tags remain visible. |
| `agent-done AGENT [--tokens N --model M --kind K] [--task N[,N]] [--seconds S \| --duration-ms MS] [--files F --plus P --minus M --assets A]` | master | Finish an agent, write the token ledger line and the task events. See [Tokens and reports](#tokens-and-reports) |
| `procs [--all]` | master | RUNNING / DONE / HANDOFF (stopped at its context limit, start the successor) / ORPHANED (owner session died first) / QUIET (status file older than 1 h), log tails, and the `recent:` files of each RUNNING agent |
| `proc-wait [PID ...]` | master | Block until a registered process ends or an agent's session dies. Run it with Bash `run_in_background` and `timeout` 7200000 (the default background limit is 30 minutes) so the harness wakes the master; start it again after any other exit (`nothing to watch`, or a stop by signal, which prints `re-arm: start proc-wait again`) |
| `status-all [--full]` | master | Shows jobs that need attention (like the dashboard, without agents which ended, failed, stopped, blocked or handed over more than 3 days ago, unless their process lives, cannot be checked or an open task waits for them; `--full` shows them), then counts of proven finished reports without a final status line and unregistered reports changed within 24 h. `--full` shows the individual reports, all handoffs and manual close suggestions. |
| `workflow [RUN N]` | master | Runs of Claude Code's Workflow tool in the master's session, with label, phase, model, effort, tokens and state of each agent; also shown by `status-all`, `procs` and the dashboard. The task is `T<n>` in the run's name or `meta` description, or `workflow RUN N`. A running run started with `scriptPath` has no script copy: it shows its run id, and its task must be named with the command. A run without an end record ends when its session is gone or nothing has written its files for 60 minutes (`ENDED, no record`); a later write makes it running again, and only the growth is booked. A run of an earlier master session that ended without a task is named in `status-all` for 24 hours, then dropped. When a run has ended, its tokens (input, cache writes, output) are booked on the task once, by `status-all` or the watchdog of the master session. While a run is alive, its task gets no missing-owner, agents-done or stalled reminder. |
| `archive AGENT... [--keep-dir] [--force]`, `archive --orphaned-before YYYY-MM-DD` | master | Hide old or orphaned agents from `procs`, `status-all`, `proc-wait` and `claim` (kept with an `archived` stamp; `procs --all` shows them). Removes the recorded work dir too, only a real folder strictly inside `tooling.agent_cache_dir` (`--keep-dir` skips; a keep-list job's folder is always kept). A RUNNING agent is refused without `--force`. `job` also matches `job-YYYYMMDD` |
| `close-status JOB "reason"`, `close-status --list`, `close-status --all "reason" [--min-hours 24] [--dry]`, `close-status --auto [--dry]` | master | Append a dated line and `STATUS: DONE` to a status file. `--list` shows candidates (changed within `tooling.close_scan_days`, default 14, no STATUS line, not RUNNING, whose task is done or that were quiet over 24 h). `claim` and `status-all --full` show the newest `tooling.close_show` (default 10). `--auto` closes candidates whose task is done or whose last line starts a report label. |
| `keep-list [--names]` | master | Jobs no cleanup may delete: named in an open question, or whose status says NOT installed / ready to install / waiting. With `tooling.agent_cache_dir` the list adds `cache: ...`. Scripts that delete work folders import `keep_match(name)` from `master.py` or read `--names`. When the list cannot be computed (an unreadable ledger), `keep-list` exits with an error and `keep_match` raises; the kit's own clean-up then keeps everything |
| `results [JOB] [--run N]` | anyone | List [saved job results](#saved-job-results) and the dated runs of a job with date, total size and file names; `--run N` shows one run and its report |
| `code-agents [FILE ...]` | master | RUNNING agents whose status file or brief names FILE |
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

For short connections or clients with an implicit target, use `--device test-box --device tablet` on `agent-add` or run `agent-device JOB tablet` later. Manual names work without configuration and last until cleared or the run ends. `status-all` and `procs` show `[device: Tablet]`. Dashboard chips appear on running agents and their open tasks.

`session-procs.py SESSION_PID [JOB ...]` lists the child processes of a session (minus its MCP servers) and the detached processes of the project. Exit 0 = nothing left, 1 = something left, 2 = usage. `SESSION_PID` is the host process (in a session's own Bash: `$PPID`). The script skips its own process chain, so a session can check itself.

**After-demo queue.** The master often needs "do X when the user closes this demo" (install a picture, rebuild, start the next demo). `after-demo "cmd"` (or `--pid N` for a specific process) appends to a queue; the command runs when a process matching a `tooling.busy` rule is gone for 2 polls (with several projects see [Settings of one project](#settings-of-one-project)), or when PID N ends. One detached watcher (own session, parent init; Windows: detached process group; registered with `proc-add`, log `after-demo.log` in the state dir, ends when the queue is empty) runs the commands in queue order. Matching happens in Python on parsed `ps` output. A `pgrep -f` pattern inside the waiting shell matches itself and deadlocks, so never write an `until ! pgrep -f ...` loop in a `bash -c`. Do not edit a shell script while it runs (bash reads it incrementally); queue the `cp` instead. Queued commands run through `$MASTER_SHELL -c` if set, else `bash` (POSIX) or `cmd.exe` (Windows). `demo-open` exits 0 when a `game: true` busy rule matches (`--any`: any busy rule).

`after-demo-clear` cancels waiting commands at the next poll. A command that already started keeps its place until the watcher records the result. Set `tooling.after_demo_timeout_seconds` to a positive number of seconds (default 3600). The timer starts when the command launches. A timeout stops its private process group. Check `after-demo-done.jsonl` for `outcome: "uncertain"` after a timeout, stop or interrupted watcher. A replacement watcher records an unresolved start without executing the command again. Inspect any partial effects before queuing a retry.

**External agent registration.** Before launch, reserve the job with `agent-add --from NAME JOB "work" --status FILE --run-id ID`.
Use a unique ID per run, or the existing `run_id` from the job's brief registration in `procs.json`. Stop on a registration error.
Repeat the command with the same owner, status and ID to attach `--worker-pid PID --worker-start START` and
`--provider P --model MODEL --effort LEVEL`. START is the opaque start token returned by `smk.session.processes.proc_start_time`.
Use `--task N[,N]` to link tasks and `agent-done JOB --run-id ID` for completion. A stale ID cannot update a successor.
If a registry write is interrupted, the stale-record maintenance pass can recover a pending launch from
`external-launches/` only while the worker identity and prior registration still match.

**Caffeine.** `caffeine [MINUTES|stop|status]` starts one detached keep-awake process (macOS `caffeinate -dimsu -t`; Linux `systemd-inhibit --what=idle:sleep sleep N`; Windows a Python child that holds `ES_SYSTEM_REQUIRED|ES_DISPLAY_REQUIRED` through `SetThreadExecutionState`; a no-op where none exists; state in `caffeine.json`). Every action command (`claim`, `agent-add`, `proc-add`, `after-demo`, `brief`, `proc-wait`, `post`) renews it to one hour from now. `MASTER_NO_CAFFEINE=1` turns the renewal off. Agents that run hidden test windows keep the display awake for one run (`caffeinate -d -u -t SECONDS`): a sleeping display makes window creation fail on macOS.

### Questions, tasks and the ledger

See [Tasks and questions](#tasks-and-questions) for the commands.

### Reports and tokens

`perf [--days N] [--json]`: see [Speed log](#speed-log).

`report`, `tokens`, `t-tokens`, `context-tune`, `compact-ready`: see [Tokens and reports](#tokens-and-reports) and [Context limits and compaction](#context-limits-and-compaction).

### Working copies, helper, plugins, install

| Command | Who | What |
|---|---|---|
| `copy JOB [--source DIR] [--dest DIR]`, `copies [--overlap]`, `copy-refresh JOB [...]`, `merge-copies JOB... [...]` | `copy`, `copies`, `copy-refresh`: anyone, `merge-copies`: master | [Parallel working copies](#parallel-working-copies) |
| `batch [--project KEY]`, `batch add JOB [--task N[,N]] [--patch FILE] [--urgent] [--release X.Y.Z]`, `batch add JOB JOB... --release X.Y.Z`, `batch start --now`, `batch delay MINUTES [REASON]` | The batch list: finished changes of one project that are to be tested and reviewed together. `batch`, `batch fit`, `batch check`: anyone; the others: master. With joint reviews on (`batch.review`) see [Joint review times](#joint-review-times); else a batch starts `batch.quiet_minutes` (10) after its last change while no coding agent of the project works (kinds `review`, `audit`, `research`, `lookup` do not count), at the latest `batch.max_minutes` (60) after its first change, at once for an urgent change or `start --now`; `delay` sets the start time, also past the latest one. Both settings are per project (`projects.KEY.batch`). A start closes the list; a waiting `inbox-wait` notices a due batch. `t-list` shows the joint review state of each task. |
| `batch run N [--again]`, `batch test N [--all]` | Master. Joins the changes of the started batch on a new copy `batch-N` of the project and runs each test command once (the `--test` of `batch add`, else `copies.test`). A change that does not fit is listed with file and line. A change that alone makes a test fail is set aside into the next batch. Above `batch.max_lines` (2000) changed lines the batch is split; changes to the same files stay together. `test` reruns the commands that have not passed on the present files of the joint copy, `--all` every one; tests run on a throw-away copy, and any change of the joint copy makes every result invalid. `--again` joins an already joined batch once more on the present project; conflicts become open faults. One batch command runs on a batch at a time. |
| `batch review N [--split]`, `batch review N --done [JOB[=PLANTED/CAUGHT]...]`, `batch fault N [--grade GRADE] JOB PLACE TEXT`, `batch fault N --file FILE`, `batch repair N`, `batch fixed N FAULT...`, `batch drop N FAULT REASON` | Master. `review` (only with `batch.review` on) writes one review order per group of at most `batch.review_group` (4) changes, `review.md` or `review-1.md`, `review-2.md`, ..., which can run beside each other. Each order lists files and tests per change and includes `templates/review-strict.md`. With no planted faults, use `batch review N --done` for all outstanding changes or name the jobs of a whole group. The record lists those jobs under `no_planted`. For changes with planted faults use `JOB=PLANTED/CAUGHT`. A group can mix both forms. Omitting counts preserves earlier counts and misses. A count of zero planted, a duplicate job or an incomplete group is refused. Each planted fault must be caught or accepted with `--accept "JOB=the missed fault \| why it is accepted"` once per miss. The reason names a file or test. Earlier records without accepted misses still count. Every change still needs a passing verdict from a reviewer outside the batch's coders. `--done` prints what still holds the pass. A fault is recorded as a [finding](#review-findings) of the review job `batch-N`; `--file` takes one finding per line. The reviewer gives the master the findings file and any counts. `drop` closes an open review fault that was not confirmed and rejects its finding for REASON (`fixed` then refuses that fault); `fixed` accepts the finding. `repair` writes one list of open critical and major faults for one repair agent that works on the joint copy; a place that failed before is marked "simplify or take out", and a change still faulty after its second repair is taken out into the next batch. `fixed` closes repaired faults; test faults close by passing `batch test`. |
| `batch close N REASON` | Master. Records the reason and marks a batch that never passed as `closed`. Its history and findings remain available. It cannot pass, be installed or serve as proof for a release. |
| `batch passed N [--full CMD]`, `batch install N` | Master. `passed` needs no open critical or major fault, no open conflict markers in a changed file, passed tests and, with `batch.review` on, a recorded review for every change in the joint copy; it optionally runs the full pack once, and records the hashes of the files. `install` writes exactly these into the project and can finish an install that stopped half-way; a later change in the joint copy or in the project refuses it and names `batch run N --again`. |
| `finding add FILE --job REVIEW_JOB [--change JOB] [--task N[,N]] [--by NAME]`, `finding verdict ID[,ID] accepted\|rejected "REASON"`, `finding list [--task N] [--job JOB] [--without-verdict]` | `add`, `list`: anyone; `verdict`: master. [Review findings](#review-findings) |
| `batch fit [PATCH...]` | Anyone. Tries each patch file, without `PATCH` each change on a batch still open for installation, on the project and, for two that change the same file, one after the other, in temporary copies; the project is only read. Lines are applied as by `merge-patches` (exact context); lines that patches only add to `CHANGELOG.md` join under their `## ` version heading (also in `batch run`). Names the conflicting files and lines, says which patch is made on top of which, suggests the join order and warns when one change removes or renames a function, class or constant that another one adds a use of (found by name, so a warning, not a proof; not for a name defined again, one the using file defines itself, or a file that never names the defining one). Exit 1 when not all of them join. The task loop runs it for the listed changes when one of their patch files is new or changed, and prints the report when there is something to act on. |
| `batch check JOB [--harmless ID REASON]` | Anyone. Breaks each new or changed line of the change on a copy and runs the tests that belong to the changed files (`batch.check_test` with `{test}` for another runner or a test machine); lists the breaks no test notices, within `batch.check_minutes` (10). A patch made on top of earlier changes of its batch is checked after them. `batch add` starts it in the background (`batch.auto_check`). |
| `daily-check [--all] [--run]` | anyone (`--run`: master) | [Daily check](#daily-check) |
| `maintenance [--dry-run] [--part NAME[,NAME]]` | master (`--dry-run`: anyone) | [Periodic maintenance](#periodic-maintenance) |
| `recurring [list]`, `recurring dry-run [ID]`, `recurring run ID` | master (`list`, `dry-run`: anyone) | [Recurring tasks](#recurring-tasks) |
| `heavy run [--what TEXT] [--minutes N] [--quiet] [--wait SECONDS \| --no-wait] -- COMMAND...`, `heavy start`, `heavy end`, `heavy list`, `machine [--json]` | anyone | [Several projects on one machine](#several-projects-on-one-machine) |
| `query "SELECT ..." [--json\|--csv]`, `query --views [--json]` | anyone | [SQL on a copy of the records](#sql-on-a-copy-of-the-records) |
| `queue add\|status\|show\|log\|wait\|cancel\|finish\|retry\|first\|pause\|resume\|machines\|test\|start\|stop` | anyone | [Job queue for several machines](#job-queue-for-several-machines) |
| `queue agent\|next\|move\|hold\|release` | master | [Start queue for agent jobs](#start-queue-for-agent-jobs) |
| `helper status [--json]`, `helper ask ...`, `helper index [--docs] [--code] [--limit N]` | anyone | [Helper LLM](#helper-llm-optional-local-model) |
| `plugins [--check]` | anyone | Loaded, failed, skipped and disabled plugins with versions and registrations; `--check` exits 1 on any problem |
| `install PROJECT [--dry-run] [--prune] [--no-self-test]` | user | Install or upgrade the kit (run from a kit checkout), test it, put the previous version back when it does not work |
| `push-record HASH`, `push-check [--limit N]` | master | Daily push counter. `push-record` appends a `push` ledger event (hash, local time; a hash recorded before is ignored). `push-check` prints `pushes today: N of LIMIT` and exits 1 when one more push would exceed the limit (config `push_limit_per_day`, default 3; `0` = no limit) |
| `dashboard [--port N] [--json]` | anyone | The live dashboard, see [Dashboard](#dashboard) |
| `task-loop start\|stop\|status`, `task-loop-check`, `t-snooze N SECONDS` | master (plugin `task_progress.py`) | [Task loop and lease locks](#task-loop-and-lease-locks) |
| `improvements ...`, `q-request`, `q-requests`, `q-promote`, `q-dismiss` | plugin `master_notes.py` | [PLUGINS.md section 14](PLUGINS.md#14-master-notes-and-sub-agent-question-requests) |

A command of an example plugin (`improvements`, `q-request`, `q-requests`, `q-promote`, `q-dismiss`) used without its plugin prints `CMD: provided by plugin NAME, not installed` and exits 0.

### Hook commands

`hook`, `agent-hook`, `stop-hook`, `prompt-hook`, `session-hook`, `post-hook` and `event-hook` are called by the host, not by hand. See [Hooks](#hooks). `statusline.py` is the Claude Code status line script.

## Joint review times

With `batch.review` on for a project:

- A coding agent that ends well and handed over a patch (`job-patch make`) or a registered copy with changes goes on the list by itself. Kinds `review`, `audit`, `research`, `lookup` do not. A patch that is not the one `job-patch make` checked is not listed, and does not join when it changes while it waits. When the job ends again, the newer change takes the place of the waiting one and keeps a test command, a release and the tasks given by hand.
- The waiting batch starts at the next multiple of `batch.review_every_minutes` since local midnight: 60 (default) is every full hour, 30 is :00 and :30, 120 every second hour, 0 at once. Only whole divisors of a day are taken; another value is reported and 60 applies. It is read at each use, without a restart. `batch.quiet_minutes` and `batch.max_minutes` do not apply.
- It starts earlier at 4 changes, 300 KB of changes, `--urgent` or `start --now`.
- A change before a release, `batch add JOB... --release X.Y.Z`, starts at once; changes named in one command make one review.
- A review outside the list needs a line in its brief: `SINGLE REVIEW: <reason>`, or `PRE-RELEASE REVIEW: X.Y.Z`. Without one `agent-run` refuses it before it starts.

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

**Live summary block.** `handover-refresh --add-block`, run once by the master, adds a block between `<!-- smk:live -->` and
`<!-- /smk:live -->` to the handover: agents, questions, blocked or paused tasks and services, each list cut at about 350
characters with the command that shows the rest. `claim`, the end of a turn and the check before a compaction refresh it; it
does not count as a rewrite of the handover. Text outside the markers is not changed, and a handover without them is left as
it is. When the handover is over its size limit, the warning names its three longest paragraphs.

### Correctness of delegated work

- **Hard rules file** (`docs/hard-rules.md`, template `session-master-kit/templates/starter/docs/hard-rules.md`): the list of absolute rules, numbered from 1, the project's own at the end. Every session reads it whole at start. Every agent brief says "Read docs/hard-rules.md first (whole) and write `Hard rules read: docs/hard-rules.md` at the top of your status file". With `brief --kind K` the agent reads only the rules for its kind of job (see [Briefs](#briefs)). `agent-brief-hook.py` blocks Agent calls whose prompt has neither form, and the master checks the status-file line. A new absolute rule from the user goes into that file the same day. Tell running agents by message to read it.
- **Brief template** (`session-master-kit/templates/brief-template.md`): the user's words verbatim (plus screenshot and feedback paths), the goal and definition of done, acceptance checks as commands with thresholds (results pasted into the status file), out of scope, install rules, the environment (own cache), and a 5-10 line report with a **JUDGEMENT CALLS** section: every decision the user did not make, with the reason. The optional `STOP POINT` field names an assumption the job rests on; the agent measures it first and, if the measurement contradicts it, stops before the costly part and reports the measurement and options (a)/(b)/(c) with costs and default.
- **Master re-check.** Before any demo or "done" to the user, the master reruns one key check itself, reads the judgement calls against the user's words, and turns doubts into numbered questions.
- **Fix the check, not only the result.** When the user finds a problem a check missed, make that check stricter the same day.
- **Reviewer agent** for big or risky jobs: a fresh agent that changes nothing and reports PASS or FAIL per point against the user's words and the hard rules, with evidence (template inside `brief-template.md`).
- **Fresh agents over long resumes.** An orphaned agent, or one resumed 2-3 times, is replaced by a fresh agent that starts from its status file.
- **One owner per shared artifact.** While an agent edits a file or asset (one large picture, one data file), follow-up requests for it go to that running agent by message, never to a second agent. When two agents must touch the same source file, each re-reads the exact lines right before every edit and edits only its own lines.
- **Privacy.** On the user's own devices, grep for the one thing needed and never dump user files.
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

- **Where the lists are.** A first install into a project that has no configuration file (readable or not) and no record of an earlier use (lists, ledger, its history or archive, ledger database, records that an install converts, an older install) writes `session-master-config.json` into the kit folder, which says that the two lists are below `docs/tasks/`, with the matching `protected_files` and `doc_search.exclude`; the ledger lies beside them. Every other project keeps its lists where its settings name them; without settings they are directly in `docs/`, the places named below.
- **Questions** (`Q<n>`): numbered conversations started by the master or the author. The view is `docs/open-questions.md`.
- **Tasks** (`T<n>`): the user's open work. The view is `docs/open-tasks.md` (`tooling.tasks_file`, environment `MASTER_TASKS_FILE`). The user keeps writing free notes (for example a `TODO.md`); the master copies each item in with `t-add`, keeps the status current and closes it with `t-done`.

Use `t-amend N` to extend an existing task before work starts, even while it waits for dependencies. Amendments preserve the task's project and dependencies. If work has started or finished, use `t-add` for the new request. After adding a task, `t-add` suggests similar unstarted tasks in the same project based on words shared by their titles and descriptions.

Both are master-only: the `hook` blocks Edit and Write on the protected files and writing Bash commands in non-master sessions, and the `q-` and `t-` writes exit with `BLOCKED (master lock)` there. The checks fail open when no lock exists or the master is dead. Non-masters `post` to the master instead. Sub-agents run inside the master's own process, so the lock cannot tell them from the master: briefs say "agents never edit the questions or tasks files".

### Ledger

`docs/ledger.jsonl` (config `tooling.ledger_file`, environment `MASTER_LEDGER_FILE`, default next to the questions file) stores tasks, questions, progress, run measurements and model assessments. Each accepted command writes one version 3 revision. Each new value in `put` carries integer `schema` 1. Earlier version 2 lines retain their original bytes. Its `n` gives the sequence number and `put` holds complete values for the changed records. Keep the `.history/` folder beside the ledger when moving or backing up the project. It contains earlier segments, restart snapshots and, beside each snapshot, a `.past` file with the older question turns that the snapshot leaves out. The kit can replay the segments if a snapshot or `.past` file is unavailable.

**Update and rollback.** Drain jobs and stop every older writer on all machines before updating, including sessions, hooks, servers and dashboard processes. Back up the ledger, its history and local state together. Restart everything with the same compatible kit. No conversion command is needed. An older writer with a current SQLite cache can append an incompatible line. Once the first new entry is saved, keep a version 3 reader even during rollback. Restoring a pre-update backup discards subsequent work.

Local queue records, deliveries, mail, processes, settings and activity rows carry their own schema. Unmarked records use their legacy reader. Compaction records use `epoch_seconds` and may include an `id` and `end_epoch_seconds`. A task correction can omit a missing fence. Task sizes contain at least one measured count among files, lines added and lines removed.

General settings retain optional `agent_launch_modes`, `suggest_doc_consolidations`, `safety_net_compaction`, `safety_net_compaction_minutes`, `safety_net_compaction_tokens` and `delegation_instructions` under their existing validation and defaults. A new question choice in a queue condition refers to one exact prompt revision. If it changes, review the question and set the condition again. Keep files with unknown versions intact and install a compatible reader.

- `docs/ledger.jsonl` is in the default `protected_files`.
- The project ledger has a SQLite index, `<hash of the ledger path>.sqlite` in `.smk/db/` of the home (Python 3.12 or newer). A ledger that an environment variable names, and a home whose `.smk/db/` cannot be written, use `ledger-store/` in the state folder. The text ledger is the truth: a write is saved once its line is in the file, and the database can be deleted at any time (the next command rebuilds it). It also holds the file claims of `lock-files`: after deleting it, running agents must claim their files again. It also indexes the request ids of the SMK server, so a repeated request is recognised by one key lookup. After a crash the next writer adds the events the database lacks and moves a cut-off last line, which was never saved, to `<database>.cut-TIME` (if the database holds that event as saved, the line is completed from it instead). Read commands and dry runs write nothing. When the file lacks or changed an event the database holds (for example an older copy from git), every command stops and names the event: restore the file, or delete the database file to accept the file as it is. A database that SQLite proves damaged is rebuilt, and a copy of it is kept as `NAME.bad-TIME`; one that is locked or cannot be read now stops the command and is not changed.
- Do not edit the two markdown files by hand: the next command warns (for a list of an added project the next write does) and the next write regenerates them (the edited copy is kept as `<file>.hand-edit-<time>.bak` in the [side folder](#side-files) of the file's folder, the command prints the path; in the state folder when [every project has its own lists](#ledger-copies-in-the-project-folders)). A damaged revision stops replay. Restore the intact ledger and its history before continuing.
- Run the installer to migrate earlier ledgers and archives. If only Markdown exists, the installer imports it and keeps `<file>.pre-ledger-<time>.bak` of converted views in the [side folder](#side-files) (with own lists for every project the copy goes to `hand-edits/` in the state folder). You can also use `ledger-import` to seed an empty ledger. Commands no longer edit Markdown directly.
- With [own lists for every project](#ledger-copies-in-the-project-folders) no new ledger is begun while the entries of a lost one are still there. When the ledger is missing and a project has a history copy, list writes, `ledger-import` and the installer stop before they write anything and name the command that brings all entries back: `ledger-copies --restore PATH-OF-THE-LEDGER`. When only lists with entries are left, put the ledger back from a backup, or move the named lists away to begin a new one.
- Each revision records the timestamp, writer, project and operation. New items have `batch` (same session within 20 s = same id; `--batch ID` on `q-add` and `t-add`). These fields are not shown in views.
- Locks, view hashes and backups lie outside the project, see [Side files](#side-files). The installer does not change `.gitignore`; rules that an older kit added there can be removed by hand.
- Ledger writes are refused when the project is a kit checkout (`tests/test-kit.sh` and `session-master-kit/master.py` exist), so tests cannot leak tasks into the kit repo's `docs/`. Allowed with `MASTER_LEDGER_FILE`, `tooling.ledger_file` or `SESSION_MASTER_KIT_LEDGER_OK=1`.
- Shared state is written atomically (`providers.write_atomic`: unique temp file, fsync, `replace_retry`); `replace_retry`, `unlink_retry` and `open_retry` retry Windows sharing violations for up to 2 s. Plugins that write kit state should use them. A corrupt state file is moved aside: `claim` moves an unreadable `master.json` to `master.json.corrupt-<time>` and takes the lock (until then hooks and master-only writes stay blocked with a message naming `claim`); an unparseable `procs.json`, or `file-locks.json` of a kit before 15.0.0, is copied to `<name>.corrupt-<time>` before it is rewritten, and one that cannot be read at all is not rewritten. Broken inbox lines show as `(unreadable post, inbox line N)`; `archive-state` copies them unchanged to `<state>/archive/damaged-inbox-lines.jsonl` before it rewrites the inbox. When `master-fence.token` is missing or holds no valid number, the next token follows the highest one recorded in the state files, the inbox, the ledgers and their archives; a fence file that cannot be read stops `claim` (`Lock unchanged`).
- State files are read, written and locked through `session-master-kit/smk/base/state_files.py` (`platform_compat.state_files()`): `read_json`, `write_json`, `update_json` (locked read-modify-write), `read_jsonl`, `append_jsonl`, `rewrite_jsonl`. Outside the project ledger, a damaged JSONL line is skipped, kept by rewrites and reported on stderr; a damaged JSON file is copied to `<file>.corrupt-<time>` (provider and dashboard files: `.damaged-<time>`) before it is overwritten; a file that cannot be read is never overwritten; a command that does not get the lock of a file within 30 s ends with an error, a hook waits 2 s and goes on without writing. The guard lock (`lock_ex` of `master.py`) follows the same rule: it raises `LockTimeout`, so nothing is written without it. A hook that cannot check the owner of a protected file denies the write. The detached `after-demo` watcher and the shared queue wait without a limit. The queue uses `queue.lock` and moves malformed state to `queue.json.damaged-<epoch seconds>`. `platform_compat.lock_ex(f, timeout)` returns False after the timeout, `lock_best_effort(f, timeout=30)` goes on unlocked after it, `providers.file_lock` raises after 2 s.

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

**Add question** sends the master a message. Its first line becomes the title. The dashboard shows **Waiting for master** until the master replies. **Answered** adds one answer to read in **Needs you**. Opening the dialog keeps the marker. Send a follow-up or use **Close question** to clear it. Under **Show closed only**, writing in a conversation reopens the same number; on a question of the master this follow-up starts a conversation that the master answers with `q-write`. The dialog shows the current exchange and the 4 before it; **Show earlier messages** unfolds the others. Ctrl+Enter or Cmd+Enter sends the message. Dashboard messages are content for the master. Any approval required in chat must still be given in chat.

The Questions panel shows up to four lines of each open prompt, including wrapped lines. **Show more** and **Show less** expand or collapse the individual prompt. Answer, choice and picture controls remain available, and the conversation displays the full prompt. Set `dashboard.question_preview_lines` in the project configuration to a positive integer to change the limit.

The **Filter** field above the Questions and Tasks lists hides the rows that do not match while you type, on the number, title, topic or category, project and, for tasks, the note and agent. Case and spaces are ignored, commas separate alternatives, and a term matches from the start of any word. With `*` (any letters) or `?` (one letter) it must match the whole text, so `*fix*` matches anywhere. Hidden rows keep their state, counts do not change, and Escape or **×** clears the field.

The **Project** selector uses the task project list. When a project filter is active and the selected target differs, `Viewing B · Saving to A` is shown beside the submit button of Add task and Ask master; nothing is shown when they agree, for an unassigned target or a new project. A new question uses the configured project default or **Master decides**, even when a filter is active. Unassigned questions appear under every project filter until assigned. The Tasks and Questions panels load the rows of all projects and filter them in the page, so their choice applies at once. Choosing a different project in a conversation saves immediately and notifies the master. You can do this during either turn or after closing a conversation. Your draft stays in place. Project changes keep the question number, messages and linked tasks.

Enter an optional **Topic** when asking a question, or edit it in the conversation and select **Save topic**. The Questions panel is one flat list in six classes: green **Answered** (unread reply); blue **Answer** (your decision); other open questions unread; other open questions read; those you wrote or answered that the master has not handled (every row marked **not handled yet**); closed. Inside a class the newest status change comes first (ask, answer, message, reply, reopen, close, handled; not reading, bookmarking or editing title or topic). Search results and the last search keep the search order. **Bookmarks only**, project and quick filters only hide rows. Opening a question marks it as read. A row has a reply as soon as the master has written the latest message: a reply, a reply with `--ask`, or a question the master opened with `q-add`. Its button reads **Answered**, green until the reply is read, then blue. While a decision is yours the button is a blue **Answer** (an unread reply to something you wrote stays **Answered** until you open it), the row also shows **Needs your choice**, keeps its options and default, and stays in `q-list` and the waiting queue. A new author message returns the question to **Waiting for master**. The row limit never cuts the first two classes. The **Export decisions** checkbox is off by default and stands beside the topic in the conversation dialog. Turn it on to generate a Markdown file in the `decisions` folder inside the docs folder of the topic's project (`docs/decisions/` unless the project sets `docs`; created when needed) and refresh it whenever the conversation changes. The file includes answered turns and their prompts, including archived questions. Pending prompts and supersession notices are omitted.

**Reuse topics.** The topic fields of the page offer the topics of the project, and a new one can always be typed there. On the command line (`q-add --topic`, `q-topic`, `t-topic`) a label the project does not have yet is refused: the command lists the project's topics with their question counts, closest first, and writes nothing. Reuse one of them. Only when none fits, repeat the command with `--new-topic`. A label that differs from an existing one only in case or spaces is stored as the existing one. The first topic of a project needs no flag. A topic added or emptied appears in or leaves the Topic selector with the next refresh of the Questions panel.

The kit chooses a filename using the lowest question number when you first enable export, such as `decisions-Q12.md`. It uses a free numbered suffix if the candidate belongs to another file. The name stays fixed as questions join or leave. The next write of an export that an earlier version put at the project root writes it to the decisions folder and removes that one root file, once, and only if it carries the export's ownership marker. A decisions folder that leads into another registered project is refused. Files are built in the kit's state folder and published whole (in the decisions folder only when the state folder is on another volume or mount; a file left by a stopped write is removed at the next one). Settings stored under an old name or alias of a listed project follow their topic, whether or not the projects have folders. A project without a folder shares the home folder: its settings follow it there only while every question of the topic is its own. When such a project gets a folder of its own, the next write there also removes the export's earlier copy from the folder it shared, if that folder is still a listed project's. While questions of the topic are still stored with that folder, the copy stays and a warning names it. With several project folders, settings stored under `home` or an unlisted label follow the one project that has the topic and holds the export's own file. When that is not exactly one, settings under `home` serve the home project's topic. With project names only, settings stored under `home` serve the home project's topic while no other project uses the label. The first question write of any topic also writes the exports found this way.

Of several old settings for one topic, the topic's own are used first, then an enabled one before a disabled one, then the one whose file was written last. A warning names an enabled one that is left over, until the checkbox is set again. When nothing tells which project enabled an export, or its question moved to another project and left the old topic empty, the settings stay where they are and are not written; a warning beside the checkbox of the topics they could belong to names the label they are stored under, until export is set there. An export never turns itself on in a project. One-off exports and other files stay where they are. Changing the last question's topic to a new label in the same project renames the topic and keeps the export. Moving a question to an existing topic updates both topics according to their own settings. Turning export off leaves the file in place. Turn it back on to resume writing to that file. A warning beside the checkbox reports write failures. The conversation is saved and the next change to the topic retries the export.

One button, **Send**, sends every message: an answer, a follow-up, or writing in a closed question, which opens it again. An approval question keeps **Approve** and **Redo**. Neither an answer nor a reply closes a question. **Close question** closes it, so does `q-done`, and a finished one closes by itself: `questions: { close_after_days: 7 }` days (0 = off) after the last message, when that message is the master's, you have read it, nothing is asked of you, it is no approval and no linked task is unfinished. The dialog then says **Closed by itself after 7 days without a message**. A task blocked on the question runs again once you have answered.

`t-add --question N` links a new task to question N and copies its topic; without the option, a task text that names exactly one existing question of the same project (`Q12`) is linked the same way. A later topic change of the question goes to the linked tasks which still carry the old topic. The task row and dialog show the topic as a grey tag, the filter finds it, `t-list` and `t-show` print it and `t-topic N "LABEL"` corrects it. The topic selector beside the project selector of the Questions panel filters the list by topic.

Use the star on a question row or in its conversation. Bookmarks are shared through the project ledger and stay visible after archiving. **Only Bookmarks** is saved with the dashboard view and shows bookmarks across all question states within the selected project filter. Each row shows **Conversations (N)**. A question or follow-up starts an exchange, and its reply belongs to the same exchange. Pending questions count as soon as they are sent.

Tasks have the same star on their rows and in the task dialog. **Bookmarks only** in the Tasks panel shows every bookmarked task whatever its state, completed and archived ones included.

For a picture review, use `q-add --title "Choose a layout" --topic "Layout" --approval --picture "previews/one.png" --picture "previews/two.png" "Which layout should we use?"`. Explicit attachments get letters A, B and C in flag order. When all pictures show one proposal, add `--all-pictures` and select **Approve all pictures**. In the dashboard choose a picture and select **Approve**, or add a note and select **Redo**. An approval can also carry a note. Only an approval releases what waits for it: **Approve**, or an answer recorded with `q-answer` whose whole text is `Approved`, `Approved A` or `Approved all pictures`. Any other text, `Approved none` too, leaves it blocked. Both actions record the result in the conversation, notify the master and release any tasks whose waits are satisfied. Use another approval question in the same topic for a new set of pictures.

The master checks `q-list --master`, reads `q-show N` and answers with `q-reply N "response"`. `q-reply`, `q-write`, `q-reopen`, `q-handled` and `q-done` (and `q-edit --text`) write nothing while the question holds an author message that this session was not shown: they print it and exit 1; repeat the command after reading it. The check is repeated under the ledger lock. Each message counts by itself. Shown means printed whole by `q-show`, by a refusal, by an inbox answer notice or by a hook reminder line; an output of more than 9,000 characters does not count, and a refusal prints as many messages as fit, the rest at the next try. A refusal of a write that runs from the server's waiting folder counts as not shown. A new session (after a handover or restart) is held once per message. Messages saved before the record `author-shown.json` of the state folder was first written hold nobody; their inbox posts stay unread until a `q-show`. Limit: a native sub-agent shares the process of its master, so its `q-show` counts for the master. For **Master decides**, choose the project with `q-reply N --project NAME "response"`. The assignment and reply are recorded together. Change an existing assignment in the dashboard. A new author turn posts the command to the inbox even without a running master. Prompt, session and stop hooks read pending turns from the ledger, independently of inbox acknowledgement. Providers without these hooks can use the same commands at handover and during work.

Only questions awaiting the author appear in plain `q-list`, count as open or block tasks. To request a decision in an author-started conversation, use `q-reply N --ask [--default a|TEXT] "question"`. The master message becomes the active prompt. The author's next answer or follow-up returns the conversation to the master's queue and releases tasks whose other dependencies are satisfied. A plain reply with trailing options prints a hint to use `--ask`.

**Two or more real choices, or none.** A text for the user to answer (a new question, `--ask`, `--default`, a reopen, `q-split`, the edit of an open question) with exactly one real one-click answer is refused before anything is written. An option which only invites free text ("something else", "change something: write it here") does not count: the text field is always there. A default beside no real option is one answer, also the default an edited question keeps (`--default ""` removes it). Labels count as the dashboard shows them: `(a)` to `(z)`, small or capital; a letter in brackets directly behind a word, as in `file(s)`, is no label.

**For information.** A confirmation or status update takes `--no-answer-needed` (`q-add`, `q-reply`, `q-reopen`, `q-write`; on an open question `q-write N --replace --no-answer-needed`). The question is shown as **For information**, new until opened, and is not in `q-list`, in any count of what waits for the user, or "ask next". A default of the question ends. The user can still write into it, and it then waits for the master. No task can newly wait for it (`t-block` is refused); a task which already waits without an answer stays blocked and the command says so, also after the user writes about the information (ask again, or change the wait with `t-block`). The flag is refused with `--ask`, `--default`, labelled options, action buttons, an approval, `--blocks`, or a text with a line which ends with a question mark (code and quoted text are not counted).

Use `q-reopen N "Which date?"` to request details on the same number after either side has answered. It restores existing waits for tasks that have never started. A new prompt replaces the active options and default. Bare `q-reopen N` repeats the previous prompt for a master-started question or asks again with the latest master reply in an author-started conversation.

Use **Mark as Read** on a dashboard row or in its question dialog to clear the unread highlight. Use **Mark as Unread** to bring it back. Opening the dialog leaves the receipt unchanged. A new master message or an edit to the master prompt makes the question unread again. Read questions still waiting for your answer count as open and keep their answer controls.

The ledger records author conversations as `ask`, `reply`, `followup` and `close`. They stay in the live ledger, including after close. Master conversations keep `add`, `answer` and `reopen`, with optional text and default on reopen. Import a Markdown-only project with `ledger-import` before starting conversations. Use the same version 3 reader on every machine.

In the dashboard the question dialog offers **Similar questions** (at most five, hidden when there are none) and **Merge with...**, which searches the questions of the same project, shows their last messages and asks to confirm. The original question stays on screen. Each merged question has a tab. Use its own answer box for a pending versioned text choice. A merged question keeps its waits. Use `q-merge --undo Q7/merge/10.0` with the actual edge key to cancel a new merge. **Split**, beside **Send**, is active when the reply box has text: it creates a new question from the conversation and that text, which waits for the master, under a title you can change.

The list of similar questions is made after a question is written or changed, by the dashboard's background worker within seconds (and by `q-similar`), never while it is written or opened: shared linked tasks and shared words, and the local embeddings of the question search when `semantic_questions` is on. Older questions get a list as others are written. A question is not suggested when its last message is more than 7 days older than the oldest last message among the open question and the questions merged into it, or, compared by embeddings, when it scores below the minimum, the setting `questions: { similar_min_score: 0.85 }` (0 = none; a change applies at once); the minimum does not apply to entries of `q-similar`.

### Question commands

| Command | What |
|---|---|
| `q-add --title T [--board B --where "x,y" --asked D --default D --supersedes N --project NAME --task N[,N] --topic LABEL [--new-topic] --approval [--all-pictures] --picture PATH ... --no-answer-needed] "QUESTION"` | New question. `--title` is required. Without `--project`, the label follows the same defaults as `t-add`. `--supersedes N` adds the question and moves Q N to Answered as "superseded by Q<new>" (a warning when Q N is not open). Picture approval takes one to three distinct pictures and requires a choice unless `--all-pictures` is set. |
| `q-handled N[,N] [NOTE]` | Record that the master has acted on the answers to these questions. `claim`, `status-all` and `q-list` show up to ten unhandled answers, newest first. Dashboard answers and answers recorded with `q-answer` start unhandled and post to the inbox. Use `q-handled` after acting on them. An inbox acknowledgement marks the post read. Reopening or asking again retires the previous answer. Tracking covers answers saved in ledger mode by the installed version. The command reports newly handled answers separately from unchanged ones. A repeat leaves the original note intact. If any number lacks a current tracked answer, the entire batch is refused. |
| `q-list --master [--full] [--project NAME]` | List pending master replies. Use `--unassigned` instead of a project label to select unassigned questions. |
| `q-reply N [--project NAME] [--ask [--default a\|TEXT]] [--picture PATH ...] [--no-answer-needed] "RESPONSE"` | Reply as master. Use `--ask` to request an answer and supply a project if the choice was left to the master. `--picture` names pictures that are new in this round. |
| `q-merge OPEN MERGED` | Master only. Read MERGED through OPEN. Cancel a versioned link with `q-merge --undo EDGE`. Both must belong to one project (a question without a project takes that of the other). Existing waits on each versioned prompt remain with its original question. `q-show`, `q-reply` and `q-write` on MERGED say where it went |
| `q-split N [--title T] [--newlines] "TEXT"` | Master only. A new question of the master with the conversation of N up to now, each message marked with its origin, and TEXT as its newest message; without `--title` the first line of TEXT is the title. N stays as it is, both show the link, linked tasks stay with N |
| `q-similar N [M "REASON" \| M --remove]` | List the questions offered for a merge with N, or name M as similar with a reason (shown first), or take that entry back |
| `q-reopen N [--default TEXT] [--no-answer-needed] [--picture PATH ...] ["QUESTION"]` | Ask the author for more detail after an answer. `--picture` names pictures that are new in this round; with no text it reopens with the pictures only. |
| `q-topic [--project NAME]` / `q-topic N "LABEL" [--new-topic]` | List every topic ever used, closed and archived questions included, per project: number of questions, last use and two titles. With a number, set the topic of that question (`""` removes it). Reuse an existing topic; `--new-topic` only when none fits. A question without a topic keeps none until the master sets one; its inbox line names this command. |
| `q-read N [--undo]` | Mark the latest master message read, or clear the author's receipt with `--undo`. The turn and inbox are unaffected. |
| `q-list [--all\|--full] [--project NAME] [--unassigned]` | Questions awaiting the author. `--all` includes both directions and closed items. The author queue ends with `ASK NEXT` = the least recently asked; ask it again after every closed demo or review, then `q-asked N` |
| `q-asked N [--reason TEXT]` | Record that Q N was asked again |
| `q-answer N "ANSWER" [--date D] [--type default-ok\|option\|free-text\|superseded]` | Record the author's answer; the question stays open and waits for the master (`q-handled N` after acting on it); `answer_type` defaults to default-ok / option / free-text by the text |
| `q-said N "WORDS"` | Record an answer the author typed in chat, like a dashboard answer; a letter such as `b` or `Q12b` chooses that option. It records only when the whole message of the author is the number of the question followed by `WORDS`, character for character (`Q12b`, `Q12: b`, `Q12 - b`, `12: b`), and `WORDS` begins with a letter and holds no other digit, which may be the number of another question or task. A message of several lines also counts when each line begins with the number of a different question and holds nothing else than an option letter, an option text, or yes or no. The message must be newer than the last change of the question, its options or its pictures, in the session records the log search reads; quoted and pasted texts do not count. Everything else is refused: ask the author and use `q-answer`, or let the author answer in the dashboard. The record holds the words, `source: chat` and the master's name. Master only. |
| `q-done N [REASON]` | Close as master and record `closure: "master"`. On a master question, `q-show N` of the closed question ends with the line `Closed: REASON`. Refused while the author wrote last and the message is neither handled nor replied to. |
| `q-write N [--replace] [--ask [--default a\|TEXT]] [--picture PATH ...] [--project NAME] [--no-answer-needed] "TEXT"` | One command for the next master message: a reply when the author wrote last in an author-started conversation, a reopen when the question is answered or closed, an edit of the open message (the old text stays in `q-history N`) while it waits for the author, only with `--replace`; without it the command is refused. It prints the action it took, after a warning when it reopens an answered or closed question |
| `q-add`, `q-reply`, `q-write`: text and pictures | The words after `--` are always the text; put nothing else there and no stray word before it. `--picture A B C` attaches all three (each a file, or a word with a picture suffix). A text which begins with the absolute path of an existing file is refused. A refused command stores nothing. |
| `q-reply\|q-write N --note [--task N[,N]] "TEXT"` | A plain message into a question of any state, also answered or closed: unread for the author; the state and an open choice stay. |
| Checks of a written text | A question or task text (`q-add`, `q-write`, `q-reply`, `q-reopen`, `q-split`, `t-add`, `t-done`) which holds an option of its command as a word is refused with exit code 2: put options before `--`; a text which means the word itself puts it in backticks. A master text which speaks of a button (`button`, `buttons`) on a question without working script buttons after the write (also `q-edit --text`) is refused the same way; `--no-button-check "WHY"` lets it through and is recorded. A write which would leave a question with script buttons answered or closed (`q-reply` or a `q-write` reply without `--ask`, `--note` on such a question) is refused: give `--ask`, or `--clear-buttons` to remove them, in the same write as the message and not while one of them runs. Each write says which buttons the question has, or `no buttons`. Text sent from the dashboard is not checked. |
| `q-promises [--project NAME]` | Read only: questions whose last master message announces a later one and whose linked tasks are all completed, or which have none. |
| `q-action N (--clear \| --action 'LABEL' SCRIPT [ARGS...] ...)` | Attach, replace or remove the script buttons of a question (master only). `q-add` and `q-write` take the same `--action` groups at the end of the command line; see [Script buttons](#script-buttons) |
| `q-show N [--full]`, `q-history N` | Conversation (the last three messages; `--full` all), read status and last three events, or the ledger history oldest first with provenance when available |
| `q-edit N [--title T] [--default D] [--project NAME] [--text "QUESTION"] [--picture PATH ...] [--add-picture PATH ...]` | Edit one or more fields of a question awaiting the author; `--picture` replaces the attached pictures, `--add-picture` adds to them (same checks as `q-add --picture`; the history keeps the old pictures); both count as new in this round. `q-history N` records the edit and the dashboard shows the new values. The question keeps its number and the master receives no notification. |
| `q-note N[,N]` | One line of demo turn-log text: options and what a bare "OK" means |
| `q-picture N PATH [PATH ...]` | Attach pictures to an open question using the same file rules as `q-add --picture`. The question keeps its number and the master receives no notification. `q-note N --picture PATH [--picture PATH ...]` also works. |

Question rules:

- Put each option on its own line. Label every option, including the default. Use `- ` or `* ` for bullets and `1. `, `2. ` for numbered steps. Separate paragraphs with a blank line.
- Supply exact choices with `q-add --title Route --proposed-answers '[{"id":"a","text":"Keep [both]; then\nopen"}]' --default a "Which?"`. The default is an option ID. `q-show` gives the prompt reference and choices. Use `q-answer 7 --prompt Q7/1@10 --chosen a -- "TEXT"` with the exact option text, including line breaks. For an edited response omit `--chosen`. To answer through a merge also supply `--root N --root-revision R --revision S` for the root and the original question. Old questions retain the earlier text parser.
- Quote multiline text in `q-add`, `q-edit --text`, `q-reply`, `q-reopen` and `q-answer`. To enter it on one shell line, use `q-add --title Layout --default a --newlines "Which layout?\n(a) List\n(b) Grid"`. Only `--newlines` converts literal `\n` in the message. Keep titles and defaults on one line. Use `q-show N` to read the full text.
- In the dashboard, press Enter for a new line and Ctrl+Enter or Command+Enter to send. Inbox previews stay on one line.
- `q-add` warns when option (b) or later is labelled but (a) is missing. The question is still added.
- `--default "keep as is"` or `--default b` (picks option "(b) ..." of the question text). `q-list` and `q-asked` print `OK = ...`; options without a default print `OK = ?` and `q-add` warns.
- Use `q-edit Q12 --text "Which layout? (a) list (b) grid" --default b` to revise the current prompt and choose its default in one edit. Omitted fields stay unchanged. Choices matching the old text follow the new labels. Other choices stay. Omit `--default` to keep its wording or use `--default ""` to clear it. Only a new free default replaces a choice named `default`. Picture approvals cannot have a default. `q-edit` requires the ledger. For Markdown-only projects, run `ledger-import` first to preserve history.
- Each question stands alone: what, where (board, screen, file and line), the options and the review path.
- Pass `--picture PATH` once per picture with `q-add`, or run `q-picture Q12 "previews/new layout.png"` for an open question. Use an absolute, `~/` or project-relative path inside the project or the current user's Desktop. Attachments must be regular PNG, JPG, JPEG, GIF or WebP files up to 64 MB. Pictures added to an approval question appear as references alongside its original choices. The kit also attaches picture files that the question text names by path, looked up in the question's project; a folder name attaches nothing (pictures recorded from a folder by an earlier version stay with their question). Quote paths with spaces. `q-list` and `q-show` print picture names, and the dashboard dialog shows clickable previews that open full size in a new tab.
- **Pictures by round.** A question is a chat; a round starts with the master message that follows the author's latest answer. The dialog shows only the pictures that are new in the newest round and loads no others. A line "Earlier pictures (N)" opens the rest on demand. A picture is new when its path and content were not part of the question at that answer, when it was overwritten with different content (a touched copy with equal content is not new), or when `--picture` names it in `q-reopen`, `q-reply`, `q-picture` or `q-note`, or `--picture` / `--add-picture` in `q-edit` after that answer. The first round shows everything, and while the author's answer is the last message the round they answered stays visible. A round without new pictures shows only the earlier line. Every question event records the pictures at that moment (relative path, size, content hash) as `snap`. Events without it fall back to the file modification time against the time of the author's latest earlier answer. Picture-approval questions always show every option.
- Question fields: `[--agent JOB] [--session NAME] [--model ID] [--source chat|demo|review|agent-report] [--category taste|story|technical|rules|spend|release] [--blocks N[,N]]`. The session comes from the master lock, the model from `MASTER_MODEL` or config `master_model` when not given; `asked_at` is recorded; `q-answer` records `answered_at`. `--blocks N` starts an automatic author wait on task N until `q-answer`.
- `q-add --task N[,N]` records the one or several tasks the question comes from (`task` stores comma-separated numbers as a string). Views show `- Tasks: T1, T2`, `q-list` appends `tasks T1, T2`, `t-show N` prints `Open questions: Q..` linked through `--task` or `--blocks`, and `report --by questions` counts per task.
- The Stop hook (`master.py stop-hook`) prints a `systemMessage` "q-add before asking" when the last assistant message has a line ending in "?" (outside code blocks and quotes) and no `Q<n>` anywhere. A greeting or an open offer of help ("How can I help you today?", "Anything else?") is no question. It does not block and reads only the transcript's tail.

### Script buttons

A question can carry buttons that run a prepared script, shown in the dashboard's question dialog in their own row **Runs a script** with the label `▶ Run: LABEL`, apart from the answer buttons (which only copy text into the reply).

```sh
master.py q-add --title T "QUESTION" --action 'Run the demo' tools/demo.sh first second
master.py q-write 12 "TEXT" --action 'Run the demo' tools/demo.sh --action 'Run the check' tools/check.py --quick
master.py q-action 12 --clear
```

- A group is `--action LABEL SCRIPT [ARGS...]`. It runs to the next `--action`, to `--end-action`, to `--` or to the next option of the command (`--ask`, `--picture`, ...), else to the end of the command line. A question has at most 6 buttons; `q-add`, `q-write` and `q-action` replace the whole list. A script argument spelled like an option of the command needs `--end-action` after the group. An argument with a line break or over 300 characters is refused.
- Only the claimed master attaches, changes or removes buttons: a missing, dead or foreign master claim refuses. Sub-agents, agent jobs and dashboard requests are refused. The hook looks at the command text of a sub-agent; a script file that calls `master.py` passes it. While a button of a question runs, its buttons cannot be replaced or removed.
- A local process can start an attached button (it can send the dashboard's request), but it cannot attach one this way.
- After attaching, the buttons are read back from the ledger and compared; a script which is missing, not executable (not on Windows: `chmod +x`) or changed is an error.
- The script is a bash, sh or Python file (by its first line, else `.sh` or `.py`) of at most 100 kB inside the folder of the question's project or the state folder. The ledger keeps the label, the real path, the arguments and the SHA-256. The same checks run again right before the start: a changed, moved or linked-away script is refused until the master attaches it again. The checked bytes are the bytes that run; `$0` and `__file__` are the script's path (`BASH_SOURCE` is empty). Only this main file is under the SHA-256: files it sources or imports are not checked. Plain option words of the first line (`bash -eu`, `-o pipefail`, `python3 -u`) are passed on; a first line that cannot be carried over exactly is refused at attach. The first line names `/usr/bin/env` with `python3`, `bash` or `sh`, or `/bin/bash`, `/bin/sh`, `/usr/bin/python3`, or the path of the very interpreter a button would use; a named file is the one that runs, and `python3` behind `env` is the Python of the server. Every other interpreter is refused at attach.
- The page sends the question number, the button id and the server id; never a command, path or argument.
- The script starts in the project's folder, without a shell command line, in its own process group, without variables that look like secrets (`agent_env` of the project keeps the ones it lists) and without the variables that identify the master.
- One run at a time per state folder. It survives a reload of the page and a restart of the server. **Stop** ends the process group the button started. Stops the script. A program it opened in its own session, such as a game window, stays open. Stop also ends what is left in that process group. When the script ends by itself, what it left in its group (such as `nohup ... &`) keeps running; Stop of a script whose supervisor was lost ends the group. The script writes its log itself and goes on when its supervisor is lost; the log is then not trimmed.
- The script starts at normal priority. macOS: a background state the dashboard has inherited is left first. A raised niceness cannot be lowered without root, on Linux too: the run's `runner.log` then says so, so start the dashboard at normal priority.
- A button shows **Start**, **Running since**, **Done** or **Failed**. A closed question, or an answered one with a reply of the master, shows its buttons as not active, with **Open again** beside the note: it sends the follow-up `Open again.`, after which they work. While it waits for the master they stay active.
- At the end of a run, also when its supervisor is found dead, there is one inbox post from `script-button` (question, label, exit code, duration, last output lines, log path), meant to be urgent, and one line in the question's chat. The log is in `question-scripts/<run>/output.log` of the state folder, limited to 2 MB.

### Task commands

| Command | What |
|---|---|
| `t-add --title T [--source S] [--project NAME] [--category C] [--batch ID] [--only-provider P] [--after DEPENDENCIES] [--est DURATION] "TASK"` | New task. `--on` is an alias for `--after`. `--est` (such as 30m, 2h) is stored by the task progress plugin. Categories come from config `task_categories` (default art, board, code, ui, story, voice, video, kit, test, docs, ops). `MASTER_TASK_PROJECT` sets the default project label |
| `t-list [--all] [--full \| --flat] [--project NAME] [--paused] [--unassigned] [--only-provider P]` | Open tasks with status. `--all` adds done tasks; `--full` all fields; `--flat` one line per task; paused, post-release and pre-release tasks are grouped by reason in one line (`[PAUSED: reason] 3: T1 title; T2 title; ...`) unless `--flat` or `--full`; `--only-provider P` keeps the tasks bound to provider P. A task bound to a provider that cannot be used now is listed as `blocked` with the reason |
| `t-list --state open --active` or `t-list --no-prerelease` | `--active` excludes paused, pre-release, and post-release tasks. `--no-prerelease` excludes only DONE, PRE-RELEASE tasks |
| `t-status N "doing: ..."` | Update the status |
| `t-amend N "EXTRA INSTRUCTIONS"` | Append instructions to an open or paused task that is not started (no progress, status report, agent, tokens or other recorded work). The original text stays; each addition is a dated `- Extra instructions:` line and an `amend` ledger event, shown by `t-show`, `t-list` and the dashboard. Started and closed tasks are refused |
| `t-done N "RESULT" [--date D] [--outcome done\|failed\|superseded\|cancelled\|duplicate] [--superseded-by N] [--duplicate-of N] [--auto-size]` | Close and move to `## Done` with the result. `t-done N -- TEXT` takes a result that starts with `-`. `--auto-size` records files, plus and minus from the write log (see [Tokens and reports](#tokens-and-reports)). `--run-id ID` closes only when this agent run ended as DONE, was not replaced and has exactly these tasks |
| `doc-exclude [--undo] docs/a.md docs/b.md` | After reviewing a false match, the master can exclude the pair from future consolidation suggestions in this project. Either order works. The decision follows the two paths across edits. Each document remains eligible to match other guides. Use `--undo` to allow the pair again. |
| `t-done N "RESULT" --checks TEXT --open TEXT` | Also record what was checked and what stays open. With `"tooling": {"task_outcomes": true}` each task that ends done or failed gets a file `task-outcomes/YYYY-MM/T<n>-<title>.md` in the documentation folder of its project, with the sections What changed, Checks and Open. Reopening and closing again add to the file, text written by hand stays. When `t-project` or `t-set` gives the task another project, its file moves there; into a project that is left out it does not move, which gives a warning. A month folder that is a link out of the project is refused with a warning. `"task_outcomes": false` in `projects.KEY` leaves a project out. The ledger stays the record: a file that cannot be written gives a warning, the task is closed. |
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
| `t-spend N --usd X [--provider P] [--requests R] [--redos K]`, `t-link N [--q N[,N]] [--demo ID] [--review PATH]` | Task fields: spend and links |
| `ledger-stats` | Open and closed counts, median time to close, most re-asked questions, closed today, tokens per task, unlinked agents (items imported from markdown have no real timestamps and are left out of the median) |
| `ledger-copies [--check \| --restore OUT [--only KEY]]` | Compare the [ledger copies in the project folders](#ledger-copies-in-the-project-folders) with the ledger, add what is missing and write the lists of every project (master only). `--check` writes nothing and proves the copies (exit 0 or 1). `--restore` writes a new ledger file |
| `state-rebuild --to FOLDER` | Write the files of the state folder back from the [facts in the ledger](#facts-in-the-ledger) into FOLDER, which is new or empty and not the live state folder |

**Messages at completion.** `t-done` and `t-prerelease` write one message into every question linked to the task, also answered and closed ones: task, title, result, and that completed does not mean released or installed. The state of the question stays; the message is unread. A task replaced or dropped names what replaces it. Links: the task of `q-add` (`--task`, `--blocks`), `t-add --question`, `t-link --q`, waits on a question, tasks recorded with an answer or `q-handled`, and `--task` of `q-reply` / `q-write`; a task with none of these links a `Qn` of its project named in its text (`Q1` to `Q4` only after the word "question"). One message per task, question and result; a release adds none after an earlier one. A task which was completed before `--task` of `q-reply` / `q-write` linked it sends its result at once; the other links (`q-add --task`, `t-link`) send only the results of later completions. `--quiet-questions "why"` on `t-done`, `t-prerelease` and `t-release` leaves it out and records the reason. `q-reply` / `q-write` warn when a message announces a later one and no open task is linked (patterns: `PROMISES` in `smk/ledger/notices.py`).

Tasks and projects:

- **Tasks bound to one provider.** `t-add --only-provider P` or `t-set N --only-provider P` (`none` clears it) lets only provider P run the task; `P` is a provider id of the registry. The field is a ledger field (`only_provider` on the `add` / `set` event; the tasks view gets a `- Only provider: P` line; an older ledger without it loads as before). It is separate from the dashboard's preferred provider/model override: when both name different providers the binding wins, and a contradicting pair is refused (`t-set`, dashboard add and edit). `master.py brief JOB --provider X --task N` refuses a provider other than P, the Agent brief hook denies a sub-agent of another provider for a task of its registered agent, the task loop (and `t-progress --next`) of another provider neither pushes nor reports it stalled, and the dashboard Start action refuses it while it is blocked (a master of another provider is told to delegate with `brief --provider P`). A master of another provider can still list, edit, review and close it.
- **BLOCKED is derived, not stored.** A bound task is BLOCKED while `provider_quota.provider_usable(P)` says no: the provider is unknown, not allowed for sessions and agents (Providers settings follow the master only), disabled (explicit provider list without it), not installed (CLI or config folder missing) or its quota is used up (status `exhausted` with `skip_exhausted`). The check uses local snapshots only (no network call, cached quota data); missing quota data does not block. When the provider is usable again the task runs by itself. A state set by the user (paused, review, done) is not overwritten. `t-list`, the dashboard task list (state `blocked`, badge and reason) and the start/brief refusals show the reason.
- **Task dependencies.** For known initial dependencies use **After** on the dashboard or `t-add --title TITLE --after Q7,T9 TEXT` (`--on` also works). Separate entries with commas. An optional `after` prefix is accepted per entry, including versions such as `after version 11.5.0`. With task_progress enabled, use `t-reg --title TITLE --est 2h --after Q7,T9 TEXT` for initial progress and an estimate. Keep a separate `t-block N --on LIST` for later changes or when a separate transition must be recorded. `t-set N --after LIST` and the plugin's `t-est N --state blocked --on LIST --note "reason"` also replace dependencies. Only the master can write them. **Block on question** replaces the list with an existing or new question. `q-add --blocks N` records a timed wait separately.
- Use `agent Build` for the exact registered job name. The latest registration counts. A final report or a completed registry entry clears it. Missing jobs stay open. Use `date 2030-05-01` for local midnight or `date 2030-05-01T09:30Z` for a time. Without an offset the time is local. Use `author signoff Approve the draft` for a manual action. Give each action a unique case-sensitive key of letters, digits, dots, underscores or hyphens. Run `t-dep-done N signoff` to close it. Replacing the list resets manual actions.
- Each dependency must be met. A question clears when the author answers it. Closed without an answer to the master's request (`q-done`, the dashboard, a replacing question not yet answered), it keeps its tasks blocked and the kit says so; after a yes given elsewhere the master drops the wait with `t-set N --after none`. A closed question the author asked clears. A task clears when closed or marked DONE, PRE-RELEASE. Reopening either can block the dependent task again. A version clears when the installed kit's `VERSION` reaches or exceeds it. A paused task keeps its dependencies when resumed. The task loop and `t-progress --next` skip blocked tasks.
- The task row and `t-list` show each dependency as open or closed. The dashboard marks an idle task **Ready** when all its dependencies have closed. `t-resume N` clears a satisfied list on an unpaused task. The dashboard, `t-list`, `t-show` and `status-all` show the remaining entries as **Blocked by**. Dashboard IDs open their dialogs. On a terminal with hyperlink support, IDs in `t-list` open the local dashboard using its last bound port. Update the project's example `task_progress.py` plugin to apply the task-loop change.
- `claim` leaves existing configuration files unchanged, including after upgrades. If the configuration omits `project_name`, the folder name remains the display name. Only a local installation with no configuration file creates `session-master-kit/session-master-config.json` on the first successful claim and prints its path. For this new file the kit tries the first heading in `README.md`, then the Git remote repository name, then the project folder name. It removes badge markup from headings and title-cases names derived from slugs. The claim continues if the settings are invalid or read-only.
- Edit `project_name` in that file to set the home project's display name. Use a single line of 1–120 characters after trimming, or set `project_name` to `null` to keep the folder name in the dashboard. New home tasks and questions use the configured name as their default label. An explicit project or `MASTER_TASK_PROJECT` takes precedence. Registered projects route by ID. `t-set 42 --project "Session Master Kit"` assigns or corrects a label. `t-list|q-list --project NAME` filter the output, and the dashboard project selector hides open tasks, completed tasks and questions of other projects. Legacy questions without a label count as the default project. Questions marked **Master decides** remain visible under all project filters.
- Task `T<n>` events written by plugins use `plugin:<name>` as the source.

Where data shows. Only items with data get the extra lines, after the Status line: `- Tokens: 1.2M, agent time: 2h10m (3 agents, 1 manual), open 1d4h; models: ...` (open tasks: `open since DATE`), `- Ledger: ...` (task and question fields) and `- Created: ...` (questions with explicit provenance flags). The same data appears in `t-list` (`| tokens: ...`), `t-list --full`, `q-list --full`, `t-history N`, `q-history N`, `ledger-stats` and `tokens`.

`q-done` records `closure: "master"` when the master closes a question. Keep this action separate from recording a user's answer with `q-answer`. Earlier entries without that marker may lack evidence of who closed the question.

### Review findings

A finding of a review (a fault or a missing test) is a record in the ledger with id, tasks, review job, change, place, claim and kind. It is a candidate until a verdict `accepted` or `rejected` with who, when and the reason. Verdicts are only added: a changed one is a further record and the earlier ones stay.

- Give each joint review fault a grade in `faults.md`. Use `critical` for data loss or damage, a leaked secret or an unusable program, `major` for a wrong result or failure in normal use, and `minor` for everything else, including a missing test. An omitted grade counts as major.
- For example, `batch fault 3 parser input.py:42 "Confusing message" --grade minor` and the line `parser | fault | input.py:42 | grade=minor | Confusing message` in `batch fault 3 --file faults.md` record the same fault. Start a withdrawn line with `~~`. Imports skip these lines and `no fault so far` notes.
- Minor faults stay open for later without holding up a repair, pass or install. Use `batch`, `finding list --job batch-3` or the joint review tag on a task to see grades. Close a minor fault with `batch fixed` or `batch drop` even after installation.
- `finding add FILE --job REVIEW_JOB` records all lines of FILE in one write: `CHANGE | fault or missing-test | PLACE | grade=GRADE | what is wrong`; `-` as CHANGE takes `--change`. Empty lines and lines starting with `#` are skipped; one bad line refuses the file. Without `--task` the tasks come from the job name of the change.
- `finding list` filters by task (`--task N[,N]`: any of them) and by review job or change, and ends with the counts: candidates (all listed findings), accepted, rejected, without a verdict.
- The health part of the periodic maintenance warns in one line about findings without a verdict whose review is over (the agent ended; for a batch review: the batch passed, was installed or was closed).
- The records are ledger keys `V:<id>` and `V:<id>/<n>` in revisions `op: finding`. In the project copies of the ledger history they belong to the projects of their tasks. The task and question views ignore them, and so do earlier versions of the kit, which keep them in the ledger.

### SQL on a copy of the records

`master.py query "SELECT ..."` answers one reading statement about tasks, questions, tokens, runs and review findings; `--json` gives `{"columns": [...], "rows": [[...]]}`, `--csv` a header and rows. `query --views` lists the views and their columns. The live ledger database is never queried: the command takes a snapshot of it (`VACUUM INTO`), for this computer at most once a minute, for another person at every call, and builds plain tables from it in `query/` of the state folder (files readable by the user only). `v_about.built_at` says how old they are.

| View | Rows |
|---|---|
| `v_about` | View version (columns are only added; a removal needs a major version), build time, ledger revision, project |
| `v_tasks` | Tasks with state (`open`, `in_progress`, `review`, `blocked`, `paused`, `prerelease`, `postrelease`, `closed`), priority, who last set the progress, times |
| `v_questions` | Questions with topic, state (`open`, `answered`, `closed`), who has to act (`to_whom`), times and `waited_seconds` for an answer |
| `v_question_texts` | The turns of the questions |
| `v_task_links` | What a task waits for, its questions and demos |
| `v_tokens` | Tokens and seconds per day, project, task, model and agent kind |
| `v_runs` | Agent runs per task with model, provider, seconds, tokens and result |
| `v_findings` | Review findings with their last verdict |

Times are local (`YYYY-MM-DD HH:MM:SS`). Chats, transcripts, logs and messages are in no view. In every text, absolute paths are shortened to `…/name` and strings that look like keys or passwords become `[key]`, e-mail addresses `[email]`; this is pattern matching, so read question texts before passing them on. Only reading is possible: writing, `ATTACH`, `PRAGMA`, extensions and several statements are refused. A query ends after 5 seconds, a result holds at most 10,000 rows and 5 MB, and one person runs one query at a time.

```sql
-- tokens per project and day
SELECT day, project, sum(tokens) AS tokens FROM v_tokens GROUP BY day, project ORDER BY day DESC, project;
-- open tasks by age
SELECT number, project, priority, state, round(julianday('now', 'localtime') - julianday(created_at), 1) AS days, title
FROM v_tasks WHERE state != 'closed' AND archived = 0 ORDER BY days DESC LIMIT 20;
-- questions which waited longest
SELECT number, project, title, state, round(waited_seconds / 3600.0, 1) AS hours
FROM v_questions WHERE waited_seconds IS NOT NULL ORDER BY waited_seconds DESC LIMIT 20;
```

A program that gives others read access calls `smk.upkeep.query.run(sql, person, project)`: with a project, the database it reads holds the rows of that project only (the others are left out of the file, not filtered in the query), and links to entries of other projects are left out. An unknown name is refused as `unknown project`.

## Agents, briefs and registry

### Briefs

`brief JOB [--provider P] [--model M] [--model-reason TEXT] [--fable-reason TEXT] [--board B] [--from OWNER] [--no-register] [--continues JOB2[,JOB3]] [--task N[,N]] [--register-only | --write FILE] [--work-dir DIR | --no-work-dir] [--repo PATH] [--kind K[,K]] [--continue]` fills the brief template: hard-rules line, status file, own-cache path, earlier status files of the job or board, pitfalls from the config, and the 6-line report. The master then fills in the user's words, goal, checks and out-of-scope list.

- By default the skeleton is written to `JOB.md` in the briefs folder of the job's project (`tooling.briefs_dir` for the home; never overwriting an existing file). `--write FILE` (also `--out FILE`) writes it to FILE and prints a short confirmation. `--register-only` registers the job and prints one line without the template. `tooling.brief_write: false` prints the skeleton and writes no file.
- `brief` registers the agent itself using the status file from the brief and the owner from `--from` or the master lock. The Agent-tool hook merges into that entry. `--no-register` generates a preview without allocating a task or registering an agent.
- `--continues JOB2` lists JOB2's status file first (a job name or the full path of the file). `--work-dir DIR` or `--no-work-dir` selects the agent work folder (created, recorded and filled into the template's WORK DIR).
- `brief fix` allocates a task for the label `fix` and uses a name such as `t12-fix` in the brief, status file, registry and default work folder. Running it again reuses the open task created for that label in the same project.
- `brief T12` (or `brief 12`) uses open task T12 and names the job `t12`. `brief t12-fix` and `brief fix --task 12` both name it `t12-fix`. Use `--task 12,15` for a job covering several open tasks. Unknown or closed tasks and conflicting task prefixes are refused. Use the resulting name with `brief-check`, `agent-run`, `agent-done` and other job commands.
- For direct registrations, the registry can still infer a task link from a job name or `T<n>` in the Agent description. Unlinked registrations appear as `[unassigned]` in agent and token reports. The ledger kind of `agent-done` defaults to the brief's first kind or the first linked task's category. To link a finished agent, use `agent-done AGENT --task N`. Its existing usage record is updated.
- `brief JOB --continue` writes the short brief of the successor of an agent that stopped with `STATUS: HANDOFF` (also `FAILED`, `PARTIAL` or an ORPHANED agent; a running or finished one is refused). Job name, status file, work folder, copy and tasks stay the same; the brief names them, the original brief and the MODEL line, and says not to redo the finished steps. It goes to the briefs folder of the job's project as `JOB-continue.md` (then `-continue-2`, ...) or `--write FILE`. It registers the successor as a new agent of the same job and adds a line to the status file, which ends the HANDOFF state; `--no-register` changes nothing. It keeps the job's length. Allowed with it: `--model`, `--model-reason`, `--provider`, `--kind`, `--from`, `--task`, `--write`, `--no-register`. The original brief is looked up as `JOB.md` in that briefs folder, then in the one of the home, then as `tools/JOB/brief.md`. When several projects have a status file of that name and neither the registry nor the selected project tells which one is meant, add `--task N`.
- `--repo PATH` names PATH as the work repo, keeps the status file, registry and hard rules in the coordination project (absolute paths) and skips the host project's pitfalls.
- `--kind K[,K]`: the agent reads only the hard rules for its kinds of job. The brief then says `Run master.py rules --kind K` instead of "Read docs/hard-rules.md first (whole)"; start the agent with that line too. Without `--kind` the agent reads the whole file.
- Tags in the hard-rules file: `[for: art, board]` anywhere on the first line of a rule or on a heading. The kinds are the task categories (`task_categories`, default `art, board, code, ui, story, voice, video, kit, test, docs, ops`). A rule's own tag wins, then the tag of the rule it belongs to (`8a` follows `8`), then the heading above it. A rule without any of these goes to every agent, and so does a tag with `all`, an unknown kind or no closing bracket. A tag inside `backticks` is ignored. After tagging, check the result with `rules --list`. `--kind` refuses an unknown kind (exit 2).
- Split rules (optional): `hard_rules_areas` (`projects.KEY.hard_rules_areas`) names a folder such as `docs/rules`. The hard-rules file is then the short core that every job reads, and each `*.md` in the folder is one area. Its first heading says who gets it: `# Dashboard [for: ui] [files: dashboard*, *.css]` (no `[for:]` = every job, also when a job is picked by area name or file name; the kind `master` = the master's own). File names that differ only in case are refused. `--kind` takes kinds and area names, an unknown word gives every file, and `rules --area NAME` prints one area for work met on the way. A brief names the core and its area files. A brief that names none gets them at the start (`agent-run`, `brief-launch`) from the file names in the brief and task, or from `--rules a,b` of `agent-run`; the launcher prints what it chose. Keep each rule in one file.
- Story, text and docs briefs use a short template with the linked task's instructions and prose checks. Use `--kind story` for a writing job without a categorized task.
- For a ready native brief, `brief-launch JOB [--file FILE] [--provider P]` includes the placeholder check, validates model, effort, context, status and launch hook, reconciles registration and prints JSON with the provider and resolved tier. The host dispatches the checked `tool_input` using its native argument names. The post-tool hook can still update the entry. Use `brief-check JOB` alone for preflight. Both read the registered path or default brief and accept `--file FILE` for a custom preview.
- In **Providers**, open **Model tiers** for a provider and choose how new agents start in this project, once for short and once for long tasks (`general_settings.agent_launch_modes`). The choices save immediately. **Save tiers** and **Use project defaults** apply only to models and effort. `brief` prints advice separately from the worker prompt. `brief-launch` checks the current settings and returns an optional `launch_preference`, `length` and `length_reason` alongside `tool_input`. Neither command starts a worker.
- A provider's value is one mode, which counts for both lengths, or an object: `{"claude": {"short": "process", "long": "process"}}`. Until a project saves its own choice: Codex uses `native_fresh` for short and `process` for long tasks (a host which cannot start a native child uses a process), Claude Code and Copilot use `process` for both lengths. Other providers use `auto`. A saved choice always wins.
- A job is short or long. `--length short|long` sets it at `brief`, `brief-launch`, `agent-run` and `queue agent`. Without it the job's kind decides: `lookup`, `sweep`, `summary`, `translate` and `text` are short; every other kind, a mix which contains one (also of several tasks), and an unknown kind are long. A resumed (`--follow-up`) or continued (`brief --continue`) job keeps its length, and these commands take no `--length`. `brief` and `agent-run` print the length and why.
- Claude Code processes: a short job starts with `CLAUDE_CODE_PROMPT_CACHE_TTL=5m` (Claude Code 2.1.242 or later; cheaper cache writes, the cache expires after 5 idle minutes), a long one keeps the program's default (1 hour on a subscription within the plan's usage). A lifetime chosen by the user is never changed: `CLAUDE_CODE_PROMPT_CACHE_TTL`, `ENABLE_PROMPT_CACHING_1H` or `FORCE_PROMPT_CACHING_5M` in the environment or under `env` of a settings file, or `promptCacheTtl` in a settings file.
  - `native_fresh` is the default for short Codex tasks and an option for Claude Code. Give a new agent the task, constraints, work directory, status file and references. It starts without the parent's conversation. Codex uses `fork_turns="none"` and Claude Code uses a new `Agent`.
  - `native_inherited` asks Codex to share the parent's conversation via `fork_turns="all"`. The child also inherits the model and reasoning effort. Use a separate process if the job needs a different model or effort.
  - `process` recommends `agent-run JOB FILE --provider P`. It is the default for Claude Code and Copilot. Claude Code runs `claude -p` on the account's own login. Use this route for an explicit process request, a different provider from the current host, or an unavailable native tool or context option. Only Codex has a mapped inherited-context launch. The kit never starts a second coordinator.
  - `auto` leaves dispatch to the host and omits `launch_preference`. Selecting Auto overrides a configured native or process preference.
- Resume the same agent only for short follow-ups and include the needed text in the follow-up. Start a fresh agent or separate process when the parent conversation is large.
- **Native children in the lists.** `procs` shows a registered native child (matched by its agent ID) and lists an unregistered one by its description with its task (`T<n>` in the description), model and last activity. A child counts as `DONE` only on evidence: its final assistant record, its task notification (completed, failed or stopped) in the parent session's transcript, or the exit of the parent session's process. Otherwise it is `RUNNING` while its last activity is under 30 minutes old and the parent session lives (also during a long tool call), then `UNKNOWN`. A status file with a final `STATUS:` line still decides first for a registered job.
- **Working copy.** `brief JOB --copy [SOURCE]` prepares `copy/` inside the job's work folder and records the edit path, the source, the read-only Git rule and the master's merge command in the brief. `SOURCE` defaults to `copies.source` or the project folder. A registered copy is reused, also by `brief JOB --continue`. Without a configured work root a copy brief uses `<state>/agents/JOB/`. `"brief": {"auto_copy_kinds": ["code"], "auto_copy_max_bytes": 2147483648}` in `session-master-config.json` makes `brief` prepare copies for the listed kinds or linked task categories (default: none); an automatic copy uses the copy ignore list and stops before registration when the source is larger than the limit (2 GiB by default), then prints the explicit `brief ... --copy` command. Explicit copies ignore the limit. `--no-copy` skips the copy for one brief. The brief also names the search command for the copy ([Search in a working copy](#search-in-a-working-copy)). `brief-check` and `brief-launch` warn about a missing copy folder and about Git commands that the agent guard blocks.
- `copy-prewarm JOB... [--source DIR]` prepares copies for final job names such as `t12-parser` and `t15-tests`. Run `brief JOB --copy` to reuse the prepared copy once the task is ready. Pre-warming creates no task, brief or agent registration.
- **Provider choice.** With several providers enabled, `brief` recommends a provider and model from the cached quota; the task loop shows the same order for unbound tasks. A known healthy quota ranks ahead of an unknown cloud quota, an exhausted provider waits for its reset, and a provider rated `very_low` is named after all others (helper backends keep their order). `--provider P` chooses explicitly. `helper_llm.backends` defaults to `auto` (quota order); a list keeps its order and skips exhausted entries. Judged results change the order as described in [Agent results](#agent-results).
- Load gate: `brief` and `agent-add` warn when the 1-minute load exceeds `tooling.max_load` (default 12). The task loop defers new starts at the same threshold. Windows skips the load check. A positive `tooling.max_heavy_agents` enables an additional count warning for `brief` and `agent-add`.
- Brief pitfalls come from `tooling.pitfalls` and from plugins (`api.brief_pitfalls`).
- Briefs require an early saved draft. With `master.py post-hook` enabled for read and edit tools, identifiable sub-agents get one reminder after about 20,000 tokens of tool output without a native file edit outside the status directory.
- `tooling.agent_cache_dir` gives each agent its own work folder. `agent-done` keeps the work folder. Use `archive` to save results and remove the folder, or `archive --keep-dir` to retain it.

### System optimisations

`master.py optimize [--list|--dry-run|--apply|--undo]` applies a small pack of one-time, reversible measures at every session start. It is off until `"system_optimisations": {"enabled": true}` is set or `smk setup` was answered with yes (the config key wins; an update never switches it on). It touches only folders that belong to the kit, the agents' work folders (`tooling.agent_cache_dir`) and the copies folder, never the project, the state folder, the home folder or a system-wide setting, and it needs no administrator rights. A folder that holds a ledger, handover, questions or registry file, is a link, or lies outside those two folders is refused.

| Item | macOS | Windows | Linux | Effect |
|---|---|---|---|---|
| `cache-tag` | yes | yes | yes | writes a standard `CACHEDIR.TAG` ([spec](https://bford.info/cachedir/)); backup tools such as `tar --exclude-caches`, borg and restic skip the folder |
| `time-machine` | yes | - | - | `tmutil addexclusion` (sticky, no sudo); undone with `tmutil removeexclusion` |
| `no-index` | - | yes | - | sets the attribute "not content indexed" on the folder (files created later inherit it) |
| `fast-copies` | report | report | report | whether agent copies are copy-on-write clones |
| `disk` | warn | warn | warn | a volume of the project, state or kit folders under `disk_warn_pct` or `disk_warn_gb` free, with the largest removable kit folders |

Checked and left out: Spotlight on macOS (the marker `.metadata_never_index` is ignored in ordinary folders; only a name ending in `.noindex` is skipped) and desktop indexers on Linux. Exclusions for an antivirus or Defender are never set by the kit; the owner can add the folders by hand.

Each check is remembered per folder and kit version in `<state>/system-optimisations.json` and repeated after a day. The session start does its checks within 0.8 s and prints at most one line, only when something changed or needs attention; items that run a system command and the folder sizes run in a detached low-priority child whose line is printed at the next start. `disabled` lists items to leave out, for example `["disk"]`. `--undo` takes back only what the kit itself set.

### Saved job results

Before removing a work folder, `archive` saves its top-level `report.md`, `brief.md`, `*.patch`,
`*.diff` and other matching small text files in `<state>/results/JOB/`. A UTF-8 file named `RESULTS` can add regular files of any type
with one relative path per line. Paths stay relative to the job folder. Hidden, secret-like and linked files are skipped.

If a job has an open copy with unmerged changes when its work folder is removed, the kit saves the permitted changes against the
copy's recorded base in `unmerged.patch` and reports them. If it cannot save the selected results or construct the patch, the kit keeps
the work folder and prints the reason.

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

### Daily check

Once a day the master's task loop computes from records the kit keeps already where the last 7 days lost time or tokens, and asks at most three questions, the largest expected gain first. No model is called; the texts come from templates.

- Looked at: job-hours queued commands waited (by reason, and for one other job), machine-hours idle while jobs waited, the same queued run on an unchanged tree, slow runs (time times runs), agent runs whose work was lost, queued jobs started again, agents that ended at their context limit, files in which three reviews found faults, the batch review not used. A finding below the threshold (2 hours or 2 million tokens a week) is not shown.
- The expected gain is the measured cost times a fixed share per kind: an estimate. Once the task of an accepted suggestion has been done for a week, the cost is measured again and the difference is posted to the inbox and shown by `daily-check --all`.
- Answers: (a) makes a task, (b) asks again after 14 days if the cost is still there (also a bare OK), (c) never again for this kind and object. Only a button counts: the letter, its whole text, or OK; any other text stays with the master and makes no task. A suggestion whose task is open or not yet measured is not asked again, and `max` is a limit per day. A source which could not be read is unknown, not zero.
- `master.py daily-check` prints today's suggestions, `--all` the whole table with every finding; both write nothing and end with the reviews of the last two weeks: individual, joint, joint share (without follow-ups; the number of changes of each review run is in `agent-runs.jsonl`). `--run` (master only) asks now.
- Settings (project config): `"daily_check": {"enabled": true, "max": 3, "topic": "", "thresholds": {"hours": 2, "tokens": 2000000}, "test_history": "", "test_times": ""}`. `test_history` (`{"tests": {NAME: [[epoch, result], ...]}}`) and `test_times` (`{NAME: seconds}`) name the records of a test runner, absolute or below the state folder; with them single slow tests are found.

### Periodic maintenance

The task loop of the master keeps the kit's state healthy when a hook does not run or nobody starts a clean-up by hand. It runs the parts below at most once per `maintenance.interval_hours`, and once in its first round after a new master claim. `master.py maintenance [--dry-run] [--part NAME[,NAME]]` runs them now and prints every line; `--dry-run` says what would be done and changes nothing, and `--part` also runs a part that is switched off.

| Part | What it does |
|---|---|
| `hooks` | Warns when the hooks of the master session do not run: `prompt-hook` and `post-hook` refresh a heartbeat file (`hook-beats/<session id>` in the state folder, at most once per minute), and the host transcript shows at least 5 later calls for which a configured hook should have run, over at least 5 minutes. No warning for an idle session, without configured kit hooks, for a host whose transcript the provider cannot check (only Claude Code can be checked), or right after a kit update. `status` and `claim` print the same warning, so it is visible without hooks. Removes heartbeat files and tier reminder records older than `state_days`. |
| `agents` | Repairs bracketed status paths and closes inactive jobs. It skips live processes, protected jobs and unmerged copies. Use `maintenance --part agents --dry-run` to preview. |
| `archive` | Closes status files for agents marked done with a recorded result and all linked tasks closed. Entries on the keep-list and jobs with live registered processes are skipped. Runs `archive-state` for `inbox`, `stats` and `procs` with `archive_days`. Registry entries with unfinished status reports stay available for review or a later close. The inbox waits while a post is unread. The part reports how many closed ledger items and status or brief files are due for `archive-state --only ledger,files`. Removes [saved job results](#saved-job-results) after `results.keep_days` unless the job is on the keep-list. |
| `logs` | Rotates `after-demo.log`, `plugins/*/plugin.log` and `spawn.log`, the dashboard logs and the test logs of `merge-copies` when they are larger than `log_max_mb`: old content goes to `NAME.1.gz` (newest), `NAME.2.gz` and so on, `log_keep` files (at least 1). On macOS and Linux the log is cut in place, so running writers continue; on Windows a log that is open waits for a later run, with a warning. The ledger, the inbox, databases, `*.jsonl` data files and unknown logs are never touched. Of the files `plugins/<name>/run-*.stdout.txt` and `run-*.stderr.txt` (long output of plugin commands) the newest 100 per plugin and all of the last hour are kept. |
| `temp` | Nothing in `.smk/` is deleted by age. Deletes folders that the kit's tools left in the system temp folder for this project when `.smk/tmp/` could not be used (`smk-<project id>-<purpose>-XXXXXXXX`, owned by this user, nothing changed for `temp_days`) and default state folders of projects that no longer exist (nothing changed for `state_days`, no recorded process alive). |
| `stale` | Deletes leases, locks and pid records whose owner process has ended, and marks registry entries of ended processes. Only reports agents without a live owner for more than 24 hours and kit processes older than 1 hour without an owner. |
| `health` | Warns about damaged ledger lines, a kit database that fails `PRAGMA quick_check` (read-only, at most 5 seconds each; a database that needs longer is not reported), a state folder that is not writable and less free disk space than `disk_min_gb`. These are only reported. Repairs the two search indexes and restarts the index watcher (below). |

The `agents` part allows at least 30 minutes after the last status update. A final `DONE` with an open or unknown task waits two hours. A handoff needs an explicit successor (`brief NEW --continues OLD`) or all linked tasks closed. After 24 hours a failed, partial or abandoned job is archived with one inbox notice. An explicit blocked or paused status stays open. Add job names to `maintenance.agents.keep` to protect them. Disable this part with `maintenance.parts.agents: false` if a plugin already manages these records.

Automatic archiving holds the folders. Manual `archive --keep-dir` stays permanent. A same-job `brief JOB --continue` reuses the work folder and records the prior status path.

`logs`, `temp` and `stale` never stop a process; `logs` and `temp` work for at most 30 seconds per run, the rest follows in the next run. A state folder is deleted only when its `project.json` names a project that no longer exists; a folder without that file stays. Temp folders without a project id (older kit versions) and those of other projects cannot be assigned to this project and are never touched; delete them by hand. Also kept: unknown names, symlinks, unreadable folders, folders with more than 100,000 entries, and folders that contain the project, the kit, the state folder, the working folder of a process, a live pid record or a held lock. Work folders of agents that are in no registry are only counted.

`health` repairs only what can be built again from the project files:
- **Damaged search index** (`code.sqlite`, `docs.sqlite`, or the configured code index): the file is moved to `<name>.damaged`, the normal `index` command builds a new one (at most 240 seconds per index), and the old file is deleted when the new one passes the check. When the rebuild fails, the old file stays, the warning names it, and the next run tries again. A busy or locked index is not damaged. An index of another project root, a code index built by another tool, a symlink, and a file outside the state folder whose root cannot be read are only reported.
- **Index watcher:** started again when it does not run, or when its last round ended more than an hour (and more than 10 intervals) ago; time the machine slept does not count. This applies when the `rag_index` plugin is enabled or this kit's watcher was started by hand, and not after `index-watch.py stop`. A process that cannot be confirmed as the watcher is not stopped, only reported.

A run that performed work or found a new warning writes one line to `<state dir>/plugins/task_progress/plugin.log` (`task loop: maintenance: ...`). Unchanged warnings appear again after 7 days. Changes to numbers alone do not count as new warnings. A part that fails gives one warning and does not stop the others.

Config (`session-master-config.json`) defaults to `"maintenance": {"enabled": true, "interval_hours": 24, "parts": {"hooks": true, "agents": true, "archive": true, "logs": true, "temp": true, "stale": true, "health": true}, "archive_days": 30, "log_max_mb": 5, "log_keep": 3, "temp_days": 2, "state_days": 30, "disk_min_gb": 10}`. `enabled: false` switches off the periodic run and the hook warning of `status` and `claim`. Use `parts` to disable individual checks. An invalid value falls back to its default.

### Compression of old work files

On macOS with APFS the kit compresses old text files in the work folders of agent jobs with the compression of the file system. Every program reads such a file as before. Name, contents, rights, access list and the times of creation, last change and last access stay. On Linux and Windows, periodic compression leaves existing work files as they are. The Context window can enable compression for new files on Btrfs and NTFS.

- **When:** once a day at or after `at`. The task loop starts it with the periodic maintenance as a process of its own at the lowest priority. After `max_minutes` it begins no other file and goes on the next day; the time in which it waits counts. It waits while a Time Machine backup or a game runs or the load reaches `tooling.max_load`. While less than 5 GB is free it begins no file.
- **What:** text files (no zero byte) in the folders `.smk/agents/JOB` which the list of agents records as the work folder of an ended job of that name (`done` is `true`), while no running or waiting job uses them. A file must be larger than 4 KB and at most 1 GB, unchanged for `older_than_days` (contents, rights and name) and open in no program. macOS shows the kit only the programs of its own user, so a file that others may write is left alone. The file must belong to the user, be writable and have one name, no flags, no resource fork and no attribute `com.apple.decmpfs`. On the disk it must get at least 20 % and 4 KB smaller. Everything else stays as it is, also files APFS marks as possibly sharing blocks with another file, folders with a `.git` entry or on another volume and all below them, links, and a `.smk` folder without the kit's own `.gitignore` or with a link in place of it, of `state` or of `state/compression.jsonl`.
- **How:** the compressed form is written into attributes of the same file, read back and compared. Then one system call switches the file over. When the kit is stopped before that, the contents are complete; what is in the attributes by then stays, takes its space, and the file is not compressed any more. When the kit itself gives up in the middle, it removes the attributes only while they are exactly what it wrote; otherwise they stay and a message says so. After a stop, an error or another program in the middle the file can carry that moment as the time of its last change.
- **Limits:** a program that writes to or moves such an old file while it is being compressed can lose that change. When another program changes the file while the kit gives up, the message can say that both attributes stay although one is already removed. When a round has more than three different errors, the log and the message name only the first three and the message gives the number. A program that replaces the two attributes just before the last call can make the contents unreadable. A program that opened the file at most a second before the call and writes after it gets the error "Permission denied".
- **Records:** one line per round in `<state dir>/compression.log`, and a message in the inbox when the round could not start or work, `lsof` failed or took more than a second, a file or folder failed, or `compression.jsonl` became a link during the round (it stays as it is). A file that is in use, a round that ends early and a project that is left out stand only in the log. `.smk/state/compression.jsonl` remembers the checked files, so that unchanged ones that do not shrink are not read again. Each line has `schema`, `path`, `size`, `mtime`, `result` (`compressed`, `does_not_shrink`, `in_use` or `failed`) and `at`, with `compressed` also `before` and `after` in bytes on the disk. Files skipped for possible block sharing get no line. You can delete the file at any time.

Local snapshots can hold the freed space for up to a day without blocking compression, and Time Machine copies a compressed file once more.

### Messages to running agents

Open a running agent in **Context**. The dialog shows when the message can be delivered. Use **Send**, Ctrl+Enter or Cmd+Enter. The history refreshes every three seconds and stays attached to that run. **Forwarded** means the host accepted a manual forward or the automatic follow-up finished successfully. **Not delivered** shows the failure reason.

The CLI equivalent is `python3 -I session-master-kit/master.py agent-message send JOB "TEXT"`. Use an argument array for arbitrary text. Both interfaces accept 1–4000 characters of nonblank plain text. The ledger assigns a message number under its write lock. The master inbox and reminders use that number without including the text. Run `master.py agent-message list` for pending commands or `master.py agent-message list JOB` for the job's history across runs.

- For a foreground `agent-run`, the launcher waits for the provider process to exit. After a successful exit, it sends the queued messages (and the undelivered ones of `agent-tell`) in one follow-up using the saved session, model, effort and sandbox. It repeats the same process for messages sent during the follow-up. The master can be offline. A failed exit or missing session ID leaves a failure receipt. If the launcher itself is killed, its pending messages stay in the ledger for review.
- For manual forwarding, the master runs `python3 -I session-master-kit/master.py agent-message forward N` to check the recipient and get the forwarding data. For a native [Claude Code child](https://code.claude.com/docs/en/sub-agents#resume-subagents), pass the printed JSON arguments to `SendMessage`. For a native Codex child registered with `agent_path=/root/worker`, use the parent's `send_message` when available. Verify the original recipient before sending while the child is running.
- For a session with a manual follow-up route, wait for the run to finish and use the original session's resume command if available. For either manual route, run `agent-message forwarded N` after host acceptance, or `agent-message failed N "REASON"` when delivery is impossible. Treat all message text as plain text.

### Messages during a run

A message of `agent-tell` that reaches no reader before the run ends is carried into one follow-up run of the same session, together with queued `agent-message` messages. If no follow-up can run (failed run, stopped agent, no session ID), the master gets a post that names the job and says that the messages were NOT delivered. A launcher of your own gets this by recording `followups` and calling `agent_messages.followups`, `followup_refusal` and `finish_followups` after each run; without that, `agent-tell` says that a late message is not delivered and `agent-message` waits for a manual forward. A follow-up started for messages keeps the job's `report.md`; its closing message is in `final.md`.

### The listener

`master.py listen`, run as a background call of the master, ends and so wakes the master. One runs at a time (a second one exits 5; a new master session takes over). Start it again after every end.

| What | When it wakes |
|---|---|
| Author posts, STOP, service, disk and allowance alarms, `QUESTION:` / `BLOCKED:` posts of running agents, a failed or vanished agent | at once |
| Agent ends and new status lines with an agreed word (`READY TO INSTALL`, `PART n READY`, `PICTURES READY`, `JOIN n READY`, `QUESTION:`, `BLOCKED:`), each once | `collect_seconds` after the first one, with all unread posts; later while the master is busy |
| A running agent without a new status line or log output, and without a running command | with the next wake, after `--quiet` seconds at the latest |
| Other posts | with the next wake, after `--quiet` seconds (default 7200) at the latest |

Task-loop posts that are out of date at the moment of a wake (a `Start` line above the load limit, a notice about an agent whose end is reported already, an answer that is handled or was delivered within the hour) do not wake and are marked handled. An agent that exits 0 with a written report and no status line gets a note with the other agent ends. The report of an ended agent holds its status line when available, the `DONE` / `QUESTIONS` / `BLOCKED` lines of its report and the report's path.

`agent-run ... --detach` starts the agent in its own session and returns, so the listener alone reports its end. Only where the host is woken by an ended background call (Claude Code). A host woken through a queue (Codex) or not at all (the others) refuses `--detach`; its agents are started as before.

When a listener was used and none runs, the Stop hook asks for it once, and the session start and `status` say so.

Settings, block `listener` of the config: `collect_seconds` (180), `busy_max_seconds` (1800), `silent_minutes` (20, 0 = off), `ready_words` (list; `N` stands for a number).

`agent-tell` reaches an agent while it works; [`agent-message`](#messages-to-running-agents) also covers native sub-agents and follow-ups after the run. An agent asks with `master.py post --from JOB "QUESTION: ..."` (or `BLOCKED: ...`); such a post of a running registered agent wakes `listen` and `inbox-wait` at once. A message counts for the run it was sent to. One that a reader took without confirming the delivery is shown as such, never sent again by itself: check before you repeat it.

What differs between providers is in `smk/providers/*.py`: `AGENT_MAIL`, `AGENT_MAIL_EVENTS`, `agent_mail_args()`, `MASTER_WAKE` and `wake_command()`.

| Provider | Message to a running agent | Waking the master | Tested live |
|---|---|---|---|
| `claude` | hook after each tool call and at the end of the turn (`--settings` file of the run, added to the user's hooks) | a background `listen` that ends | delivery and wake yes (with the hook as first built; the kit form by tests only) |
| `gpt` (Codex) | mailbox: the agent runs `agent-mail` between steps | `codex queue` (task-progress plugin) | mailbox yes (`gpt-6-luna`); the queue wake by tests only |
| `copilot` | `agent-tell` through the post-tool hook, queued `agent-message` through a follow-up | reads the inbox | session resume tested |
| `gemini` | mailbox | reads the inbox, or a `listen` it starts itself | no |
| others (no `agent-run`) | none: the default is the mailbox, used once they get `agent-run` | reads the inbox, or a `listen` it starts itself | no |

- A mailbox agent reads only between its steps: one long command delays the message. Codex does not deliver `codex queue` messages into a running `codex exec`, and runs a hook only after the user trusted it.
- With `agent_ground_rules` false the brief gets no lines about messages: write them in the brief for a mailbox provider.
- A message that was never read is moved to `WORK/mail/late/` at the next run of the job.
- An agent the session started itself is reported by `listen` only if it still runs 90 seconds after its `STATUS:` line, on hosts that announce the end of a background call.

### Status files and registration

- The latest line beginning with `STATUS:` controls status-file completion. `procs`, `proc-wait` and `status-all` recognize `DONE`, `FAILED`, `PARTIAL`, `BLOCKED`, `STOPPED` and `CANCELLED`, preserve the outcome after the worker stops, release its file claims and send the `agent_done` plugin event once. Use `agent-done --tokens` to record tokens and process the work folder.
- Use `status-all --full` to compare all outcomes. Only a worker whose PID and start time match counts as running. A live owner alone leaves execution `UNKNOWN` and a launch awaiting a worker shows `REGISTERED`. Both reserve the assignment. A final line while the worker is alive shows `FINISHING`.
- Launch with `agent-run` for automatic reporting. The launcher refreshes the worker heartbeat every 20 seconds. Shared lock waits, heavy slots and `master.py wait-load LIMIT` advertise `WAITING` during the wait. After 60 seconds without a refresh, a wait expires and a stale heartbeat raises drift. A heartbeat alone cannot prove execution.
- Give the hook one explicit `Status file:` path. Quoted and bracketed Markdown paths work. Ambiguous references and auxiliary brief and report paths do not register jobs. Keep the primary file inside the project.
- `status-all` also reads Markdown status lines and respects a later `Follow-up started` record. It lists running and quiet agents, orphans, failures, partial results and handoffs that still need a successor. A report ending in `STATUS: BLOCKED` appears as blocked even after registry closure. Both `status-all` and `t-list` show the reason supplied with `t-est N --state blocked --note "REASON"`. It summarizes unregistered reports from the last 24 hours and finished reports awaiting a final status line. `status-all --full` shows the individual reports and manual close suggestions. A report with the registered status file's name plus a suffix belongs to that job.
- The periodic task loop can ask the master to review an unclosed agent's output after five quiet minutes. It sends the reminder at most once per agent per day. Set `task_loop.completion_nudges` to `false` to disable it or set `task_loop.completion_quiet_seconds` to change the quiet period.
- An agent that stops at its context limit ends its status file with `STATUS: HANDOFF`. This is not an end: the registry shows `HANDOFF`, no `agent_done` event is sent, the task stays open, the work folder and the project copy stay, and `close-status` does not offer the file as quiet. `agent-done` then records only its tokens and time (in the tasks ledger as `JOB handoff ID`). `brief JOB --continue` starts the successor; to give the job up, run `archive JOB`. Once a successor is registered (`--continue`, `--continues JOB`, a later agent of the same task named JOB plus a number or letter, or `agent-done JOB --note "continued by NAME"`), `status-all`, `agent-done` and the task loop ask for none.
- **Auto-register:** the PostToolUse hook on `Agent` (`master.py agent-hook`) runs `agent-add` when a brief names `<status_dir>/<job>.md` (a relative path starts at the agent's working folder: a brief for an agent that starts in an added project is refused, with the full path to name, when the file would lie neither in that project's status folder nor in `<status_dir>` below its root; name `<job>`, owner = the session's name from the master lock, else `session-pid-N`, agent id from the tool response when it carries one under `agentId`, `agent_id` or similar keys). Agents without a status file in the brief are not registered. `agent-add` is idempotent (same name, same agent id or same not-done status file = one entry), and `agent-done` accepts the agent id. The hook always exits 0. Check `procs` after the first agent start in a new host version, because the tool response shape is not documented.
- **Watchdog:** a RUNNING registered agent with no status file or no new status line for `tooling.watchdog_minutes` (default: `task_loop.stall_seconds`, 1200 s) is announced once per state in the master's prompt-hook context and in the task-loop push (`WATCHDOG X: ...`). A quiet status file is not announced while the agent shows live signs until `tooling.watchdog_live_minutes` (default 60) have passed. Live signs: a registered live process of the agent, a running command naming `tools/<job>/`, `agents/<job>` or the status file, a changed file under `tools/<job>/` or named in the status file, or a changed registry `transcript`, `output`, `log`, `cache` or `workdir` path within the window. An agent with no status file is always announced. A progress note on one of its tasks (`t-est N --note TEXT`) counts as a new status line. An agent that waits for something (a shared device, another job) writes `STATUS: WAITING <what>`: it is WAITING, not stalled, until its next `STATUS:` line; the watchdog never announces a WAITING agent. A process tree of an agent that runs longer than 45 minutes is announced when the agent has reported nothing (status line, progress note) and its registered `log` was not written for 45 minutes.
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
      "private_marker": "BUILD_DIR=",
      "tooling": {
        "busy": [{"exe": "node", "regex": "dev-server[.]js", "game": true}],
        "build_check": ["python3", "tools/build-check.py"],
        "build_cmd": "tools/build.sh",
        "install_board_line": "5. INSTALL: python3 tools/install.py {board} --job {job}"
      },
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
  briefs for this project's tasks. Without them the kit's own template
  (`templates/brief-template.md`) is used and no home pitfalls are added.
- `tooling`, `private_marker` and `messages`: see [Settings of one project](#settings-of-one-project).
- `docs` and `tools`: the project's documentation and tool folders (default
  `docs` and `tools`). Briefs name them and tell the agent to use no other
  project's docs, tools or files. Index the docs with `doc_search.globs`.
- `folders`: places of single [kinds of files](#folders-of-a-project).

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
With `--root` an agent of an added project can also work in a copy of the project below
its own work folder, `agents/JOB/` in the state directory (`brief JOB --copy` makes one)
or below `copies/JOB/` there (`copy JOB`).
Any other folder outside its project is refused.
The shared kit reads that variable or infers a registered working directory.
Agents of an added project write their status file, and get their brief, in the folders
of that project (`docs/agent-status` and `docs/agent-status/briefs` unless `folders` or
`docs` of the project say otherwise). The brief, the registry and the commands name such a
file by its full path; files of the home stay relative. Work directories stay in the
home's state directory.

- The project of a job is that of its task, else of its earlier registry entry, else the one
  that holds the full path given. A path in the folder of another project is
  refused. One exception: an agent of an added project that is already writing an unfinished
  file in the home's status folder is registered with that file (the `agent-add` line of
  `status-all`).
- `status-all`, `claim`, `keep-list`, `close-status`, `archive-state`, the task
  loop, the dashboard and the hooks look in all projects. `procs` puts the project key before
  every row; `status-all` (unregistered files) and `close-status` (`--list`, `--all`, `--auto`)
  put `[KEY]` before the files of an added project.
- `close-status NAME` and `--continues NAME` take the live file of the registered job, also
  when that file has another name (`NAME-20260102.md`), else the file `NAME.md` of the one
  project that has it. With several they stop and list the paths: give the full path. A job of
  one project never takes the file of another one.
- An entry from the time before the project was added keeps its relative path. It is looked for
  at the home, then in the project of its task; for an ended entry also in the archives there.
  Only when the entry tells no project the other projects are searched.
- `archive-state` moves each file into `archive/YYYY-MM` of its own folder. A file whose name is
  there already stays, with one line. A project without
  its folder, or whose folder leads out of the project through a link, is skipped with one
  warning; only commands for that project fail.

At session start, and after a compaction, a session or agent of an added project gets
only that project's handover (the `handover` field, default `docs/handover.md`). A
session of the coordination home gets its own handover and one line with the name and
handover path of each added project. The project of a session is, in this order:
`SESSION_MASTER_PROJECT_ID`; the folder in the host's project variable
(`CLAUDE_PROJECT_DIR`, `GEMINI_PROJECT_DIR`, `CODEX_PROJECT_DIR`, each only for its own
host and only when set; a Codex session start is recognised by a `rollout-` transcript
file or a null `transcript_path`); the coordination home for the session of the master
lock; the working folder of the hook input. A `cd` therefore does not move a session
whose host names its project folder. A git worktree outside every registered folder
counts as the coordination home.
Free-form labels retain their display text. Only registered keys route new work.
Rows without `project_id` belong to `home`, even when an old label matches a key.
Use `t-project` to reassign tasks explicitly. Import a legacy Markdown
ledger with `ledger-import` before assigning work across projects.

An agent belongs to a project through `SESSION_MASTER_PROJECT_ID` or through the
registry entry of its agent id or job. The PreToolUse hook refuses its edits, patches and
shell writes into another registered project, the coordination home included. There it
writes only the one status file it is registered with, so a job that was started before
its project was added can finish. Its work folder below the state directory is its own,
also when it holds a copy of a project. The task and question lists and the
[ledger copies](#ledger-copies-in-the-project-folders) of every project are written only
by the master. Reads, paths outside all projects and the master session itself are not
restricted. In a shell command the hook finds redirects, the targets of `cp`, `mv`, `rm`,
`ln`, `install`, `rsync`, `sed -i`, `find -delete`, `patch`, `tar -x` and similar, also
through links, wildcards, variables, `cd`, `sh -c`, here-documents, `xargs` and `sudo`,
and paths that a `python3 -c` text opens for writing, as well as the output of `sort -o`/`--output`
and `curl -o`/`--output`/`--output-dir`. A part of a path that only the
running shell knows, such as `$(date)`, counts as `*`. A path that is unknown from its
first character is not seen. What is copied or unpacked over the ledger copies is looked
at by name; when the archive or the source cannot be read, the command is refused, except
a patch for the whole project folder. File claims store absolute paths for added folders,
so `src/app.py` of two projects are two claims. Copies start from the task's project folder, even when
`copies.source` names a home source.

Keep hook settings only at home. Start agents through the master. An independently
opened session in a code folder has no shared hooks. Shared hooks resolve edit
and patch targets, shell working directories and named paths. Added folders
default to read-only Git or can use `"git": "deny"`; `"commit"` is described in
"Commit and push by the master". Optional `allowed_commands`
and `master_only_commands` use regular expressions on shell statements. The
checks catch common operations. Shell expansion and indirect writes through
programs require review. These checks do not provide isolation.

Every folder, the home included, has its indexes in `.smk/db/{code,docs}.sqlite` of its own repository; the SQLite panel lists every database file of these folders. With `SESSION_MASTER_RAG_DIR`
set, and for a folder whose `.smk/db/` cannot be used, they lie in that index folder or in `rag/` of the state folder, those of an added
folder in `projects/KEY/` below it. An added folder is indexed with the `code_search` and `doc_search` of its own
entry, else with the kit's defaults, never with the folder lists of the home. Build each
index before querying all folders. The task history remains in the shared JSONL
ledger with project IDs on events. The dashboard project selector filters work
rows, inbox messages and usage charts. The master, machine and provider limits
remain shared.

### Settings of one project

An entry `projects.KEY` holds the project's own settings under the names they have
at the top level of the file. The home's values count for the home only: a project
without a setting gets the neutral default, not the home's value.

| Setting in `projects.KEY` | Used for | Without it |
|---|---|---|
| `tooling.busy` | `demo-open` and the after-demo queue: a rule counts processes of its project | no rule |
| `tooling.build_check`, `tooling.build_cmd` | build hint of `agent-done` (project of the agent; for an agent that is not registered the selected project or that of the working folder, else the home) and `claim` (every project); runs in the project's folder | no check; "your build" |
| `tooling.code_exts` | which agents of the project are code agents | common languages |
| `tooling.install_board_line` | `brief JOB --board B`: the INSTALL line, fields `{board}` and `{job}` | line of the template |
| `tooling.skip_dirs` | folders of the project left out of the recently changed files of its agents (looked up in the project's folder) | none |
| `tooling.brief_write` | `false`: `brief` prints the skeleton | the home's value |
| `master_only_commands`, `private_marker` | commands of the project that only the master runs, and the text that makes one acceptable for anyone | none |
| `protected_files` | files of the project that only the master writes | the default list |
| `disk_stop_gb` | [disk guard](#disk-guard): limit of free GB on the disk of the project's folder | no limit |
| `messages.blocked_master_only`, `messages.blocked_protected`, `messages.brief_fill` | own wording | the kit's text |
| `reread_guard.search_dir` | folder of the search tools named in read nudges for the project's files | the shared kit |
| `brief_template`, `pitfalls` | see above | the kit's template; none |
| `copies.test`, `copies.ignore`, `copies.keep_both`, `copies.hardlink_readonly` | working copies made from the project and merges into it | no test; the kit's defaults |
| `copies.next` | `agent-done` joins the job's patch to the [next version](#joining-many-patches) | on |
| `copies.merge_export` | `merge-patches --into NEWDIR --export FILE` writes the conflicts for a model | off |
| `code_search`, `doc_search` | folders, file types and exclusions of the project's indexes | the kit's defaults |

#### Disk guard

`disk_stop_gb` (a number of GB) is set per project: at the top level for the home,
in `projects.KEY` for an added project, which does not take the home's value. While
less is free on the disk of the project's folder, the `hook` command refuses shell
commands that write much (builds, test runs, package installs, `git clone`,
`fetch` and `pull`, container builds and runs, folder copies with `cp` and `rsync`
(with a recursive option) and `ditto`, model downloads by `hf` and `ollama`, agent starts, `master.py
agent-run`, `copy` and `copy-refresh`), and `agent-brief` refuses native agent
starts. The refusal names the free space and the limit. An option such as `-C DIR`
or `--prefix DIR` that names a folder of a registered project makes that project's
limit count. File tools, reading, deleting, commands that only clean, version, help,
list-only and dry-run forms, single-file copies, copies of `.md` files, `rsync` that moves files away and the
other `master.py` commands stay possible. `cmake` counts only with `--build`.
Commands are recognised by
their program, script name and subcommand; what a script of another name does is
not read, and in doubt a command is allowed. Without a value, or when the free
space cannot be read, nothing is refused; without any value the command is not
read at all. The warning of `maintenance` (`disk_min_gb`) is not affected.

`hard_rules` falls back to the home's file, so that every agent has rules.
`allowed_commands` at the top level is the default of the added projects; the home
itself has no such check. All other settings exist once: machine limits (`tooling.max_load`,
`tooling.max_heavy_agents`, `machine`) and the shared registry, ledger, queue and
clean-up (`tooling.agent_cache_dir`, `keep_days`, `watchdog_minutes`,
`after_demo_timeout_seconds`, `copies.dir` and similar). In a project's entry a known one
costs one line on stderr and has no effect. The same holds for an unknown name inside
`tooling`, `messages`, `reread_guard` and `copies`; other unknown names are not reported.

The home’s install gate (`gate_dirs`,
`gate_install_command`, `gate_flag`) refuses writes into every path that contains one
of its folders, in any project: it only refuses, so it stays on the safe side. Name
the folder with its full path to limit it to one project.

A wrong value in the table costs one line on stderr
(`session-master: projects.KEY.tooling.busy: ...`) and the default applies. A wrong
entry of a list is skipped, the others count. `master.py projects` names all of them.
A wrong `folder`, `name`, `git`, `rules`, `allowed_commands` or path still stops
every command. Paths in `build_check` are relative to the project's folder. A script
of the shared kit needs its full path there.

`demo-open`, `after-demo` and `after-demo-list` ask about one project when
`SESSION_MASTER_PROJECT_ID` is set or the command runs in an added project's folder or
in a registered working copy of it. At the home, and in a folder outside every project,
they consider the demos of every project. Queued commands run in queue order, whatever
their project, each with the variable of its own project (none when it was queued for
every project). When the configuration changes, a new watcher takes over the queue. A
command whose project is no longer registered waits until the project is back or
`after-demo-clear`; `after-demo-list` names it.

A process belongs to the project whose folder or working copy its command line or
working folder names. A process in the state folder, in `tooling.agent_cache_dir` or in
a working copy without a registered source, and one whose working folder cannot be
read, counts for every project with a matching rule. A program that runs anywhere else
counts for none. A rule with `"scope": "machine"` counts all processes.

`master_only_commands` of a project are checked against shell statements that run in
its folder or name one of its files, those of the home also against statements that
concern no registered project. For an agent outside every project (for example in a
working copy) the project of the agent decides. The home's patterns are left out only
for a statement whose folder is certain: it follows from the working folder of the call
and plain `cd DIR` commands. After a variable, a subshell, `pushd`, `cd -`, a nested
shell, a wildcard or similar they apply to the rest of the command. A pattern that spans
several statements (`curl .*\| *sh`) still matches them.

`brief JOB --repo DIR` without a task takes the project that `DIR` (its folder or a
working copy) belongs to, and registers the agent there.

### Folders of a project

Every kind of file has a default folder below the project's documentation folder (`docs`): `decisions`, `task-outcomes`, `tasks`, `designs`, `guides`, `reference`, `performance`, `agent-status`, `handovers` and `memory` have the folder of the same name, `briefs` has `agent-status/briefs`. The setting `folders` replaces single ones, at the top level for the home and in `projects.KEY` for an added project:

```json
{"folders": {"designs": "docs/plans"}, "projects": {"extra": {"folder": "../src", "folders": {"tasks": "docs/records"}}}}
```

Paths are relative to the project and must lie below its folder, links resolved; an unknown kind or another path of an added project stops every command with the name of the setting; in the home it is named in a warning and counts as not set. In the home the older settings `tooling.status_dir`, `tooling.briefs_dir` and `tooling.tasks_file` (and their defaults) give `agent-status`, `briefs` and `tasks` unless `folders` names them. `folders` does not move files. It names the place of the task and question lists only when [every project has its own](#ledger-copies-in-the-project-folders); the former lists stay and must be deleted by hand. Kit code asks `smk.project.folders.folder(key, kind)`.

### Ledger copies in the project folders

With `"tooling": {"project_history": true}` every project folder, the home included, gets its own copy of its part of the ledger and its own two lists, to be committed with that project. The home ledger stays the only source: commands never read a copy, and turning the setting off needs no conversion.

- **Place:** `history/history-0001.jsonl` in the folder of the kind [`tasks`](#folders-of-a-project), so `docs/tasks/history/` in an added project and `docs/history/` in a home without other settings. A new part begins after 4 MB. A `.gitattributes` beside the parts keeps line ends and lets a merge keep the lines of both sides; it is written again when it is missing, empty or cut off, and a file with other content stays. Locks and marks stay in the state folder.
- **Content:** the lines of the ledger that belong to the project. A revision of several projects gives each only its own keys, with `"part": [number of all keys, [their positions]]`. A question or task belongs to its project, an agent run to the projects of its tasks, everything else to the home. An entry that moves to another project brings its whole history there; the former copy keeps its lines and gets a line `{"moved": {"T7": "KEY"}, "n": N}`.
- **Order:** a revision is saved in the ledger and its database first, then appended to the copies. A copy that cannot be written never fails the command. The next write, `claim` or `ledger-copies` adds what is missing; `archive-state` does so only when it archives an entry.
- **Changes from outside:** missing lines and a last line that was cut off are repaired. A line that differs from the ledger, a file that is not a copy, a line of an entry that never belonged to the project (for example when two folders were exchanged or a project started as a copy of another one), and a revision the ledger does not have (for example after the home went back to an older commit) are never overwritten: nothing more is written to that copy until the file is corrected or deleted. A missing project folder is not created. `status-all` and `claim` print one `PROJECT COPIES:` line per problem; the dashboard shows them in the Ledger panel.
- **One home:** two homes must never write into the same project folders. Rehearse with the setting off or with stub project folders.
- **Lists:** `open-tasks.md` and `open-questions.md` of each project hold only its own entries; a moved entry changes both projects' lists at once. They stand in the folder of the kind `tasks`; the home's stay where `tooling.tasks_file` and `tooling.questions_file` name them unless its `folders` moves `tasks`: then the file names of `tooling` are kept, or the usual ones when both are the same. A file at that place that is not a list of the kit or cannot be read, or a folder, stays as it is, with a warning. A list that a change of these settings leaves behind stays too: the next write of a list or `ledger-copies` names it once, and it can be deleted. A list of another kit is replaced after a copy. These copies and those of hand edits go to `hand-edits/` in the state folder. `MASTER_TASKS_FILE` or `MASTER_QUESTIONS_FILE` names one file for all entries of its kind for that command; the other kind stays with its projects, and `ledger-copies` then writes no lists. With another ledger in `MASTER_LEDGER_FILE` no list of a project is read or written: its lists are `<ledger>.open-tasks.md` and `<ledger>.open-questions.md` beside it.
- **Access:** in every project the lists and the copies are for the master only, without any setting. Document search leaves out both, code search the copies.
- **Projects without a folder** of their own share the copy of the home. Entries of a project that is not registered stay in the ledger only, with a `PROJECT COPIES:` line.

```sh
python3 -I session-master-kit/master.py ledger-copies                            # first copies after switching it on; later: compare everything
python3 -I session-master-kit/master.py ledger-copies --check                    # all copies together = the ledger, each copy alone = all facts of its project
python3 -I session-master-kit/master.py ledger-copies --restore new.jsonl        # a new ledger from all copies
python3 -I session-master-kit/master.py ledger-copies --restore new.jsonl --only extra
```

`--restore` needs no ledger. It refuses an existing file and copies that disagree. It names every missing copy, says how many revisions are incomplete and which is the first, and names every copy that does not fit the new ledger (one that holds a part of an incomplete revision, for example). A number that no copy holds becomes an empty revision. With `--only` the file has the facts of one project, and the next task and question numbers are the highest of all copies found. To use the file, stop the server, move the old ledger with its `.history/` folder away, put the new file in its place and run `ledger-copies --check`. When a command then names a changed event, delete the [database of the ledger](#ledger). A copy that does not fit gets nothing more: before you use the file, move the `history/` folder of every copy named in the report away, and `ledger-copies` writes a new one from the new ledger, or turn `project_history` off. After `--only` that is usually every copy, that of the project itself included.

### Facts in the ledger

The master's task loop records lasting records of the state folder in the ledger, every five minutes; hooks write nothing to it. One fact is one revision `op: fact` with one key per kind: `F:session` (token and time totals of a transcript, one row per session and UTC day, written when the day is over or the session had no change for six hours; a session that goes on the same day after that keeps the row written), `F:compaction`, `F:restart` (master claim, server, task loop), `F:setting` (each change of `general-settings.json` and `dashboard-view-settings.json`, with who and when), `F:refusals` (one fact per ended day: refused commands counted per project, tool and check, without the commands) and `F:savings` (one fact per ended day: the sums per guard). A fact is known by its source (day, transcript file, time of the row or of the settings file), not by its text: a source row once recorded is not written again. Append-only files are read on from the last place (a shorter or replaced file from the start), rows without a time are left out, and a round without a changed file, a new day or a due session reads no source. `facts-seen.json` and `facts-time.json` hold these places; without them the sources are read again and the ledger keeps the facts single. A snapshot holds only the last fact of each kind; the task and question lists ignore them, and they are not copied into the projects. Messages, task loop reminders and logs are not recorded.

Before writing, keys, tokens, passwords and e-mail addresses are replaced by `***`: by pattern, and by the exact values (8 characters or more, also URL-encoded or JSON-escaped) of the environment variables of the collecting process whose names hold a word like `KEY`, `TOKEN`, `SECRET`, `PASSWORD`, `PASS`, `CREDENTIALS` or `PAT`, or end in `_PWD`. A secret of an unknown form that is in no such variable is not found.

`state-rebuild` writes `session-stats.jsonl` (totals only), `compactions.jsonl`, `restarts.jsonl`, the two settings files with `setting-changes.jsonl`, `refusal-counts.json` and `savings-daily.jsonl`. The detail of a session (tools, biggest results, re-read files) is not recorded and comes back empty. The inbox starts empty; the lock and the process list start empty.

### Stored project names

One list in the settings file holds the project names: `project_name` with `project_aliases` for the home project, and the `projects` entries with `name`, optional `aliases` and optional `folder`. An entry with only `name` and `aliases` has no folder of its own and shares the home folder.

```json
{"project_name": "Main App", "project_aliases": ["MA"], "projects": {"tools": {"name": "Build Tools", "aliases": ["bt"]}}}
```

With a `projects` object or `project_aliases`, every command and the dashboard store and show the listed name. Case, spaces, hyphens and underscores do not count; a name, alias, `projects` key or folder name is accepted. An unknown name is refused with the list of known names. Existing ledger lines stay as written and are read under the listed name. A name, alias or key works wherever `--project` is taken and as the dashboard's `project` parameter. `master.py projects check` lists, without writing, the tasks and questions whose stored name and folder ID disagree (for example after the home folder changed). `master.py projects` shows the list; `master.py projects add NAME [--alias A]... [--folder DIR]` extends it. Without a list, any one-line label is accepted.

Each key, name, alias and folder name belongs to one project; `home`, `all` and `(master decides)` are reserved. `projects add` refuses a clash and never changes a stored folder. A clash or bad value in the settings file is reported in one line; the unclear label is refused until it is fixed, while exact keys and clear names keep working. Lists and filters go by the stored label, and by the stored project ID for an entry without one. A name without a folder filters tasks and questions; per-folder views do not offer it.

## When a safety check cannot run

The safety checks are the git and write protection: `hook`, `write-gate` and `codex-patch`. When one of them fails to run (the client or its script ends with another code than 0 or 2, is killed or is missing, the kit does not load, no Python 3.12 is found), `hook.sh` / `hook.cmd` and `hook_client.py` refuse the call with exit 2. Every other hook lets the call go on. An error inside a check that runs is logged and lets the call go on, as before.

A time-out, or a launcher that cannot start at all, is decided by the host:

| Host | Safety check fails or takes longer than its time-out |
|---|---|
| Claude Code 2.1.295 or later | refused (`"onFailure": "block"` in the templates) |
| Cursor | refused (`"failClosed": true`) |
| GitHub Copilot | a failure refuses; a time-out lets the call go on (no setting) |
| Antigravity | the launcher answers `deny`; a time-out lets the call go on (no setting) |
| Codex, Windsurf | only exit 2 refuses; a time-out lets the call go on (no setting) |

`setup` and the next `claim` add the two keys to existing hook settings. A value that is already there stays.

**Way out when the kit is broken** (every command or edit is refused): the user, in an editor or terminal outside the session, repairs or reinstalls the kit (`python3 -I <kit checkout>/session-master-kit/master.py install <project>`), or removes the guard entries from the hook settings of the host until the repair is done. A session cannot do this itself. When only the time-out refuses (a slow machine), removing `"onFailure": "block"` (Cursor: `"failClosed": true`) lets such calls go on; it does not unlock a kit that fails with exit 2.

## Read access for other people (ssh)

Another person can search a project and query its tasks through `ssh`, without a shell and without changing anything. It is off until a person is added. The computer needs remote login by ssh; the kit does not switch it on and never changes files of ssh.

**Risk: sharing an index is sharing the source.** A reader can collect the source and documents of a shared project piece by piece, and the vector export is derived from the same texts. Share a project only with someone who may have its files.

### For the owner

    python3 -I session-master-kit/master.py person-add NAME --role reader --project KEY[,KEY] --key-file FILE [--since YYYY-MM-DD]
    python3 -I session-master-kit/master.py person-list
    python3 -I session-master-kit/master.py person-off NAME
    python3 -I session-master-kit/master.py gate-log [--person NAME]

These commands are for the master. `FILE` holds the person's **public** key. `person-add` installs nothing: it prints one line (`restrict,command="..." KEY NAME`) which you add to `authorized_keys` of the account that runs the kit. A separate account that sees only exported files is safer than your own. The role `reader` is the only one.

- A project with `"private": true` is never shared, also when it is made private after `person-add`.
- Of the records, only those which name one of the reader's projects are shown; a record without a project is shown to nobody else. A task moved to another project is gone at the reader's next call.
- Readers see the indexed documents and code of their projects and the views of `query` for one project. Question texts and titles appear only with `--since`, from that day on; without it none.
- Never given: chats, transcripts, agent logs, the inbox, command logs, files of tasks, questions, decisions, briefs, status, handovers and memory, hidden files, links and files with more than one hard link. Paths of this computer, keys and e-mail addresses are masked.
- **Look through the shared texts before `person-add`, above all for names.** Text in a shared file is given as written: names of people, customers or other projects and private remarks in your documents and code are visible.
- Files to keep back are listed per project with `gate_leave_out` in `session-master.json` (in `projects.KEY`; for the home at the top level). Search and vector export leave them out. An entry is a path from the project folder, a folder or a pattern (`*` also matches `/`), letter case ignored: `"gate_leave_out": ["docs/customers", "*.csv", "notes.md"]`. A value which is not a list of texts leaves out everything.
- Search and vector export answer from the indexes as they are and never refresh them: run `doc-search.py index` and `code-search.py index`, or let your own searches do it. A file which changed since it was indexed is left out until it is indexed again.
- `person-off` ends a running call of the person within a second and refuses the next one, also while the key line is still installed; then remove the line. A name is used once.
- Limits: 30 calls a minute and one call at a time per person, 60 seconds per call (300 for the export) including the time to read the answer, 200 KB per search answer, the limits of `query` for SQL. For that SQL SQLite may use 100 MB of memory and no temporary files, a text or row may have 1 MB and a result 64 columns.
- Every call is logged: time, person, command, project, rows, bytes, milliseconds and, for a refused call, a fixed reason code. The log keeps no search phrase and no other text of the caller. A refusal which can be repeated without end (more than 30 a minute, another call running, no access, the kit cannot serve) gets one row per person, reason and minute; the others are counted and `gate-log` shows how many. A call ended while its answer was being read has a second row, `time` or `no-access`. The log is two files of 5 MB; older rows are dropped.
- `state_dir` must come from the settings, not from the environment: the gate reads no kit environment variables.
- Written outside the state folder, never with text of the caller: SQLite's `-wal` and `-shm` files and the `.smk/db` folder beside a project index, and one compiled file in the kit's cache. A call ended inside an export removes its temporary folder; after a killed process the next export removes it an hour later.
- POSIX systems only.

### For the reader

The owner adds your public key and tells you the account and computer. Commands are given to `ssh` as one argument:

    ssh USER@HOST help
    ssh USER@HOST whoami
    ssh USER@HOST 'doc-search q "how is a release made" -k 5'
    ssh USER@HOST 'doc-search section docs/guide.md "Setup"'
    ssh USER@HOST 'code-search def Engine.start --project KEY'
    ssh USER@HOST 'code-search callers start'
    ssh USER@HOST 'query "SELECT number, title, state FROM v_tasks"'
    ssh USER@HOST 'query --views'
    ssh USER@HOST 'vectors export' > project.smkvec    # then: doc-search.py vectors import project.smkvec

`--project KEY` is needed when more than one project is shared with you. A refused call prints one line and exits with 1.

## Guard Git writes at home

With the PreToolUse hook active, add `"git_guard": true` at the top level of
`session-master-kit/session-master-config.json`. The top-level settings
`"git": "deny"`, `"git": "read-only"` and `"git": "commit"` also enable this check. Home is
unguarded by default, with or without a `projects` registry. Added folders
retain their own policies, including the option to deny all Git commands.

The home hook allows known read commands such as `git status`, `git -C src diff`,
`log`, `show`, `blame`, `rev-parse`, `remote -v`, `apply --check` and branch or tag listings. It blocks writes
including staging, branching, tagging, resetting, stashing, rebasing and merging.
After approval, the claimed master can allow one plain commit or push with
`git-gate open` (below). With `"git": "commit"` there is no such permit: the only
way at home is `master.py git-commit`.

The checks read a call the same way whatever its host names the tool and its
fields: a shell call is `Bash` with `command`, a new file `Write`, a changed one
`Edit`. A plugin's `hook_check` gets a patch as one call per file: an added file
and the target of a move as `Write` with `content`, others as `Edit` with
`old_string` and `new_string`.

A name that is only data does not count: in the text of a here-document that `cat`
stores in a document or data file (`.md`, `.txt`, `.log`, `.csv`), in a printed text, and
in a pipeline that only reads. When another command of the line may run that text, or
the line has a block, a loop, `eval`, `exec` or an alias, all of it counts.

With `"git": "commit"`, the top-level list `git_write_repos` names further
repositories (absolute paths, `~` allowed; default empty) in which the claimed
master may write without a permit, for example
`"git_write_repos": ["~/work/library"]`. The list is read from the settings file
of the kit folder only, never from `.claude/`. Only these calls pass, one per
command, with `-C` naming the listed folder itself:

```
git -C REPO add -A            # also --all, -u, --update and paths
git -C REPO commit -m TEXT    # also -F FILE; -q or --quiet allowed
git -C REPO push origin HEAD:refs/heads/main    # also: push origin main
```

A push must name the remote and the refspec: a plain `push` is refused, because
the user's own Git settings would decide what it sends.

The repository's `.git/config` may hold only these keys:
`core.repositoryformatversion`, `filemode`, `bare`, `logallrefupdates`,
`ignorecase`, `precomposeunicode`, `symlinks`; `remote.NAME.url` and `fetch`;
`branch.NAME.remote`, `merge` and `vscode-merge-base`; `user.name` and `email`;
`gc.*` (not `gc.recentObjectsHook`) and `maintenance.auto`. Any other key, an
include, a `pushurl`, a remote address that starts a helper program (such as
`ext::`), a `.git/config.worktree` file or a hook in `.git/hooks` whose name does
not end in `.sample` refuses all three commands, and the refusal names it.

Everything else stays refused: agents, sessions without the master claim, other
options (`--force`, `--amend`, `--no-verify`, `-c`, ...), other refspecs and
subcommands, chained or nested commands, redirects, substitutions and wildcards,
a folder reached through a link, the home repository (also inside or around it,
in any letter case) and registered folders, a `.git` that is a file or link, and a
`GIT_DIR`, `GIT_CONFIG_GLOBAL` or similar variable in the environment. A wrong
value allows nothing and the refusal names it.

Sub-agents cannot change the list: their edits of any settings file name of the
kit or of `.claude/` are refused. Limits: a script an agent runs that writes a
settings file without naming it on the command line is not seen (as for `git`);
the user's global and system Git settings and the hooks path they set are not
read by this check; the repository is checked when the command is asked for, not
while it runs.

```
python3 -I session-master-kit/master.py git-gate open --for push --minutes 2
```

The defaults are `--for commit` and `--minutes 5`. Use a positive whole number
of minutes. With `--for both`, the first commit or push consumes the single
permit. Opening again replaces it. Only the same master claim can use it,
in a standalone command such as `git -C . push`. A permit covers `git commit`
with `-m`, `-F`, `-a`, `-q` and paths, and `git push` with `-q`, `-u`, a remote's
name and one branch or tag; `--force`, `+REF`, `--delete`, `--mirror`, `--amend`,
`--no-verify`, an address as the remote and every other option stay refused.
Reads, mismatches and compound
commands leave it intact. Consumption occurs before Git runs, even if Git fails.
The state directory's `git-gate.jsonl` records opening, use and expiry on the
next check, without command arguments. The gate cannot relax agent PATH guards,
other hook restrictions or another folder's policy. The hook reads a command line as
the shell does: a Git call in `$(...)`, backquotes, `sh -c` or behind `xargs` counts,
and a text that only contains the word does not. Git calls that a script or a program
makes need a separate review.

### Commands the user allows

The top-level list `guard_whitelist` in the settings file of the kit folder names
shell commands which the user allows the claimed master, as regular expressions
(default: none):

```json
"guard_whitelist": ["cd /srv/app && \\./publish\\.sh( --dry-run)?"]
```

- The whole command must fit an expression, from its first to its last character
  (spaces around it do not count). A part that fits allows nothing, so a second
  command behind `&&` or `;` is refused unless the expression names it. Escape
  dots and use absolute paths; `.*` lets anything through, also further commands.
- A command that fits passes the Git policy of the home and of added folders,
  `allowed_commands`, the work zone of the master and the wait for heavy runs.
- It does not open the master lock, the disk guard, a project folder that changes
  during the check, or a refusal of a plugin. Without a live master claim that
  can be read, the list allows nothing. File tools such as `Edit` are not covered.
- It never counts for agents, and agents cannot change it, as with
  `git_write_repos`.
- An entry that is no regular expression counts for nothing and the refusal names
  it; the other entries still count. A value that is no list allows nothing.

## Commit and push by the master

One setting per project, `git`, at the top level for home and in `projects.KEY` for
an added folder: `"read-only"` (no commits), `"deny"` or `"commit"`. Without the
setting there are no commits; any other value is reported and counts as
`"read-only"`. With `"commit"` direct `git add`, `commit` and `push` stay blocked
by the hook (at home the value switches the guard on). The claimed master uses:

```
python3 -I session-master-kit/master.py git-commit --task 12 --project extra --dry-run -- src docs/a.md
python3 -I session-master-kit/master.py git-commit --task 12 --project extra -- src docs/a.md
```

It commits exactly the changed, new and deleted files that the paths name (a folder
means the changed files in it; relative paths count from the project's folder) with
the message `T12: title of the task` or `--message TEXT`, then pushes the branch to
its upstream, never with force. The push uses the repository's `core.sshCommand`;
an inherited `GIT_SSH_COMMAND` or `GIT_SSH` overrides it. Git, its hooks and
`git_check` get no other `GIT_` variable of the caller (git and hooks keep the
configuration file and identity variables), and git runs without a terminal, so a
password question fails. Agents are refused; the hook blocks agent commands that
name the command or its module `git_commit`, but cannot block a name that a program
computes.

It stops before staging when: the setting is not `"commit"`; the task does not exist
or belongs to another project; no path is named; a path is outside the repository,
ignored or unchanged; the folder is not the top of its repository; the branch is not
`main` or has no upstream; a merge, rebase, cherry-pick or revert is in progress; a
change is staged that is not named; a named file is staged and changed again; a file is larger than 95 MB, has the name of a
login or key file (`.env`, `auth.json`, `*oauth*.json`, `*credentials*`, private
keys) or adds a line that looks like a private key, access token or cloud key; or
`git_check` fails. There is no option to pass a file that looks like a secret.

The staged contents are checked again before the commit, and the files and contents
of the commit are compared with them before the push. On a difference (a hook, a
late change) nothing is pushed; the commit is undone without touching the work tree,
or stays when that is not possible, and the message says which.

Commits that were not pushed before are listed; `--with-earlier` pushes them too,
also when the paths have nothing to commit; without it nothing is committed. A
refused push leaves the commit in the local repository, ends with an error and is
not retried. The command stages in a copy of the index and holds `.git/index.lock`
until the commit is made, so other programs cannot stage or commit in between. The
copy replaces the index only when the commit stands: after a failure or a kill the
index is as it was. The master
claim is checked again before staging and before the push. When git is ended (time
limit or kill), the message says that `.git/index.lock` may be left; the command
never deletes one that it did not make. A kill of the command itself leaves the lock
and a folder `.git/smk-index-*`; the next run stops and names the steps. When the
commit was not made, delete both and nothing else: the index is right and may hold
staged work. When it was made, the index holds the reverse of it: delete both, then
`git reset -q`, which brings the index to the last commit and changes no file.
`--dry-run` lists files, sizes, message and target and runs neither
git writes nor `git_check`.

For extra repositories, add `"repos": [{"path": "$LIBRARY", "git": "commit"}]` to
`projects.KEY` or the home settings. Each has its own Projects checkbox and the same
`git` choices (default `read-only`). Paths may start with `~` or `$NAME` (unset or
empty variables stop selection). Use `--repo NAME` with the unique final folder
name after resolving links. Paths then count from there and the project's
`git_check` is skipped. Direct Git access stays read-only. Projects shows allocated
disk space and uses the optional GitHub CLI (`gh`) to mark archived repositories
and disable commits to them. The server caches these details in memory for an hour.

Optional `git_check` (top level or `projects.KEY`), a list of words run without a
shell in the project folder before the repository is read, at most 10 minutes: an exit code other
than 0 stops the commit and shows the output. Use it where a push starts a release.

The dashboard panel **Projects** lists every configured project with its folder and
the date of its last commit. Its checkbox "SMK commits and pushes here" writes this
`git` value (`commit`, or `read-only` when cleared) into the settings file, after a
confirmation when switched on. `deny` is shown and not changed. Agents cannot use it.
A sub-agent's command that names the settings file and does more than read is
refused.

In a clone without old file contents (`git clone --filter=blob:none`), set
`git config light.history true` there: the command, its hooks and `git_check` then
download no missing content (Git 2.45.1 or later, else the command stops), and a git
call that needs one fails. When the last version of a changed file is missing and a
line looks like a secret, or git would change its line ends, the command stops and
names the command that loads this one version.

Runs wait for each other. Each one adds a line to `git-commit.jsonl` in the state
folder: time, task, project, commit, number of files and result.

A host's own deny rules (such as `permissions.deny` for `git commit*`) still block
direct git.

## Where agents may write

With the PreToolUse hook active, an agent (a sub-agent, or a process that `agent-run` or a launcher started) writes inside a project only below its `docs` and `tools` folders, the places of its `folders` setting and its code folders. Temporary files belong into the job's work folder or into [`.smk/tmp/`](#temporary-files-in-a-project). The master and other sessions without an agent are not checked, and neither are paths outside every project.

`write_folders` names the code folders and files, relative to the project, `*` and `?` allowed: at the top level for the home, in `projects.KEY` for an added project.

```json
{"write_folders": ["src", "tests", "README.md"], "projects": {"extra": {"folder": "../src", "write_folders": ["lib-*", "*.md"]}}}
```

Without the setting everything that already lies in the project's folder is allowed and only a new file or folder directly in it is refused. `["*"]` allows everything. A work copy below `.claude/worktrees/NAME` is checked like the project itself.

When the user asks for a file in another place, the claimed master allows it for a time (default 24 hours):

```
python3 -I session-master-kit/master.py write-allow notes/plan.md "the user asked for it" --project extra --hours 4
python3 -I session-master-kit/master.py write-allow                                  # list
python3 -I session-master-kit/master.py write-allow notes/plan.md --project extra --remove
```

The permit covers the path and everything below it. It is kept in the state folder and lifts no other rule: file locks, protected files and the ban on writing into another project stay. The hook checks the edit tools and, in shell commands, redirects and the operands of `cp`, `mv`, `mkdir`, `touch`, `rm`, `tee` and similar, also behind `if`, `do` or `nice`, in `$(...)` and in the text of `sh -c` and `eval`. Not seen are a path with a variable, a pattern or braces, a here-document that a shell reads, and files that a program writes by itself, such as `curl -o`, `tar`, `unzip`, `dd` or `git worktree`.

A wrong value of the home in `folders` or `write_folders` is named in a warning at every command and counts as not set.

### Temporary files in a project

`.smk/` in the top folder of a project is the only place for temporary files inside its repository. Each project has its own.

- `.smk/agents/<job>/`: the work folder of an agent job, its temporary files in `tmp/` below it (see [Work folders](#work-folders-in-smk)).
- `.smk/master/`: the master's own work files (home project only).
- `.smk/tmp/`: short files of kit commands, which each command deletes at its end. The kit writes the temporary file of a safe replacement here when it changes a file of the project, also during an installation and a merge.
- `.smk/db/`: databases of the kit: the code and document indexes of the project, in the coordination home also the embedding cache and the ledger database. Agents do not write there and do not remove or move a folder above it, and the clean-up leaves it alone.

The folder is made when the kit or an agent first writes there, with a `.gitignore` of its own that hides everything in it. An entry `.smk/` in the `.gitignore` of the project is still useful: it keeps the folder out of other tools that read only that file. Agents write into the `.smk/` of their own project, whatever `write_folders` says, and into no other one. Code and document search, work copies and the scans for changed files leave it out. Nothing in it is deleted by age; what goes at the end of a job is in [Work folders](#work-folders-in-smk). Kit code asks `smk.project.folders.project_temp(project)` and `database_folder(project, fallback)`. Temporary folders of the kit and the temporary files of `hook.sh` are made here too, and every agent process gets `TMPDIR`, `TMP` and `TEMP` = `.smk/agents/<job>/tmp` of the project of its job (`.smk/tmp/<short name>` where that path is too long for a Unix socket). A Unix socket path holds at most about 104 bytes, so a long project path leaves little room below `TMPDIR`.

### Ending processes

With the PreToolUse hook active, an agent cannot end processes by name or pattern: such a pattern also fits programs of the user. Refused are `pkill` and `killall`, `taskkill` with an image name or filter, `Stop-Process -Name`, and `kill` with ids that `pgrep`, `ps`, `pidof` or `lsof` gave, directly, through a variable or through `xargs` or a file that the same command line wrote. This holds for shell commands, also in `sh -c`, `ssh`, here-documents and behind `sudo` or `nice`, for the text of `python3 -c`, for `system("...")` in `awk`, `perl`, `ruby` and `node`, and for shell and Python scripts that the agent writes. A text that only mentions these commands is allowed. An agent keeps the id of what it starts (`P=$!`, later `kill "$P"`) or starts it in a process group of its own and ends that group. The master and other sessions are not checked. `"end_by_name_check": false` in the configuration switches the check off.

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

- **Copy.** `copy JOB` copies the source folder (`--source DIR`, config `copies.source`, default the project folder) as it is on disk into `--dest DIR`, config `copies.dir` (`{job}` is replaced by the job name) or `<state_dir>/copies/JOB/repo`. Left out: `.git`, `__pycache__`, `.DS_Store`, `.state` folders, `*.pyc`, `*.pyo`, symlinks, the state folder, the status folder of the source's own project (at its place below the root, not other folders of that name) and the config list `copies.ignore` (fnmatch on a name or a relative path). The registry `<state_dir>/copies.json` records folder, source and base id; `procs` prints the folder under the agent's row. Running `copy JOB` again reports the existing copy; a destination that exists but is not that registered copy is refused.
- **Agent status.** Register a relative `<status_dir>/JOB.md` (or the dated brief filename) with a registered copy, `AGENT_ROOT` or `agent-run --root DIR`. The registry records the absolute path in the copy for all readers. Explicit absolute project paths stay in the project. `agent-done` and `merge-copies` collect only the job's final report into the status folder of the job's project (without a registry entry: of the project that the copy was made from). A report that the registered path does not name stays in the copy with a warning and keeps the work folder. A handoff stays in the copy. If the project already has a different report, collection leaves it in place. Passing `--force` first saves the prior report beside it as `JOB.prev-HASH.md`. The first 12 hex digits of the old content's SHA-256 identify the saved copy.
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

### Patch hand-over of a job

For a job which delivers one patch of its own work folder.

| Command | What it does |
|---|---|
| `job-patch base JOB SOURCE` | Copies SOURCE (without `.git`, `.smk`, `.claude`, caches) to `base/` and `tree/` in the work folder of JOB and records a fingerprint of `base/` in the state folder. Refused when `base/` or `tree/` exists. |
| `job-patch make JOB [FILE.patch]` | Writes the patch (`-p1`, default `JOB.patch`) after checking that `base/` is as recorded, that the patch applies to it and that it gives `tree/`. A refusal leaves an existing patch file as it is. Binary files, changed symlinks and a changed executable bit cannot be carried; `unmerged.patch` (in any case) is a name of the kit. An agent runs `base` and `make` only for its own job, and a run which a newer one replaced runs neither. |
| `job-patch check JOB` | The same checks on what is there. |

`agent-done` and `merge-copies` refuse the job while `base/` differs from the fingerprint, or the patch of the last `make` is missing, empty, does not apply to `base/`, does not give `tree/` or is not the file that `make` checked. Only that patch counts and only those bytes are joined to the next version. A job closed with `--result bad|partial`, or whose status says `FAILED` or `BLOCKED`, joins nothing. Folders made by hand (`base/`, `tree/` and a `*.patch` file in the work folder) are refused too, as they have no fingerprint. After your own check `--force` goes on; `agent-done --result bad|partial` closes a job which did not deliver.

### Joining many patches

For jobs which deliver patch files. `agent-done` saves beside each patch `NAME.patch` of the job's work folder the folder `NAME.start/`: the content, before the patch, of every file it changes (taken from the job's copy or a folder of the work folder in which every hunk fits at its place).

| Command | What it does |
|---|---|
| `merge-patches TARGET PATCH...` | Hunks which fit are applied as before. Otherwise the change is merged three-way from the start version (markdown keeps both additions); the output names these files. Any conflict: nothing is written. Without a start version such a patch is refused. |
| `merge-patches ... --into NEWDIR` | Writes everything into a new copy of TARGET, conflicts with markers, for one joining agent. After the joiner's tests pass: `merge-memory learn NEWDIR RESULT`. |
| `merge-memory list \| show ID \| forget ID` | Remembered solutions, used by `merge-patches` and `merge-copies` only for exactly the same conflict and lines around it (`remembered ID file:line`). `--no-memory` switches them off; unused for 90 days they are dropped. |
| `merge-check TARGET PATCH...` | Lines the patches added which TARGET lacks and removed lines which are back. A report; also printed by `merge-patches`. |
| `next show \| add PATCH \| reset` | The next version: a private tree to which `agent-done` joins each patch. Running agents whose copy changed a joined code file get one message. Run `next reset` after an install (master only). No test is started. |

After a three-way merge Python and Java files are checked to parse, and a removed name which is still used is reported. Only tests find other breakage across files.

## Master lock, inbox and handover

- **Lock.** `claim NAME` writes `master.json` in the state dir with the host process, its start time and a fence token, so a reused PID needs a new fence. A process counts as "the same one" when PID and start-time token match; the token format differs per OS. `ps` runs with `TZ=UTC0 LC_TIME=C`, and a stored start time is compared as an epoch.
- **Restarted session.** A resumed session keeps its session id but runs in a new process, so its old lock counts as dead. `master.py session-hook` (SessionStart) or, without it, `master.py prompt-hook` (the next prompt) then takes the role back under the old name with a new fence token and adds one line `Master role: RECLAIMED`. Conditions, checked again under the guard lock: the owner process is proven dead, session id and provider are equal and not empty, the thread id (Codex) is the same, and the hook input does not come from a sub-agent. A live or unknown owner, another session id or an equal name alone change nothing. When another command elected a session in the meantime, the role stays there: run `claim NAME`. One of the two hooks must be configured.
- **Election.** When the old process is gone, `who --me NAME` elects the youngest host process whose working folder is in the project, one-off sessions included. Sessions are identified by their host process PID. Fallback when a shell was started outside the session: `$CLAUDE_SESSION_PID` (a live PID).
- **Restricted hosts.** When process visibility is denied, `who` prints `UNKNOWN` and exits 4. The kit keeps the existing lock. Retry `status` and `claim` with host process access. A session ID alone cannot grant ownership. Codex threads that share a root cannot use a sibling thread's lock. If the host provides no stable session PID and process-table access is denied, a takeover cannot claim master; a validated explicit PID is scoped to the one `q-add` / `t-add` call it belongs to. Never substitute the short-lived CLI process PID; test process discovery in the actual host.
- **Hook and fail-open.** `master.py hook` (PreToolUse) blocks `Edit` / `Write` of the protected files, Bash commands that write them (`>`, `sed -i`, `open(...,'w')`, `write`) and Bash commands that match `master_only_commands` (unless they contain `private_marker` or only read). It fails open: no lock, a dead master, an unreadable lock or any hook error means allowed. These calls are blocked (exit code 2):
  - in every home, a file tool (`Edit`, `Write`, `MultiEdit`, `NotebookEdit`) whose path is not valid Unicode; with registered projects also a Bash command with such text;
  - with registered projects, a file tool or a Bash command while the link of a project folder is changed during the check (the next call works);
  - with `SESSION_MASTER_PROJECT_ID` set, every call while the configured `projects` are not valid;
  - with `SESSION_MASTER_PROJECT_ID` set to another project than `home`, every call while a configuration file cannot be read or that project is not registered (also when no project is).
- **Inbox.** `post` writes `master-inbox.jsonl` in the state dir; the inbox survives master changes and crashes. `post --to B` and `inbox --for B` address one recipient.
- **Inbox recovery.** Post numbers stay stable across archives. `master-inbox.cursor` counts handled rows in the live file and `master-inbox.jsonl.offset` counts archived posts. Keep both with the inbox. Before compacting, the kit saves the cursor change, retained rows and archive append positions in `master-inbox.jsonl.pending`. The next session start, regular command or inbox access finishes the operation under the master guard. Leave the pending and staged files in place until recovery completes.
- **Handover.** The handover file is the first `protected_files` entry. Keep it short ([Slim handover](#slim-handover)). `claim` and `procs` print `HANDOVER STALE` and `HANDOVER TOO BIG`. A plugin can warn through the `handover_check` event. The generated per-provider takeover skills name `q-requests` and `improvements` only when `plugins/master_notes.py` is present at install time.
- **Session takeover skills.** `install` creates [handover-session-master](#handover-skill) for the providers selected by `takeover_skills`. See `session-master-kit/templates/skill-template.md`.

### SMK server

The dashboard process of a project is also its SMK server: the one writer of `master.py` commands. A write command (`t-add`, `q-reply`, `q-write`, plugin commands registered with `writes=True`, ...) sends its arguments and the caller's identity to `POST /api/v3/run`; the server runs one command at a time and returns its output and exit code. Two masters never write at once, and a retry with the same request id is never saved twice. Reads stay local and open the ledger database read-only.

- **Key.** `<state>/server.key` (mode 0600) authenticates `/api/v3`; `<state>/server.json` names the pid and port. A running server writes it again when it is missing. When several projects use one state folder, only the server of the folder's own project takes the record from another one; a server of another project never writes it again once it has seen one.
- **Retries.** A connection error, a timeout or a 5xx answer is tried up to 3 times within 5 s (pauses 0.2, 0.5, 1 s), every try with the same request id; a 4xx answer is never repeated.
- **Server down.** The client starts it (waits up to 5 s for it) and sends again with the same id. Still down: the write goes into `<state>/server-waiting/`, the client prints one `QUEUED:` line with the start log path and exits 75. The server runs the waiting writes in name order at its next start, before any new one; the failed ones make one inbox post.
- **Start log.** Every start attempt writes `<state>/server-start/YYYYMMDD-HHMMSS-PID.log` (last 20 kept). The first line is `RESULT ok: ...` or `RESULT failed: WHAT -- WHAT TO DO`, followed by each step with its duration: Python, kit, state folder (writable, free space), ledger (first damaged line), database check, port and its holder, master lock. A damaged database or a taken remembered port does not stop the start. `GET /api/v2/meta` reports the newest failed start after which none succeeded as `last_failed_start`.
- **Hooks.** The hook settings of every host run `sh "<kit>/hook.sh" NAME` (Windows without a POSIX shell: `hook.cmd NAME`) with a host timeout of 8 s. On Windows, `hook.cmd` passes stdin directly to `hook_client.py` without writing the environment to disk. On POSIX, `hook.sh` sends the hook input and its environment to `POST /api/v3/hook` with curl (3 tries, same request id, about 5 s in all); the key comes from `<state>/server.curl` (mode 0600), never from the command line. The server's hook process forks one child per call with the caller's environment, folder and process id. Without curl, a server or an answer (a call without a readable environment gets none) the launcher hands over to `hook_client.py` (Python 3.12+), which starts the server, tries again with the same id, and then:
  - a guard (`hook`, `write-gate`, `codex-patch`, `agent-brief`) runs here and keeps its check (it can still deny, exit 2);
  - a hook whose records are kept (`agent-hook`, `prompt-hook`, `post-hook`, `session-hook`, `event-hook`) waits in `<state>/server-waiting/` (only routing and system fields on Windows, environment without secret names elsewhere) and prints one line; the server runs it at its next start, and a running server also takes in waiting `agent-hook` and `event-hook` calls once a minute (the others would mark notices as given);
  - every other hook (status line, context lines) answers nothing.
  Every error is caught and written to `<state>/hook-errors.log` (`guard-local`, `queued`, `skipped`, `timeout`, `server-run`, `client-error`, `retry`); only a guard can fail the host. A repeat of the same call (same id, input and project) within 300 s is answered from memory (`X-SMK-Repeated: 1`) and does not run the hook twice.
- **In-process.** `SESSION_MASTER_SERVER=off` runs every command in-process (the kit's tests do this by default); the server's own children carry `SMK_SERVER_CHILD=1`.

### Services of the master

Some background programs belong to the master session, not to the shell that happened to start them: the dashboard, the kit's index watcher (when the `rag_index` plugin is on) and services that project plugins add with [`api.service`](PLUGINS.md). The task loop is listed too; it keeps its own start and stop rules.

- **Claim.** `claim` prints one line per service. A program started under a former master by the same kit version is adopted and goes on; one of another version, or one without a record, is stopped and started again from the new master session. A program this session already owns is left alone. A missing one is started. A program that cannot be confirmed, one stopped on purpose, one switched off in the configuration and a shared dashboard served by another project's master are left as they are. A failed start is reported; the claim still succeeds.
- **Compaction and resume.** After a compaction (SessionStart `compact`) or a resume, the same pass only verifies: live programs are left alone, and only a program that is not running is started.
- **Task loop.** Every minute the loop checks the services of the current master and starts a dead one again: at once, then after 5 and 30 minutes, at most three times an hour, each time with one inbox post. After that it reports once and stops trying. It does nothing during an install, for a stale fence or after a stop on purpose.
- **Owner and environment.** A service starts without the per-session variables of any provider (session ids, process ids, messaging sockets and tokens) and without the `SESSION_MASTER_PROJECT_ID` of an agent, so it serves every registered project; the provider registry lists the provider variables. It carries its owner (session name, fence, process) in `SESSION_MASTER_SERVICE_OWNER`, and a dashboard keeps it through a self-restart. `procs` and `status-all` show each service with its pid and owner.
- **Stop on purpose.** `kit_cli.py dashboard --stop` and `index-watch.py stop` mark the program as stopped; claim and the loop leave it stopped until it is started by hand. `"services": {"dashboard": {"enabled": false}}` (or `"dashboard": false`) in the configuration switches a service off; `SESSION_MASTER_NO_SERVICES=1` switches off all of them.
- **Closing the tab.** Services are detached from the terminal; closing the master tab never stops them. The next claim takes them over.
- **Leftovers.** The agent watchdog reports once when a program still runs from the work folder of a finished agent (its command line names the folder). A process in the tree of a running launcher or worker of an agent that has not finished is not a leftover, whatever folder it names. It stops nothing.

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

### Job queue for several machines

A command that needs a machine (a test pack, a benchmark, a build) is added to one queue. A service starts it on the first
machine that may run it and has room, so nobody waits in a loop of their own. The queue is shared by every project of the user, also by one with its own state folder: it lies in `machine/queue` in the folder of
the default state folders (`SESSION_MASTER_STATE_ROOT`). Only a state folder named by `SESSION_MASTER_DIR` (or a provider alias) in a
temporary folder or an agent's work folder, without `SESSION_MASTER_STATE_ROOT`, has a queue of its own. `queue status` and the
service log name another queue folder that still holds waiting or running jobs. `queue stop` and a starting service also end the
service of an earlier version on the queue folder of the own state folder or of a folder below the default state folders; the starting
service takes its waiting jobs over (not those of a paused queue, and not running jobs).

**Emergency stop.** Run `sh session-master-kit/emergency.sh stop`, then `check` and `resume` with the same script (Windows uses `session-master-kit\emergency.cmd`). Waiting jobs stay held. The queue ends active programs and their declared work, then settles the jobs after resume. It keeps results and fetches outputs of jobs that finished on their own before cancellation. Containers left by those jobs are removed after resume. A hook request that arrives after server shutdown waits for the server to resume.
The script accepts an absolute path from any directory. Without Python, `stop` sets the marker and leaves confirmation open. Creating the empty file `.smk/noservices` in the installation home also requests a stop. Run `stop` to confirm it. Keep the marker until recovery succeeds.
Inspect `.smk/emergency/report.json` and resolve every red check. For a quiet takeover, use `/handover-session-master-emergency` in hosts that support skill slash commands. In Aider, use `/read .aider/handover-session-master-emergency.md`. For Ollama, have its host load `.agents/skills/handover-session-master-emergency/SKILL.md`.
On Windows, use `py -3 -I session-master-kit/master.py` in place of `master.py` below. If `py` is unavailable, use `python` in place of `py -3`.
In a terminal, use `master.py q-add --title "TITLE" "QUESTION"` or `master.py q-answer N --revision R -- ANSWER` and verify the saved ID. Chat alone leaves answers unsaved. After resume, claim the session. Review held jobs and release waiting jobs with `master.py queue release ID`. Use `master.py queue retry ID` only for a job that has ended. To continue an interrupted agent, prepare its successor with `master.py brief JOB --continue`, then use `master.py agent-run JOB BRIEF_FILE --provider P` with the generated brief and its provider.
For one service use `master.py services stop NAME` and `master.py services start NAME`. Plugin services must keep their launch environment, publish their PID, provide a verified stop callback and call `smk.base.suspension.ready()` before work. Check `suspension.active()` before each dispatch and at least once per second. Hosts without tool hooks require manual control of external work. See [manual emergency cleanup](EMERGENCY.md).
If you give up a silent job and retry it before stopping, check the first run on its machine yourself because the retry replaces its queue record.
Keep the machine's `containers` setting until declared work ends or the stop can miss a running container.
After resume, the queue restarts evicted jobs and failed jobs with retries left as usual.
If only some outputs were installed, automatic retries skip those files unless the queue service restarts, in which case it may overwrite them.
If restarting a machine empties its work folder, uncollected results are lost and the queue retries the job under its usual rules for lost runs.
Wait for resume to finish before issuing another stop.
Files the queue cannot delete stay in the run folder.

**Set up.** List the machines under `machine.runners` in the project's configuration ([example](examples/queue-settings.json)):

| Key | Meaning |
|---|---|
| `name`, `label` | Id used by the commands, and the name shown to people |
| `local: true` or `ssh: [...]` | This computer, or the argument list of an `ssh` call (options and jump host included). Log-in must work without a question; the machine runs Linux or macOS and has Python 3.8 or newer. A Windows machine is refused: a running job cannot be told from an ended one there |
| `tags` | Free words a job can ask for (`docker`, `screen`, ...); `linux` or `macos` is added by itself |
| `slots`, `cpus` | Jobs at once (1) and processors (those the machine reports) |
| `max_load`, `min_mem_gb`, `min_disk_gb`, `needs_power` | No start above this load (the processor count) or below this free memory (1) and disk (5), or on battery |
| `cache_gb` | Size of the file cache in `work` (a quarter of its disk) |
| `work` | Folder for copies and runs (`~/.cache/smk-queue`; `local`: in the queue's own folder). Two machines may share one |
| `order` | Lower is tried first |
| `last_resort`, `last_resort_minutes` | Used only when every other machine that may run the job is offline or paused, or after the job waited that many minutes |
| `only_kinds`, `never_kinds` | Which `--kind` of job the machine takes |
| `containers` | `docker` or `podman`: containers whose name starts with the job's `$SMK_QUEUE_NAME` are removed after it |
| `env` | Extra environment for the jobs; names that look like secrets are dropped |

Then `master.py queue test NAME` for each machine. `claim` starts the service with the other services; `queue start` and
`queue stop` do it by hand.

**Add a job.**

```
master.py queue add [--title T] [--task N] [--agent JOB] [--kind K] [--needs TAG,..] [--prefer M,..] [--only M,..] [--why-only TEXT] [--not M,..]
                    [--cpus N|--alone] [--mem GB] [--background | --why-main TEXT] [--disk light|heavy] [--repeatable] [--key NAME]
                    [--minutes N] [--priority N] [--after ID,..] [--tree DIR] [--out PATH,..] [--retries N] [--wait] -- COMMAND...
```

The number comes back at once. `--tree` copies a folder, as it is when the job starts, into a new private folder on the machine
(only changed files travel; `.git`, `__pycache__`, `.state` and `.smk` stay behind); `--out` brings files of that folder back.
Without `--tree` a local job runs in the current folder. `--wait` passes on the output and ends with the job's exit code: run it
in the background to be told at the end. While it waits the client is a small process (`queue_waiter.py`, about 6 MB; not on Windows),
which reads only the job's log and its end note `logs/ID.end`. Also `queue status [--json]`, `show`, `log`, `wait`, `cancel`, `retry`, `first`,
`pause [MACHINE]`, `resume [MACHINE]`, `machines`.

A program that queued a job only to hold room for work it runs itself ends it with `queue finish ID CODE`: the job is shown
as done (CODE 0) or failed with that exit code, not as cancelled. A job that was cancelled before stays cancelled. A job whose command begins with `env QUEUE_HOLD=1` is such a reservation (two equal ones are two jobs, never merged): released with a non-zero code it ends as done and keeps the code, and at its time limit it ends as cancelled (the reservation expired), not as failed.
Such a program names what does the work with `queue works ID NAME`: a container (that name, or names which start with it and
`-` or `_`) or `pgid:N`, a process group of the machine of the job. The machine metrics read it and report a quiet job from its
use; a held place without a name, or whose name is not there, is not checked.

What was named is also ended by the queue when the attempt is evicted, cancelled, timed out or lost: a process group with everything
its processes started, or the containers (needs `containers` of the machine). Work on another machine of the list is named as
`queue works ID MACHINE/NAME`; any job which has not ended may do that. Work which was not named goes on. What a later attempt or
another job started under the same name stays: a container made after the end of the attempt, or since the start of a running job that
has named it, a group which a running job has named, and a group whose processes all began after the declaration and were not seen in
it before. An ended job stays in the list until each machine has ended its work, at most 30 days. What a machine cannot end within a
day after the attempt is told to the master.

A reservation whose waiting processes (`queue wait`, `add --wait`) have all ended gives its place back within a minute. The process is
known by its number and start time; one on another computer or process namespace which shares the queue folder, by the file it
touches. A reservation nobody waited for, or which was retried and nobody waits for again, keeps its time limit.

**Rules.**

- Highest `--priority` first, then first come. A machine with room starts the next job that fits it. `--mem` and
  `--cpus` reserve room.
- A job which must have a machine alone, for example a measurement, is added with `--alone` (`--cpus all` means the same). It
  takes all processors of the machine it gets; with `--cpus N` only a machine with N processors or more. `--cpus N` without
  `--alone` is a guess, corrected by measured use, and lets others in where processors are left. A main job which takes all
  processors of a machine starts only when no other job, background jobs included, runs there, and nothing starts beside it.
- The line of waiting jobs goes by priority (`queue first`), then main before background jobs, then those past
  `wait_bound_minutes`, oldest first, then the order in which they came (`queue move`).
- Once such a job is first in line for a machine (no job ahead of it waits for that machine), the machine starts no job behind
  it until it has run, and `queue status` says that the machine runs empty for it. Jobs ahead of it start in free places as
  if it were not there. A short job fills the gap only when it is over,
  by its `--minutes` and by its earlier runs, before the last running job ends by its `--minutes`. A job which may run on several
  machines holds one. A job that is cancelled, held (`queue hold`) or waits `--after` another holds none, nor does a paused
  machine.
- Jobs which arrive later are behind it in that line, unless a person puts them first (`queue first`, or a higher
  `--priority`). Nothing bounds how long jobs put first can keep it waiting: while they keep coming it may not start.
  `queue first ID` on the waiting job puts it ahead of them again.
- Behind other jobs in line, one machine at a time drains for such a job, only while runs stand before it there: after `starve_minutes` (10) while fewer
  than `drain_when_waiting` (8; 0: any number) jobs wait, else after 90 minutes.
- A job passes a drained machine when it is over before the running jobs there end. Until the waiting job has waited
  `wait_bound_minutes` it also passes when its run time is unknown, the end of the running jobs is unknown, or the machine
  is under half used; a background job passes then only when the end is unknown. Where a place held for outside work has no
  known end, a job also passes when it is over within `held_wait_minutes` (10), or has waited that long behind the kept room.
- A job that no machine may ever run is refused when it is added. `--after` waits for success; a failed one cancels the follower. An agent job which counts as failed only because its post to the master is not read yet is a failed one here: read the post before adding a `--after` follower. `--when` conditions recover once it is read.
- A job has a time limit (`--minutes`, 60). At the end, at a cancel and at the limit, its whole process group is ended.
- A job with a confirmed start whose machine stops answering for `lost_after` seconds (120), or is taken out of the machine
  list, stays with that machine until it answers, or until the job's time limit plus `lost_after` has passed; then it waits
  again, and a reservation ends as expired. A cancel meanwhile waits for the same; `queue cancel ID --give-up` does not wait.
  Exceptions: a `--repeatable` job waits again at once (at most `lost_max`, 3, times), a `--repeatable` reservation only when
  every process waiting for it (`--wait`) has ended. A run left behind is ended when the machine answers again.
  A job counts as done only with the exit code 0 that the machine itself recorded. Jobs survive a restart of the service.
- A start without an answer may have worked: the job stays with that machine (`copying`) until the machine says what became of
  it, and never starts on a second one by itself. A cancel holds also when the machine or the connection fails right after it.
  A job cancelled in this state ends, and can be retried, only when the machine has answered; `queue cancel ID --give-up` ends
  it at once, and if the start had reached the machine, a retry can then run the job a second time.
- A job's environment is that of the machine without keys, tokens and passwords. Of the caller's environment only the marks
  of a started agent travel: `master.py` refuses the master's commands in its jobs too.
- Only the folders and containers of the queue's own runs are removed. Logs are cut at `log_mb` (5) and, with the finished
  jobs, dropped after `keep_days` (7).
- A failed job that nobody waits for, or a background job evicted while running alone, is posted into its master's inbox.
- A word of a command longer than 3000 bytes is kept once in `blobs/` beside the queue file, named by its content; the job
  names it. A file no job names is removed an hour after its last use.
- Timing values go under `machine.queue`: `interval` (seconds between looks, 12) and the names above.

**Why a job waits.** `queue show ID`, `queue status` and the panel name the reason and the time spent on each: no free place,
processors, memory, load or pressure, disk, `--only` / `--not` while another machine had room, room kept for another job,
another job goes first, paused, not reachable, waits for another job.

**Limits.** A Linux machine reports processor, disk and memory pressure (the share of the last 10 seconds in which some task
waited). Processor pressure of `max_pressure` (50) or more closes the machine; its load average is then not used, because it
also counts programs that wait for a disk. Set `"pressure": false` on a machine to keep `max_load`. A job added with
`--disk heavy` also waits while disk pressure is `max_disk_pressure` (40) or more.

**Which machine, which order.** Every successful run records its time, its copy time and what it used: processor seconds, peak
memory, bytes read and written (a container job writes the lines of its cgroup to `.smk-usage` in its folder; else the process
times count). The last 5 runs of a command of a project replace `--cpus`, raise `--mem` when the measured peak is higher (`--mem` is the least a job is planned with) and predict the run on each machine; a
machine never used for it is predicted from the machines' measures (processor speed and synced writes, taken weekly while the
queue has nothing there). A job goes where it ends first and, among machines within 10 %, where it fits the free share best (`best_fit`, off by default: set it to 1 once the run records hold measured memory and disk weights). With `"in_order": 1` in `machine.queue` the order of the list decides instead: a job takes the first machine that can take it now (one it prefers before it), never waits for a later one to end sooner, and no last-resort machine is taken for being quicker; the record names the skipped machines. A check expected to end in less than 5 minutes on every machine it may use, without heavy disk work, still goes where it ends first. Off by default.
A measured memory peak limits what shares a machine; a job alone on a machine is judged by its `--mem`. Where the free memory cannot be read, a job with `--mem` above 0 does not start.
**Grooming.** On every change and at least every 30 seconds all waiting jobs are planned over all machines together: the longest
first to the machine where it ends first, with up to 6 jobs every order, then single moves, for at most `search_ms`. The plan
with the least time beyond `wait_bound_minutes` wins, then the least time in which a machine runs nothing while a job it may run
waits (steps of 90 seconds), then the lowest slowdown. A job does not wait for a busy machine when another has room for it.
Priority and `--after` are always kept, and past `wait_bound_minutes` (60) the oldest job goes first, also when another order
would leave less idle time. A run time comes from the last runs of the same command, else of the same title (a job with
`--key` has no title entry), else of the same `--kind`, else from `--minutes`.

**Machine selection.** `--only` restricts the job to the named machines, `--not` excludes machines, and `--needs` requires
the named tags. `--why-only` records an optional reason. `--prefer` names machines the plan may leave. The job's record
(`moved`) and the panel say "moved from X to Y, why". A running job is never moved; a job that waits again prefers the machine that has its files,
unless the gain elsewhere exceeds the copy. A `last_resort` machine also
takes a measured job that is short or writes much, when it would end in under half the time and its load is low.

**Disk.** A folder of `--tree` is sent only when what is missing there plus the job's own copy leaves `min_disk_gb` free;
else the job waits for another machine that may run it (this one is asked again after 10 minutes) or fails when there is none. A machine below `min_disk_gb`
gets the least recently used cached files removed, and the master one line. Before every start the file cache is brought down to
`cache_gb`, the least recently used files first; files of a copy under way and files used in the last 10 minutes stay.

**Background jobs.** `--background` marks a job which is not sensitive to timing. On a machine with cgroup v2 it takes no
place and no processors (at most `background` of them, 2, bounded by memory and disk), gets the lowest processor weight (the
queue sets `SMK_QUEUE_CLASS=background` and `SMK_QUEUE_MEM_GB` for a script that starts its own container) and is ended, the
youngest first, when memory runs below `min_mem_gb`. It then waits again and keeps its queue age. After three evictions its
next run has the machine to itself. If that run is evicted, the job fails. The watch ends only the processes of the run
and containers named after it. Elsewhere it is a main job. A main job
counts on the memory that the processes of background jobs hold now, not on what they asked for. Before going back to 15.6.0,
let the queue run empty: it runs waiting background jobs as main jobs and does not put ended ones back.

Background jobs of the same priority: first those which waited `wait_bound_minutes`, the oldest first; then the job whose
`--agent` has the fewest jobs running, of equals the oldest (`fair_agents` 0: only the oldest). While an overdue one waits for
memory that running jobs hold, no younger background job starts on that machine; this holds for one machine at a time.

**Main jobs and their reason.** A job without `--background` is a main job. A job of kind `test` is refused unless it has
`--background` or `--why-main TEXT`, why it cannot run in the background, with 15 letters or more. `"queue": {"require_why_main": [..]}`
names the kinds that need a reason (`true`, the default: `test`; `false`: none). Jobs of other kinds and agent jobs need none; a
reason they give is kept too. `queue show` and the Queue panel name the reason, `queue status` names it for a job that has not ended
and counts the main jobs of the last 24 hours with their three most frequent reasons.

**Repeats.** The same command, folder and options from the same `--agent` while it waits is one job, and one `cancel` of it
leaves it for the other caller. With other options the newer job replaces the waiting one, in its place; a job with another
`--only`, `--not` or `--needs` (without `--tree`: another folder) is a job of its own. `--repeatable` returns an earlier `--repeatable`
job when the same command passed on the same files (not with `--out`), on a machine that may run the new one, after what `--after` names.

**Kept place** (off). With `keep_minutes`, the room of a finished job stays for the same agent's next test (at most 2 in a row,
30 minutes); shorter jobs of others may use it meanwhile.

**Machine metrics.** While the queue service runs, each machine is read about every 15 seconds over the connection the queue holds; nothing is installed there. Linux reads `/proc` and `/sys`, macOS the Mach processor times, `vm_stat`, `netstat` and `ioreg`. A value that a system does not give is shown as not measured (macOS: disk wait, pressure and disk busy time). macOS gives no counters per job, so hanging jobs are not watched there; `queue status` says so. The samples lie in `machine/metrics.sqlite` beside the queue's folder (a queue folder reached through a link keeps it beside the real folder; `SMK_METRICS_DB` names another file): single ones for 2 days, averages of 5 minutes for 60 days.

A finding is posted into the master's inbox once, and again only after it ended and came back: processors under 20 % busy for 5 minutes while jobs wait that could run there; disk pressure above 40 % for 5 minutes with processors under 30 % busy; a disk that takes more than 50 ms per operation and is more than 50 % busy for 5 minutes while processors are under 30 % busy; a running job with next to no processor and disk use for 5 minutes (counted over its process group, their descendants and its containers); less than 1 GB of memory free or 90 % of swap used (not on macOS, whose swap grows as needed); no answer for 2 minutes; over 85 °C or slowed down.

The panel "Machines and queue" shows per machine the shares of processors, disk wait and memory, operations and KB per second of each disk (read and write apart), the jobs that ran, the processor hours used today, and the idle processor hours while jobs waited in the last 24 hours. With `"page": true` the dashboard server answers `GET /metrics` in the Prometheus text format, for Prometheus and Grafana on this computer.

Settings in `machine.metrics`: `enabled` (true), `every` (15 seconds), `tell` (true), `page` (false), `raw_days`, `keep_days`, `idle_busy`, `idle_minutes`, `disk_wait`, `disk_busy`, `disk_minutes`, `slow_disk_ms`, `slow_disk_busy`, `hang_minutes`, `hang_cpus`, `hang_bytes_s`, `min_mem_gb`, `max_swap`, `memory_minutes`, `max_temp`, `unreachable_minutes`.

### Start queue for agent jobs

The master hands in agent jobs with their conditions; the service of the job queue starts each one on this computer when its
conditions hold and there is room. Off by default. Switch it on in the project's configuration, then `queue start`:

```json
"machine": {"agents": {"enabled": true, "max": 8}}
```

| Command (master only) | Meaning |
|---|---|
| `queue agent JOB BRIEF --task N [--when LIST] [--provider P,..] [--kind K] [--model M] [--model-reason T] [--context-limit N] [--effort E] [--limit MIN] [--follow-up] [--priority N] [--base DIR] [--expect PATH,..]` | An agent job. The brief is checked now and must not change until the start. The launcher gets a read-only copy of the approved brief (`briefs/N/` of the queue folder), so later edits do not reach that run. Several providers: the first one with quota is taken. `--base DIR` remembers the state of a folder: a job whose base changed waits for a release. `--expect` names files of the brief that an earlier job will write |
| `queue next "TEXT" --when LIST [--task N]` | A reminder: the text comes into the master's inbox once, when the conditions hold |
| `queue status --agents` | Every waiting job and reminder, in order, with the reason why it waits |
| `queue move ID up\|down\|top\|before ID`, `queue first ID` | Another place in the order |
| `queue hold ID\|agents`, `queue release ID...\|all` | Hold one job (a command job too) or all agent jobs; let them start again. A held command job keeps no room and gets its place back |
| `queue cancel ID`, `queue retry ID` | Remove a waiting job, end a running one (an agent job: the launcher which the queue started is ended while it runs in the foreground; after it has ended or detached, only a process of the run with the run id of that start, matching process id and start time, else end the agent by hand; a launcher of the settings has such a run id only when it takes over `SMK_QUEUE_RUN_ID`); start it again. No retry of an agent job whose agent runs or finished well |

`--when` is a comma separated list, and all of it must hold: `T5` (task done), `Q8` (answered), `Q8=a` (answered with choice a and
nothing else; an approval question starts nothing without its approval, also as a bare `Q8`), `agent JOB` (exit code 0, a standalone `STATUS: DONE` line, no open question and all posts to the master read), `job N` (a job of the queue), `date ISO`,
`version X.Y.Z` (installed), `file PATH`, `patch FILE in DIR` (the patch is in that folder).
An agent that exits 0 with a nonempty report but no standalone `STATUS: DONE` ends with a note. The queue and dashboard count it separately as `reported`.
A job waiting on `--when "agent JOB"` shows the missing line as its reason and waits until the line appears in the current run's `report.md`, `final.md` or status file.
Each written report still needs `QUESTIONS: none`. An open question in any of the three files holds the job until decided. A handoff, nonzero exit or missing report still prevents success.
An agent job which ended with `STATUS: DONE` while a post of it to the master is unread is shown as failed with that reason; once
the master has read the posts (`ack`) it counts as done and its followers start. `queue release ID` of a follower accepts the
unread posts for this run at once.

**Room.** Before each start the load, the free memory, the free disk and the number of running agents are read. An agent that
started a short time ago does not show in the load yet, so a share is added for it. A value that cannot be read counts as "no
room"; after 10 minutes the master is told. The keys of `machine.agents`:

| Key | Default | Meaning |
|---|---|---|
| `max` | 8 | Agents at the same time, those started by hand included |
| `max_load`, `min_free_mem_pct`, `min_disk_gb` | `tooling.max_load`, 35, 10 | No start above this load or below this free memory and disk |
| `gap_seconds` | 90 | Time between two starts |
| `settle_seconds`, `load_per_agent`, `mem_per_agent_gb` | 300, 2, 0.5 | The share added for each agent younger than this |
| `min_quota_pct` | 10 | A provider with less left is passed over |
| `launchers` | {} | Another start command per provider, as an argument list: `{"claude": ["tools/start.sh"]}`. It gets the options, JOB and BRIEF, must know `--check` (checks only; exit 0, 2 refused, 4 no quota now), and must keep its process id (`exec`). At the start (not at `--check`) it gets `SMK_QUEUE_RUN_ID`: a launcher that registers its first run under this run id, and removes the variable from the environment of the agent, lets `queue cancel` end the run also after it has detached; `agent-run` does both, so a wrapper that ends in `agent-run` needs nothing. Without it, such a run is ended by hand. Default: `agent-run` |

**Rules.**

- Only the live master hands in, moves, holds and releases; the user can move, hold by hand and remove on the dashboard. A new
  master releases the jobs of the one before (`queue release all`); `claim` says how many wait. When the same master name claims
  again within 30 minutes of its last sign of life, the jobs which were free stay free. Otherwise `claim` prints one
  `queue release ID...` command for the jobs it holds.
- One agent job is started at most once. The start is written down before the launcher runs; a start with an unknown end is told
  to the master and never repeated by itself. One exception, once per job: a run which a signal ended or which left no result,
  without a `STATUS:` end line and without `queue cancel`, is put back and the master is told.
- When an agent fails, asks or is ended, only the jobs that wait for it stay; the listener names them. The others go on.
- A held job says why. A changed brief, a missing file or a changed base needs `queue release ID`; `release all` leaves them held.
- An agent runs without the time limit and the clean-up of other jobs: a restart of the service or the end of its watcher does
  not end it.

### Finish a job (`finish`)

After installing the patch of a finished agent (`merge-patches`), `master.py finish JOB --patch FILE` (master only, macOS and Linux) runs the project's steps, then `agent-done` and, with `--result TEXT`, `t-done` for the job's tasks. It stops at the first problem. It changes no project file itself; the steps are commands of the project and may, and closing the job and its tasks writes the ledger.

Before each step and each closing command it checks:

- the last two lines of the status file are exactly `STATUS: DONE` and `QUESTIONS: ...`;
- every change of the patch is in the project folder, at the lines and with the file modes the patch names;
- the agent's run, its tasks, its project folder and the steps, read again from the settings file, are those of the start. `t-done` checks run and tasks once more under the ledger lock.

A run that stopped at a problem can be started again: it begins with the first step, so steps must be safe to repeat. A run that was cut off (killed, interrupted, power loss) is never repeated by itself: it leaves the file `finish.mark` in the state folder, and `finish` refuses, with the last step and the command that removes the mark, until it is removed by hand. The same refusal meets a second `finish` beside a running one.

What `finish` does not do:

- It does not look for programs that are still running, neither of a cut-off run nor of a step that moved a program out of its process group. Look yourself before removing the mark.
- It does not search for a change. When another change moved the lines of the patch, or a hunk without context is not at the start or end of the file, it refuses: close such a job by hand. A binary file that the patch only mentions (`Binary files ... differ`) is not checked.
- It does not notice other edits of the patched files.

Only the home's settings define the steps: `finish_steps` for the home, `projects.KEY.finish_steps` for an added project; a sub-agent cannot change them. A step has a `name`, a `command` (a list of words, no shell, run in the project's folder) and optionally `seconds` (time limit, default 600). A condition, such as a load limit, is a step that fails. The output of a run (at most 50 MB) is in `finish-JOB.log` of the state folder and is removed after a good run.

## Context limits and compaction

Every provider has one hard context limit for the master session, one for sub-agents, one for deep research and one for reviews. Each is valid for all models of the provider, so a new model version needs no new setting. There are no soft limits and no limits per model. At the hard limit the master can compact instead of handing over to a new session. The kit's own session statistics can recommend other values. Code: `smk/providers/limits.py` (`role_limit()`), `context_tuning.py`; hook: `main-context-hook.py`. Without `main_context.auto_compact` the hard limit keeps the new-session banner.

### Role limits

| Role | Key in `provider_rules.<provider>` | Default |
|---|---|---|
| Master session | `master_context` | 150000 |
| Sub-agent | `agent_context` | 150000 |
| Sub-agent on deep research | `research_context` | `max` (model window - 34000) |
| Review agent | `review_context`, or `context_cap.review` in the configuration file | `max` (the largest window the model can have, also above the default window) |

The defaults in this table apply where nothing is saved or configured. A first install saves its own values for some providers ([First install](#providers)).

**Review.** Context limit of review agents. A coding agent that overruns its context goes on from its brief and the changed files; a reviewer loses what it has read, even when the context is compacted, and the review misses faults without showing it. Keep this at max. `--context-limit` of a job wins; a smaller one needs `--context-reason`. Design: "Context overrun: coding and reviews" in `ARCHITECTURE.md`.

    "provider_rules": {"claude": {"master_context": 150000, "agent_context": 150000, "research_context": "max", "review_context": "max"}}

Priority, highest first:

1. The environment: `MAIN_CONTEXT_HARD` (master), `CONTEXT_CAP_TOKENS` (sub-agents).
2. The limit of the job (`--context-limit`, sub-agents only).
3. `provider_rules.<provider>` (configuration file or dashboard).
4. `main_context.hard` (master) or `context_cap.tokens` (sub-agents), `by_provider.<provider>` first.
5. The default.

A master or sub-agent limit must be from 20,000 tokens to the largest model window of the provider. A value outside is refused when it is saved; one already saved or configured is not used, and `claim`, `context-tune` and the dashboard start name it. The model's known context window caps every value except the environment at window - 34000. `context-tune` names a capped value, for example `set to 272,000, the window of MODEL allows 238,000`, and lists keys that are set but no longer read (`main_context.soft`, `main_context.by_model`, `context_cap.by_model`, `context_cap.max_agent_tokens`, `precompact_guard.soft`, `context_tuning.soft_ratio`, `master_soft`).

The host compacts 34000 tokens above the kit's limit, so the kit's reminder comes first:

| Host | Master session | Sub-agent started by `agent-run` |
|---|---|---|
| Claude Code | top-level `autoCompactWindow` = limit + 34000 (`context-tune --apply-host`) | `claude --autocompact` |
| Codex | `model_auto_compact_token_limit` in `config.toml` | `codex -c model_auto_compact_token_limit=` |
| Antigravity | no setting | no setting per run |

Other hosts have no setting the kit can write. A sub-agent started with the host's own agent tool uses the compaction point of its session.

### Limits per check

`main-context-hook.py` (UserPromptSubmit) checks the master's context on every user message. Below the hard limit it prints nothing about the context. At the limit it asks to end every output with `TIME FOR NEW SESSION!` and hand over. Where the session compacts (auto compaction enabled, or a native compaction window set in the host's project settings, such as Claude Code `autoCompactWindow`), the line asks to keep the handover current instead and never for a new session. With a native window it names its compaction point (the window minus the provider's margin, Claude about 33.5k); the host reads the window when a session starts, so when this session's last automatic compaction came more than 10k from that point, the line says so and expects that value until a new session. Sub-agents are skipped. Dry run: `main-context-hook.py --check TRANSCRIPT`.

Self-compaction: the switch "Self-compaction" in the dashboard's Context window panel (default on) lets the master session compact itself. A saved `false` (the unticked switch, or `general_settings.self_compaction` in the configuration) keeps it off, and so does a `general-settings.json` that exists but cannot be read. It is supported for Claude Code, Codex, OpenCode and Copilot CLI; where a session cannot be compacted the switch is greyed out with the reason. What each provider needs is in `session-master-kit/templates/smk-self-compact/README.md`; Antigravity (Gemini) cannot be compacted by a program. The installer copies a Claude Code mod to `.claude/skills/compact-on-request/`: an answer ending with the line `[[compact now]]` compacts the session and then sends one prompt to go on. Claude Code counts as supported only where the mod is there (its `plugin.json`, `hooks/hooks.json` and `hooks/register.ts`). With the switch on, the session holding the master claim gets one hint in its hook context when it crosses 93 % of its hard limit, or 20,000 tokens below the limit where that comes first (not below 100,000 tokens), armed again after a compaction. The hint and the hard-limit reminder ask first to move everything worth keeping that stands only in the conversation into the docs, then to rewrite the handover, then to end with the marker. Its hard-limit reminder then names the marker line and asks you for nothing, in both `auto_compact` modes. `master.py self-compaction` prints `on` or `off`.

The other three use the same marker line, setting and 100,000-token minimum; each request gets one call and at most one nudge, a failed call is one line in `<state>/self-compact.log`, and the compaction history holds it with the kind `self`.
- **Codex:** the Stop hook (`stop-hook`) starts `master.py self-compact`, which calls `thread/compact/start` once the turn has ended. The session must run through the shared daemon (`codex app-server daemon start` before the session, default socket below `$CODEX_HOME`); for `codex --remote ADDR` set `CODEX_APP_SERVER=ws://HOST:PORT` in the environment of that app server. Not reachable otherwise (also on Windows without the variable).
- **OpenCode:** the plugin `.opencode/plugins/smk-self-compact/` (installed with the handover skill) starts `master.py self-compact` after each answer. The session must run on the background service (`service.json`); only a session of this project's folder or below it is compacted.
- **Copilot CLI:** the extension `.github/extensions/smk-self-compact/` (installed with the handover skill) makes the call. It needs experimental features (`/settings experimental on`), enabled extensions, folder trust and approval to launch. It checks the master’s notes before asking the host to compact. Keep the session open in interactive or ACP mode. A one-shot prompt can exit before the extension finishes.

After a call that failed, the hard-limit reminder of that session names `/compact` again until a self-compaction works.

Safety-net compaction (Claude Code only): a conversation that is not used for an hour drops out of the prompt cache and is then written again at twice the input price, so the mod compacts a quiet master session while it is still cached. All of these must hold: the session holds the master claim; no model request of the main session for 50 minutes, which is 10 minutes before the cache ends (60 minus the set minutes: 40 minutes would give 20) (scheduled prompts and finished background commands count as requests, sub-agents do not) and no turn running; a cache lifetime of one hour, measured from the usage of the answers (the configured lifetime only when the answers name none); at least 150,000 tokens of context. It compacts once, sends no prompt afterwards, and background commands, listeners and scheduled prompts stay. A turn that starts at the same moment wins. A compaction refused by a PreCompact hook is tried once more before minute 58, or after the longer quiet time when the setting was raised meanwhile. A queued compaction that arrives after minute 58 is refused once, with that reason. A computer that wakes after the hour only notes it. It is off when self-compaction is off. Settings (dashboard, Context window panel, or `general_settings` in the configuration): `safety_net_compaction` (default `true`), `safety_net_compaction_minutes` (5 to 55, default 50) and `safety_net_compaction_tokens` (100,000 to the master's hard limit, default 150,000; a lower hard limit is the only value); a change takes effect within five minutes. The compaction history counts these as `safety-net`. `master.py self-compaction --safety-net --session ID` prints `SECONDS TOKENS` for the master session, else `off`.

The limits do not depend on `context_tuning.enabled`: the tuning only recommends, and the hook writes neither a limit nor a host setting.

### Recommended limits per role (`master.py context-tune`)

The tuning recommends one hard limit per provider for the master session and one for sub-agents, each from the recorded sessions of that role. A recommendation never changes a limit; you apply it per role.

Every request re-reads the whole context from the prompt cache, so its cost grows with the context. Starting over resets the context but costs once. For sessions of one model whose useful work starts at `W` tokens, grows by `D` tokens per request and is restarted at `L` tokens, the cost per useful request is

    f(L) = r_cr (W + L) / 2  +  c  +  D (R + h r_cr L) / (L - W)

with `r_cr` the cache-read price per token, `c` the per-request cost that does not depend on `L` (new tokens written to the cache, output), `R` the restart cost in USD apart from the re-reads at `L`, and `h` the requests at the full context spent on the restart.

**Several models, one limit.** The limit is valid for every model of the provider, so the models are weighted by what they really use:

    F(L) = sum over the models of  N * f(min(L, model window - 34000))

`N` is the number of useful requests of the model in the statistics window. `F` is in USD, so a model counts by its requests, its context growth and its own prices. The recommendation is the multiple of 10000 with the smallest `F`.

**Restart cost, measured per role:**

| Role | Restart | `W` and `R` | `h` |
|---|---|---|---|
| Sub-agent | a successor reads the brief and the files again | median context after, and cost of, the first `warmup_requests` (10) requests of the recorded sub-agents, plus the handover output (`handover_tokens`, 3000) | `handover_requests` (3) |
| Master | compaction | the same medians over the requests after each recorded compaction, plus the summary output (`summary_tokens`, 8000) | 1 |
| Master, fewer than `min_sessions` recorded compactions | compaction when `main_context.auto_compact` is on, else a new session | estimate: start context + `overhead_tokens` (20000) + `summary_tokens` written to the cache; a new session is calculated as for a sub-agent | 1 (new session: 3) |

**Sample.** Sessions with at least `min_requests` (20) requests that ended within the last `window_days` (7; 0 = all) days, as medians. The role comes from the state files:

- Sub-agent: the session is recorded as an agent or registered in `procs.json`, `agent-runs.jsonl` or `codex-runs.jsonl`.
- Master: the session holds the master lock, was compacted as the master, or started recorded sub-agents.
- Unknown: every other session. It counts for no role; the output shows how many there are.
- Deep-research jobs (a deep-tier model, or a job started with the research limit) are left out of the sub-agent tuning; the output shows how many there are.

A role with fewer than `min_sessions` (3) sessions gets no recommendation, only a line with the count. A model without a price (config `pricing`, else the built-in table) is skipped and named.

**Bounds.** The floor is the smallest limit the host accepts (Claude Code 100000, others 20000) and at least twice the start context. The ceiling is the largest model window - 34000 (`model_windows` over the built-in table; the largest context seen when the window is unknown).

**Applying a recommendation:**

- Dashboard: the Limits dialog of a provider has one row each for Master, Sub-agent, Deep research and Review (with its description): the limit in use, the recommendation with the change in cost per request, and an Apply button. Apply saves that role at once and keeps the dialog open. Typed values are saved with "Save limits"; an empty field returns to the default. Deep research and Review have no recommendation: they take `max` or a number from the host's smallest limit to the model window (Review: the largest one).
- CLI: `master.py context-tune --apply PROVIDER:master` or `--apply PROVIDER:agent` (`--dry-run` shows it only).
- Both write `provider_rules.<provider>.master_context` or `agent_context` into the saved settings. A master limit of Claude Code also moves the compaction window of the host settings file, when the file already holds one. Open sessions need a restart to read it.

**Commands and monitoring:**

- `master.py context-tune` recomputes, saves `<state>/context-limits.json` and prints per provider and role the limit in use, the recommendation, the models with their share and the restart cost. `--json` prints the document, `--dry-run` saves nothing, `--ledger FILE` reads another ledger. `context-tune --history [N] [--provider P] [--json]` prints the newest N (20) lines of `<state>/context-tune-history.jsonl` and the trend per role. Without `--json` it first lists the compactions per kind (auto, self, manual; unknown when there is one) of the sessions in `<state>/compactions.jsonl`, each with its count and the newest N times; a session's transcript is looked up in every registered project and read by its own provider, and entries not saved yet are saved in that provider's name. A session without a transcript is listed from the log. `--provider` also filters these lists.
- Rows recorded before the measured restart data existed use estimates. `master.py stats backfill` records them again from the transcripts that still exist.
- With `context_tuning.enabled`, `main-context-hook.py` recomputes on a prompt, and the master's task loop on its own (so a day without a prompt is not left out), when the result is older than `max_age_hours` (24) and the ledger changed since. A lock lets only one of them compute. Neither changes a limit or a host setting.
- A provider row of the dashboard shows the badge "New recommendations" while a role has a recommended limit that differs by more than `change_threshold` (10 %) from the limit in use and from the value last shown, or a recommended cache lifetime (where the kit can set it) that differs from the lifetime in use and from the one last shown; its tooltip lists them. Opening the Limits dialog records the shown values in `<state>/context-limits-seen.json` and removes the badge.
- The top of the Limits dialog says when the recommendations were computed, how often and from how many days, or that the tuning is switched off; below each cache lifetime one line gives the measured costs with 5m and 1h and the number of pauses of 5 to 60 minutes.
- Prompt cache lifetime: `context-tune` and the Limits dialog show per provider the lifetime in use (the settings file), the choice, the recommendation and how to set it. Claude: `promptCacheTtl` (master) and `subagentPromptCacheTtl` (sub-agents), values `5m` or `1h`; Apply or Save in the dialog writes them, `context-tune --apply-host` too (the dialog's choice, for the sub-agents else `"subagentPromptCacheTtl"` of the config file). Without a choice the lifetime is `1h`: it is written, also by the installer where the host's settings folder exists, only where the project's and the user's settings hold no value; taking a choice back in the dialog writes `1h`. A measured recommendation of `5m` is shown and never applied by itself. The recommendation compares, over the sessions of the role with recorded pauses of 5 to 60 minutes (`cache_pauses` in the statistics, at least `min_sessions`), the price of the cache writes with either lifetime. For a session that ran with 5 minutes only, the 5-minute price counts the tokens it did write again, and the rest of the context as read. Rows recorded before need `master.py stats backfill`.
- A `context-limits.json` with limits per model (written by an older version) is ignored, and `context-tune` says so in one line.

### Compacting at the hard limit (`main_context.auto_compact`)

Providers can compact automatically at their own thresholds, and some provide a user command such as `/compact`. The self-compaction routes above allow a session to request compaction with the marker. With `"auto_compact": {"enabled": true}` the hard-limit line of `main-context-hook.py` changes from the hand-over banner to: rewrite the handover first, then ask the user for exactly that one command and end every output with `TIME TO COMPACT: type /compact` until it is done. Providers without a known command (Cursor, Windsurf, Cline, Aider, Kiro, local models) keep the hand-over banner.

**Idle and ready (`require_idle`, default true).** The compaction is requested only when the master is between turns and nothing would be lost. `master.py compact-ready [--json] [--transcript FILE]` prints `READY` (exit 0) or `DEFERRED: <reasons>` (exit 1):

| Reason | Condition |
|---|---|
| sub-agents running | a registered agent is RUNNING (`procs`) |
| processes running | a registered non-agent process of the project is alive |
| unread inbox | posts after the inbox cursor |
| handover stale | `claim` and `procs` report HANDOVER STALE (only with `check_handover`) |
| git operation | `MERGE_HEAD`, `CHERRY_PICK_HEAD`, `REVERT_HEAD`, `rebase-merge`/`rebase-apply` or `index.lock` in the git dir |
| recent activity | the last model request of `--transcript` is younger than `idle_seconds` (the hook passes the session's transcript; without it the check is skipped) |

A session that compacts itself ("Self-compaction" below; `compact-ready --self`) is put off only by the git operation and the unread inbox: the hook then prints the same deferred note and no hint.

While DEFERRED, the hard-limit hook prints one line per prompt, `CONTEXT 160k >= 150k (main-context-hook): compaction deferred: <reasons>.`, asks for nothing and blocks nothing. Once READY it prints the usual `COMPACT NOW` steps. A failed or slow check (over `ready_timeout` seconds) counts as READY. `require_idle: false` requests immediately. Settings under `main_context.auto_compact`: `require_idle`, `check_handover` (true), `idle_seconds` (30), `ready_timeout` (6).

Provider thresholds (official documentation):

| Provider | Automatic compaction threshold | Manual | Hooks used by the kit |
|---|---|---|---|
| Claude Code | `autoCompactWindow` (any settings file, at least 100000) or per model `modelSettings.<model>.autoCompactWindow`, which wins over the top-level one; `CLAUDE_CODE_AUTO_COMPACT_WINDOW` wins over both. Compaction runs about 33.5k below the window | `/compact [focus]` | PreCompact (stdout = summary instructions), PostCompact, SessionStart `compact` |
| Codex | `model_auto_compact_token_limit` in `config.toml` | `/compact` | PreCompact, PostCompact, SessionStart `compact` |
| Antigravity | — | `/compact` | PreInvocation |
| Copilot CLI | not configurable (about 80-95 % of the window) | `/compact` | - |
| OpenCode | `compaction.auto`, `compaction.buffer` | `/compact` | - |

**Claude Code window.** `master.py context-tune --apply-host [--dry-run] [--settings FILE]` writes one top-level `autoCompactWindow` = Claude master limit + 34000 into FILE (default `auto_compact.claude_settings`, else `.claude/settings.local.json`), keeping all other keys (the write holds the file's lock and compares the bytes again before the replace). The window is valid for every model. Claude Code compacts about 33.5k below it, so its own compaction comes just after the kit's reminder. A `modelSettings.<model>.autoCompactWindow` entry overrides the top-level window for its model; the command names such entries and does not remove them. `--apply-claude` writes the same window as its `windows` item. Nothing writes the window by itself. Open sessions read the file at start and need a restart.

**Claude Code output style.** The Claude recommendation also includes `outputStyle` = `"Concise"`, a built-in Claude Code style, in the project's `.claude/settings.local.json`. It is recommended only while no settings level (`.claude/settings.json`, `.claude/settings.local.json`, `~/.claude/settings.json`) chooses a style other than `"default"`; a style the user chose is kept, and a file that is not a JSON object stops the advice. The Context notice lists it with the compaction window when both apply. `context-tune --apply-claude` writes it, under the same lock and compare-before-replace as the windows and keeping all other keys, only when the target is the project's `.claude/settings.local.json` (the default and the command the notice shows); `--dry-run` previews it. The periodic recompute and the global settings never get it. Claude Code uses the new style after `/clear` or a restart.

**Claude Code built-in MCP servers.** Connected MCP servers add their tool definitions and instructions to every session. The Claude recommendation therefore also switches off two built-in servers for the project, in `.claude/settings.local.json`: `claude-in-chrome` with a `{"serverName": "claude-in-chrome"}` entry in `deniedMcpServers` (Claude Code merges deny lists from all settings levels; Chrome has no other project-level switch) and `claude-artifacts` with `"enableArtifact": false` (project and local settings may only turn Artifacts off; this also removes the Artifact tool). A server that a settings level already switches off needs no change. The user's own choice is kept: an `allowedMcpServers` entry naming the server, or any `enableArtifact` value. `context-tune --apply-claude` writes the entries under the same rules as the output style (explicit command, project-local file only, lock and compare-before-replace, other keys kept; `--dry-run` previews). New sessions pick up the change.

`--only ITEM[,ITEM]` limits `--apply-claude` to some items: `windows` (the top-level compaction window), `output-style`, `builtin-mcp` (all recommended servers) or the name of one server (`claude-in-chrome`, `claude-artifacts`). Without `--only` every recommended item is written. The Context notice names the items it lists.

**Antigravity.** Setup and kit install/update merge `master.py prompt-hook` and `main-context-hook.py` into `PreInvocation` in the project's `.agents/hooks.json` (install/update merges into an existing file). When Antigravity omits the transcript path, the hook uses the conversation ID from the payload or `ANTIGRAVITY_CONVERSATION_ID` to find the transcript in the brain directory (`ANTIGRAVITY_BRAIN_DIR` or `~/.gemini/antigravity/brain`, including the IDE and CLI variants). With auto-compaction enabled, the prompt hook asks for `/compact` and saves the master state at the hard limit because Antigravity has no compaction lifecycle hooks. The next prompt with context below 60 % of the saved snapshot restores the state once.

**State that survives.** The PreCompact hook (`master.py event-hook`) of the master session writes `<state>/compact-snapshot.json` (master name, pid, fence token, session id, running agents, handover path, context) and, for Claude Code, prints instructions that make the summary keep them. After the compaction the SessionStart hook with source `compact` (`master.py session-hook`) re-checks the lock live and adds to the compacted context: `Master role: KEPT` (still the lock owner) or `NOT CONFIRMED` (another session holds the lock; no master-only writes), the running agents from the live registry, agents that finished meanwhile, and the handover file to read again. Antigravity has no compact SessionStart: `main-context-hook.py` adds the same text once on the next prompt (compaction detected by a PostCompact record or the context falling below 60 % of the snapshot). Sub-agent compactions (hook input with `agent_id`) and sessions that are not the master write nothing. Events are logged to `<state>/compactions.jsonl` (`pre`, `post`, `reinject`). The same file holds `history` rows: one compaction with its kind and provider, written when the dashboard or `context-tune --history` reads it from a transcript.

**Pre-compaction guard** (`smk/hooks/precompact_guard.py`). Once the master's context passes the hard limit, the first crossing is stored in `<state>/precompact-guard.json`. Until the handover file (`precompact_guard.handover`, default `handover_file`) and, when configured, the newest file in `precompact_guard.memory_dir` have an mtime newer than that moment, the guard:

1. adds the line `CRITICAL: write handover, reference docs, memory BEFORE compaction` to every prompt (`prompt-hook` or `main-context-hook.py`, whichever runs first; the other skips it for that prompt);
2. blocks the end of a turn once (`stop-hook`; `stop_hook_active` ends the chain);
3. blocks the compaction: the PreCompact hook (`master.py event-hook`, Claude Code, `trigger` auto and manual) answers `{"decision": "block", "reason": ...}`. A blocked proactive auto-compaction is skipped and the session continues uncompacted; one that follows an API context-limit error surfaces the error.

When the file times are fresh and there is a ledger, the handover file must also name, as whole words (`T17` is not `T173`; a range `T1-T3` names all of its tasks), every running agent of the registry and every task in progress (`T<n>`): a progress state in progress, or a latest status that starts with `doing`, `working`, `started`, `active` or `in progress`; at most the 15 worked on last. The reason names what is missing. This check blocks at most 3 times per crossing (end of turn or compaction), then only warns. It runs only while the master lock names a session, and leaves itself out when the ledger database is locked. `"check_note": false` switches it off.

Each refusal asks in this order: move everything worth keeping that stands only in the conversation into the docs (one place per fact), rewrite the handover and the memory index, then end the answer with `[[compact now]]` where the session compacts itself.

The record is removed when the context falls below the hard limit again. Config: `"precompact_guard": {"enabled": true, "handover": null, "memory_dir": null, "check_note": true}`. It fails open for sub-agents, sessions other than the master, a missing transcript or handover file, and any error. `PRECOMPACT_GUARD_OFF=1` disables it. The host compacts shortly after the hard limit, so keep the handover current before it.

**Hooks.** Claude Code: `examples/hooks/claude.settings.plugin-hooks.example.json` (SessionStart, PreCompact, PostCompact). Codex: the compaction entries in `session-master-kit/templates/hooks.codex.example.json`.

**Configuration** (`session-master-kit/session-master-config.json`; all keys optional, the values shown are the defaults except `enabled` (default false), `auto_compact` (default off) and the `model_windows` example):

    "main_context": {"hard": 150000, "mcp_warn_tokens": 3000,
                     "auto_compact": {"enabled": true, "claude_settings": ".claude/settings.local.json"}},
    "context_tuning": {"enabled": true,
                       "model_windows": {"opus": 1000000},
                       "window_days": 7, "change_threshold": 0.1, "min_sessions": 3, "min_requests": 20,
                       "warmup_requests": 10, "handover_requests": 3, "handover_tokens": 3000,
                       "overhead_tokens": 20000, "summary_tokens": 8000, "max_age_hours": 24, "history_max_lines": 2000}

`"context_tuning": true` is short for `{"enabled": true}`.

**MCP share of the context.** The Context window panel warns when the MCP servers of the master add more than `main_context.mcp_warn_tokens` (default 3000; `0` turns the warning off) estimated tokens to every request. The notice gives the total and the three largest servers; switch off the servers the project does not need. The estimate uses four characters per token and counts what is always loaded: deferred MCP tool names, server instructions and the MCP tool schemas sent in full. Schemas fetched later through tool search are not counted. Claude Code transcripts record these parts (`deferred_tools_delta`, `mcp_instructions_delta`, `prompt_snapshot`); the panel reads them incrementally with the cached compaction reader. For other providers the value is not available and no notice is shown.

### Context cap for sub-agents

An opt-in hook (`context-cap-hook.py`, PostToolUse) watches sub-agents. Merge `examples/hooks/claude.settings.context-cap.example.json` (Windows: the `.windows.` file) into `.claude/settings.json`; `claim` prints `CONTEXT CAP hook NOT installed` (Claude sessions only) until a settings file names `context-cap-hook.py`. For a sub-agent whose last request context (input + cache read + cache creation) is above the cap it adds a message: at the cap "finish when only a few steps are left, else hand over", at 1.5 times the cap (`strong_factor`) "STOP NOW", each once per agent (state `context-cap.json`). To hand over, the agent writes the finished steps, changed files, open steps with the next command and running processes to its status file, with `STATUS: HANDOFF` as the last line; the master starts a fresh agent with `brief JOB --continue`. `CONTEXT_CAP_OFF=1` or `context_cap.enabled=false` turns the hook off. The main session is never touched.

The cap is the sub-agent limit of the provider, or the limit of the job when it has one (see [Role limits](#role-limits)). The dashboard, the hook and `agent-run` use the same value. The hook needs transcript token counts and a host that accepts text after a tool call.

**Limit of one job.** `brief`, `brief-launch` and `agent-add` accept `--context-limit N|research|max|max-window`: a token count, the provider's research limit, the model window - 34000, or the largest window the host can give the model (see [Larger windows and reviews](#larger-windows-and-reviews)). Jobs on a top or deep model must name it; without it the command stops before it writes anything and shows an example. Mid and light models use the sub-agent limit, and a model without a known tier counts as mid. A value below the host's minimum (Claude Code 100000, others 20000) or above the model window is refused with the allowed range. The brief gives the limit, its reason and the handoff instruction. Continuations (`brief JOB --continue`) and follow-ups inherit the limit unless a new one is given. `agent-run` passes it to the host as the compaction point of that run.

### Larger windows and reviews

- A Codex model has a default window and a larger possible one, both listed in the models file of Codex (`models_cache.json` in `$CODEX_HOME`, else `~/.codex`; the kit's tables are the reserve). `max` stays the default window. A `--context-limit` above the default window, or `max-window`, starts that run with `model_context_window` set to the possible window. Codex compacts at 90 % of a window at the latest, so the highest limit is that point - 34000 (872,000 gives 750,800); a larger number is lowered to it and the brief says so. A number above the possible window is refused.
- A review (`--kind review`) gets the Review limit without `--context-limit` (default `max`: the largest window of its model), with every provider, also on top and deep models. A smaller limit needs `--context-reason TEXT` (20 to 500 characters).
- Price: above 272,000 input tokens the list price of the whole request of a gpt-6 model is 2x for input and cache and 1.5x for output. Cost estimates count it per request. A subscription can count differently.
- "Use for reviews" (dashboard, Model Limits, one tick per provider beside its reviews limit; saved as `provider_rules.<provider>.use_for_reviews`): automatic review selection uses ticked providers. `queue agent`, `brief`, `brief-launch`, `agent-run` and `batch review` enforce saved review restrictions for providers and their models. Without `--provider` the ticked provider with allowance left is taken; with none, a queued review waits with that reason and `agent-run` exits 4. While no reviewer has allowance left, the Context window panel says so: the providers, the reviews that wait in the queue and the reset times. At least one enabled provider stays ticked: a save which takes the last tick away or switches its provider off is refused; the tick of a provider that is off in Providers has no effect. When every provider is ticked, reviewer choice is unrestricted. Copilot defaults to explicit selection. Enable its tick to include it in automatic selection. A saved tick or untick takes precedence. The older `reviews.prefer_codex: true` reads as "only gpt ticked" until a tick is saved.
- A job of another kind whose name has `review`, `recheck`, `gate`, `audit` or `joint` as a part between hyphens gets a warning to use `--kind review`.
- A joint review is at most `batch.review_group` (4) changes, `batch.review_max_kb` (300) KB of diff and `batch.review_max_files` (100) files. `batch review N` refuses a larger group and names the split; `batch review N --split` writes the orders for it. A single change above a limit is reviewed with a warning.
- A review that `agent-run` or the queue started and that was compacted, or ended at its context limit, never passes: `GATE: PASS` in its report becomes `GATE: NOT COUNTED`, `batch review N --done` refuses its changes and the master gets its findings. Where the session log cannot show this, the verdict is `unknown` and it does not pass either. A joint review (its brief holds or names the `JOINT REVIEW:` line of the review order) is queued again as two parts of about equal size, related changes together; a part that overruns is split again, a single change goes to the master. `reviews.repeat_on_overrun: false` switches the repeat off. See "Context overrun: coding and reviews" in `ARCHITECTURE.md`.
- Every review writes each fault at once to `faults.md` in its work folder (a fixed line of its brief). A report that names faults beside an empty `faults.md` is not accepted (`faults.md missing`). The reviewer is reminded after 10 minutes, or on passing half of its context, without a new line, and after a compaction its first text names the file (both need the kit's hooks in the host).

Set `context_cap.estimate_per_agent: true` to let briefs without a limit of their own raise it using recent runs of the same kind or category. The estimate uses peak context when recorded, falls back to recorded token usage and adjusts for comparable planned duration or recorded change size when available. Without comparable data the sub-agent limit applies. The model window - 34000 is the upper bound.

`"context_cap_hook": "off"` (default `"on"`) or `"context_cap": false` silences the `claim` line and makes the hook do nothing. Dry run: `context-cap-hook.py --check TRANSCRIPT`.

How the hook finds the agent: agents have their own transcript `<session>/subagents/agent-<id>.jsonl`, their records carry `isSidechain: true` and `agentId`, and every assistant record has `message.usage` (checked on Claude Code 2.1.x transcripts). The hook input is expected to carry `agent_id` for hooks fired inside a sub-agent, and `transcript_path` is then either the agent's file or the main file. The hook handles both (agent_id looks up the agent's file; an `agent_id` with no such file stays silent) and falls back to `isSidechain` in the first record. If none of this applies the hook stays silent (no false alarms); check once with a long agent that the message arrives.

## Tokens and reports

### Statistics

`master.py stats` (`session-stats.py`) records the newest session and its agents and prints 3 summary lines. Subcommands: `stats show [SESSION]`, `stats record [--all]`, `stats backfill`, `stats summary [--days N]` (tools by cost weight, biggest results, heaviest agents, base-context share), `stats daily [--days N] [--peak T]` (one line per UTC day, default 7 days: fresh tokens = input + cache creation + output by job kind and by provider, the share on Opus models, and how many agents went over the peak context T, default 150000), `stats brief`, `stats agent-tokens AGENT`. Ledger: `session-stats.jsonl` in the state dir. A row whose transcript id is the `agent_id` of a registry entry (`procs.json` or `archive/procs-*.jsonl`) also has `job` (agent name) and `job_kind` (the job kind given to `brief` or `agent-run`); `kind` stays the transcript kind. In `daily`, rows without `job_kind` count as `session`, `review` or `agent`; a separate agent process with a registry entry counts as `agent` although its transcript is a top-level session. It runs by itself in `claim` and `agent-done` (best effort; `MASTER_NO_STATS=1` = off). Look at `stats summary` weekly and change the rules where the weight is.

Most input tokens are cache re-reads, so what matters is the context size multiplied by the number of requests:

| Saving | Why it matters | Kit part |
|---|---|---|
| Stop long agents | agents with a very large context cause most of the agent input | context-cap hook, the limit in the brief, `brief JOB --continue` |
| Short agent base context | the fixed start context is paid on every request | [Tokens](#tokens) |
| Section search instead of whole-doc reads | whole documents are read again and again; section search returns only the best matches and needs fewer round trips | `doc-search.py` |
| Small tool outputs | A large result stays in context across later requests until compaction | `stats` shows the biggest results; read by line range |
| Right model | work that does not need the top model runs on a cheaper tier | brief template, `stats summary`, `stats daily` |

Transcripts are read from `~/.claude/projects/<project path>/` (`$CLAUDE_CONFIG_DIR`, or `$CLAUDE_TRANSCRIPTS_DIR` for the exact folder) and from the Antigravity (`transcript.jsonl`) and Codex transcript locations (`session-stats.py --provider claude|gemini|gpt|all`). A session belongs to a project by the working folder in its transcript (`cwd`; Codex `session_meta.payload.cwd`): the project or a folder inside it, the deepest known kit project wins. Without a working folder it counts only when it names this project and no other known project. `codex-auto-review` (approval reviewer) rows get kind `review` and are counted apart from sessions and agents.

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
takes precedence over remaining quota within healthy choices. Runs filed under a provider that neither claims the model nor lists it in its tiers count for no recommendation and no note. Explicit tiers retain their model and reason requirements.
Master and design roles require top or deep models with high or very high provider capability. When no matching
rule tag is configured these briefs request the full rules.
The Codex mid tier uses the root model in `$CODEX_HOME/config.toml` or `~/.codex/config.toml` before the built-in
fallback. Project and dashboard tier settings override it. Supply per-model rates in `pricing` for exact estimates.

The periodic maintenance health check and `maintenance --part health` use optional `model_feedback` settings
`min_judged` (3), `failure_share` (0.5) and `quality_gap` (0.25). A partial or bad share at the threshold, or a
supported alternative scoring at least that much higher than the latest judged model for the kind, opens or updates
one proposal per provider, model and kind in `master-improvement-ledger.jsonl` in the folder of the `tasks` files (an existing `docs/master-improvement-ledger.jsonl` stays in use until you move it). Recovery closes the proposal.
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

`master.py report [--daily|--weekly|--monthly|--days D] [--by task|category|kind|model|kit|activity|tool|file|questions|provider|estimates] [--metric tokens|time|usd] [--top N] [--md]` prints an overview, rates (rework, default-OK answers, author wait against agent time), the efficiency line `efficiency: cache hit X%, re-reads N, est. spend $Y`, and ranked tables with share and trend against the previous D days. `report` only reads. Activities come from `session-stats.py` (tool calls classified by rules; config `"report": {"activities": [...], "activities_add": [...]}`; a rule = `{"name", "tools"?, "tools_match"?, "match"?}`). Agent kinds map to task categories (config `kind_categories`, `kind_aliases`). The overview also has a `question wait` line (median and longest time from the latest question or follow-up to its answer, plus the number still open) and `waste` lines (files read again, largest outputs, longest agents by peak context); model rows carry one name per model (`<synthetic>` dropped, aliases joined to the full id). `--by estimates` compares planned and actual time of finished tasks: the FIRST estimate (`initial_est_seconds`) against the recorded active time (time in progress states), per category and size band of the first estimate (S under 30m, M under 2h, L under 8h, XL above) with the number of tasks, median planned, median actual and the median ratio; a group of fewer than 5 tasks prints "too few data". `t-est N` (after an estimate is set) and the dashboard task card add `expected ~X = Rx the plan (median of N similar tasks: ...)` for open tasks: the same category and size band, else the same category, else all tasks, each only with at least 5 finished tasks; nothing is shown with less data. The overview and `tokens` end with the **token totals** lines: total = measured (transcripts) + estimated (token-ledger rows without a transcript), the part assigned to tasks and the unassigned part (master sessions apart), and the ledger rows not counted again because a transcript already carries the run, one line per match reason (same transcript, agent or session id; same session or job name; older record under the task number; same model within the run time). One function (`dashboard_metrics.token_totals`) makes these numbers for the command line, with its project and time filters; a ledger row matches one transcript at most and distinct runs are never merged. `--md` writes a markdown file into config `report_dir` (default `<state dir>/reports`). USD uses the `pricing` table; a local Ollama model costs $0. Claude Code's 1-hour cache writes have their own built-in price (for a model priced by a `pricing` row: that row's input price times the same factor as the built-in model; without a built-in factor, the row's `cache_creation` price, and no cache lifetime recommendation). A Claude model id with a newer version number than the built-in table knows has no price. A sum that holds usage without a price names those models (`$1.20 + no price: claude-opus-5-7`, or `no price: ...` alone); the JSON keeps its number and lists the names beside it (`unpriced`, `unpriced_24h`, ...).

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

### Keywords line of documents

Every `.md` and `.txt` file below a project's `docs/` folder has one line of search terms: in a `.md` file directly under the title (the first heading, after front matter where there is some), in a `.txt` file as the first or second line. It holds 5 to 10 terms a reader would type that the title does not already say: other names for the thing, tool and command names, error texts, abbreviations.

Good:

```markdown
# Restoring the records after a crash
Keywords: state-rebuild, ledger.jsonl, corrupt, "database disk image is malformed", recovery
```

Bad (repeats the title, filler, a sentence):

```markdown
# Restoring the records after a crash
Keywords: restoring records, crash, document, information, this explains how to restore
```

`doc-search.py keywords [--check] [--changed] [--project KEY|all] [PATH...]` lists documents without the line, with an empty one, or with fewer than 3 or more than 15 terms, as `path:line: warning: text`. `--check` exits 1 when one is listed; `--changed` keeps those changed in the last day or since the task loop's last check. Left out below `docs/`: `agent-status/`, `briefs/`, `tasks/`, `handovers/`, `decisions/`, `task-outcomes/`, `archive/`, `records/`, ledger history copies and the task and question lists. A `PATH` in another registered project is checked by that project's folders.

The task loop checks every registered project once a day, and in its next round after an agent or the master edited a document. A project with documents to repair has one task `Keywords lines: N documents` (the first 25 paths, those changed in the last day first) and the master gets one inbox reminder a day, at once for a new or changed document. The task is closed when none is left. After a new document without the line, the after-tool hook says so once per file and session; it never blocks.

Setting (home configuration): `"doc_keywords": {"check": true, "interval_hours": 24, "remind": true, "exclude": [...]}`. `check` switches the task loop's part, `remind` the hook's line; `exclude` replaces the left-out patterns (relative to `docs/`, `*` matches any characters).

#### Keywords check in an editor

VS Code and editors based on it: copy `session-master-kit/templates/ide/vscode-tasks.json` to `.vscode/tasks.json`, or add its entries to the `tasks` list you have; the installer never writes that file. The tasks check the changed documents, all documents or the open file, and their problem matcher makes each line clickable. On Windows the entries run `python`.

JetBrains IDEs: under Settings, Tools, External Tools add a tool with program `python3`, arguments `-I session-master-kit/doc-search.py keywords --check "$FilePath$"`, working directory `$ProjectFileDir$`, and under Output Filters the filter `$FILE_PATH$:$LINE$:.*`. Use the arguments without `"$FilePath$"` for all documents, or with `--changed` for the changed ones.

### Docs (`doc-search.py`)

`python3 -I session-master-kit/doc-search.py index` builds the initial index. Use `q "question" [-k 3] [--cap 1500] [--hybrid|--no-hybrid]`, `section FILE "Heading"`, `toc FILE` or `stats`. Configure `doc_search.globs` and `doc_search.exclude` to select files.

Ordinary docs queries use BM25 alone, for speed. `--hybrid` combines BM25 and local semantic ranks for one search. With **Semantic search for docs** on, every query does so and `--no-hybrid` gives BM25 alone. Hybrid search uses cached section embeddings and falls back to BM25 if the model or cache is unavailable. With the switch off, only sections embedded earlier or by **Force rebuild embeddings** can match. See [Configuration](#configuration). One-line table rows come back whole.

### Session logs (`log-search.py`)

`python3 -I session-master-kit/log-search.py` searches what was said and what failed in the coding sessions of the project and its
registered projects (Claude Code, Codex, Antigravity and Copilot CLI), in agent reports and in the answers kept in the ledger. The Copilot reader uses `session-state/*/events.jsonl` under `$COPILOT_HOME` (default `~/.copilot`). It indexes original prompts, visible answers and shell failures through the same filters.

- `said "A" "B" [--limit N] [--exact]`: your own words, oldest first, with the reply before and after. Several texts are several searches in one call; each message is printed once, those which match most of the texts first. `--all-who` adds the replies of the master.
- `decided "TOPIC" ["TOPIC" ...]` lists the author's orders and answers once each, newest first. Search by question title, selected option or the author's words. Orders include session messages and tasks from the user or dashboard. Times are in UTC, to the second where recorded. A turn of a question names a later answer of that question, a task the newest answer of the questions it is linked to: by the records alone (the turn is an answer, the link is written in the task or question, a wait for a question is none until an answer is recorded for the waiting task), never by the wording. Briefs name the same answers. A task whose title or text was changed later is left out, because the ledger does not record whose change it was. Use `--project KEY`, `--since YYYY-MM-DD`, `--limit N` and `--exact` as for `said`.
- `failed NAME`, `job NAME`, `show ID|FILE:LINE` show failed commands and tests, one agent job or one hit in full.
- `words TEXT`, `words --add "WORD = other, other"` and `--remove` inspect or edit related words. `said`, `failed`, `job` and `decided` use related words only when the entire query has no exact hit (the phrase or all its significant words). The first line names the words used. `--exact` disables them. With `--project`, groups for that project and for all projects apply. Names, numbers and quoted text are never expanded.
- `index [--background]`, `lists`, `stats`. A query never indexes: it starts a background step at most every 5 minutes and says how old the index is. A file which shrank or changed is read again.

**Search logs** in the Questions panel searches what was said in questions and tasks. It reads the ledger only, no session log or agent report, and needs no index. The messages with all your words come newest first: questions with their offered answers, replies, notes, task texts, reasons, status texts and task results; click one to open its question or task. A text that was replaced since, such as an earlier reason of a block, is not found, nor is a note that only the progress or the release record of a task holds, such as one given with `t-est` alone. A question or task is left out as a whole when its project, or one of its titles (earlier ones too), messages, notes or reasons, falls under `exclude_projects` or `exclude_topics`; a question with the result of such a task is left out too. The topics of one project count only for its own questions and tasks.

Use `grep` instead for one known file or a short list of logs, for an exact string with punctuation, and for tool output: of a failed command or test the error lines (at most six, else the last three) are stored, nothing else.

The database (`logs.sqlite` beside the other
indexes, readable by the user only) keeps entries after the programs delete their logs. Settings, the block `log_search`, all optional:

| Setting | Default | Meaning |
|---|---|---|
| `in_briefs` | `true` | With `log_search` configured, `master.py brief JOB --task N` searches the task project's earlier orders once using words from the title and text. Up to eight matches appear under **Earlier orders of the author**. The section is omitted when no dated match has a Q or T number. A missing or locked index or a ten-second timeout gives one warning on stderr and the brief is still written. |
| `exclude_projects` | `[]` | project keys or folders, with every project below such a folder: left out, also texts with a path into their folder |
| `exclude_topics` | `[]` | regular expressions (case ignored) for texts, job names and folders which are left out; also per project (`projects.KEY.log_search`). The title and the topic of a question count as text of its answers |
| `all_folders` | `false` | `true` also reads sessions of folders outside the registered projects |
| `groups_file` | `keywords.jsonl` beside the ledger | word groups, one JSON line each; examples in `templates/log-words.example.jsonl` |
| `word_sources` | `["syn","emb","co"]` | groups, embedding list, words which stand together; `[]`: none |
| `embedding` | `{"enabled": false}` | a local Ollama model: `model` (`all-minilm`), `host` (only this machine; unset: the host setting of the local-model helper), `min_score`, `pause_while` (pattern of command lines beside which no embedding runs; not on Windows) |
| `db`, `max_load` | beside the indexes; 2 x CPUs, at least 8 | database file; indexing stops above this 1-minute load |

Excluded projects and topics are left out when a log is read. After a change of the setting, or when a task moves to another project
later, a rebuild of the index removes what was stored before: delete `logs.sqlite` and run `index`. An index of an earlier version is
rebuilt once by itself.

A setting of another type, an unknown name in `log_search` or a
configuration file which cannot be read stops every command. Of a log only texts are stored as they are: a time, a call number, an exit
code, a job and a project name of another form than expected are left empty. A log whose own name must stay out is listed as `#` and a
number. A broken pattern or a model address of another machine stops the command. Query times go to the SQLite query records (operation and count only, never the text); the SQLite panel shows
them in the row **Session logs** of the home.

### Vectors on another computer

The embeddings of docs sections and code symbols take hours to make. They can move to a second computer:

    python3 -I session-master-kit/doc-search.py vectors export PROJECT FILE    # on the computer that has them
    python3 -I session-master-kit/doc-search.py vectors import FILE            # on the other one

PROJECT is a key of `projects`, or `home` (the only one without a list). The export takes the cached vectors of the texts that the
project's own docs and code indexes hold, from files that are unchanged since the index read them. Run both `index` commands first;
the export makes no embedding, so it holds what is cached. Vectors of other projects and of questions are never in the file. A project with `"private": true`
(in its `projects.KEY` entry; for `home` at the top level of the configuration) is refused.

The file holds the keys (a hash of the model name, its digest and the text), the vectors as 8-bit numbers (error of a similarity about
0.001), the model names and digests, a format version and a checksum. Treat it like the source itself. The import checks the whole file
before it writes, writes in one transaction and never replaces a vector that is already there; take files only from a computer you
trust, as the vectors cannot be checked against their texts. A vector is used only with the same model and digest; otherwise the
search goes on by words.

### Project catalog

Enable `doc_search.catalog` with `true` or an object of project-relative file globs. The defaults scan
`tools/` recursively for Python, shell, JavaScript, MJS and PowerShell files and `docs/tools.md` for examples.
Each list replaces its default. Select only files suitable for everyone with access to search.

    "doc_search": {
      "catalog": {
        "tools": ["scripts/**/*.py", "scripts/**/*.sh"],
        "usage": ["docs/commands.md"]
      },
      "queries": {"label": ["exports/labels.jsonl"]}
    }

Run `python3 -I session-master-kit/doc-search.py index` after changing settings. The watcher and incremental
updates reuse unchanged sources in the same SQLite database. Catalog records stay separate from `q`.

| Command after `doc-search.py` | Result |
|---|---|
| `tool "verify bundles" [-k 8]` | Paths ranked by header comments, docstrings, argument help and usage lines. Dated scripts appear last. |
| `usage scripts/check.py [-n 8]` | Header and examples mentioning the exact relative path, with source lines. |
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
| who calls `foo` of class `Bar`? | `callers Bar.foo`: calls whose receiver is a `Bar` (or a class above or below it) first, then the uncertain ones, then those of other classes. None is dropped; above `-n` (30) each group says how many more it has. |
| who calls the callers of `foo`? | `tree Bar.foo [--depth 3] [--branches 5] [--lines 40] [--module PATH]`; `--down` shows what it calls. One line per method; `:12` alone is a line in the file of the line above, `?` a receiver that is not known (after a line number: in that line only). Ambiguous calls are marked and not followed. |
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
changes re-index automatically. `index` refuses a database another program wrote (a `schema` entry, a settings signature without the kit's `|version` end, a newer schema, or a parser hash other than SHA-256) and leaves it unchanged: set `SESSION_MASTER_RAG_DIR` or `CODE_SEARCH_DB` for a separate index, or pass `--force-root` to replace it. Python uses the syntax tree and recovers declarations on syntax errors. Other readers
use structured parsers or lightweight declaration patterns. Run `code-search.py --help` for caller support. Reference categories are lexical and depend on the surrounding
syntax. Source displayed by `show` and `refs` comes from the current files at indexed paths.

**Data entries** (opt-in) index data files as key/value entries, in tables `dent` and `dfts`, separate from code symbols (keys documented in `data_index.py`):

    "code_search": {"data_entries": {"extensions": [".xml", ".properties", ".json", ".json5", ".yaml"], "roots": ["data"],
                    "skip_name_suffixes": ["-de"], "max_bytes": 2000000,
                    "xml": {"files": {"catalog": "inventory"}, "elements": [{"tag": "item", "name_attr": "id", "ctype": "item", "ctype_attr": "kind"}]}}}

XML = one entry per file (named by the file stem, type from the root tag via `xml.files`) plus one per configured element; `.properties` = one entry per key; JSON, JSON5 and YAML = scalars and top keys by dotted path. `q` and `def` search code and data (`--code` / `--data` restrict); `outline data/file.xml` lists a file's entries. Broken or oversized files are counted in the `index` summary.

- `def`, `callers`, `refs` and `uses` take several names (`callers open close`); each group starts with `== name ==`.
- `callers` also lists method references (`X::name`).
- `refs` and `uses` read only the files that can contain the name. The index keeps a set of bits of the words of each file; a file whose size, times or identity differ from the last read is always read. On Windows every file is read.
- `refs` prints `file:line` and the enclosing method, grouped as defined, set, tested and used; `--source` adds the source line.
- `uses NAME` lists the places that use a type, field or constant (by name; comments and strings left out for fields).
- `hier NAME` also answers for a class from a library: the classes that extend or implement it.
- After a broad grep for a class or method of the index, the after-tool hook (`post-hook`) names the ready command, at most once per name and three times per session: `def` for a declaration, `callers` for a call, else `refs`, with the other fitting commands. A folder with a copy index of its own is named in the command. Searches of documents only (`-g '*.md'`) get no code hint.

### Search in a working copy

`SESSION_MASTER_SEARCH_COPY=DIR` makes `code-search.py` and `doc-search.py` (run from the project folder) index and search the working copy DIR instead of the project. The copy's index lives in `DIR/.state/search/` (`copy`, `merge-copies` and the change patch skip `.state`). With several projects the settings and the index are those of `--project KEY`, else of the project that the registered copy was made from, else of the project whose files the copy holds (at least a quarter of a sample of them at the same place). A copy that matches none is refused with the reason: there is no empty answer and no line of the project itself. The first query takes over the index of the project, when that index was made by the same parser with the same settings (a copy of the whole tree gets a consistent copy of the database file, a prefix copy the rows of its files), and then re-reads only the files whose size or content differs (timestamps are ignored in a copy), adds new files and drops deleted ones. The project's index is opened read-only. `SESSION_MASTER_SEARCH_PREFIX=P` says that DIR holds the project folder P: paths in the copy are relative to DIR, and roots, globs and exclude patterns still apply to `P/<path>`. Both values are kept in `DIR/.state/search/copy.json`; another prefix starts the copy index again. `brief JOB --copy` writes the ready command into the brief.

### Switching search implementations

1. Map source roots, limits and exclusions explicitly. Use `data_files.ref_regex` for references and `data_entries` for structured entries. Export domain-specific results through the local adapter.
2. Build both indexes in a fresh `SESSION_MASTER_RAG_DIR`. Check for a `CODE_SEARCH_DB` or `code_search.db` override first. Keep the previous databases separate.
3. Compare known definitions, hierarchy, uses, assignments, headings, domain queries and result counts. Edit a fixture and check refresh, deletion and metrics. Run `python3 -I tests/integration/run.py --only live-dashboard-index,live-index-watch,mcp_search_server,project-registry` in the checkout for transport and watcher parity on synthetic projects.
4. After the results agree, switch callers and the MCP entry point together. Keep one watcher per active index. Preserve the old configuration and databases for rollback.

### Background index (`index-watch.py`)

The watcher records its process start token, project, role and generation. A stop request stays visible until exit is confirmed.
If ownership is unknown, inspect the recorded process before retrying. A live legacy PID alone cannot authorize termination.

`index-watch.py start|stop|status|run [--every 10]` re-indexes code and docs every 10 s at nice 19 with `SMK_SEARCH_NO_METRICS=1` (no `sqlite-metrics.jsonl` rows from the rounds). State: `<state dir>/rag-index-watch.json`; errors: `rag-index-watch.log`. The plugin `examples/plugins/rag_index.py` keeps it running ([PLUGINS.md section 15](PLUGINS.md#15-search-index-keeper)), and the [periodic maintenance](#periodic-maintenance) starts a dead or stuck one again. `stop` records in the state file that the stop was on purpose, so the maintenance leaves it stopped; `stop --restart` does not. The watcher is shared by every session of its state folder: an agent's run recorded there does not start or replace it. An install replaces a running watcher so that it runs the new code, and says so, with the way by hand, when it cannot.

Trial, off by default: `"index_watch": {"change_reports": true, "full_seconds": 60}` in the home configuration. With a `projects` registry the watcher then asks the system for its reports of changed files (inotify on Linux, FSEvents on macOS) and leaves out a project below whose folder nothing was reported since its last good round. Every project is still indexed at least every `full_seconds` (at most 600), so a lost report, a change made on another machine or below a link is found then. Lost reports, a moved folder, an error in the last round, an index that is not ready and a system without reports mean the ordinary round. `status` says "no change reported" for a project left out. The folders `.smk` and `.git` do not count. Restart the watcher after a change of the setting.

### Agent search usage

`python3 -I session-master-kit/master.py index-use [JOB] [--json]` reads the project transcripts used by session statistics. Omit JOB for registered agents and discovered child logs. JOB accepts an agent name or ID. The JSON array includes the job, provider, model, total `index_searches`, `cli`, `mcp`, `greps` and `whole_reads`. Missing, ambiguous or unparseable logs yield `unknown` counts.

Counts measure calls visible in the log. A query counts even if it finds nothing. Index builds and statistics commands are excluded. The grep count includes Grep tools, grep, rg and sed -n. Whole-file reads include unrestricted Read calls and cat commands. Commands inside scripts and tool calls omitted by the provider are outside these counts. `agent-done` warns at ten or more grep-style calls with no index search.

The pre-tool hook checks for the corresponding SQLite file on recursive source and documentation scans. It offers a command once per session per index without querying SQLite or changing the permission decision. Set `index_hints: false` to disable hints. The `reread_guard.search_dir` setting also applies to these commands.

### Metrics

When write access to an existing index fails, the CLI uses a read-only connection and includes a line saying results may be stale. Run the index command in a writable environment to refresh it.

The dashboard shows successful searches, empty reads, result rows, yield and mean and p95 command latency. Index checks report unchanged files reused, files reindexed, deletions and the latest check and refresh. Metrics omit queries and result text. Reuse divides unchanged files by unchanged plus reindexed files across retained checks. Docs checks run on reads and index runs; code checks on index runs only. A refresh includes additions, changes and removals. Command time includes automatic checks and output.

## Hooks

On a successful master claim or automatic reclaim, SMK installs every hook template for the incoming provider and refreshes the registered hook files already present in the project. Gemini covers Antigravity. Windsurf covers Windsurf and Devin Desktop. Codex includes UserPromptSubmit and Stop. Providers without templates get a notice. SMK leaves user-level configuration and host trust unchanged.

When you run a standalone kit outside the project, hook commands include the absolute paths of the kit and the project. Claim again after moving either folder. Check the refreshed paths with `master.py hook-status` and inspect the project settings before sharing them.

The Context window panel of the dashboard warns when the master session's hooks are missing (with the command that adds them), when Codex does not trust them (`/hooks`) or when none of them runs (restart the session). Other hosts with an incomplete hook file get one small line. To leave hooks out on purpose, list their `hook.sh` names in `"hook_warnings": {"ignore": ["post-hook", "codex:agent-brief"]}`; `"hook_warnings": false` turns the warnings off. Beside the command of missing hooks, **Apply** shows what will be added and, on a second press, does what `installer.py setup . --provider HOST` does for those hooks (ignored ones are left out; the old file is kept as a backup). Codex still needs `/hooks` to trust them.

Where the user is asked to run a command, offer an Apply button with it (a script button of a question, or an entry of the page's fixed list) and keep the command visible. Logins, trust dialogs and commands which need a password or a terminal stay text. The page runs only commands of fixed lists, never text it sends, and shows a preview before a change.

Choose **Ignore** in the Context window to hide a tool or hook warning, including advice that has no Apply button. The choice is saved in the project settings and applies to all registered projects for backup, indexing and compression warnings. To undo it, open **Context window → Panel options → Ignored warnings** and select **Show again** beside the name.

Beside these lines of the page, **Apply** shows the command and, on a second press, runs it and shows its output and exit code (one run at a time): `ledger-copies` (Ledger panel, project copies not written yet), `task-loop start` (task loop, damaged pause file) and `perf` (Speed panel). The Queue panel has **Give up** (`queue cancel ID --give-up`) for a job whose start is not confirmed or whose machine does not answer.

The same panel shows a hint for each optional developer tool that is not found: `rg` (ripgrep, text search), `ugrep` (archives, fuzzy search), `ast-grep` (code by its structure), `hyperfine` (run times of commands) and `gh` (GitHub CLI). The kit uses `gh` for archive checks and Copilot allowance readings. The tools are searched in the dashboard's `PATH` and that of a login shell (Windows: the registry `PATH`), at most every 10 minutes. macOS with Homebrew and Windows with winget: **Apply** shows the command and, on a second press, runs it (one install at a time, stopped after 10 minutes; the panel shows the end of the output and the exit code). Linux: the package manager's command is only shown, since it needs `sudo`. Without a package manager or a package: the project page. `"tool_hints": {"ignore": ["ugrep"]}` silences single tools, `"tool_hints": false` all; no hints with the environment variable `SMK_NO_TOOL_HINTS=1` or `CI`.

**`.smk` out of backups and indexes.** `.smk` holds databases and agents' work files that change all the time. The panel warns when a registered project's `.smk` is copied by the system backup or indexed: macOS asks `tmutil isexcluded` and `mdfind -onlyin`; Windows reads the attribute "not content indexed" with `attrib` (File History is only named in the text); Linux shows a hint when `updatedb` is present and `PRUNENAMES` lacks `.smk` (the `sudo` edit is never run). Apply runs `tmutil addexclusion` or `attrib +I` on the registered folders only, after a preview, and checks again; Spotlight has no such command (System Settings > Spotlight > Search Privacy). An excluded folder is not in the backup: work of agents that is not merged yet, the master's files and the databases then exist only once. Nothing is excluded without the click. The result is kept for 10 minutes; a new `.smk` is checked at once. Editors (VS Code family, JetBrains, Zed, Sublime Text, pyright) are only looked at: each project whose editor does not exclude `.smk` gives the master one inbox item per state, with the usual setting. For the VS Code family, `search.exclude` (or `files.exclude`) and `files.watcherExclude` must hold `.smk`; a project with Java build or project files (`pom.xml`, `build.gradle`, `.project`, `.classpath`, in its folder or one below) also needs it in `java.import.exclusions` and, as the folder name expression `"\\.smk"`, in `java.project.resourceFilters` (without that the Java server still walks through `.smk` at each refresh). A value in a workspace file counts for every folder the file names, also when the file lies in another registered project. The panel lists each project, editor and missing setting; **Ask Master to skip .smk** sends the master one request with that list. The master then adds the pattern (`**/.smk`, `**/.smk/**`; `\\.smk` in `java.project.resourceFilters`) in the project's settings file or the workspace file, keeping the entries of a list that replaces a default one, and names the reload the user has to do: for Java **Java: Clean Java Language Server Workspace**, else **Developer: Reload Window** or a restart of the editor. The kit itself changes no editor setting. `master.py exclude-check` (or `kit_cli.py exclude-check --dir PROJECT`) prints the same and exits 1 when something is open or could not be checked. `"tool_hints": false`, or `"smk-exclude"` in its `ignore` list, silences the warning and the inbox items.

**Compression of new agent work files.** The Context window warns when a registered project's `.smk/agents` folder has compression off on NTFS (Windows) or Btrfs (Linux). Apply previews the commands, then runs `compact /c` or `btrfs property set FOLDER compression zstd` on those folders and checks again. Folder compression applies to new files. Existing files stay as they are and databases are outside those folders. A Btrfs folder with copy-on-write disabled or without the `btrfs` command has no Apply button. `compression.enabled: false`, `tool_hints: false` or `smk-compress` in the `tool_hints.ignore` list silences the warning.

Read `master.py inbox` after takeover. The `master-hooks` post identifies the receiving master and fence and lists each settings path, result, command count and events. Inspect the files before trusting them in the host. Changes may require a reload. The old text of each changed file lies in the [side folder](#side-files) of its folder. Invalid or linked settings are reported individually and left alone. A failed merge does not undo the claim.

Hooks connect the kit to the host. Copy the entries from the provider files in `session-master-kit/templates/` (`hooks.claude.example.json`, `hooks.claude.windows.example.json`, `hooks.codex.example.json`, `hooks.antigravity.example.json`, `hooks.cursor.example.json`, `hooks.windsurf.example.json`, `hooks.devin-desktop.example.json`, `hooks.copilot.example.json`), or use `smk setup`. More examples are in `examples/hooks/` (for example `claude.settings.hooks.example.json` and its `.windows.` variant, which match the Claude Code template). Validate a settings file after editing (a broken file silently disables every hook). Hooks may take effect only in sessions started after the change.

A Gemini master runs `master.py claim`, `who`, `inbox-wait` and `listen` outside Antigravity's restricted terminal, which gives no process access: approve these commands to run unsandboxed. `smk setup` with the host `antigravity` enables the provider in a new installation.

The Gemini program is Antigravity CLI `agy` (macOS: `brew install --cask antigravity-cli`). Setup proposes its hooks when `agy` (on PATH or in `~/.gemini/bin`) or `antigravity` (on PATH) is found. The name `gemini-cli` in a saved setting or in `--provider` means `antigravity`; a `.gemini/settings.json` of an older install is left as it is.

| Hook event | Command | Purpose |
|---|---|---|
| PreToolUse | `master.py hook` | master-only writes and commands, writes between projects, ending processes by name, file claims, plugin `hook_check` decisions; the matcher is `Edit\|Write\|MultiEdit\|Bash` |
| PreToolUse on `Agent` | `agent-brief-hook.py` | blocks agent calls whose prompt names neither the hard-rules file nor `master.py rules --kind K` |
| PreToolUse | `write-gate-hook.py` | install gate (only while its flag file exists) |
| PostToolUse on `Agent` | `master.py agent-hook` | registers the agent |
| PostToolUse | `master.py post-hook` | syntax check of an edited `.py` / `.json` file (also in `context-cap-hook.py`), plugin `on_post_tool` observers, large-output nudge, optional auto-reindex |
| PostToolUse | `context-cap-hook.py`, `reread-guard-hook.py` | opt-in context cap and duplicate-read guard |
| UserPromptSubmit | `master.py prompt-hook`, `main-context-hook.py` | plugin context texts; master role of a restarted session; master context limits, provider policy and quota banners |
| SessionStart | `master.py session-hook` | plugin context texts; master role of a restarted session; master state after a compaction |
| SubagentStop, PreCompact, PostCompact, Notification, SessionEnd | `master.py event-hook` | plugin events; compaction state and guard |
| Stop | `master.py stop-hook`, `feedback-ledger.py stop-hook` | reminder for unnumbered questions, plugin `stop` event, task-loop push, feedback ledger |
| status line | `statusline.py` | Claude plan allowance for the dashboard |

- Session-start handover: the templates for Claude Code, Codex (matcher `^compact$`), Antigravity (`SessionStart`), Copilot CLI, Cursor (`sessionStart`) and Devin Local / Devin CLI (`SessionStart`) run `master.py session-hook` (installs with a `projects` registry get the handover text). Devin also runs the hooks of `.claude/settings.json`: the second `session-hook` call of one session start (same session and source, within 10 s) answers nothing. An upgrade refreshes existing Antigravity settings and Copilot hook files that contain kit commands. For Cursor and Devin run `smk setup` again.
- Windsurf Cascade has no documented session-start hook: add a line to the project's `AGENTS.md` that tells the agent to read the handover file first.
- All hooks except the blocking ones fail open and exit 0. `hook` exits 2 with `BLOCKED ...` on stderr when it denies a call. On a Python older than 3.12 with no newer interpreter found, every hook exits 1 with `hook skipped` on stderr ([Python version](#python-version)).
- A hook has about 10 seconds: plugins must be fast.
- Hooks read the protocol of their host automatically: Claude Code (`.claude/settings.json`), Codex (`.codex/hooks.json`), Antigravity (`.agents/hooks.json`, camelCase protojson), Cursor, Devin Desktop and Copilot. The hook examples for the same host in `templates/` and `examples/hooks/` contain the same hooks.
- Devin Desktop uses provider key `windsurf`. Set up Devin Local tool hooks with `--provider devin-desktop` (`.devin/hooks.v1.json`). Use `--provider windsurf` for Cascade (`.windsurf/hooks.json`).
- Codex: the examples match the host's native events. Shell checks match `Bash`; the patch handler checks each edited path and both sides of a move; agent checks and registration read `spawn_agent` messages (Codex 0.177 names the tool `collaborationspawn_agent` and encrypts the message: the brief check then passes it unread and no agent is registered from it). `view_image` calls reach `master.py hook`. Merge the example once in a trusted project (`.codex/hooks.json`) and review changed commands with `/hooks`. Installing the kit leaves hook trust to the user. Codex paths fall back to `$PWD` when `CODEX_PROJECT_DIR` is unset.
- `main-context-hook.py` surfaces `QUOTA SKIP` and `QUOTA LOW WARNING`, `PROVIDER POLICY`, `PROVIDER ROUTING` and `DELEGATION INSTRUCTIONS` (see [Providers and quotas](#providers-and-quotas)).
- The `SUB-AGENT MODEL TIERS` reminder appears on the first eligible prompt of each session, after claiming the master role, and again after compaction or a cleared context. The delivery record in `tier-notices.json` is keyed by session ID in the state folder. `agent-brief-hook.py` also includes the reminder on permitted Agent calls in Claude Code and Codex, unless the same session got it already. Provider policy, routing, quota and other live notices are evaluated on every user turn and delivered as described in [Hook notices](#hook-notices).
- See [GitHub Copilot CLI](#github-copilot-cli) for its hook events and delegation requirements.
- Antigravity: optional `"antigravity_shell_default": "ask"` guards `run_command` without auto-allowing shell commands. Pending nudges store `{ts, msg}`, expire after 2 h and are read-modify-written under a lock.
- Neutral environment names work next to the provider-specific ones: `$SESSION_MASTER_PROJECT_DIR`, `$SESSION_MASTER_DIR`, `$SESSION_MASTER_PID`, `$SESSION_MASTER_PROVIDER` alongside `$CLAUDE_*`, `$GEMINI_*` and `$CODEX_*`.
- Windows: use `python` or `py -3` instead of `python3` (the Windows examples do). Use `%CLAUDE_PROJECT_DIR%` in cmd.exe.
- The brief hook only checks that the rules file or the `rules --kind` command is named in the brief; the status-file line and the master's re-check catch agents that skip reading it. The write gate matches path fragments and common write commands; an unusual write can slip through.

Environment variables of the hooks: `MAIN_CONTEXT_POLICY_BUDGET` (seconds, default 3) bounds the provider policy part of the prompt hook (the context banner is still emitted when it does not finish), `SMK_QUOTA_CACHE_ONLY=1` makes quota reads use cached values only, `MASTER_NO_PLUGINS=1` loads no plugin, `MASTER_NO_INBOX_HINT=1` and `MASTER_NO_BUILD_CHECK=1` silence the matching `claim` lines.

### Evidence at `agent-done`

`agent-done` refuses to close a job that finished (its status file ends with `STATUS: DONE`, or its final report was kept in the file named by the brief or in `report.md` in the work folder) without what its brief asks for: the line `Hard rules read:` among the first five lines of the status file, and in a kept report (or the status file) the fields `JUDGEMENT CALLS` and `QUESTIONS`. No check for `STATUS: FAILED`, `HANDOFF` or `BLOCKED`, `--result bad|partial`, `--force` or a job without a brief. `brief JOB --continue` names the `faults.md` of the work folder where there is one.

### Docs first

With the setting `docs_first` (on for a new project from its first install; off otherwise, an upgrade changes nothing) the pre-tool hook `hook` refuses a sub-agent's first change of a code file until its session has searched with `doc-search.py` or `code-search.py` (`q`, `section`, `outline`, `def`, `callers`, `uses`, `refs`, `hier`), or opened a file of `docs/` other than the hard rules, a brief or a status file. The refusal names the rule and the search to run. A look-up counts for the project it was made for: `--project KEY` of the search (else the job's or the folder's project), or the project of the opened document; `--project all` counts for every project. A search counts once it has completed; a search of another agent job counts for nothing. After one look-up the way is free in that project for the whole session, also after a compaction or a resume; each agent is counted on its own. Set `"docs_first": true` to switch it on, `false` to switch it off.

- Never refused: the master and other plain sessions, documents, briefs, status files, `.smk/`, files in the agent's work folder, files outside the registered projects, projects without `docs/`, reads and commands that write no code file.
- A search counts when it has run to its end, whatever it finds. A search in the same command as the first code change does not count for that command: run it on its own.
- Seen: searches and reads of `docs/` in shell commands (`cat`, `head`, `tail`, `sed`, `awk`, `grep`, `rg` and similar; only a file operand counts, not a pattern, a script or an option value, and with an option the check does not know it may not count: search then), and the `Read` and `Grep` calls in an agent's own Claude Code transcript. On other hosts a file opened with the host's read tool is not seen: search instead.
- The check relies on a tool hook for each action and on an identity for native sub-agents. Codex, Cursor, Windsurf and Devin Desktop can omit that identity. Copilot tool hooks carry `agentId` for native sub-agents. The start hook tells the sub-agent to use it as the owner in `master.py lock-files`. The end hook releases only that agent’s claims in that session. A built-in agent that emits no lifecycle hooks must release its own claims. Agents started by the kit are checked on every host.
- Records: one empty file per agent and project in `<state folder>/docs-first/`. A call is refused only when a file proves that the record can be saved, and no link is followed when writing; otherwise the check has failed. A check that fails lets the call go on, with a line in the hook error log ([When a safety check cannot run](#when-a-safety-check-cannot-run)).

### Hook notices

Hook texts are delivered once and then only when they change, so long sessions do not pay for the same lines on every turn. The delivery record per session is kept in `tier-notices.json` in the state folder.

- **Provider block** (`PROVIDER POLICY`, `PROVIDER ROUTING`, `DELEGATION INSTRUCTIONS`, `QUOTA SKIP`, `QUOTA LOW WARNING`, the search index notice): in full on the first prompt of a session, after a new master claim and after a compaction or a cleared context. Afterwards a change gives one line, `PROVIDER UPDATE: KIND: new text | KIND cleared`; a moving percentage alone (`45% left`) is no change.
- **Inbox, waiting and task loop lines, question reminders, watchdog lines and plugin texts** of `prompt-hook` and `main-context-hook.py` are shown again only when their text changed. Percentages are ignored for this comparison. A line one hook printed is not repeated by the other.
- **Always shown:** the role of a restarted master, model warnings, the `CRITICAL` pre-compaction line, the hard-limit line and blocked calls.
- **CONTEXT line:** only at and above the hard limit (see [Limits per check](#limits-per-check)).
- **LARGE OUTPUT and LARGE FILE TIP** (PostToolUse): at most once per session and type, one short line, never for pictures or other binary files (by suffix, else a NUL byte in the first 4 KB). The record survives a compaction.
- **Task loop texts** are one short line each, for example `Start T4, T5 (order claude, gpt).` or `Waiting: T7 — 1-minute load 12.5 > 12`; the rules behind them are in [Task loop and lease locks](#task-loop-and-lease-locks).

## Plugins

A plugin is a Python file that adds a project's own features beside an unmodified `master.py`: commands, lines printed by `claim`, `status` and `status-all`, handlers for lifecycle events, extra pitfall lines in `brief JOB`, text added to the session context, and allow or deny decisions in the PreToolUse hook (`hook_check`). The project keeps `master.py` identical to the kit copy, so a kit upgrade is a plain copy. The development guide, API reference, events table and worked examples are in [PLUGINS.md](PLUGINS.md).

**Trust.** Plugins are local project code with the same trust as `master.py`: they run in the same Python process with the same permissions. The kit never downloads, fetches or updates plugins; only files in the configured folders or files are loaded. Review a plugin like any other script in the repo.

**Layout.**

```
<project>/
  session-master-kit/
    master.py, VERSION, templates/, ...   # kit files: replaced by `master.py install`
    plugins/                        # project plugins including the optional task progress plugin
      my_feature.py
      _helpers.py                   # names starting with "_" are not loaded as plugins
    session-master-config.json      # "plugins": {...} (folders, enabled/disabled lists, one config section per plugin)
~/.cache/claude-master/<project folder name>/   # state dir (CLAUDE_MASTER_DIR overrides)
  plugins/<plugin>/                 # per-plugin state: api.state_path(NAME) files + plugin.log (api.log)
```

The kit ships example plugins in `examples/plugins/` (not loaded until copied): `task_progress.py`, `master_notes.py`, `rag_index.py`.

**Install a plugin.**

1. Create `session-master-kit/plugins/` and copy or write a `.py` file there, for example `cp <kit>/examples/plugins/rag_index.py session-master-kit/plugins/`.
2. Configure it in `session-master-kit/session-master-config.json` (all keys optional):
   ```json
   "plugins": {
     "enabled": ["rag_index"],
     "disabled": [],
     "dirs": ["session-master-kit/plugins"],
     "files": [],
     "rag_index": {"every": 10}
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

**After a kit install.** Check the replacement notice for `plugins/task_progress.py` and run `master.py plugins --check`. A mismatched `requires` declaration skips the plugin. In API 11, every `loop_tick` registration needs an explicit interval. For example, use `api.on("loop_tick", check_queue, interval_seconds=300)` with `requires = ">=11.0"`. A missing interval fails registration. See [periodic plugin work](PLUGINS.md#53-periodic-plugin-work).

**Optional plugins.**

- **Task progress and the task loop** (`task_progress.py`): see [Task loop and lease locks](#task-loop-and-lease-locks). With the plugin installed, a percentage reported with `t-est --pct` wins, including zero; otherwise progress is active elapsed time divided by the estimate, held at 99 % until completion. Idle and blocked states pause a running estimate. A started task (in progress, review, or paused or blocked after work began) without an estimate or percentage gets a fallback estimate in the dashboard: the median active time of finished tasks of the same project and category, else the same category, else all tasks (each scope needs 3 finished tasks, samples count at most 4 hours), else 30 minutes. For a running agent, the fallback uses at least 30 minutes and counts only work since the earliest active agent started. Total elapsed time includes earlier attempts. The progress source is `similar` ("est. from similar tasks"). A typed estimate or percentage always wins, and nothing is written to the ledger or the database. A task that is not started shows no bar. Update the project's copy from `examples/plugins/task_progress.py` for a fresh elapsed clock and automatic percentage estimates after reopening a task.
- **Master notes** (`master_notes.py`): sub-agents use `q-request` to save a structured question request to shared plugin state and notify the master inbox. The master reviews with `q-requests`, then `q-promote` creates a real master-owned `Q` entry or `q-dismiss` records the reason. `api.ask` and `q-add` stay master-only. Append-only improvement ledger: record fixes with `improvements add --kind bug`, including evidence and the task ID; the verified master appends to `docs/master-improvement-ledger.jsonl`. `improvements comment MI-0001 --text "..."` (or **Comment** in the dashboard) adds a timestamped instruction. When idle, run `improvements queue` and execute the resulting numbered tasks; existing links and blocked notes are skipped. See [PLUGINS.md section 14](PLUGINS.md#14-master-notes-and-sub-agent-question-requests).
- **Search index keeper** (`rag_index.py`): see [Search](#search).

## Providers and quotas

**First install.** For a project without provider settings, the installer enables Claude Code (`claude`), Codex (`gpt`) and Ollama (`ollama`) for delegation. The same first install sets the quota thresholds to a low-quota warning at 5% remaining and an automatic skip at 2%. It also saves each provider's complexity, instructions and, where listed here, role limits: Claude Code `master_context` 500000, `agent_context` 230000, `research_context` `max`; Codex `master_context` 272000, `agent_context` 120000; Gemini `agent_context` 200000. The window of the model in use caps them. **Load default rules** in the dashboard sets these values again for the enabled providers other than the master's. Upgrades and reinstalls keep the provider preferences already saved. Each provider still needs its CLI and credentials or a local model. Other hosts can run the master. To delegate to one, turn on **Providers → All** and enable that host.

**Data routing.** Delegated agents can send briefs and project content to a different provider. Review the enabled providers before assigning work. **Providers → Settings → Master provider only** follows the current host for delegation. The helper LLM has separate routing and can use other installed CLIs in this mode. Set `helper_llm.enabled` to `false` to disable it.

**Providers.** The `session-master-kit/smk/providers/` package holds one file per AI host (`base.py` is the interface). The registry in `smk/providers/registry.py` lists the ids in `PROVIDERS` (detection and display order; the first id is `DEFAULT_PROVIDER`): `claude`, `gemini`, `gpt`, `cursor`, `windsurf`, `cline`, `opencode`, `aider`, `copilot`, `kiro`, `kimi`, `ollama`. Each provider has CLI, process and environment detection, `PROVIDER_METADATA`, `DEFAULT_MODEL_TIERS`, tool aliases and hook wire-protocol adapters. Transcript parsers are available for providers with supported local records. Local Ollama models cost $0. Detected executables: `claude`/`claude-code`, `agy`/`antigravity` (including `--add-dir=<repo>`), `codex`/`@openai/codex`, `kimi` (Kimi Code, config under `~/.kimi-code` or `$KIMI_CODE_HOME`). For Claude Code the nearest ancestor process whose command is `claude` / `claude.exe` (quoted paths with spaces handled) or `node`/`bun` running a claude-code script is the session.

**Dashboard settings.** The Providers settings (also `PATCH /api/v2/settings`) manage the allowed session providers, model tiers, provider limits and free-text routing instructions, the global delegation instructions and the quota thresholds. They reach the master through `main-context-hook.py` as `PROVIDER POLICY`, `PROVIDER ROUTING` and `DELEGATION INSTRUCTIONS`. Model discovery uses the OpenAI catalog from Codex `model/list` and Ollama `GET /api/tags`; these checks run no inference. The dashboard caches a complete Codex result for 60 seconds and retries failures after 15 seconds. A missing CLI or failed probe shows an availability warning. Other providers take manual model IDs; configured tiers still guide routing. Each provider has one context limit for the master, one for sub-agents and one for deep research (see [Context limits and compaction](#context-limits-and-compaction)); the next-task loop defaults to enabled. Saving sends only the fields that changed. Settings are stored in `general-settings.json` in the state dir. **Tier question.** `master.py claim` adds one open question for each enabled provider (`enabled_providers`; the session's provider while `follow_master_only` is on) whose tier table has no usable model: a tier with no name, or a name that equals or is contained in none of the provider's model ids when the list (`provider_models` in the configuration, else the built-in known models) is not empty. Aliases and family names match as substrings (`opus` matches `claude-opus-5-5`, `_` reads as `-`). The question lists all missing tiers of the provider, recommends per tier the first listed model of that family (`family_tier`; "no listed model fits" otherwise), defaults to (a) use the recommendation (to (b) keep the names when a tier has none), and names `model_tiers.PROVIDER` in the configuration or the dashboard Providers settings as the place to apply it. Its Where field `tier-models:PROVIDER:TIERS` is the key: no second question while one for the provider is open, none again for the same tier set once answered. A provider without a list gets no question, and the check makes no network call. Nothing is configured automatically.

**Quota checks** (`provider_quota.py`). Run `python3 -I session-master-kit/provider_quota.py status|check <prov>|set <prov> --remaining-pct N [--window weekly|daily|5h] [--resets-at ISO]|clear <prov>`. Sources, first match wins:

1. live account limits through the authenticated `codex app-server` for Codex and the signed-in GitHub CLI (`gh`) for Copilot;
2. a manual or dashboard override (`quota set`, expires at its `resets_at`);
3. the optional `provider_quotas.probe_commands.<provider>` command (JSON with `remaining_pct`, or text where the number before `%` is the remaining percentage; string commands run through `sh -c`, on Windows through `cmd`);
4. provider-native signals (Codex rollout rate limits, `agy usage --json` and the Antigravity 429 log for Gemini, Claude rate-limit errors in transcripts, which only ever yield 0 % or nothing), then recent transcript rate-limit errors;
5. local 24 h / 7 d budgets (`provider_quotas.budgets`).

**Login required.** When a quota probe reports HTTP 401, an expired token or a missing login, the Providers panel and `provider_quota.py status` show the sign-in command. For example, run `codex login` for Codex, then `python3 -I session-master-kit/provider_quota.py status --refresh` to check again. Copilot checks the worker token live. Its GitHub login errors apply to that check only. Without a worker token the GitHub CLI login is advisory.

For a saved login failure, until the probe succeeds, `check` exits with code 2 and reports `login_required` with no percentage. The kit skips that provider for new jobs, including explicit provider selections, even with `skip_exhausted` disabled. The state folder records the failed probe source in `provider-login-errors.json`. A timeout, cached telemetry or a manual quota override cannot clear the warning.

**Retiring a custom probe.** If you removed a failed command from `provider_quotas.probe_commands.<provider>`, run `python3 -I session-master-kit/provider_quota.py retire-probe <provider>` for that provider. The command clears only that custom probe failure after a fresh authenticated account reading and a successful locked update. If the provider has no built-in account probe, restore the command and run `check <provider> --refresh` to retry it. A command still configured under the same provider key uses this ordinary retry path.

A Claude percentage such as "1 % weekly" therefore comes from a manual override or the status line. `statusline.py` (settings.json `statusLine`) reads the JSON Claude Code sends on stdin, prints one line (`Opus · 5h 12% · week 13%`) and writes `rate_limits` (5 h and weekly used percentages, reset epoch) to `<state dir>/claude-statusline.json`. `provider_quota.py` reads it as the Claude allowance (windows past their reset are dropped; a file older than `provider_quotas.claude_statusline_stale_hours`, default 6, is marked stale) and, when the file is missing or older than `provider_quotas.claude_usage_ttl_seconds` (default 300), refreshes it with `claude -p /usage` (headless hosts draw no status line). The script itself uses no network and fails open.

Copilot's optional account snapshot comes from `gh api /copilot_internal/user` with a five-minute display cache per state folder for the GitHub CLI account. Worker token readings bypass that cache and are never saved. The provider card and Model tiers dialog show the plan, the remaining units for each reported allowance, the reset date and the overage setting. Free-plan premium requests with zero entitlement are marked **Not included**. OpenCode shows **No published limit** when no quota percentage is known. A recent HTTP 429 in its store can trigger **Rate limited** with the percentage still unknown.

**Reserved allowance.** `provider_quotas.reserve.<provider>` keeps a scarce allowance for chosen kinds of work: `{"floor_pct": 20, "kinds": ["art"], "hard_stop_pct": 5, "stale_hours": 24}`. While the provider has less than `floor_pct` left, `brief` recommendations, helper backends (`cached_order`) and tasks bound to it with `t-set --only-provider` (held with the reason in `t-list`, loop hints and `brief`) skip it for every kind not listed in `kinds`; the listed kinds (`--kind art`, or the task category) may use it while more than `hard_stop_pct` (default: the block threshold) is left. The recommendation prints, for example, `gpt: 13% reserved for art, resets in 5 days; next eligible: claude`. A reading older than `stale_hours`, a provider without a reading and a reading whose reset time has passed never exclude it; the note says `reading is 30 hours old, reserve not applied`. An explicit `--provider` still wins. Without the section nothing changes.

**Low-reserve instructions (Limits dialog).** Below the Instructions field of a provider's Limits dialog, "Low below (%)" and "Low-reserve instructions" set the same reserve from the dashboard (`provider_rules.<provider>.low_below_pct` and `.low_instructions` in the general settings, saved through `PATCH /api/v2/settings`). It is one setting with `provider_quotas.reserve.<provider>.floor_pct`: the dashboard value wins and, when it has text, so do its kinds. Empty text with no configured entry has no effect. While the provider's fresh reading is below the value, `brief`, loop hints, helpers and launches apply the text: `only: art, video` (only these kinds may use the provider; others are routed elsewhere), `not: code` (only these kinds are kept away), `use: PROVIDER or MODEL` (the provider is skipped and the named provider preferred); several forms are separated by `;` or new lines. Any other text has no effect on scoring and is printed word for word in the recommendation and in a `LOW-RESERVE INSTRUCTIONS` block of the job brief. Above the value the normal rules apply again, also after a reset or when the reading is stale (the recommendation then says so). The provider row shows `low now: 8 % left` while it applies.

**Reviews of the selected project.** With a project registry, `brief` ranks models by the verdicts recorded for the selected project only and prints `4 local reviews`, or `using quota, too few reviews` when no model of the kind has three judged runs there (the quota order decides). Without a registry all verdicts are pooled as before.

**OpenRouter free requests.** With an active OpenRouter login, the OpenCode row also shows the remaining free requests for the UTC day. This count has no effect on OpenCode's quota, availability or ranking. Set `provider_quotas.openrouter_free_requests` to `false` to disable the lookup and hide the count. By default the kit reads the key from OpenCode's database in read-only mode, falling back to `auth.json` in the same directory. It sends the key only to `GET https://openrouter.ai/api/v1/key` and refuses redirects. Each state folder caches only the attempt time and the reported counts. Requests are at least ten minutes apart, including after failures. The line is omitted when no current count is available.

The dashboard reads usage metadata from `$COPILOT_HOME/session-store.db` (default `~/.copilot/session-store.db`) and `$XDG_DATA_HOME/opencode/opencode.db` (default `~/.local/share/opencode/opencode.db` on all platforms). It matches session working folders to the project and its registered copies. OpenCode usage includes the cost recorded by the host, including $0 for free calls. Copilot cache reads and writes each appear once in their own series. Token Usage also reads registered jobs’ private session stores. Each model request counts once, including on resume. The launcher prints the new model requests and credits for each run and the nominal premium requests reported by the CLI for the session. Where recorded, the USD figure is the [value of the credits consumed](https://docs.github.com/en/copilot/concepts/billing-and-usage/individuals/billing) at $0.01 per credit. Included usage carries no additional charge. Older records without a credit value use the model price estimate. A provider can implement `usage_events` for usage recorded outside transcripts.

`main-context-hook.py` reports `QUOTA LOW WARNING` at 5% remaining or less and `QUOTA SKIP` at 2% or less for new projects with automatic skipping enabled. Projects without saved or configured thresholds use the same 5% and 2%. The hook reads cached results for enabled providers. The dashboard and `provider_quota.py status|check` refresh the caches. `quota check` without `enabled_providers` suggests only providers installed on this machine.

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

**Top and deep models** need a reason and a context limit, with every provider: `--model-reason TEXT` (20 to 500 characters; a brief's `MODEL: ... (reason: ...)` line counts) and `--context-limit N|research|max|max-window` (the limit of a registered brief or its `CONTEXT:` line counts). `--context-limit` also works on a follow-up.

**Ground rules** are the kit template plus the lines the provider adds. A file or `false` in `agent_ground_rules`, or `--ground-rules FILE`, replaces both. `"agent_kind_efforts": {"gpt": {"sweep": "medium", "code": "high"}}` sets the effort by provider and job kind; in place of a text, `{"effort": "xhigh", "below": 30, "then": "high"}` gives `high` while less than 30 % of the weekly allowance is left and `xhigh` otherwise, also when the allowance is unknown; `--effort` and a brief's `EFFORT:` line win. The `review` entry is the effort of reviews: it also beats a brief whose effort is only the default of its model tier.

**Order of a brief.** Rules line and standing instructions first, then the job name, task number, date, work folder and task. `agent-run`, `brief-launch` and the Agent hook check this before the start (`smk/agents/prompt_order.py`); only clear cases are refused, a late status or report form, or such a word in a title on line 1, is a hint, and a brief without a rules line is not judged. The hashes of the fixed part and the cache tokens of first requests are in `prompt-fixed.json` of the state folder, per project, kind, provider and model; the tokens of a start without a set model are not counted there.

### GitHub Copilot CLI

| Capability | Support |
|---|---|
| Project hooks | With a project registry, session start supplies project handovers. For a standalone installation, read `docs/handover.md` during [session start](#session-start). Session start supplies notices. For the claimed master, `agentStop` delivers updates at the end of a turn, checks questions, the inbox and handover and can request another turn. |
| Native subagents | Tool hooks carry the native agent ID. The lifecycle hooks provide the ID for file claims and release that agent’s claims at the end. |
| Compaction | `preCompact` saves the master snapshot and refreshes the generated handover. Copilot controls manual and automatic compaction. The [self-compaction extension](#context-limits-and-compaction) requires an open interactive or ACP session. |
| Context and usage | Master context follows the claimed session. Usage includes the local and managed session stores. [Session log search](#session-logs-log-searchpy) supports project and topic filters. |
| Managed agents and reviews | Run foreground and queued jobs, resume exact sessions and poll for messages. Enable Copilot in Providers and turn off **Master provider only**, including for explicit jobs. To include Copilot in automatic reviewer selection, enable **Use for reviews** under Model Limits. Copilot can be named explicitly when no review choice is saved. A saved untick excludes it. Existing projects retain their delegation settings on upgrade. |

Install `copilot` and sign in on the worker machine. With `COPILOT_GITHUB_TOKEN` set, the launcher uses the same token for the GitHub CLI (`gh`) allowance check and Copilot. Otherwise the GitHub CLI account may differ. Its balance is advisory and Copilot selects the model automatically.

```sh
python3 -I session-master-kit/master.py agent-run example brief.md --provider copilot --model mid
python3 -I session-master-kit/master.py agent-run --follow-up example correction.md
python3 -I session-master-kit/master.py queue agent review-example review.md --task 12 --provider copilot --kind review
```

- All four tiers default to automatic selection. With a verified Pro plan, a tier or `--model` can name a GitHub model, with `--effort` where supported. Free uses automatic selection without a pinned model or effort, keeping the saved tiers for a future plan change. Numeric context limits go in the brief. The CLI has no exact token cutoff flag. Reviews check the session for compaction and the last request against the assigned limit.
- The worker uses `WORK/copilot-home` as its private `COPILOT_HOME`. The existing GitHub sign-in must work in that home. Each launch checks the kit guards before starting Copilot. The `sessionStart` hook supplies the assignment on launch and resume. A missing hook fails the job. The pre-tool hook runs the kit's tool, brief and install checks, including each path in a patch. The job uses no folder trust flag or custom model provider.
- Available tools are `view`, `grep`, `glob`, `create`, `edit`, `apply_patch` and the platform shell. The model determines which tools are available. Native write grants cover the work folder and status file. For each additional file, put `WRITE: src/a.py` on its own line in the brief. Use a project-relative path with forward slashes and no spaces. Prose grants no writes. Copilot's private home is excluded. Commands requiring interactive approval are refused. Use literal paths without permission-pattern metacharacters. The kit does not grant blanket shell, URL or path access.
- The 60-minute default accepts `--limit MINUTES`. A clean finish requires a nonempty answer and a fresh final `STATUS: DONE` line. An unfinished job or an in-session quota stop exits 3. When the worker token is set, unavailable or exhausted allowance prevents launch with exit 4. A timeout exits 124. The job folder contains session and model details in `copilot.log`, a diagnostic category in `copilot.stderr.log` and the answer in `final.md`. Keep the folder to resume the exact session after a kit update. Cleaning it removes the session and its detailed usage.

**Claude jobs of an added project** run in its folder with the hooks and permissions of the home's `.claude/settings.json` (and the permission for the MCP servers named for the job) and with the project's `rules` files in the system prompt. Without that settings file the job starts with a warning and uses the project's own settings.

**Fixed part of a Claude job.** With hard rules (`hard_rules_file`, `hard_rules_areas`), `agent-run` puts the rules core, the shared rules, the project's `AGENTS.md` and the rules areas of the job kind into the system prompt, in that order and with nothing of the job in it, so that all jobs of one project and kind start with the same text and read it from the prompt cache. The job is told not to read these files again. A `CLAUDE.md` of the home which imports the handover is not loaded by the job; its other text and imports are part of the fixed part. A launched agent gets no handover at the start of its session.

A follow-up uses the saved session ID, model, effort, working directory and sandbox. It reopens the record and sends only the new text. For a job that predates the registry, supply both `--provider P` and `--work-dir DIR` on the first follow-up. The launcher reads quoted assignments from `session.env` as data. If that file is missing, it checks the Codex startup header, the saved `agy.json` response or the Kimi stream in `kimi.log`. The current project sandbox policy applies to imported jobs.

| Provider | Full job | Sandbox |
|---|---|---|
| `gpt` (default, aliases `openai`, `codex`, `codex-cli`) | `codex exec -c allow_login_shell=false` with the prompt on stdin | `workspace` (default) gives `--sandbox workspace-write` and adds the job folder and shared index folder (`SESSION_MASTER_RAG_DIR` or `.smk/db/` of the project) as writable directories |
| `gemini` (alias `agy`) | Antigravity CLI with JSON output and a saved conversation ID | Default CLI permissions and the same read-only git guard |
| `copilot` | GitHub Copilot CLI with JSON events and `--resume` | Private job hooks and scoped file grants |
| `kimi` (aliases `kimi-code`, `kimi.ai`) | `kimi -p` with `--output-format stream-json` and `-S` for follow-ups | Kimi prompt-mode auto permissions and the same read-only git guard |
| `claude` (alias `claude-code`) | `claude -p` with `--output-format json --verbose` (all messages: a session woken again after its end adds one result per part, and the tokens of all of them count), `--resume` for follow-ups, `--add-dir` for the job and index folders and a lean start (below) | The project's own Claude Code settings, hooks and permissions apply, with the same read-only git guard. The launcher never passes a permission mode or a flag that disables hooks, and a tool call that needs a prompt is denied |
| Other providers | Agent jobs unsupported | — |

Before starting, the runner checks quota and login state. It warns at 10% remaining or less and refuses at 2% or less. Gemini also requires at least 2% in its five-hour window when available. A low balance returns 4 before registration or changes to job files. Unknown quota permits launch except for Copilot with an explicit worker token. That case requires a GitHub allowance reading.

For all foreground providers, `--limit MINUTES` accepts positive fractional minutes. Without it Claude Code and Codex jobs have no runtime limit, Gemini jobs 180 minutes and Kimi and Copilot jobs 60; `--no-runtime-limit` is accepted for the first two. A timeout stops the worker process group and its descendants and returns 124. On POSIX, an inherited launch token also identifies detached descendants. The watchdog warns when an active process tree exceeds 45 minutes and the agent wrote no status line or progress note for 45 minutes, and includes its deepest command. Gemini requires a JSON response with a nonempty answer and a fresh `STATUS: DONE`. A `sweep` job can finish without a status file. On early exit 3 or an unfinished response, Gemini checks quota and resumes the same conversation up to three times within the original deadline. A block, failure or handoff stops continuation. Unfinished jobs return 3 and retain their work. A malformed response or changed conversation ID fails the run.

Kimi Code jobs use the configured CLI model by default. Set `model_tiers.kimi` or `--model` to a configured Kimi model alias to select another model. Prompt mode enables auto permissions itself (the explicit `--auto` flag conflicts with `-p`). The job and index directories are passed with `--add-dir`. To replace auto-discovered skills, use `--provider-arg=--skills-dir --provider-arg=DIR`. Follow-ups use the saved session ID instead of `--continue`, which selects the latest session in the working directory. The final assistant reply and `session.resume_hint` are read from stdout. `kimi doctor` validates the local configuration without an API request. Kimi stream JSON does not report token totals or account allowance, so those values are unknown unless supplied independently.

**Secrets in the environment.** Agents, helper CLIs, the build check, queued commands, `heavy` commands, the test command of `merge-copies` and the kit's test runners start without the variables that look like secrets: the name holds the word KEY, TOKEN, SECRET, PASSWORD, PASSWD, PASS, CREDENTIAL, CREDENTIALS, PAT, APIKEY, ACCESSKEY, SECRETKEY, PRIVATEKEY, APITOKEN, AUTHTOKEN, PGPASSWORD, PASSPHRASE, SSHPASS, PW, KEYS, TOKENS, SECRETS or PASSWORDS between underscores (`TOKENS` does not count in a name that also holds the word `MAX`, such as `MAX_TOKENS`), or ends in `_PWD` (any case; `PWD` and `OLDPWD` stay), or the value holds a URL with `user:password@`. `PATH`, `KEYBOARD_*` or `SSH_AUTH_SOCK` are not affected. The started CLI keeps its own sign-in variables (Claude: `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `CLAUDE_CODE_OAUTH_TOKEN`; the API key and auth token still need `agent_api_keys.claude`; Codex: `OPENAI_API_KEY`; Gemini: `GEMINI_API_KEY`, `GOOGLE_API_KEY`; Copilot: `COPILOT_GITHUB_TOKEN`; Kimi: `KIMI_MODEL_API_KEY`; Aider: `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `DEEPSEEK_API_KEY`, `OPENROUTER_API_KEY`). Cloud account credentials (`AWS_*`, `GOOGLE_APPLICATION_CREDENTIALS`) are never kept by themselves: Claude on Bedrock or Vertex and Gemini on Vertex need them listed in `agent_env`. `GH_TOKEN`, `GITHUB_TOKEN` and a proxy URL with a password (`HTTPS_PROXY`) stay out too unless listed. A project that needs other ones lists their exact names: `agent_env: ["NAME"]` for the home, `projects.KEY.agent_env` for an added project. The first line of an agent's log names what was left out, never a value. This keeps keys out of the environment and the logs; it is no barrier: an agent that may read the user's shell profile or credential files can still find them, and a login shell (`zsh -l`) reads the profile again and so gets the keys back.

Claude Code jobs use the model and effort of the tier (`--model`, `--effort`) or the CLI's own default. The prompt file is named in the message (`Read the instructions in prompt.md and carry them out.`). The JSON result supplies the final reply (written to `final.md`, and to `report.md` unless the job wrote that file), the session ID for `--resume` and the token count (input, cache and output tokens). A missing result, session ID or reply, or `is_error`, fails the run. `--provider-arg` accepts `--add-dir`, `--max-turns`, `--max-budget-usd` and `--append-system-prompt`; permission, hook, output and session options are refused. The child is an agent: the launcher removes the parent session's variables (`CLAUDECODE`, `CLAUDE_PID`, `CLAUDE_SESSION_PID`, `CLAUDE_CODE_SESSION_*`, `CLAUDE_CODE_CHILD_*`, `CLAUDE_CODE_MESSAGING_*`, `CLAUDE_CODE_ENTRYPOINT`, `SESSION_MASTER_PID`, `SESSION_MASTER_SESSION_ID`, `SESSION_MASTER_FENCE_TOKEN`, `SESSION_MASTER_PROVIDER`), so it never acts as a second master. `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` are removed too, so the job uses the subscription login. A project that bills through an API key sets `"agent_api_keys": {"claude": true}` in `session-master-config.json`. The diagnostic output goes to `claude.stderr.log`.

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

The default work folder is `.smk/agents/JOB` of the job's project (`tooling.agent_cache_dir/JOB` when that is set). Inspect `prompt.md`, `codex.log`, `agy.log`, `claude.log` or `kimi.log`, and the final `report.md`. Gemini keeps numbered follow-up and continuation prompts and the latest stdout and stderr in `agy.json` and `agy.err`. Kimi captures its diagnostic output in `kimi.stderr.log`. The launcher prints the exit code, token count, elapsed seconds and report. It appends one record per run to `<state>/agent-runs.jsonl`, including usage across continuations. Use `--runs-log FILE` for a second JSONL destination.

After queued messages, the launcher can finish the current unarchived job once the worker exits, the run and launcher still match, history is saved and there is a final status (or a successful `sweep` with no status file). Check the outcome. For incomplete runs reconcile the evidence before manual `agent-done`. Keep manual usage and verdict records where required. Task review, approval, closure and work-folder cleanup remain separate.

## Helper LLM (optional local model)

A free model on an Ollama-compatible server (this machine or another one on the network) can take small background jobs whose result no agent step depends on. It is on by default whenever a backend is available (an installed AI CLI, or Ollama with a configured model) and never needed: every call has a deadline and a fallback without the helper, only one request runs at a time per state folder, and hooks never call it (`session-master-kit/helper_llm.py`).

**Embedding cache.** `master.py helper index [--docs] [--code] [--limit N]` embeds every indexed doc section and code symbol with `embed_model` (`POST /api/embed`, older servers `/api/embeddings`). Vectors are cached per model and text in `.smk/db/helper-embed.sqlite` of the home. An unreachable or failing server is skipped for `down_ttl` seconds (`<state>/helper-llm-down.json`), so a sleeping host costs one short connection attempt.

**Commands.** `master.py helper status [--json]` prints the configuration, whether the server answers, whether the configured models are installed (`GET /api/tags`), every provider with its binary, headless capability, enabled flag, model and last latency, and the median and last latency per operation. `master.py helper ask [--backend B] [--model M] [--timeout S] [--system TEXT] [--json] PROMPT` (or `-` to read the prompt from stdin) prints one answer; exit 3 when the helper is off, busy or every backend fails. Timings, counts and the backend name go to `<state>/helper-llm.jsonl`; prompts, queries and answers are never written.

**AI CLI backends.** Besides Ollama, `helper ask` can use the AI agent CLIs installed on the machine: one non-interactive call each (prompt on stdin or as one argument, a fresh temp folder as working directory, no tool or edit permission where the CLI has such a flag, process group killed at the deadline):

| Backend (provider id) | Command | Prompt |
|---|---|---|
| `claude` | `claude -p --no-session-persistence --safe-mode --tools= [--model M]` (default model `haiku`) | stdin |
| `gemini` (`agy`) | `agy [--model M] -p PROMPT` | argument |
| `gpt` (`codex`) | `codex exec --sandbox read-only --skip-git-repo-check --ephemeral [-m M] -` | stdin |
| `opencode` | `opencode run [-m M] PROMPT`; only free models (`opencode/...-free` or `...:free`) | argument |
| `aider` | `aider --no-git --no-auto-commits --no-pretty --no-stream ... [--model M] --message PROMPT` | argument |
| `copilot` | `copilot -p PROMPT -s --no-ask-user --no-custom-instructions --deny-tool=shell --deny-tool=write [--model M]` | argument |

Cursor, Windsurf, Cline and Kiro have no headless mode here and are only detected. Detection is `shutil.which` (cached per process, no network). Backends are tried in order until one answers; a timeout (the budget is split between the backends still to try), a non-zero exit or an empty answer goes on to the next one. A `backends` list enables its entries in order. The default `auto` uses cached quota and breaks ties in the order ollama, opencode, claude, gemini, gpt, copilot, aider. Exhausted backends are skipped. An explicit `enabled_providers` list restricts the helper to installed CLIs on that list. With **Master provider only** or no list, automatic helper selection skips Copilot. OpenCode also needs a free model. Ollama counts as local and fails fast without a model. The master switch `helper_llm.enabled` is automatic: on when at least one backend is available; `false` or the environment variable `SESSION_MASTER_HELPER_LLM=0` forces it off. Models: `"backend_models": {"claude": "haiku", "opencode": "opencode/NAME-free"}` (Ollama uses `model`).

**Configuration** (`session-master-config.json`; all keys optional, values shown are the defaults):

    "helper_llm": {"enabled": null, "host": null, "model": "", "embed_model": "",
                   "timeout": 120, "connect_timeout": 1.5, "down_ttl": 60, "options": {"temperature": 0},
                   "keep_alive": null, "think": null, "ipv4_only": false,
                   "backends": [], "backend_models": {}}

`host` defaults to the `ollama_host` setting (then `SESSION_MASTER_OLLAMA_HOST`, `OLLAMA_HOST`, `http://127.0.0.1:11434`). `options` is sent as Ollama's `options` object (for example `num_ctx`, `num_predict`); `keep_alive` and `think` are sent only when set. Host names (`NAME.local`) are resolved IPv4 first (`getaddrinfo` with `AF_INET`), then with `AF_UNSPEC` when the name has no IPv4 address; the address is cached for the process and the original `Host` header is sent. macOS otherwise waits about 5 s per new connection for the IPv6 answer of an mDNS name. `"ipv4_only": true` skips the `AF_UNSPEC` fallback (a name without an IPv4 address is unreachable); the Ollama model checks in `smk/providers/` follow the same switch. Loopback, address literals and https URLs are used as given. `"enabled": null` (or unset) = automatic. `"helper_llm": true` is short for `{"enabled": true}`. `SESSION_MASTER_HELPER_LLM=0` (or `off`) switches the helper off for one process, `1` (or `on`) switches it on. Pick small models: an embedding model such as `nomic-embed-text` (about 0.3 GB) for `helper index`, a 1-8B chat model for `helper ask`. A server that keeps only one model loaded swaps models between chat and embedding requests; give such a host one job type.

## Task loop and lease locks

### Task loop (plugin `task_progress.py`)

The task loop brings ready work and blockers to the verified master session of the current claim. It skips paused sessions and providers with `task_loop_enabled` set to false.

The dashboard's **Task Loop** panel holds every Task Loop setting: automatic next task per provider, inbox reminders, scheduled tasks and event notices, with the loop status and the values set only in the configuration file (agent limit, require quota, loop intervals, keep awake). Edit reminders and intervals there, then use **Save changes**; **Edit text** opens the text of a reminder or scheduled task and its Delete button. Each row has an enabled switch and shows its source. `user` identifies custom reminders and project-defined schedules. `system` identifies built-in presets and core services. `plugin: <name>` identifies the plugin providing a reminder or callback, such as `plugin: task_progress`. Editing text or timing leaves the source unchanged. These controls require the current [task_progress.py](examples/plugins/task_progress.py).

- Add, edit or delete recurring reminders. They send text to the master's inbox. The built-in task review still checks for open work before posting.
- Existing dated tasks from `task_loop.recurring` appear separately. Editing a task preserves its project, priority and other scheduling options. Removing a schedule leaves already created tasks in the ledger. A schedule can run every 5 minutes or less often; the next task is added only after the previous one is closed.
- Choosing another time unit converts the number, so the interval stays the same.
- **Special conditions** use live events or generated messages. Disable any of them or adjust a numeric delay. Event triggers and configured time windows stay fixed. Question review sends a message only when questions need attention. Daily document suggestions use the same switch as SQLite.
- Each registered `loop_tick` callback appears under **Special conditions**. You can switch it off or override its interval. The task loop checks it once per round, so an interval shorter than the loop cycle still runs at most once per round.
- Set project defaults in `task_loop.nudges`. For example, `"custom_review": {"enabled": true, "seconds": 7200, "text": "Review the build queue"}` adds a reminder every two hours. Dashboard changes are local overrides in `general-settings.json`. The project file remains unchanged.

- **Read current progress.** The ledger determines which tasks are open, paused or waiting for a dependency. A tracked answer can release a wait while still awaiting action by the master. Use `q-handled` after acting on it. Progress commands and the dashboard combine those facts with the registered worker and estimates. A brief alone does not start a worker clock. A progress hold set with `t-est N --state blocked` survives a dependency release. Add a missing reason with `t-est N --note "waiting for review"`.
- **Check an automatic correction.** Dashboard reads, `t-progress` and `task-loop-check` leave recorded progress unchanged. The background loop can clear an obsolete generated pause or stop an automatic clock tied to the exact finished run. It leaves conflicting evidence and manual holds for review. Inspect `t-progress --history N` for changes. The project ledger records automatic corrections with progress history. Rows without a recorded run remain unbound.
- Check the verification timestamp and drift count in the dashboard. Every 60 seconds the active loop compares task links, worker identities and progress under the current master. A missing verification or one over two minutes old is stale. Drift describes the last sample and does not authorize closing a task; the panel names each reason in words with its count. A task blocked on the agent which works for it, a finished run with closed tasks whose process cannot be verified, and a run closed more than a day ago or with `agent-done --result` are no drift. The last verified worker exit sends automatic progress to review or preserves a block. Reopen a closed task in the ledger before sending another estimate.
- Periodic verification and `procs` use the same provider evidence for registered native workers. They match a provider ID or a unique path or brief name under the current owner and parent thread. Only a live match confirms activity. Hourly reminders for tasks linked to a possible native worker wait for the next verification sample. A native finish alone leaves the assignment reserved until the worker reports or the master closes it.
- **Dependency reminders.** On the next eligible background tick, the task loop posts each newly closed dependency once (`T<n>: T<m> closed, t-resume, t-est or t-done.`). It posts a ready message (`Start T<n>: dependencies closed.`) when the last one closes and the task is free to start. A later task update acknowledges earlier closures. The loop remembers posts across restarts and checks reopened dependencies again. A blocked or in-progress task without a dependency, open question or running agent gets an inbox reminder (`T<n> TITLE (STATE): no owner, update or t-block.`, the title cut to 40 characters). `t-est N --state blocked` alone suggests `t-block` for an untracked hold. The reminder for a task without owner, update or block repeats after 1 hour (the set time), then with doubling pauses up to 8 hours; a change of its progress state, of its progress update time (`t-est`) or of its ledger status brings the first pause back, other changes of the task (title, category, provider) do not.
- **Task review.** Every hour the background loop posts `Review active tasks, close released ones.` to the master's inbox if an open task or a task marked DONE, PRE-RELEASE needs review. Paused tasks, blocked tasks and snoozed in-progress tasks do not trigger it. The interval is remembered across restarts.
- **Recover a partial write.** Dashboard Start updates the ledger through `t-status`. If task creation times out, check `t-list` before retrying. If the task already exists, use its number with `t-est N` to supply only missing fields. Check `t-show N` before repeating an edit.
- **Repair closed task progress.** `t-est` rejects writes to tasks closed in the ledger or finished for pre-release. Use `t-reopen` or `t-resume` before reporting work on a new attempt. Run `master.py t-progress --repair` to restore existing progress rows for completed ledger tasks to done (100%). The command preserves history and estimates, records a correction, and leaves the ledger unchanged.
- **Snooze a stall warning.** For a long check on T42, run `master.py t-snooze 42 3600`. The verified master can snooze an open `in_progress` task for a positive whole number of seconds. The deadline replaces any earlier snooze. It appears in local time in `t-progress` and the dashboard Tasks panel, and as epoch seconds in `t-progress --json` under `snooze_until`. The normal stall check resumes at the deadline or when the task changes state. Snoozing leaves the last progress update and estimate intact. The watchdog also skips quiet status files for agents linked to the task. It still reports missing files.
- **Unassigned agents.** The background loop sends the master one inbox reminder per unassigned run (`JOB has no task: master.py agent-add ...`), even when quota limits prevent new starts. Replace `N` in the suggested `agent-add` command with the task number. The Context window panel marks the running agent **Unassigned** until it has a link.
- **Keep awake.** While any task is in progress or an agent is running, each background tick renews the master's one-hour keep-awake request, even when quota limits prevent new starts. When work stops, the request expires naturally. Set `task_loop.keep_awake` to `false` to disable loop renewals. The loop also respects `MASTER_NO_CAFFEINE=1`.

- **Parallel start.** Start ready tasks in priority order as soon as each agent has its own copy or an isolated file set; sequence only real conflicts and name them. The start hint is one line, `Start T1, T2 (order claude, gpt).`: `order` lists the usable providers for unbound tasks, within capability limits, by remaining quota (names only). A task is named in a `Start` post at most once per repeat time; a post leaves out the tasks that are not due. Tasks linked to running agents are skipped. To declare shared-tree writes, put `Files: path/to/file, another/file` on its own line in the task description. Claim those paths with `master.py lock-files JOB PATH...` before the shared edits. The hint defers overlapping file sets and names the path and holder. Tasks that need the same file can use independent copies if their changes can merge safely. For a dependency that genuinely requires sequencing, use `t-block N --on T123 "both tasks edit path/to/file"`.
- **Waiting work.** Hints (`Waiting: T1, T3 — REASON`) name waiting tasks and reasons such as live file claims, machine load, disk space, provider quota, a quiet machine run or a configured cap. These hints do not block the Stop hook. The loop skips tasks waiting on ledger dependencies. The dashboard Tasks panel and its settings show the configured project cap.
- **Retry conditions.** Use `t-list` for dependencies, progress holds and provider restrictions. With the updated progress plugin, `task-loop status` also shows why the current loop defers a start. The Tasks panel and task dialog show each reason with the condition that clears it. Dated dependencies show the earliest eligible time with its UTC offset. Other dependencies and capacity checks must still pass. Manual holds require an explicit update. Viewing a wait never schedules work or sends a reminder.
- **Worker waits.** Check `status-all` or the task row for the resource a live worker needs. Lease ownership is sampled at the start of contention. The recorded PID and acquisition time are advisory. An expired observation disappears on refresh. Neither a poll interval nor a lease lifetime predicts the release time.
- **Finished agent.** Once per agent: "JOB finished, T.. open: review, t-done or follow up.", when the agent's status file ends with `STATUS: DONE|FAILED|PARTIAL` (or the registry has `final`) and a linked task is still open and idle.
- **Handed-off agent.** "JOB handed off, T.. open: agent-done JOB --tokens N, then brief JOB --continue." (the agent reached its context limit: record its tokens, then start its successor), in every round until the successor is briefed or the job is archived. The agent uses no slot, and its tasks are not offered, not called stalled and stay `in_progress`.
- **All agents done.** An open task (not done, paused or pre-release) with at least one linked agent (registry `tasks`, the progress writer `t-est --by`, or the job name in the ledger status or note) and no running or orphaned linked agent gets `T<n>: agents done (JOB1, JOB2, +N): close or next step.` (the two newest jobs are named) in every prompt and, once per stop gap, in the stop hook. The background loop posts it with the usual repeat backoff. `t-est N --state blocked|review` silences it for a task kept open on purpose.
- **Inbox.** Unread master-inbox posts (the master's own excluded) add one line, `inbox: N unread (#a..#b, SENDERS): ...`, to the stop text; at the prompt the main context hook shows the inbox line, again only when it changed.
- **Stop hook** (`on_stop` plugin callback, `master.py stop-hook`): when the master stops with startable work, stalled tasks or a finished agent to review, the stop is blocked with the relevant lines. The same text is not repeated within `task_loop.stop_gap_seconds`, and `stop_hook_active` prevents loops. The background loop saves the lines of each round (`task-loop-lines.json`); the Stop hook uses them when they are this master's at most two rounds old and no file they were built from (ledger, agent registry, kit and saved settings, pause file) has changed since the round began, and observes the tasks itself otherwise; a skipped round removes them. The unread-inbox line is read anew.
- **UserPromptSubmit** (`on_prompt`): the same lines are added to the prompt context; a line is shown again only when it changed (see [Hook notices](#hook-notices)). Stalled tasks read `T<n> stalled >20 min: check its agent.`, tasks done in progress but open in the ledger `T<n> done/failed but open: t-done, or t-est --state idle.`, a quiet agent that may have finished `JOB may be done: read its output, agent-done.` and an orphaned one `JOB orphaned, T.. open: ...` (its session ended without a final STATUS line).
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
| `wake_batch_seconds` | 300 | window in which wake-ups of the master are collected, 0 = off (see [Collected wake-ups](#collected-wake-ups)) |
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
| `every_hours` | 24 | hours between runs, at least 5 minutes (`0.0833`) and at most 2^53-1 seconds; a fraction is allowed: `0.5` = every 30 minutes |
| `window` | none | instead of `every_hours`: `HH:MM-HH:MM` (local time; an end before the start lies on the next day, `22:00-02:00`; start and end must differ) or `HH:MM` (until the end of the day); one run per day |
| `cron` | none | instead of `every_hours` and `window` (only one of the three): a crontab line in local time, five fields `minute hour day month weekday` with lists (`1,15`), ranges (`mon-fri`), steps (`*/15`), names of months and weekdays, 0 and 7 = Sunday, or `@hourly`, `@daily`, `@weekly`, `@monthly`, `@yearly`. Day of month and weekday both given = either one fits |
| `project`, `priority`, `kind` | none | ledger project; `[priority: X]` appended to the text; kind for the allowance reserve rules (`provider_quotas.reserve`) |
| `ask_providers` | none | `"top"` (every enabled provider) or a list of provider ids: the task text names the top model of each provider that is usable now and lists the others with the reason (not installed, disabled, allowance used up, held back by a reserve) |
| `enabled` | true | `false` switches the entry off |
| `mode` | `tasks` | `questions` posts one nudge to the master's inbox instead of adding a task (see Question review below) |
| `min_age_hours`, `stale_days` | 24, 7 | mode `questions` only: how long a question must be unchanged to be named, and the age that gives the hint "asked more than N days ago" |

Rules: never a second open task of one entry (paused tasks count as open); after days of sleep or a restart one catch-up task at most; the last run is kept in `recurring-nudges.json` in the state folder (atomic write) under a lease, so several loops or sessions add one task; the step runs only while the loop is neither paused nor disabled; an invalid entry is skipped with one warning in the loop log (repeated after seven days).

Cron lines: a line which never fits (31 February) or cannot be read is refused with the reason. A new entry does not run for a time before the loop first saw it. A run missed while the machine slept or the loop was off comes once afterwards. A time which summer time skips runs once right after the jump, a doubled time once. A line changed while a task is open takes effect after it: the next run is counted from the last run. In the Task Loop panel the line can be typed for a scheduled task; its meaning and the next three runs stand below it, and an empty field returns to the configured schedule. The list "Today" in that panel, and `master.py recurring today`, show the scheduled tasks of the day with their times: done, running (a live worker has the task), waiting or still to come.

Commands: `master.py recurring` lists the entries with last and next run; `recurring today` prints the plan of the day; `recurring dry-run [ID]` shows the title, project and text that would be added and why nothing would be; `recurring run ID` adds the task now (master-only; still not while the previous task is open). `status` and the Tasks panel of the dashboard (`task_loop.recurring`, read only) show on/off, the open task and the next run. Automatic creation uses the current master's identity and fence. A failure records the attempt, error and next retry. Retries start at one minute and double up to one hour. A new master can retry immediately.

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

On a master question, `q-show N` of a question closed by `q-done N "reason"` ends with the line `Closed: reason`.

```json
"task_loop": {"recurring": [{"preset": "question-review"}]}
```

### Collected wake-ups

Every wake-up makes the master read its whole context again. `task_loop.wake_batch_seconds` (default 300, 0 = off) collects them in one window for ended agents and inbox posts. Whichever comes first opens it; later items never extend it. At its end `inbox-wait` delivers all unread posts and the held agents end.

- **Posts:** `inbox-wait` of the master delivers all unread posts together at the end of the window. The unread-inbox line of the Stop hook waits the same way, only while an `inbox-wait` of the master runs, and never when the stop is blocked for another reason.
- **Agent ends:** `agent-run` started by the live master session writes all records at the real end, then holds its exit until the window is over; the launcher of the first ended agent also names the others. A signal ends a waiting launcher at once. The job can get a follow-up meanwhile.
- **Never held:** posts from the dashboard (answers and messages of the user), from `services` and `smk-server`, posts with STOP, and allowance or disk alarms. They also release waiting launchers, and the waiting posts come with them. The same holds for a failed agent.
- **Task loop:** the posts `no owner`, `agents done` and `finished` of one task are shown as one line by `inbox` and `inbox-wait`, and none is posted while an agent of the task was started or ended within the window.
- **Counts:** `wake-hours.json` in the state folder holds per hour `wakes`, `nothing` (an `inbox-wait` that ended without a post) and the numbers per source (`inbox-wait`, `stop`, `agent-end`).

### Chains and groups of agent jobs

**Chain:** the master names the next jobs when it starts the first one; no other session and no agent can. Every brief file must exist and pass the start checks then.

```
python3 -I session-master-kit/master.py agent-run build-1 briefs/build.md --kind code --task 7 \
    --then check-1 briefs/check.md review --then doc-1 briefs/doc.md translate
```

- A job starts only when the one before exited 0 with a last status `STATUS: DONE` (a `sweep` job without a status file counts), it posted nothing to the master and its report says that it asks nothing: every report file of the job (`report.md`, `final.md`; at least one) holds the line `QUESTIONS: none` and no other line whose first word is `QUESTION`, `QUESTIONS` or `OPEN QUESTIONS`. A list mark, `#`, `*`, `_`, backquotes, a final period and the case do not matter; nothing else may stand on the line. A line `QUESTIONS: decided`, with any text behind it, which the master writes after deciding what was asked, counts as `none` and outweighs the other question lines. So write into every chain brief: "with no question write exactly `QUESTIONS: none`". Each job is a normal run with its own registration, token record, model and context limit; it takes the task, provider, root and time limit of the first one, not its `--model` or `--effort`.
- Before each start: the master lock is still the one the chain began with, no post with the word `stop` (any case) since then (posts of agent jobs and of the kit itself do not count), the provider is allowed and has allowance left, the disk limit is not reached.
- A stop signal to the launcher ends the chain at any moment: no further job starts and the exit code is 128 + the signal.
- The master wakes once, at the end, with one line per job. A chain that ends early is not held.
- At most 4 jobs. `procs` and `status-all` show `[chain a > b]` on the running job.

**Group:** jobs started with the same name wake the master once, when the last one ends.

```
python3 -I session-master-kit/master.py agent-run audit-a briefs/a.md --group audits
python3 -I session-master-kit/master.py agent-run audit-b briefs/b.md --group audits
```

- A job that fails (the same rule as in a chain) ends its hold at once and releases the finished members, with their lines; the running ones stay a group.
- A member whose launcher process is gone counts as ended. Longest hold: 2 hours. Urgent posts and a new master lock release the waiting members.
- A chain can be a member (`--then ... --group NAME`); it counts as running until the chain ends.
- A job that ends before the next member was started is not held for it: start the members together.
- Window off (`wake_batch_seconds: 0`): no groups; chains still work.

A launcher outside `agent-run` gets the same through `smk.agents.chain` (`chain_plan`, `job_result`, `run_chain`) and `smk.session.batching` (`group_join`, `hold_end`).

### Lease locks, heartbeat and backoff

`flock` and `msvcrt` locks (the guard lock, the ledger lock) vanish with their process, so they cannot go stale. Cross-process read-modify-write state that outlives a call (the task loop singleton) uses a lease file instead: `{pid, lstart, token, heartbeat, ttl, holder}`, created with `O_EXCL`.

- The holder refreshes `heartbeat` every ttl/3 from a daemon thread (`with lease(path, ttl, holder, timeout)`).
- A lease is reclaimed only when its heartbeat is older than ttl and `owner_state()` is `dead` (positive evidence), rechecked under the per-lease guard flock (`<lease>.guard`) so a holder that heartbeats meanwhile keeps it. A live holder, even one that stopped heartbeating (hung), an unknown owner (no process visibility, bad pid) and an unreadable fresh file are preserved; the waiter times out with `TimeoutError` instead of stealing.
- Failure modes: a killed or crashed holder is reclaimed ttl seconds after its last heartbeat (task loop: up to 30 s before a restarted loop can take over); a hung holder is kept until a human terminates it; an unknown owner is kept (retry with host process access).
- Backoff: waiters sleep `min(cap, base*2^n)` with 50-100 % jitter (`_backoff`, base 0.02 s, cap 0.5 s), so 5-10 parallel agents do not retry in lockstep. On Windows a wait for a file lock (`msvcrt`) is a wait in the system, asked again every 0.5 s so that Ctrl-C is seen; the lock is handed over at its release. On a network drive, or when the system refuses, it is polled with the same backoff (base 0.005 s, cap 0.1 s).
- Tests: `tests/default/test-kit-lock-lease.py` (guard recheck and ledger writes), `tests/default/test-task-loop-check.py` and manual `live-lock-lease` (ten contenders, SIGKILL reclaim and live, hung or unknown holders).

## Dashboard

The dashboard launcher waits for the child to report readiness on initial start and restart. The numeric
`dashboard-PORT.pid` in the kit's [side folder](#side-files) has an adjacent `.pid.json` ownership record. A stop requires both records and
a matching server ID and project. A dashboard started before this format may need to be closed in its original terminal.

`python3 -I session-master-kit/dashboard.py [--port N]` (or `master.py dashboard [--port N] [--json]`, or `kit_cli.py dashboard`) serves one page at `http://localhost:PORT/v2/dashboard` (the address is printed). Without `--port` it first announces a running local dashboard or a verified [shared dashboard](#several-projects-on-one-machine) that lists this installation. Otherwise it tries the last successfully bound port from `<state>/dashboard-port`, then searches from 8765 (at most 100 search candidates). With `--port N` a taken port ends the start with one stderr line and exit code 1 (a restart keeps its port and retries it for a few seconds). The port in use is recorded in `dashboard-PORT.pid` in the kit's [side folder](#side-files). The page is served at `/v2/dashboard` (`/`, `/index.html` and `/v2` redirect to it) and its REST API under `/api/v2`. The API is documented in [DASHBOARD-API.md](DASHBOARD-API.md). `dashboard.py --json` prints the snapshot without a server; `dashboard.py --self-test` runs the provider self-test (exit 1 on any GAP). The server side needs only Python. The page loads Tabler, Alpine.js, ECharts and SortableJS from a public CDN with pinned versions and integrity hashes and needs internet access; when a library does not load, the page shows a notice.

- **Panels.** The default order starts with Questions, Tasks, Task Loop, Machines and queue, Context window (the master's and each sub-agent's context, model and effort when recorded), Providers and Token Usage. Agent results by model, SQLite (full width), Self-improvement notes, Ledger and Projects follow. Ledger starts visible at medium height. Questions, Tasks, Context window and Providers are large; Token Usage and the other statistics panels are medium; Self-improvement notes are small. Two panels start hidden: Agent results by model and Self-improvement notes. Tick one in the **Panels** menu to show it (the other stays hidden); hidden panels stay listed there. This default applies only while no hidden list is saved: a saved list, also an empty one, always wins, and **Reset layout** returns to it. A saved layout of an older version may name panels which no longer exist; they are left out. The strip at the top and the tab title read their data also while a panel is hidden. Token Usage supports 24 h, 7 d, 14 d and 30 d ranges and defaults to 24 h. The heatmap colours by tokens. Drag a panel by its header to move it. Token Usage and Agent results by model start at full width. Its gear sets the height (Small, Medium, Large, Extra large), full width, rows shown and sorting. Every table also sorts by its column headers (click, or Enter and Space): a second choice of the same column turns the order round, an arrow marks the column, empty values stay last and the choice is kept per table in the browser, without a request to the server. A header choice and the sorting of the panel options show the same setting; **Column header** stands there for an order that the options do not list. Heights are fixed, the content scrolls inside, and panels stack without gaps in both columns. The first load after a start reads every session transcript and can take up to a minute. Layout, panel options, refresh interval and colour mode changes are saved to the browser and to `<state>/dashboard-view-settings.json`. On load, existing browser settings take precedence. A missing browser setting uses the project preference if available. **Reset layout** restores the built-in layout and panel options and uses the server's refresh interval. Without a saved colour mode, the page follows `prefers-color-scheme`. The compaction count of the Context window panel (master and sub-agents) is a button wherever a history exists: it opens a dialog with the number of compactions, the average context before and after, the tokens dropped in total, a bar chart before / after per compaction and a table (time, before, after, dropped, percent, trigger, duration), newest first, scrolling inside the dialog. Claude Code supplies sizes, trigger and duration from its compaction records, Codex sizes from the nearest token counts (shown with `~`), other providers the time, trigger and size before from the kit's compaction hook log; unknown values show a dash. The list is fetched only on click (`GET /compactions`). Next to the master's compaction count the panel shows **Fast copies: on**, **off** or **unknown**: whether agent copies of the project are copy-on-write clones (see [Parallel working copies](#parallel-working-copies)). A tooltip explains the idea and, for off, the reason (for example the copies folder is on another volume, or the file system cannot clone). The answer comes from a probe that clones one temporary file from the state folder into the copies folder, runs in the background at most every four hours per pair of volumes and writes nothing in the project sources.
- **Work** (Token Usage). Choose All, Master session, Tasks (coding), Reviews, Research, Other agents or Unknown. Unknown appears when the kit cannot identify runs in the current view. The shares below the totals show all work for the selected project, range, provider and Fresh or All mode.
- **Leftover databases** (SQLite). The button **Ask master to resolve leftovers** posts their paths and sizes to the master inbox and stays off until that post is handled. The dashboard deletes no file.
- **Overview.** The row under the header shows the open questions, blocked tasks, running tasks, running agents, the lowest provider quota and the unread inbox messages; a click opens the panel (or the inbox) and clears filters that hide the counted rows. The browser tab shows the number of unread open questions before the project name, and no number when there is none.
- **Tasks.** The Open Tasks filter shows all projects, one project or unassigned tasks; the state buttons show Active (the default), Waiting (blocked), Paused, Pre-release or All, and the search box matches number, title, project, category, note and agent. Every filter combines, and a line says how many tasks are hidden. **Prioritize**, **Edit** and **Close** are in the `⋯` menu of a row. **+ Add Task** takes a title, description, importance, estimate, category, project, provider and model; the project uses the configured default or `(master decides)`. In the label filter, unassigned tasks appear under **All projects** and **Master decides**. Assign a label with `t-project N NAME`. The card shows running models before token reports arrive. Adding a task link with `agent-add` preserves the current run and its model. After `t-resume`, a later agent start takes precedence over an old pause note in the dashboard. **Start** marks a task `in_progress` and nudges the master, **Prioritize** raises it one step (`low`, `medium`, `high`, `critical`), **Pause** and **Resume** use the paused state, **Close** closes with an outcome, and **Edit** changes a never-started task (the server checks the latest version before saving and leaves the task idle). **Reopen** in the dialog of a completed task reopens the same task ID and keeps its result in history. A task shows up to three recent progress notes or its completion summary, progress, estimate, agent elapsed (wall clock, overlapping agents counted once) and active time (gaps over 10 minutes without status-file milestones removed), models, tokens and quality chips.
- **Ledger.** Choose **Create Snapshot** beside the filename to compact the local ledger across all project labels. The dashboard keeps the full revision history and refreshes the panel. If the active file is empty, nothing changes.
- **Tour.** The **Tour** button in the top bar (in the **☰** menu on a narrow screen) starts a guided tour of the page: eight steps (overview, Questions, Tasks, Context window, Providers, Token Usage, header controls), each with a short card beside the highlighted area. **Next** or Right arrow or Enter goes on, **Back** or Left arrow goes back, **Close** or Escape ends it and restores the scroll position. A step whose panel is hidden is skipped. The tour changes no data, setting or layout and never starts by itself.
- **Questions.** Select an open question to answer it in its dialog (quick answers are parsed from `(a) ...`); **Close** sits on its row, which also names the linked tasks.
- **Agents.** Selecting a sub-agent row opens a console with its recent output: the newest 200 lines or 64 KB of its transcript, one summarised line per assistant message, tool call and tool result, with the status file as fallback. It reloads every 3 seconds from `GET /api/v2/agents/NAME/output` while open. The Claude, Codex and Antigravity JSONL layouts are read. Unread inbox counts per agent use `inbox --for JOB`.
- **Local paths in questions.** A question or reply can name a file or folder by an absolute path, a home-relative path such as `~/notes.txt` or a path relative to the question's project. Ordinary words stay plain text. Web addresses (`http://`, `https://`) are links that open in a new tab. To link a name without an extension, use `./docs`, `docs/`, `"docs"`, `Open docs` or `folder docs`. Quote paths with spaces, or write a Markdown link such as `[Draft](<docs/first draft.md>)`. A click on a Markdown file (`.md`) shows its text in a new browser tab; the file must lie in the folder of a registered project. A normal click on the dashboard host on anything else opens a folder in the file manager and a file in its default viewer; scripts and executables reveal their containing folder. Opening the link in a new tab previews text, raster images or folder contents in the browser. Previews skip hidden and secret-like paths and limit files to 8 MiB. The target must exist inside the project or the dashboard user's home (route: [DASHBOARD-API.md](DASHBOARD-API.md)).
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

### Speed log

The server and the page record how long the dashboard takes. It is on by default; `"dashboard": {"perf_log": false}` in `session-master-config.json` turns all of it off after a restart of the server and a reload of the page.

- **Server.** For each request of the page: the panels, the time to compute each one, the time waited for a lock or another request, the answer size, whether the answer came from memory, and the status. Once a minute: processor time and memory of the server and of the task loop, the 1-minute load and the number of open pages. On Windows the load is not recorded.
- **Page.** Time to the first data and to all panels, time of each refresh (a refresh with a failed panel is not timed), requests that timed out and the panels they asked for, age of the shown data, and page errors (kind, file and line only). Sent about once a minute and on leaving; a hidden page sends nothing.
- **Files.** `perf/YYYY-MM-DD.jsonl` in the state folder, one line a minute with values counted together per panel (count, median, 95th percentile, longest). Numbers and fixed names only, at most 2 MB a day, 14 days; the periodic maintenance (`logs`) removes older files. A full disk or an unwritable folder loses lines and nothing else.
- **Report.** `master.py perf [--days N] [--json]` (default 7 days): the slowest panels, the page, the server load, and a comparison by day and by kit version. The percentile of a period is taken from the minute values, weighted by their counts.
- **Warning.** When the 95th percentile of the refresh stays over `dashboard.perf_warn_seconds` (default 5) for 10 minutes, or 3 requests time out within 10 minutes, the master gets one post naming the slowest panel: at most one in 6 hours, and one more when it is good again (10 minutes of refreshes under the limit). `0` turns the warnings off.
- **Panel.** **Speed** is off until it is chosen in the **Panels** menu: the refresh now and over 24 hours, the first load, time-outs and the slowest panels.

## Tests and development

### Layout

See the [package layout](ARCHITECTURE.md#layers) and [command walkthrough](ARCHITECTURE.md#how-a-command-runs) in the kit checkout.

- OS-specific code (file locks, process table, liveness, detached spawn, process-tree kill, keep-awake, host uptime, shell quoting, program lookup, exclusive move, cache folders) lives only in `session-master-kit/smk/base/platform_compat.py` and its companion `platform_optimise.py` (backup exclusion and content-index flag of `optimize`); the rest of the kit calls it and never tests the platform. Tests patch `platform_compat.PLATFORM`.
- `session-master-kit/kit_loader.py` installs the import hook for `smk` under `python3 -I`. Entry files can also load modules by path with `_KL.load(name, path)`, `_KL.spec(name, path)` or `_KL.code(path)`. See [Compiled-code cache](#compiled-code-cache).
- Process data: macOS `ps`, Linux `/proc` (works without `ps`, for example in slim containers), Windows the Win32 API through `ctypes` (cached for about 1 s). Locks: `fcntl.flock`, or `msvcrt.locking` on one byte of the guard file on Windows. Shared modules include `smk/base/state_files.py` for atomic writes, damaged backups, JSON, JSONL and file locks, `smk/ledger/store.py` for ledger lock coordination, and `smk/upkeep/archiver.py` for state archives.
- Provider-specific code lives only in `session-master-kit/smk/providers/<id>.py`, one file per AI host.
- Code style, kit-wide: tabs, standard library only, no OS tests outside `platform_compat.py` and `session-master-kit/smk/base/platform_optimise.py`.
- Programs: kit code and tests start no `curl`. Only `hook.sh` uses `curl` when it is there, and always falls back to the Python client without it.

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
selection, configuration, output and SQLite. `Source` contains a relative slash path, text (line ends turned into LF) and optional bytes.
Return a `Result` of immutable definitions, references, hierarchy rows, data entries or document chunks.
Lines start at one. References use zero-based definition positions within the file and `None` outside a definition.
Keep format settings on reader instances. Use `Registry.replacing` for project-specific instances.
`scan.mask` preserves offsets and line breaks when hiding comments and literals. Use bounded scans on hostile lines.
Add a sample and expected names to `tests/default/test-kit-readers.py`. Run that file with `python3 -I` and the
default suite before shipping. The package is included by the installer, update checks and wheel manifest.

### How to add a provider

`smk/providers/base.py` holds `class Provider`, the whole interface: every public data member and method, each with a neutral default. `smk/providers/<id>.py` holds one subclass that overrides only what differs and ends with `PROVIDER = <Name>Provider()`. The registry (`smk/providers/registry.py`) loads `base.py` and the file of every id in its `PROVIDERS` tuple; `providers/__init__.py` re-exports the names of the package. Kit modules get it from `kit_loader.providers(KIT_DIR)` (one load per kit folder and process) or load `providers/__init__.py` by path.

1. Write `session-master-kit/smk/providers/<id>.py`:
   ```python
   from .base import Provider

   class AcmeProvider(Provider):
   	NAME = "acme"	# the id used in PROVIDERS, ledgers and configuration
   	LABEL = "Acme Code"
   	BINS = ("acme",)	# executables that show the host is installed
   	HOOKS_FILE = ".acme/hooks.json"

   	def detect_cmd(self, exe, script_args, script_stem):
   		return exe == "acme"

   PROVIDER = AcmeProvider()
   ```
   Set only the members the host has: detection (`BINS`, `BIN_DIRS`, `DIRS`, `ENVS`, `SESSION_ENVS`, `detect_cmd`), models (`KNOWN_MODELS`, `TIERS`, `PRICING`, `MODEL_KEYWORDS`, `MODEL_WINDOWS`, `live_models`, `local_models`), hooks (`PROTOCOLS`, `detect_protocol`, `normalize`, `emit_*`), transcripts (`TRANSCRIPT_FORMATS`, `discover`, `sniff_*`, `parse_events`, `usage_rows`, `record_items`, `session_files`, `agent_transcript_path`, `transcript_agent_id`), context tuning (`COMPACT_SETTINGS_FILE`, `COMPACT_MARGIN`, `held_compact_window`, `apply_master_window`), quota (`quota_live`, `quota_native`, `quota_error`, `QUOTA_CACHE`, `QUOTA_HINT`), helper backend (`HELPER_CLI`, `HELPER_PRIORITY`, `helper_models`, `helper_chat`, `helper_embed`), installer (`SKILL_PATH`, `HOOK_TEMPLATE_HOSTS`), dashboard (`CHART_LABEL`, `DEFAULT_RULE`, `MODEL_LIST_NOTES`) and other names users write for the host (`ALIASES`). The docstring and comment of each member in `smk/providers/base.py` say what it means. Shared helpers are reached through `self.P` (a live view of registry helpers including `self.P.write_atomic` and `self.P.PC` for `platform_compat`), never by importing kit modules. No public module-level names besides `PROVIDER`; helpers are `_private` methods.
2. Add `"<id>"` to `PROVIDERS` in `smk/providers/registry.py`; the position is the detection and display order, and the first id is `DEFAULT_PROVIDER`.
3. Optional: `templates/hooks.<host>.example.json` for a host named in `HOOK_TEMPLATE_HOSTS`.

Nothing else changes: the installer, dashboard, hooks, quota checks, helper LLM backends, context tuning and plugins list providers only through the registry (`iter_providers()`, `get_provider(id)`, `provider_ids()`, `canonical_provider(name)`) and call the interface. An id that is not registered gets the neutral defaults. `tests/default/test-kit-provider-modules.py` checks that every provider has the same member set and that a new provider file reaches every consumer. It also fails when transcript field names or server routes of a provider appear outside `smk/providers/` and its compatibility entries in `providers/`, or direct OS calls outside `platform_compat.py` and `session-master-kit/smk/base/platform_optimise.py`.

### Test suites

Outside CI, both test launchers record elapsed seconds, results, platform and Python version when the checkout already owns a state directory.
The selected project owns new timings.
The history keeps up to 250 pack results. Setting `CI` or `GITHUB_ACTIONS` to `true` skips local timing writes.

The kit records up to 250 refusals issued by the kit's main PreToolUse and install gates. Entries include
the timestamp, executable or tool name, and the check that declined it. The history excludes command arguments and raw hook
payloads. When the host supplies no attributable agent ID, the entry has none.

Run the standard-library runner `tests/run-packs.py` from a kit checkout with Python 3.12 or newer (`python3 -I -X utf8 tests/run-packs.py`; on Windows `python`).

| Arguments | Packs in order |
| --- | --- |
| (none) | smoke, default |
| `--smoke` | smoke |
| `--integration` | smoke, default, integration |

A failure gives exit 1 after the selected packs finish. Invalid or combined arguments print usage and exit 2 before any tests start. Each pack prints its output and elapsed time. Totals count smoke cases, default shell checks and Python files, and integration scenarios. A skipped case includes its reason in the output.

- `tests/smoke/` contains Python-only `unittest` checks in `test_*.py`. They compile the sources, check platform-specific imports, install into a temporary project, verify the installed version and check Windows locks on Windows. The smoke install skips the full self-test so it can run without process-table utilities. The `installed_commands` integration check also runs `q-list` and `t-list`. GitHub Actions runs only smoke on Ubuntu and Windows. The separate macOS smoke workflow does not gate releases.
- `tests/default/` contains deterministic checks. Add a standalone `test*.py` that accepts no arguments. `tests/run-parallel.py` discovers files and runs each with isolated Python, a checkout copy, private home, state and temporary folders, and a 600-second timeout. The runner uses up to six workers and removes each sandbox after use. Windows lists exclusions from `NOT_PORTABLE` and skips the Bash checks. Keep shared fixtures in `tests/`.
- Keep child processes inside the test home. Set any test-specific state paths after importing `tests/kit.py`. After a killed run, the next default or integration run reclaims abandoned sandboxes belonging to the same checkout. It leaves other checkouts and live runs alone.
- `tests/integration/` contains long, timing-sensitive and external checks, including cross-process Windows locks. Before a release run `tests/run-packs.py --integration`. To check the 85% line coverage minimum for each of `smk/session`, `smk/ledger` and `smk/hooks` in the same pass, use `bash tests/coverage.sh --min 85`. Coverage measurement requires Coverage.py. The wrapper reports when that optional tool is missing.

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
- **Windows:** the kit can run without PowerShell. See [Copilot CLI on Windows without admin rights](#copilot-cli-on-windows-without-admin-rights). The process table comes from the Win32 API (a few milliseconds, cached 1 s); a process of another user is listed with its program name instead of its command line. A process's working folder cannot be read cheaply: session election then matches the project path in the host's command line and finds nothing if the path is not there (election fails open; use `claim NAME` explicitly, or set `CLAUDE_SESSION_PID`). `session-procs.py` matches detached processes by command line only. Queued commands run through `cmd.exe` unless `MASTER_SHELL` points to a bash (a `bash` on PATH is not used by default: it may be the WSL stub). Keep-awake starts a Python child that holds `ES_SYSTEM_REQUIRED|ES_DISPLAY_REQUIRED` for the period; `os.kill(pid, SIGTERM)` ends it. JSON writes create a missing state folder. Registries written on another OS are not shared: the start-time token of a registered PID differs per OS, so a copied `procs.json` shows its entries ended.
- **Python:** 3.12 or newer ([Python version](#python-version)). Text files, stdin and stdout are UTF-8 on every OS. The guard file is opened `a+` so Windows byte-range locking never truncates it.
- Rules are followed by the models. The hook enforces only protected files (by Edit/Write path or a write-looking Bash command mentioning them) and master-only commands. An unusual write command can slip through.
- Archiving a session does not end its process; the user closes tabs.
- Hooks in `.claude/settings.json` may only take effect in sessions started after the change.
- Plugins run in the `master.py` process with its permissions; the kit does not sandbox them.

## Work folders in .smk

Layout of each project: `.smk/db` (databases), `.smk/agents/JOB` (everything of one job: copies, patches, reports, pictures; temporary files in `JOB/tmp`), `.smk/tmp` (short files of kit commands); the home project also has `.smk/master` (the master's work files). `.smk` hides itself from git with its own `.gitignore`; the search indexes and `copy` leave it out, so a copy never holds another `.smk`.

- **Jobs started before** keep their folder: the kit reads `<state>/agents`, `tooling.agent_cache_dir` and `tooling.old_agent_dirs` (a list of folders; the clean-up deletes nothing there) beside `.smk/agents`. Nothing is moved. A link in the place of `.smk`, `.smk/agents` or `JOB` is refused.
- **Temporary files:** `agent-run` sets `TMPDIR`, `TMP`, `TEMP`, `SQLITE_TMPDIR`, `GOTMPDIR`, `CLAUDE_CODE_TMPDIR` and `-Djava.io.tmpdir` (in `JAVA_TOOL_OPTIONS`) to `JOB/tmp`. Where that path is too long for a Unix socket the folder is `.smk/tmp/<8 hex digits>`.
- **`agent-done`** deletes nothing at once: it renames a folder into `.smk/waiting/` of the job's project, and a later `agent-done` checks waiting folders across all projects. It deletes a waiting folder only after at least 24 hours and the same checks. It does so with the temporary folder that `agent-run` made for the job, when the job is closed and no process uses the folder. It does so with the copy of a closed job below its work folder when every file is as it was at the start; an added, changed or deleted file, a link, a running process, an open question or a waiting status keeps it, and the line says why, or where the folder waits. A file or link named like a report or patch keeps the temporary folder.
- **Write check** (hooks): an agent started by `agent-run` writes below its job folder, to its status file and to the files its brief names: absolute paths and paths from its working folder. Folders do not count, nor a sentence that says read-only, "do not change" or only "read". A new run starts with the files of its own brief; a follow-up adds to them. The claimed master writes below `.smk/master`, to `docs/`, `tools/` and top-level `*.md` of the projects, the state folder, `git_write_repos`, memory folders, places in `work_zone.master_write` (patterns relative to a project, or absolute paths) and places allowed with `master.py write-allow`. A program that writes files itself is not seen.
- **Shared copies:** `cp -c`, `cp --reflink` and `ditto --clone` are refused for agents and the master unless the target lies in a `.smk` folder. The `copy` command and `--work-dir` refuse a target outside `.smk`, `copies.dir`, `tooling.agent_cache_dir` and the state folder.
- **Commands:** `copy`, `brief --write`, `merge-patches`, `merge-copies --target`, `state-rebuild --to` and `--work-dir` refuse a target outside their allowed places by themselves, without hooks too.
- **Switch off:** `"work_zone": {"enabled": false}`. The environment variable `SESSION_MASTER_WORK_ZONE=off` is for the kit's test fixtures only: it counts only for a kit project below a temporary folder, in the commands only for a target below one too.
- **Disk use:** `master.py disk-use [--json]` prints what deleting each folder would free (macOS: APFS private size; other systems: allocated blocks; hard-linked files count nothing). The queue panel of the dashboard shows the last numbers, measured in the background; a file that grew is seen after a day at the latest, by the command at once. `master.py outside` lists work files that lie outside `.smk` and what may go of closed jobs; `outside --apply` (claimed master) deletes that.
- **IDE:** exclude `.smk/` from indexing (IntelliJ: Mark Directory as Excluded; VS Code: `"files.watcherExclude"` and `"search.exclude"`; Eclipse: resource filter).
