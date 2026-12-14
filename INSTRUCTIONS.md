# Session Master Kit installation and operation


**Why:** long sessions get expensive. Start a NEW session whenever context gets big (~200k tokens), but leave the old one open until its
background agents finish. Without rules, two sessions then act at once: duplicated work, clashing builds, two rewrites of the handover,
lost reports. This kit makes the newest session the **master** and turns older ones into "finish your own work, report, go idle".

**Version numbers (from 9.1.0; file `VERSION`, `master.py version`):** MAJOR.MINOR.PATCH. MAJOR = breaking (state file format, commands or
arguments removed or changed, hook configuration the user must change, a migration step is needed); MINOR = new features, commands or hooks
that are backward compatible (old state + settings keep working); PATCH = fixes and docs only. Earlier releases v1-v9 = 1.0.0-9.0.0.

**10.7.0** adds 8 more coding-agent providers (11 total: Cursor, Windsurf/Cascade, Cline/Roo Code, OpenCode, Aider, GitHub Copilot CLI, Kiro/Amazon Q, Ollama/local), provider token/quota availability checks before cross-provider delegation (`provider_quota.py` + `master.py quota`), interactive dashboard actions (`Start`, `Prioritize`, `+ Add Task`, `Close`, per-panel settings, General Settings), monotonic fencing tokens (`master.py fence`), `archive-state`, and atomic multi-provider ledger writes. Also includes the optional master_notes plugin for sub-agent question requests and provider-attributed improvement notes. Backward compatible. See "10.7.0".

**10.5.0** adds token optimizations (`reread-guard-hook.py`, per-provider context thresholds), cross-provider orchestration (`post --to`/`inbox --for`, advisory `lock-files`/`unlock-files`/`file-locks`, `antigravity_shell_default`), efficiency & estimated USD reporting (`--by provider`), `t-done --auto-size`, and a zero-dependency live dashboard (`dashboard.py` / `master.py dashboard`). Backward compatible. See "10.5.0: token optimization, orchestration, dashboard".

**10.4.0** adds native multi-provider support (**Claude Code**, **Gemini / Antigravity**, and **GPT / Codex**) via `session-master-kit/providers.py`: process/session detection (`claude`, `agy`, `gemini`, `codex`), multi-protocol hook I/O, multi-provider transcript parsing in `session-stats.py` and context hooks, and `model_tiers`. Backward compatible. See "10.4.0: multi-provider".

**10.2.0** adds reporting: tokens, time and exact model per task (agents linked with `brief`/`agent-add --task`, `agent-done`
events, `t-tokens`), more task and question fields in the ledger (category, outcome, rework, spend, waits, links, size, checks;
question provenance, answer type, cost, rules; UTC offset, kit version and batch id on every new event) and `master.py report`
(what consumes tokens, time and spend). Backward compatible. See "10.2.0: tokens per task, ledger fields, report".

**10.1.0** adds plugin hooks (`prompt-hook` UserPromptSubmit context, `session-hook` SessionStart context, `post-hook` PostToolUse,
`event-hook` SubagentStop/PreCompact/Notification/SessionEnd), new plugin events, `*_path` payload fields, plugin actions and storage
(`api.post/ask/task/spawn/after_demo/lock/sqlite/notify/emit`). Backward compatible. See "10.1.0" and [PLUGINS.md](PLUGINS.md).

**10.0.0** installs the kit as ONE folder, `<project>/session-master-kit/` (scripts, `session-master-kit/templates/`, the project's `plugins/`, `briefs/`
and `session-master-config.json`): `master.py install PROJECT`, `master.py migrate` for older installs (forwarders at the old paths), the project
found from the script location, config keys `state_dir`, `messages`, `tooling.brief_write`. MAJOR: hook paths change. See "10.0.0".

**9.10.0** adds plugins: project features in `session-master-kit/plugins/*.py` beside an unmodified `master.py`
(`master.py plugins [--check]`). Backward compatible. See "Plugins" and [PLUGINS.md](PLUGINS.md) (development and adoption guide).

**9.7.0** adds the slim-handover tools (`start-load`, `HANDOVER TOO BIG`, `todo-open.py`, `quotes-check.py`, templates). Backward compatible. See "9.7.0: slim handover".

**9.3.0** makes every agent visible: `claim`/`status-all` list UNREGISTERED and QUIET agent status files,
`brief` registers the agent, flag-like text is refused (`after-demo --list`), the after-demo watcher runs detached, `brief`/`agent-add`
warn at high load. Backward compatible. See "9.3.0: no invisible agents".

**9.2.0** adds `code-search.py` (symbol and call-graph search over source code, configured in `session-master-kit/session-master-config.json` `code_search`; see "9.2.0: code search"). Backward compatible.

**9.1.0** adds token statistics (`stats`), section search for docs (`doc-search.py`), an opt-in context-cap hook for sub-agents
and advice for a short agent base context. Backward compatible. See "9.1.0: fewer tokens".

**9.0.0** makes the kit OS-independent: macOS, Linux and Windows, Python 3.8+ standard library only (no zsh, `lsof`, `psutil`).
All OS differences are in the "PLATFORM HELPERS" section of `master.py`; `session-procs.sh` became `session-procs.py`. See "9.0.0 changes".

**8.0.0** keeps the user's open work in the repo next to the questions: a numbered TASKS file (`T<n>`, `t-add` / `t-list` /
`t-status` / `t-done`), and makes the questions + tasks files master-only (hook + master.py itself). See "8.0.0 changes".

**7.0.0** closes lifecycle gaps: finished agents left RUNNING, quiet status files, questions asked
without a number, a stale handover, briefs written from memory. Agents end their status file with `STATUS: DONE`; a hook registers every
agent the master starts; `status-all`, `archive`, `handover-age`; `q-add` needs `--title`; a Stop hook reminds about unnumbered questions.
See "7.0.0 changes" (with the upgrade steps from 6.0.0).

**6.0.0** adds keep-awake: `master.py caffeine [MINUTES|stop|status]`; every master action renews it to one hour, so the
machine sleeps again an hour after the last action. See "Caffeine (6.0.0)".

**5.0.0** adds small tools that remove recurring manual work: an **after-demo queue** (`master.py after-demo "cmd"`: one detached
watcher runs queued commands when the open demo/process is gone), an **open-questions file** (`docs/open-questions.md` + `q-add/q-list/q-asked/q-answer`),
**briefs from a script** (`master.py brief JOB`), and a **build-staleness check** (`session-master-kit/build-stale.py`, pattern below).
See "5.0.0: tools".

**4.0.0** adds debounced batching of user messages before they go to an agent (see "3.0.0: tokens").

**3.0.0** adds token savings that keep decision quality: model tiering, one owner agent per job while its loop lasts,
numbers before pictures, short HOW TOs, a fixed 6-line report and a token ledger (`agent-done --tokens`, `tokens`). See "3.0.0: tokens".

**2.0.0** adds correctness of delegated work: a hard-rules file every agent must read (hook-enforced), a brief template
with verbatim user words, acceptance commands and JUDGEMENT CALLS, master re-checks, a reviewer agent for risky jobs and an optional
install gate. Absolute rules buried in long documents are easy to miss, and a passing check does not always mean a correct result.

Developed with Claude Code on macOS (IntelliJ plugin and CLI); Linux and Windows paths are tested by `tests/test-kit.sh`, `tests/test-kit-linux.sh` (Docker) and `tests/test-kit-windows.py` + `tests/test-kit-features.py`. Needs Python 3.8+ only. Cross-session messages need Claude
Code's `ListAgents` / `SendMessage` (sessions on the same machine).

**Option names:** `--board` (in `q-add` and `brief`) is an optional label for the work area a question or job is about, and `--where` its location; use them for any named area (a module, a page, a file and line) or leave them out. In the `busy` rules, `"game": true` marks a real running application the user is looking at, as opposed to a script that launches one.

## Interactive setup and CLI

Run setup only in a trusted project. From a checkout, use `python3 -I session-master-kit/installer.py setup /path/to/project`.
With the packaged CLI you can run the same operation from the target directory.

```sh
pipx install /path/to/session-master-kit
smk setup . --dry-run
smk setup . --provider claude --provider codex
smk version
smk dashboard
```

For a temporary environment use `uvx --from /path/to/session-master-kit smk setup .`. Once the package is published,
`pipx install session-master-kit` and `uvx session-master-kit setup .` can resolve it from a package index.
Both console commands use the same entry point. `smk --version` shows the packaged version.
Inside a trusted project, `smk version` and other master commands use the nearest installed
`session-master-kit/master.py` up to the repository root. Setup and install use the packaged files.
The wheel has no runtime dependencies. Build it from a clean checkout with `python3 -m pip wheel --no-deps .`.

Setup detects candidate hosts from local CLI names and configuration directories. Review the listed paths before
answering yes. The default answer is no. `--dry-run` previews without writing and `--yes` approves the listed actions.
Repeat `--provider` to replace detection with explicit choices among `claude`, `codex`, `gemini-cli`, `antigravity`,
`cursor`, `windsurf` and `copilot`. Other integrations use the CLI or their host's manual configuration.

The installer writes project-local hooks only. It preserves unrelated settings and existing options for matching
commands. It refuses malformed JSON, conflicting template versions and linked settings paths. An existing file is backed
up beside the original with a `.bak` suffix, adding a timestamp if needed. Keep backups private. To undo a merge,
restore the backup or remove only the newly added entries. Review hooks in the host before trusting them.
Setup leaves host trust and global configuration untouched. Follow the project rules and configuration steps below.

## Install into a project
1. `python3 -I <kit checkout>/session-master-kit/master.py install <project>` (10.0.0; `--dry-run` lists the files first). The kit goes
   into `<project>/session-master-kit/`, next to `docs/` and `tools/`: the scripts (`master.py`, `session-procs.py`, `session-procs.sh`,
   `agent-brief-hook.py`, `write-gate-hook.py`, ...), `VERSION` and templates. It also creates takeover skills for supported
   providers in their project skill directories; marked generated files refresh on upgrade, while unmarked project files are kept.
   For Codex, merge `session-master-kit/templates/hooks.codex.example.json` into `.codex/hooks.json` in a trusted project, then review
   and trust the hooks with `/hooks`. Copy
   `session-master-kit/templates/hard-rules.md` to `docs/hard-rules.md` and fill it in. The same command run from a newer kit upgrades;
   `plugins/`, `briefs/` and `session-master-config.json` in that folder belong to the project and are never replaced. Older install in
   `tools/session-master/` or a forked copy: see "10.0.0" (`migrate`).
2. Optional config `session-master-kit/session-master-config.json` (copy the checkout's `session-master-config.json`: JSON5 with a comment
   on every setting; the older names `session-master.json` / `session-master.example.json` and the 9.x location
   `.claude/` are still read, the kit-folder file wins per key; per folder the first existing of the three names is used):
   - `protected_files`: files only the master writes (default `docs/handover.md`).
   - `master_only_commands`: regexes of Bash commands only the master may run (builds into the shared output folder, demos, deploys).
   - `private_marker`: text that makes such a command OK for anyone (e.g. `BUILD_DIR=` = the session's own output folder).
   - `hard_rules_file`: text every agent brief must contain (default `docs/hard-rules.md`); `brief_hook_exempt_types`: read-only agent
     types that need no brief rules.
   - `tooling` (5.0.0): `busy` = rules for "a demo is open": `{"exe": "java|node|...", "regex": "...", "arg": N?, "game": true?}` (`exe` = basename of the
     program, `regex` searched in its arguments, or only in argument N; `game` = a real running app, as opposed to a script that starts them), `template`
     (brief template path, default `session-master-kit/templates/brief-template.md`), `briefs_dir`, `brief_write`, `status_dir`,
     `questions_file`, `pitfalls` (lines added to every `brief`), see `session-master-config.json`.
   - `state_dir`, `messages`, `questions_head`, `tasks_head` (10.0.0): see "10.0.0".
   - `gate_dirs` / `gate_install_command`: optional install gate (see below); empty = off.
3. Configure hooks from the provider-specific files in `session-master-kit/templates/`. For Claude Code, merge
   `hooks.claude.example.json` into `.claude/settings.json`; for Codex, merge `hooks.codex.example.json` into `.codex/hooks.json`
   in a trusted project, then inspect/trust them with `/hooks`. Gemini CLI and Antigravity examples are in the same directory.
   Codex paths fall back to `git rev-parse --show-toplevel` when `CODEX_PROJECT_DIR` is unset.
   Already-running sessions may not pick the hook up until restarted; tell them the rules by message.
4. Paste "Rules for AGENTS.md / CLAUDE.md" below into the project's AGENTS.md or CLAUDE.md, and the "Session start" lines into the
   project's start skill / handover instructions.
5. State lives in `~/.cache/claude-master/<project folder name>/` (override: config `state_dir`, or env `CLAUDE_MASTER_DIR`): `master.json`
   (lock), `master-inbox.jsonl` + `.cursor` (durable inbox), `procs.json` (process/agent registry).
6. Optional (9.10.0): project features as plugins in `session-master-kit/plugins/` instead of edits to `master.py`; see "Plugins".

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
python3 -I session-master-kit/master.py brief JOB --task 12 --register-only   # register only, no template output
python3 -I session-master-kit/master.py brief JOB --task 12 --write /path/brief.md   # skeleton to FILE (never overwrites)
python3 -I session-master-kit/master.py agent-done <agent> --tokens 120000 --model sonnet --task 12

# Older session: find the master and report to it
python3 -I session-master-kit/master.py who --me <own-name>
python3 -I session-master-kit/master.py post --from <own-name> "3-line summary"

# Where tokens and time went
python3 -I session-master-kit/master.py report --weekly --by task
```

## Commands (`python3 -I session-master-kit/master.py ...`)
| Command | Who | What |
|---|---|---|
| `claim NAME` | new master | Verify the host process, take the lock and review active sessions and unread posts. Use a distinct session name. |
| `status` | anyone | Show process state, fence and older sessions. |
| `claim NAME` older-session lines (10.10.0) | master | An older live master is listed under the title the host application shows for it (Claude Code: the `name` of `~/.claude/sessions/PID.json`, stored in the lock at claim and re-read at claim time; override the folder with `SESSION_MASTER_CLAUDE_SESSIONS_DIR`), followed by the name it claimed with. Without a title the line keeps the claimed name, the messaging socket and the pid hint. `post` by the master itself prints that the post waits in the inbox instead of asking to message itself. |
| `who --me NAME` | anyone | Return the owner. If the old process is gone, elect the youngest detectable project session. Exit 1 means no session, 3 means elected but unnamed, and 4 means verification failed. |
| `am-i` | anyone | Exit 0 means no conflicting owner. Confirm the named owner with `who` before treating this as a successful claim. |
| `post --from NAME "TEXT"` | non-master | durable copy of a report/question (then SendMessage the same text) |
| `inbox` / `ack N` | master | unread posts / mark handled up to N |
| `proc-add --from NAME PID "what" [--log F] [--status F]` | anyone | register a long-running process (PID + start time, so reused PIDs are detected) |
| `agent-add --from NAME AGENT "what" --status F` / `agent-done AGENT` | anyone | register / finish a sub-agent |
| `agent-done AGENT --tokens N --model M --kind K` / `tokens [--days D]` | master | 3.0.0 token ledger (`token-ledger.jsonl` in the state dir): per kind/model totals and the biggest agents; 10.2.0: `agent-add`/`brief`/`agent-done --task N[,N]` + per-task section |
| `procs [--all]` | master | RUNNING / DONE / ORPHANED (owner session died first) / QUIET (status file > 1 h old), log tails |
| `proc-wait [PID ...]` | master | blocks until a registered process ends or an agent's session dies; run it with Bash `run_in_background` and `timeout` 7200000 (the default background limit is 30 min) so the harness wakes the master; start it again after any other exit (9.9.0) |
| `after-demo [--pid N] [--from NAME] "COMMAND"` | master | queue a command that runs when the open demo (a process matching the config `tooling.busy` rules) is gone for 2 polls, or when PID N ends; queue order kept; ONE detached watcher (registered with `proc-add`, no time limit, ends when the queue is empty; log `after-demo.log` in the state dir). Matching is done in Python on parsed `ps` output, never with a `pgrep -f` pattern inside a shell command line (the waiting shell matches itself: deadlock) |
| `after-demo-list` / `after-demo-clear` / `demo-open [--any]` | master | show the queue + watcher / empty it / exit 0 when a `game: true` busy rule matches (`--any`: any busy rule) |
| `q-add --title T [--board B --where "x,y" --asked D --default D --supersedes N --project NAME] "QUESTION"` (7.0.0: `--title` required; 9.9.0: label every option "(a) ... (b) ...", `--supersedes N` closes Q N; 10.9.0: `--project`, default `MASTER_TASK_PROJECT` or the folder name), `q-list [--all\|--full] [--project NAME]` (10.9.0), `q-asked N`, `q-answer N "ANSWER" [--date D]` | master | `docs/open-questions.md`: numbered entries (asked / last asked, board, where = coordinates, question, status), Open + Answered sections. `q-list` ends with `ASK NEXT` = least recently asked; re-ask it after every closed demo, `q-asked N`; when answered `q-answer` moves it to Answered |
| `brief JOB [--model M] [--board B] [--from OWNER] [--no-register]` | master | prints the brief template filled: hard-rules line, status file, own-cache path, earlier status files of the job/board, pitfalls from config, 6-line report; the master then fills in the user's words, goal, checks, out of scope. 9.3.0: also registers the agent (`agent-add`, owner `--from` or the master; `--no-register` = print only) and warns at high load (see "9.3.0"). 9.4.0: writes the skeleton to `tooling.briefs_dir` (default `session-master-kit/briefs`)/JOB.md, never overwrites an existing one; `--continues JOB2` lists JOB2's status file first |
| `brief-check JOB` | master | 9.4.0: exit 1 and lists the `<placeholders>` still in the brief file; run it before starting the agent |
| `status-all` (7.0.0) | master | one line per not-done agent: name, RUNNING/QUIET/ORPHANED, status-file age, last `STATUS:` line or last log line; 9.3.0: also `UNREGISTERED` status files (changed in 24 h, no final `STATUS:` line, in no registry entry) and `NO STATUS LINE` ones (registry says done), `QUIET > 1 h` when not updated for an hour |
| `archive AGENT...` / `archive --orphaned-before YYYY-MM-DD` (7.0.0) | master | hide old/orphaned agents from procs/status-all/proc-wait/claim; kept with an `archived` stamp, `procs --all` shows them; `job` also matches `job-YYYYMMDD` |
| `handover-age` (7.0.0) | master | minutes since the handover (first `protected_files` entry) changed + tracked/untracked files changed after it (`git status`, read-only); `claim`/`procs` print `HANDOVER STALE` when > 25 files or > 3 h |
| `agent-hook` / `stop-hook` (7.0.0) | settings.json | PostToolUse on `Agent`: auto `agent-add`; Stop: reminder when the last message asks an unnumbered question. Both fail open |
| `q-show N`, `t-show N` | any | one question/task in full + last 3 events |
| `q-history N`, `t-history N`, `q-reopen N`, `t-reopen N`, `ledger-stats`, `ledger-import` (9.9.0) | master | ledger commands, see "9.9.0" |
| `t-add --title T [--source S] [--project NAME] "TASK"` (8.0.0; `--project` 10.9.0) | master | new numbered task `T<n>` in the tasks file (`tooling.tasks_file`, default `docs/open-tasks.md`; env `MASTER_TASKS_FILE`) |
| `t-list [--all] [--full] [--project NAME] [--paused]` (10.9.0) / `t-status N "doing: ..."` / `t-done N "RESULT" [--date D]` (8.0.0) | master | open tasks with status; update status; close (moves to `## Done` with the result) |
| `push-record HASH`, `push-check [--limit N]` (10.10.0) | master | Daily push counter. `push-record` appends a `push` ledger event (hash, local time); a hash recorded before is ignored. `push-check` prints `pushes today: N of LIMIT` and exits 1 when one more push would exceed the limit (config `push_limit_per_day`, default 3; `0` = no limit; `--limit` overrides). Example git pre-push hook: `examples/hooks/git.pre-push.push-record.example.sh`. |
| `t-pause N [REASON]`, `t-resume N`, `t-pause --project NAME [REASON]`, `t-resume --project NAME`, `t-list --paused` (10.9.0) | master | PAUSED task state. A paused task stays open with `- Status: PAUSED: REASON (date)`, is listed after the active tasks, and is skipped by the task loop and `t-progress --next`. The `--project` forms act on every open task with that project label and print the affected tasks. `t-status` on a paused task resumes it; `t-done` is allowed. `t-history` shows the `pause` / `resume` events. The dashboard shows a PAUSED badge, dims the card, offers Pause / Resume buttons and a "Hide paused" toggle. |
| `t-prerelease N [NOTE]`, `t-release [--project NAME] [NOTE]` (10.10.0) | master | DONE, PRE-RELEASE task state for finished work that waits for the release commit. The task stays open with `- Status: DONE, PRE-RELEASE: NOTE (date)`, is listed after the active tasks and is skipped by the task loop, the hooks and `t-progress --next` exactly like a paused task. `t-release` closes every pre-release task (of the project with `--project`) as done with NOTE as result and prints one line per task; `t-done N` closes a single one; `t-resume N` or `t-status N` reopens it. The dashboard shows a DONE, PRE-RELEASE badge and dims the card. |
| `t-tokens N[,N] TOKENS [--seconds S] [--model ID] [--agent A] [--kind K] [--note TEXT]` (10.2.0) | master | tokens + time spent on a task (manual entry); `brief`/`agent-add --task N[,N]` link an agent, `agent-done` then records its tokens and time (not again after `t-tokens --agent`); correction: `t-tokens N --note REASON -- -TOKENS` (10.8.1); see "10.2.0" |
| `--unassigned` (`t-list`, `q-list`, `t-pause`, `t-resume`), `t-project N[,N] NAME`, `q-project N[,N] NAME`, `t-project\|q-project --unassigned NAME` (10.10.0) | master | Entries without a `- Project:` line (older than project labels) can be listed, paused and resumed in bulk with `--unassigned` (not combinable with `--project` or a task number). `t-project` / `q-project` label open tasks or questions through a ledger `set` event, either the listed numbers or every open entry that is still unlabelled. |
| `q-add --task N[,N]` (10.10.0) | master | A question records the one or several tasks it comes from (`task` is a number for one task, a list for several; old events keep working). The questions view shows `- Tasks: T1, T2`, `q-list` appends `tasks T1, T2`, `t-show N` prints `Open questions: Q..` linked to the task (`--task` or `--blocks`), `report --by questions` counts per task, and the dashboard question card and dialog show clickable task chips. |
| `t-set`, `t-redo`, `t-spend`, `t-wait`, `t-link`, `t-size`, `t-check`, `q-cost`, `q-rule` (10.2.0) | master | ledger fields of a task / question; see "10.2.0" |
| `report [--days D] [--by SECTION] [--metric tokens\|time\|usd] [--top N] [--md]` (10.2.0) | anyone | what consumes tokens, time and spend; see "10.2.0" |
| `version` / `stats [show\|record\|summary\|brief\|agent-tokens AGENT]` (9.1.0) | anyone | kit version / token statistics, see "9.1.0: fewer tokens" |
| `hook` | settings.json | blocks non-masters from writing protected files and from master-only commands; fails open when no master is alive; 9.10.0: plus plugin `hook_check` decisions |
| `prompt-hook` / `session-hook` / `post-hook` / `event-hook` (10.1.0) | settings.json | plugin hooks: UserPromptSubmit and SessionStart context from plugins, PostToolUse observers, SubagentStop/PreCompact/PostCompact/Notification/SessionEnd events (`examples/hooks/claude.settings.plugin-hooks.example.json`); PreCompact and SessionStart `compact` also save and restore the master state ("Context limits and compaction"). All fail open, exit 0 |
| `compact-ready [--json] [--transcript FILE]` (10.10.0) | any | READY / DEFERRED + reasons for the hard-limit compaction ("Context limits and compaction"); read-only, exit 0 = READY |
| `context-tune [--json] [--dry-run] [--ledger FILE] [--apply-claude [--settings FILE]]`, `context-tune --history [N] [--model M] [--json]` (10.9.0) | master | per-model master context limits from `session-stats.jsonl` (inputs and result printed, one history line per model); `--history` prints the recompute trend; `--apply-claude` writes Claude Code's per-model `autoCompactWindow` ("Context limits and compaction") |
| `copy JOB [--source DIR] [--dest DIR]`, `copies`, `merge-copies JOB... [--target DIR] [--test CMD \| --no-test] [--test-end] [--dry-run] [--force] [--keep-both] [--verbose]` (10.10.0) | `copy`: anyone; `merge-copies`: master | one local clone per agent, recorded in the copies registry, and the ordered 3-way merge of their changes into the target work tree without a commit ("Parallel working copies") |
| `helper status [--json]`, `helper ask [--model M] [--timeout S] [--system TEXT] [--json] PROMPT\|-`, `helper index [--docs] [--code] [--limit N]` (10.10.0) | anyone | optional local helper LLM: configuration, reachability, installed models and latencies / one chat answer / embedding cache for search reranking ("Helper LLM") |
| `plugins [--check]` (9.10.0) | anyone | loaded / failed / skipped / disabled plugins with versions and registrations; `--check` exits 1 on any problem. See "Plugins" |
| `install PROJECT [--dry-run]` / `migrate [--from DIR] [--update-settings] [--dry-run]` (10.0.0) | user / master | install or upgrade the kit into `PROJECT/session-master-kit/` (run it from a kit checkout) / move an older install into the kit folder, forwarders at the old paths. See "10.0.0" |

`python3 -I session-master-kit/session-procs.py SESSION_PID [JOB ...]` (or the `session-procs.sh` wrapper): child processes of a session (minus its MCP servers) and detached processes
(parent 1; Windows: parent gone) of the project; exit 0 = nothing left, 1 = something left, 2 = usage. SESSION_PID = the `claude` process (in a session's own Bash: `$PPID`; or the PID shown for the session in `ListAgents`/`master.py status`). It skips its own process chain, so a session can check itself.

## Rules for AGENTS.md / CLAUDE.md (paste and adapt)
- **Master session.** The session that ran the session-start routine last is the master: it runs `master.py claim <its name>`. Only the
  master starts next steps, runs demos/deploys, builds into the shared output folder, rewrites the handover file and asks the user for
  decisions. A PreToolUse hook enforces the file/command part.
- **New master, first minutes:** `claim`; `master.py inbox` -> act (handover "Running"/"Open items") -> `ack N`; `master.py procs` and
  start `master.py proc-wait` with Bash `run_in_background`; `ListAgents` and `SendMessage` (with `notify_when_idle: true`) every busy
  older session: "<name> is master now: finish your running agents, results into their status files, start nothing new, no handover
  rewrite, no shared builds, no demos; register your processes/agents; when done send me a 3-5 line summary and go idle". List their work
  in the handover "Running" as "owned by <session>".
- **Non-master sessions** (older sessions): only see their own agents through. Before EVERY report, question or forwarded user instruction:
  `master.py who --me <own name>`, then `master.py post --from <own name> "TEXT"`, then SendMessage the same text to that name. Never rely on
  a remembered master name, never ask the user directly. A NEW instruction the user types into an old tab is forwarded to the master
  instead of acted on (unless it is about the session's own running agents).
- **Name sub-agents after their tasks:** `brief JOB --task 12,14` hints to name the job after them (`t12-t14-JOB`, never renamed); the Agent hook hints when the description lacks `T12 T14`.
- **Register work:** every long-running process (`proc-add`) and every sub-agent (`agent-add`, `agent-done` when finished). A job that must
  outlive its session is started detached (`nohup ... &`, own log file); sub-agents live inside their session's process and cannot move:
  an ORPHANED agent is restarted by the master as a fresh agent from its status file. Agents write results to status files, not only chat.
- **"SAFE TO CLOSE THIS TAB"**: an old session tells the user exactly this ONLY when (1) all its agents finished and wrote status files,
  (2) `session-procs.py $PPID` exits 0 (registered DETACHED processes are allowed: the master owns them), (3) its summary with EVERY open
  user question went to the master (post + SendMessage), (4) nothing waits for a user answer. After that it never asks the user anything.
  Closing a busy tab does not stop the session in the IntelliJ plugin; the line still tells the user when closing is safe.
- **Closing old sessions (master):** after the summary AND an idle notice: `session-procs.py <PID>` exit 0 -> archive the session
  (session-manager `archive_session`; it marks only, the process stays idle at no token cost). Anything left -> wait or ask; never kill
  another session's work.
- **Master change while old sessions are busy:** before the user opens the next session, the master writes every received summary and open
  question into the handover; a replaced master forwards late messages to the new one and registers its still-running agents.
- **Quiet sessions:** an agent's status file not updated for > 1 h (`procs` shows QUIET) -> ask its owner session.

## 2.0.0: correctness of delegated work (paste and adapt into AGENTS.md / CLAUDE.md)
- **Hard rules file** (`docs/hard-rules.md`, template `session-master-kit/templates/hard-rules.md`): the SHORT list of absolute rules (one screen). Every
  session reads it whole at start; every agent brief says "Read docs/hard-rules.md first (whole) and write `Hard rules read: docs/hard-rules.md`
  at the top of your status file". `agent-brief-hook.py` blocks Agent calls whose prompt lacks it; the master checks the status-file line.
  A new absolute rule from the user goes into that file the same day. Running agents: SendMessage them to read it.
- **Brief template** (`session-master-kit/templates/brief-template.md`): user's words VERBATIM (+ screenshot/feedback paths), goal + definition of done,
  ACCEPTANCE CHECKS as commands with thresholds (results pasted into the status file), OUT OF SCOPE, install rules, env (own cache), and a
  5-10 line report with a **JUDGEMENT CALLS** section: every decision the user did not make, with the reason (where agents drift).
- **Master re-check:** before any demo or "done" to the user, the master reruns one key check itself and looks at the result; reads the
  judgement calls against the user's words; doubtful -> numbered questions to the user.
- **Fix the check, not only the result:** when the user finds a problem a check missed, make that check stricter the same day.
- **Reviewer agent** for big/risky jobs (e.g. whole regenerations): a fresh agent that changes nothing and reports PASS/FAIL per point
  against the user's words + hard rules, with evidence (template inside brief-template.md).
- **Fresh agents over long resumes:** an orphaned agent, or one resumed 2-3 times, is replaced by a fresh agent with the template that
  points at its status file (cheaper and it re-reads the rules).
- **Optional install gate:** one project script (`gate_install_command`, e.g. `tools/install.py`) is the only way to write into the
  important output folders (`gate_dirs`): it checks nothing is open/running, makes a backup, runs verification, checks provenance (e.g. a
  manifest of allowed processing steps), and logs the install. `write-gate-hook.py` blocks other writes there (Edit/Write paths and
  write-looking Bash), but only while the flag file exists (`~/.cache/claude-master/<project>/install-gate.on`, env `WRITE_GATE_FLAG`
  for tests): switch it on (`touch`) only when no agent is still installing the old way. The install script itself is project-specific.

## 3.0.0: tokens (paste and adapt into AGENTS.md / CLAUDE.md)
Sub-agent tokens go mostly to re-reading long documents and viewing pictures; the rules below reduce both.
- **Model tiering:** top model = master, design, judgement, user corrections; `sonnet` = reviewers, check runs, translations, scripted
  fixes, demo scripts, doc work, mechanical batches; `haiku` = read-only mechanical sweeps with a clear pass/fail (inventories,
  grep/count/scan reports, log and status summaries, ledger and registry bookkeeping, link and key checks), never judgement, design, code
  edits or questions to the user; `fable` = exception tier for work where extended thinking is clearly needed and the top model
  is not enough (deep multi-step reasoning, hard algorithm or analysis work); never a default: `brief --model fable` is refused
  without `--fable-reason "..."` (>= 20 characters), which is written into the brief's MODEL line. Default model: top (opus).
  The reviewer only checks evidence, so quality holds. `master.py agent-done ... --model haiku` and `tokens` take any model name.
- **One owner agent per job** while the user's feedback loop on it lasts: corrections go to that agent by SendMessage while its history
  is < ~150k tokens; above that, orphaned, or a different job -> fresh agent from the status file. (Five fresh agents on one board = five
  times the doc reading.)
- **Batch user messages, debounced per group (4.0.0):** when a user message arrives that will be forwarded to an agent (or acted on), wait 20 s; every further RELATED message (same agent/job/topic) RESETS that group's 20 s timer; when 20 s pass with no new related message, send the whole group as ONE message. Each group has its own timer (an unrelated message starts its own group and never delays or resets another group). Urgent stop/cancel messages go out at once.
- **Numbers first:** automatic checks before looking; look only at flagged parts.
- **Short HOW TOs:** a short rule list at the top of each topic doc, details below (verify nothing was lost with a line-presence check
  against git HEAD); briefs: "read the HOW TO section, grep the details for your topic".
- **6-line reports** (DONE / CHECKS / JUDGEMENT CALLS / RULES / QUESTIONS / COST): reports stay in the master's context for good.
- **Token ledger:** record every finished agent (`agent-done --tokens`), look at `master.py tokens` weekly and tune where it is big.

## 5.0.0: tools
- **After-demo queue:** the master often needs "do X when the user closes this demo" (install a picture, rebuild, start the next demo, edit a
  script that is running). `after-demo "cmd"` (or `--pid N` for a specific process) appends to a queue; one detached watcher runs the commands in
  order. Never write your own `until ! pgrep -f ...` loop in a `bash -c`: the loop's own command line contains the pattern and matches itself.
  Don't edit a shell script while it runs (bash reads it incrementally): queue the `cp` instead.
- **Open-questions file:** every question the user has not answered goes into `docs/open-questions.md` (`q-add`), with the place it is about
  (board name + coordinates / file + line) and the date asked. After each closed demo/review the master re-asks the next one (`q-list` -> `ASK NEXT`),
  then `q-asked N`; the user's answer -> `q-answer N "answer"`. Seed it from the handover's open items. Handover then only points at the file.
- **Briefs from a script:** `brief JOB --model sonnet [--board B]` removes the copy/fill chores and the easy-to-forget lines (hard rules, status file,
  own cache, pitfalls, report format, earlier status files). The master fills only what needs judgement: the user's exact words, goal, acceptance
  checks, out of scope.
- **Build staleness pattern (demos must not show an old build):** `python3 -I session-master-kit/build-stale.py --src SRC_DIR [--src ...] --out BUILD_DIR
  [--ext .java,.kt] [--stamp .build-stamp] [--skip bin,vendor] [--list N]` prints `FRESH` (exit 0) or `STALE n source file(s) newer than the build`
  (exit 1; also when BUILD_DIR is missing/empty). Build time = mtime of `BUILD_DIR/<stamp>` (make your build script `touch` a temp file at the START of
  the build and `mv` it to `BUILD_DIR/.build-stamp` when the build succeeded), else the newest file under BUILD_DIR. In every script that opens a demo:
  stale and nothing open -> rebuild first; stale and the demo/app is open (cannot rebuild) -> say "OLD BUILD" in the message the user sees.
  Example wrapper: `build-stale.py --src app/src --out build/classes || ./build.sh`. Reads timestamps only.
- **Board/expensive agents:** the top model keeps the decisions; repeated measuring loops (verify scripts, seam/lint checks after every tweak, contact
  sheets) go to a sonnet helper that reports numbers only (also in `session-master-kit/templates/brief-template.md`).

## Parallel working copies
10.10.0. Several agents can change one repository at the same time without branches: each agent works in its own local clone,
and the master merges the results one copy after the other into its work tree.

```
python3 -I session-master-kit/master.py copy JOB                 # agent (or master): clone for JOB; prints its folder
python3 -I session-master-kit/master.py copies                   # registered copies: folder, base, changed paths, last merge
python3 -I session-master-kit/master.py merge-copies JOB1 JOB2 --dry-run   # check each copy against the target, write nothing
python3 -I session-master-kit/master.py merge-copies JOB1 JOB2 --test "python3 -m pytest -q"
```

- **Copy.** `copy JOB` clones the committed HEAD of the source (`--source DIR`, config `copies.source`, default the project's git
  work tree) into `--dest DIR`, config `copies.dir` (`{job}` is replaced by the job name) or `<state_dir>/copies/JOB/repo`. The
  registry `<state_dir>/copies.json` records folder, source and base commit; `procs` prints the folder under the agent's row.
  Uncommitted changes of the source are not part of a copy (a note counts them). Running `copy JOB` again reports the existing
  copy. The agent edits only its copy and makes no git writes there.
- **Export.** For each JOB, every change of the copy against its base (changed, new, deleted, renamed and binary files; ignored
  files left out) becomes one binary patch, `<state_dir>/copies/patches/JOB.patch`. A temporary index is used, so the copy's own
  index and history stay unchanged. A copy that is not registered is still found at the default folder; its base is the source
  commit it was cloned from.
- **Renames in the target.** Files the target renamed or moved since the copy's base (committed, staged or unstaged, as `git diff -M`
  finds them) are followed: changes go to the new name, new files of a moved folder go to the new folder. A file renamed to the
  same name on both sides becomes a change of that name. The rewritten patch is kept as `JOB.target.patch`.
- **Apply.** `git apply --3way` writes into the target's work tree and index. Nothing is committed and no other git write happens in
  the target; review with `git status` / `git diff --cached`, then commit.
- **Tests.** `--test CMD` (or config `copies.test`, a string or an argv list) runs in the target after each applied copy; output
  goes to `<state_dir>/copies/logs/JOB-test.log`. `--test-end` runs it once after the last copy, `--no-test` skips it.
- **Output.** One line per copy: files and line counts, `skipped` / `no changes`, hunks kept by `--keep-both`, test PASS/FAIL counts,
  and for a conflict the files with their hunk counts. `--verbose` adds the header, rename notes, test command and log path. When no
  test command is given and the target holds `tests/test-kit.sh`, `tests/test-kit.sh --summary` runs once after the last copy.
- **Keep both.** `--keep-both` resolves conflict hunks in which both sides only add lines at the same place (command lists, usage
  lines, test registrations): ours first, then theirs; the file is staged again and each resolved hunk is reported. Hunks where a
  side changes or deletes existing lines remain conflicts and stop the merge.
- **Stops.** The merge stops at the first problem and names the files: conflicts (markers in the files), a change to a file the
  target deleted, a new file that already exists in the target, a file renamed to different names on both sides, unstaged target
  changes in a file the patch touches (stage or commit them first: `--3way` works on the index), a refused patch, failing tests.
- **Resume.** After resolving, `git add` the files and run the same command again: copies applied with the same changes are skipped,
  the resolved copy is tested and the merge continues. A copy that changed after it was applied is refused unless `--force`.
- **Dry run.** `--dry-run` exports every copy and checks it against the current target (each check on its own, not in sequence);
  exit 1 when any copy would not apply cleanly.

## Plugins
9.10.0. A plugin is a Python file that adds a project's own features beside an UNMODIFIED `master.py`: commands, lines printed by
`claim` / `status` / `status-all`, handlers for lifecycle events, extra pitfall lines in `brief JOB`, and allow/deny decisions in the
PreToolUse hook. Projects keep `master.py` identical to the kit copy, so a kit upgrade is a plain copy.

**Trust.** Plugins are local project code with the same trust as `master.py` (they run in the same Python process, with the same
permissions). The kit never downloads, fetches or updates plugins; only files in the configured folders/files are loaded. Review a
plugin like any other script in the repo.

### Folder layout
```
<project>/
  session-master-kit/
    master.py, VERSION, session-master-kit/templates/, ...   # kit files: replaced by `master.py install` (upgrade)
    plugins/                        # project plugins (default folder; not part of the kit, never overwritten by an upgrade)
      deploy_gate.py
      my_feature.py
      _helpers.py                   # names starting with "_" are not loaded as plugins
    session-master-config.json             # "plugins": {...} (folders, enabled/disabled lists, one config section per plugin)
~/.cache/claude-master/<project folder name>/   # state dir (CLAUDE_MASTER_DIR overrides)
  plugins/<plugin>/                 # per-plugin state: api.state_path(NAME) files + plugin.log (api.log)
```
The kit ships examples in `examples/plugins/` (not loaded until copied): `deploy_gate.py`, `keep_awake.py`, `activity_log.py`.

### Installing a plugin
1. Create the folder `session-master-kit/plugins/` and copy (or write) a `.py` file there, e.g.
   `cp <kit>/examples/plugins/deploy_gate.py session-master-kit/plugins/`.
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
   - Without `"enabled"` every plugin in the folders loads; with it, only the listed ones. `"disabled"` turns single plugins off
     (never imported). `"dirs"` replaces the default folder (paths relative to the project); `"files"` adds single plugin files.
     `dirs`, `files`, `enabled`, `disabled` are reserved and cannot be plugin names.
   - `"<plugin name>": {...}` is that plugin's config section (`api.config()`).
   - Env `MASTER_NO_PLUGINS=1` loads no plugin (one command, e.g. to rule a plugin out while debugging).
3. Verify: `python3 -I session-master-kit/master.py plugins --check` (exit 0 = every plugin loaded; exit 1 lists each problem) and
   `master.py plugins` (one line per plugin: `LOADED name version | commands, claim/status/brief/hook counts, events`, `FAILED`,
   `SKIPPED`, `DISABLED`, `WARNING`). `--check` imports the plugins and calls `register(api)`; it runs no plugin command or callback.
4. Plugin commands appear at the end of `master.py --help`. Hook checks need the existing `master.py hook` PreToolUse entry from
   `examples/hooks/claude.settings.hooks.example.json` (no new hook entry).

### Migrating a forked master.py to plugins
For a project whose `master.py` was edited locally (own commands, extra claim warnings, extra hook checks): diff the fork against the
kit copy, map each change to a plugin hook (`api.command`, `api.on_claim`, `api.on_status`, `api.on`, `api.brief_pitfalls`,
`api.hook_check`, `api.state_path`, `api.config`), move ONE change at a time into `session-master-kit/plugins/`, run
`master.py plugins --check` after each move, then replace `master.py` with the kit copy. Checklist and mapping table:
[PLUGINS.md section 7](PLUGINS.md#7-adopting-plugins-in-an-existing-project).

### Upgrading the kit with plugins installed
Run `python3 -I <new kit>/session-master-kit/master.py install <project>`: the `plugins/` folder is not part of the kit and is left as it is.
A plugin whose `requires` does not match the plugin API version is SKIPPED; run `plugins --check` after every upgrade.
Details: [PLUGINS.md section 8](PLUGINS.md#8-upgrading-the-kit-with-plugins-installed).

### API, events, testing, troubleshooting
A plugin is a module with optional `version`, `requires` and a required `register(api)`. API: `api.command`, `api.on_claim`,
`api.on_status`, `api.on`, `api.brief_pitfalls`, `api.hook_check` (any deny blocks, deny wins over allow), `api.config`,
`api.state_path`, `api.log`; 10.1.0: `api.on_prompt`, `api.on_session_start`, `api.on_post_tool`, `api.emit`, `api.post`, `api.ask`,
`api.task`, `api.spawn`, `api.after_demo`, `api.lock`, `api.sqlite`, `api.notify`, `api.run`. Events: `agent_add`, `agent_done`, `proc_add`,
`proc_end`, `q_add`, `q_answer`, `t_add`, `t_done`, `handover_check`; 10.1.0: `master_claim`, `inbox_post`, `q_asked`,
`brief_written`, `after_demo_queued`, `after_demo_done`, `stop`, `session_start`, `subagent_stop`, `pre_compact`, `notification`,
`session_end`, custom `plugin.<plugin>.<event>`. Plugins never start agents. Signatures, payload fields, decision format, worked
examples, a test template and troubleshooting: [PLUGINS.md](PLUGINS.md) (complete events table: section 4.3).

## Context limits and compaction

The master session's context limits can be tuned per model from the kit's own session statistics, and at the hard limit the master
can compact instead of handing over to a new session. Code: `session-master-kit/context_tuning.py`; hook: `main-context-hook.py`.
Both are opt-in: without `context_tuning.enabled` the hooks use the configured limits, and without `main_context.auto_compact` the
hard limit keeps the new-session banner.

### Per-model hard limit (`master.py context-tune`)
Every request re-reads the whole context from the prompt cache, so its cost grows with the context. Starting over resets the context
but costs once: the old session writes the handover at the full context, and the new session pays its warm-up (start files written to
the cache, handover and working files read again) before it does useful work. For a session whose useful work starts at `W` tokens,
grows by `D` tokens per request and is restarted at `L` tokens, the cost per useful request is

    f(L) = r_cr (W + L) / 2  +  c  +  D (R + h r_cr L) / (L - W)

with `r_cr` the cache-read price per token, `c` the per-request cost that does not depend on `L` (new tokens written to the cache,
output), `R` the restart cost in USD apart from the re-reads at `L`, and `h` the requests at the full context spent on the handover.
`f` is smallest at

    L* = W + sqrt(2 D (R / r_cr + h W))

Inputs, per model, as medians over its main sessions in `<state>/session-stats.jsonl`:
- New session (default): `W` = context after the first `warmup_requests` (10) requests, `R` = the cost of those requests plus the
  handover output (`handover_tokens`, 3000), `h` = `handover_requests` (3). The warm-up is measured from `start_requests` (tokens of
  the first 20 requests, recorded by `session-stats.py`); rows recorded before that field existed use the start context plus
  `overhead_tokens` (20000), written once and read on each warm-up request. `master.py stats backfill` re-records old rows.
  `D` = growth per request after the warm-up. The output also shows the start-load estimate of the files loaded at session start
  (`master.py start-load`); the measured start context adds the system prompt and tools.
- Compaction (`main_context.auto_compact`): `W` = start context + `overhead_tokens` + `summary_tokens` (8000), `R` = cache write of
  `W` plus the summary output, `h` = 1 (the summary request reads the full context once).
- Prices: only `r_cr` and the price ratios matter; config `pricing`, else the built-in table. A model without a price is skipped.
- Sample: main sessions with at least `min_requests` (20) requests that ended within the last `window_days` (7; 0 = all) days; a
  model needs `min_sessions` (3) of them, otherwise it is skipped and keeps its previous active limit.

Bounds and smoothing:
- Recommended limit = `L*` rounded down to 10k, kept between the floor and the ceiling. Floor: `min_hard_limit` for the model's tier
  (top and deep 200000, mid 150000, light 100000, unknown 200000; tiers from `model_tiers`), and at least twice the start context.
  Ceiling: `max_hard_limit` (int or per tier; default the configured `main_context.hard` of the provider), never above the model's
  context window (`model_windows` over the built-in table; the floor obeys it too).
- The active limit moves only when the recommendation differs from it by more than `change_threshold` (10 %), or when it falls outside
  the floor or ceiling. Medians over a 7-day window plus this threshold keep one unusual day from moving the limit.
- The soft limit lies at the configured soft/hard ratio of the way from the start context to the hard limit.

Commands and monitoring:
- `master.py context-tune` recomputes, saves `<state>/context-limits.json` and appends one line per model to
  `<state>/context-tune-history.jsonl` (time, previous and new active limit, recommendation, optimum, inputs, sample size; cut to the
  newest `history_max_lines` lines). It prints per model the inputs (sessions in the window, measured warm-ups, start and warm-up
  context, growth, output, restart cost) and the result (optimum, recommendation, floor, ceiling, window, previous -> active limit,
  cost per useful request at the ceiling and at the active limit). `--json` prints the document, `--dry-run` saves and logs nothing,
  `--ledger FILE` reads another ledger. `context-tune --history [N] [--model M] [--json]` prints the newest N (20) history lines and
  the trend of the active limit per model.
- Periodic (tuning enabled): `main-context-hook.py` recomputes on a prompt when the cached result is older than `max_age_hours` (24)
  and the ledger changed since (the ledger is updated by `master.py stats`, which `claim` and `agent-done` run). Otherwise the hook
  only reads the config and checks two file times.
- Dashboard: the context panel uses the active limit of the master's model and lists the tuned hard/soft limits per model with the
  last recompute time ("Tuning off · suggested" while tuning is disabled).
- Priority of the master limits: `MAIN_CONTEXT_SOFT` / `MAIN_CONTEXT_HARD`, then the dashboard's per-provider limit, then the tuned
  limit of the model of the transcript's last request (tuning enabled), then `main_context(.by_provider)`, then 200000 / 300000.
  Without enough statistics nothing changes.

### Compacting at the hard limit (`main_context.auto_compact`)
No supported provider lets a hook or the model start a compaction; it is either automatic at the provider's own threshold or typed by
the user (`/compact`, Gemini CLI `/compress`). With `"auto_compact": {"enabled": true}` the hard-limit line of `main-context-hook.py`
changes from the hand-over banner to: rewrite the handover first, then ask the user for exactly that one command and end every output
with `TIME TO COMPACT: type /compact` until it is done. Providers without a known command (Cursor, Windsurf, Cline, Aider, Kiro, local
models) keep the hand-over banner. Without `auto_compact` the behaviour is unchanged.

**Idle and ready (`require_idle`, default true):** the compaction is requested only when the master is between turns and nothing
would be lost. `master.py compact-ready [--json] [--transcript FILE]` prints `READY` (exit 0) or `DEFERRED: <reasons>` (exit 1):

| Reason | Condition |
|---|---|
| sub-agents running | a registered agent is RUNNING (`procs`) |
| processes running | a registered non-agent process of the project is alive |
| unread inbox | posts after the inbox cursor |
| handover stale | `handover-age` reports HANDOVER STALE (only with `check_handover`) |
| git operation | `MERGE_HEAD`, `CHERRY_PICK_HEAD`, `REVERT_HEAD`, `rebase-merge`/`rebase-apply` or `index.lock` in the git dir |
| recent activity | the last model request of `--transcript` is younger than `idle_seconds` (the hook passes the session's transcript; without it the check is skipped) |

While DEFERRED, the hard-limit hook prints one line per prompt, `CONTEXT 310k >= 300k (main-context-hook): compaction deferred:
<reasons>.`, asks for nothing and blocks nothing; once READY it prints the usual `COMPACT NOW` steps. A failed or slow check (over
`ready_timeout` seconds) counts as READY. `require_idle: false` restores the immediate request. Settings under
`main_context.auto_compact`: `require_idle`, `check_handover` (true), `idle_seconds` (30), `native_margin` (15000), `ready_timeout` (6).

Provider thresholds (official documentation):
| Provider | Automatic compaction threshold | Manual | Hooks used by the kit |
|---|---|---|---|
| Claude Code | `autoCompactWindow` (any settings file, >= 100000) or per model `modelSettings.<model>.autoCompactWindow`; `CLAUDE_CODE_AUTO_COMPACT_WINDOW` wins over both. Compaction runs about 33k below the window | `/compact [focus]` | PreCompact (stdout = summary instructions), PostCompact, SessionStart `compact` |
| Codex | `model_auto_compact_token_limit` in `config.toml` | `/compact` | PreCompact, PostCompact, SessionStart `compact` |
| Gemini CLI | `model.compressionThreshold` (fraction of the window, restart needed) | `/compress` | PreCompress (advisory); no compact SessionStart |
| Copilot CLI | not configurable (about 80-95 % of the window) | `/compact` | - |
| OpenCode | `compaction.auto`, `compaction.buffer` | `/compact` | - |

- **Claude Code window:** `master.py context-tune --apply-claude [--settings FILE]` writes `modelSettings.<model>.autoCompactWindow`
  for every Claude model in the statistics into FILE (default `auto_compact.claude_settings`, else `.claude/settings.local.json`),
  keeping all other keys; with `auto_compact.claude_settings` set, the periodic recompute writes it too. The window applies to
  sub-agents of the same model as well, so it is never set below the sub-agent cap (`context_cap.tokens`) plus 35000: sub-agents
  still reach their context-cap message first. Claude Code compacts about 33k tokens below the window, so with `require_idle`
  the written window is at least the master's hard limit + 35000 + `native_margin`: the native compaction never fires before the
  kit's ready point and the kit decides when to compact (the native one stays the backstop for a master that never becomes idle).
  The written window also includes `context_tuning.compact_buffer` (default 30000; 0 = none): window = hard limit + buffer, so
  Claude Code's own compaction (about 33k below the window) lands after the soft limit instead of a few thousand tokens past it,
  leaving room to write handover, docs and memory first. A rerun of `--apply-claude` keeps the buffer.
- **State that survives:** the PreCompact hook (`master.py event-hook`; Gemini CLI: PreCompress) of the master session writes
  `<state>/compact-snapshot.json` (master name, pid, fence token, session id, running agents, handover path, context) and, for Claude
  Code, prints instructions that make the summary keep them. After the compaction the SessionStart hook with source `compact`
  (`master.py session-hook`) re-checks the lock live and adds to the compacted context: `Master role: KEPT` (still the lock owner) or
  `NOT CONFIRMED` (another session holds the lock; no master-only writes), the running agents from the live registry, agents that
  finished meanwhile, and the handover file to read again. Gemini CLI has no compact SessionStart: `main-context-hook.py` adds the
  same text once on the next prompt (compaction detected by a PostCompact record or the context falling below 60 % of the snapshot).
  Sub-agent compactions (hook input with `agent_id`) and sessions that are not the master write nothing. Events are logged to
  `<state>/compactions.jsonl` (`pre`, `post`, `reinject`).
- **Pre-compaction guard** (`precompact_guard.py`): once the master's context passes the soft limit, the first crossing is stored in
  `<state>/precompact-guard.json`; until the handover file (`precompact_guard.handover`, default `handover_file`) - and, when
  configured, the newest file in `precompact_guard.memory_dir` - has an mtime newer than that moment, the guard (1) adds the line
  `CRITICAL: write handover, reference docs, memory BEFORE compaction` to every prompt (`prompt-hook`, `main-context-hook.py`),
  (2) blocks the end of a turn once (`stop-hook`; `stop_hook_active` ends the chain), (3) blocks the compaction: the PreCompact hook
  (`master.py event-hook`, Claude Code, `trigger` auto and manual) answers `{"decision": "block", "reason": ...}`. A blocked
  proactive auto-compaction is skipped and the session continues uncompacted; one that follows an API context-limit error surfaces
  the error. The record is removed when the context falls below the soft limit again. Config:
  `"precompact_guard": {"enabled": true, "handover": null, "memory_dir": null, "soft": null}` (`soft` null = the master soft limit).
  Fails open: sub-agents, other sessions than the master, missing transcript or handover file, errors. `PRECOMPACT_GUARD_OFF=1`
  disables. Keep the soft limit well below the compaction point (`context-tune --apply-claude` writes `autoCompactWindow` above the
  hard limit) so the guard gets turns to act.
- **Hooks:** Claude Code: `examples/hooks/claude.settings.plugin-hooks.example.json` (SessionStart, PreCompact, PostCompact). Codex
  and Gemini CLI: the compaction entries in `templates/hooks.codex.example.json` and `templates/hooks.gemini-cli.example.json`.

Config (`session-master-kit/session-master-config.json`):

    "main_context": {"soft": 200000, "hard": 300000,
                     "auto_compact": {"enabled": true, "claude_settings": ".claude/settings.local.json"}},
    "context_tuning": {"enabled": true,
                       "min_hard_limit": {"top": 200000, "deep": 200000, "mid": 150000, "light": 100000, "default": 200000},
                       "max_hard_limit": null, "model_windows": {"opus": 1000000},
                       "window_days": 7, "change_threshold": 0.1, "min_sessions": 3, "min_requests": 20,
                       "warmup_requests": 10, "handover_requests": 3, "handover_tokens": 3000,
                       "overhead_tokens": 20000, "summary_tokens": 8000, "max_age_hours": 24, "history_max_lines": 2000,
                       "compact_buffer": 30000}

All keys are optional; the values shown are the defaults except `enabled` (default false), `auto_compact` (default off) and the
`model_windows` example. `"context_tuning": true` is short for `{"enabled": true}`.

## Helper LLM (optional local model)

A free model on an Ollama-compatible server (this machine or another one on the network) can take small background jobs whose
result no agent step depends on. It is off by default and never needed: every call has a deadline and a fallback without the
helper, only one request runs at a time per state folder, and hooks never call it (`session-master-kit/helper_llm.py`).

**Search reranking.** With the helper on, `doc-search.py q` and `code-search.py q` fetch the best `rerank_top_n` keyword matches
(BM25), let the helper order them and print the best `-k`. Two modes:

- **embed** (`embed_model` set, recommended): the question and every candidate are embedded (`POST /api/embed`, older servers
  `/api/embeddings`) and ordered by cosine similarity. Vectors are cached per model and text in `<state>/helper-embed.sqlite`, so a
  repeated search needs one small request. `master.py helper index [--docs] [--code]` fills the cache for every indexed doc section
  and code symbol; run it in the background after large doc changes (while it runs, searches use the keyword order).
- **chat** (only `model` set): the candidates are sent as numbered passages (`POST /api/chat`, older servers `/api/generate`) and the
  answer's numbers give the order. Slower; suited to fast hosts.

The keyword order is printed unchanged when the helper is off, has no model, is busy with another request, cannot be reached within
`connect_timeout`, fails, or needs longer than `search_timeout` for the whole rerank. An unreachable or failing server is skipped
for `down_ttl` seconds (`<state>/helper-llm-down.json`), so a sleeping host costs one short connection attempt, not one per search.
A one-line note on stderr says what happened (`reranked by helper ...` or `helper not used (...); keyword order`); stdout keeps
its format. `--no-helper` forces the keyword order for one search, `--helper` reranks even with `"search": false`.

**Commands.** `master.py helper status [--json]` prints the configuration, whether the server answers, whether the configured
models are installed (`GET /api/tags`) and the median and last latency per operation. `master.py helper ask [--model M]
[--timeout S] [--system TEXT] [--json] PROMPT` (or `-` to read the prompt from stdin) prints one answer; exit 3 when the helper is
off, busy or fails. Timings and counts go to `<state>/helper-llm.jsonl`; prompts, queries and answers are never written.

**Configuration** (`session-master-config.json`; all keys optional, values shown are the defaults):

    "helper_llm": {"enabled": false, "host": null, "model": "", "embed_model": "",
                   "timeout": 120, "search": true, "search_timeout": 8, "rerank_top_n": 12,
                   "connect_timeout": 1.5, "down_ttl": 60, "options": {"temperature": 0},
                   "keep_alive": null, "think": null, "ipv4_only": false}

`host` defaults to the `ollama_host` setting (then `SESSION_MASTER_OLLAMA_HOST`, `OLLAMA_HOST`, `http://127.0.0.1:11434`).
`options` is sent as Ollama's `options` object (e.g. `num_ctx`, `num_predict`); `keep_alive` and `think` are sent only when set.
Host names (`NAME.local`) are resolved IPv4 first (`getaddrinfo` with `AF_INET`), then with `AF_UNSPEC` when the name has no IPv4
address; the address is cached for the process and the original `Host` header is sent. macOS otherwise waits about 5 s per new
connection for the IPv6 answer of an mDNS name. `"ipv4_only": true` skips the `AF_UNSPEC` fallback (a name without an IPv4 address
is unreachable); the Ollama model checks of `providers.py` follow the same switch. Loopback, address literals and https URLs are
used as given.
`"helper_llm": true` is short for `{"enabled": true}`. Env `SESSION_MASTER_HELPER_LLM=0` (or `off`) switches the helper off for
one process, `1` (or `on`) switches it on. Pick small models: an embedding model such as `nomic-embed-text` (~0.3 GB) for search;
a 1-8B chat model for `helper ask`. Larger models work but often exceed `search_timeout` on small hosts. A server that keeps
only one model loaded swaps models between chat and embedding requests; give such a host one job type.

## Task loop push and lease locks

### Task loop push (plugin `task_progress.py`)
The master stalls when its last task ends and nobody prompts it. The following pushes close the gap, all limited to the verified master session of this claim and all skipped when the session is paused, the provider's `task_loop_enabled` is false, or fresh local quota data cannot confirm capacity above the blocking threshold:
- **Parallel start**: the running agents are counted from the registry (`procs.json`, kind `agent`, not done/ended/archived and without a final `STATUS:` line). Free slots = `task_loop.max_parallel` (default 6) minus running. The line names every runnable pending task up to the free slots, highest importance first ("N pending, R agents running, F free slots: start T1, T2 now IN PARALLEL ..."); tasks already linked to a running agent are skipped. With no free slot the line reads "all N slots busy; next: T.." and does not block the stop.
- **Finished agent**: once per agent line, "agent JOB finished; T.. still open: review its report, t-done or start the follow-up", when the agent's status file ends with `STATUS: DONE|FAILED|PARTIAL` (or the registry has `final`) and a linked task is still open and idle.
- **Stop hook** (`on_stop` plugin callback, `master.py stop-hook`): when the master stops while runnable tasks wait and a slot is free, or tasks stalled, or an agent finished, the stop is blocked with the lines above. The same text is not repeated within `task_loop.stop_gap_seconds` (30), and `stop_hook_active` prevents loops.
- **UserPromptSubmit** (`on_prompt`): the same lines are added to the context of every prompt.
- **Settings** (config key `task_loop`; invalid or non-positive values fall back to the default): `max_parallel` 6, `stop_gap_seconds` 30, `inbox_gap_seconds` 120, `interval_seconds` 30, `stall_seconds` 300 (a task in an active state without update for this long is "stalled"), `require_quota` true (`false` lets a provider without a fresh local quota snapshot run unless its transcripts show an active rate limit; needed for Claude Code, which keeps no local quota percentage).
- **Background loop**: `master.py task-loop start|stop|status`. It checks every `task_loop.interval_seconds` and posts the lines to the master inbox (from `task-loop`, same text at most every `task_loop.inbox_gap_seconds`). It starts automatically on `claim` / `handover-start` (the `master_claim` event) unless paused, disabled or unverified, and exits by itself when the master changes or dies. One loop only: a lease (`task-loop.lease`) plus `task-loop.pid.json`; a second `run` prints "already running". Set `SESSION_MASTER_NO_TASK_LOOP=1` to disable autostart.
- **Switch**: `task-loop stop` pauses the session and terminates the loop; `task-loop start` clears the pause and starts it. A new claim starts unpaused. `task-loop-check` (one-shot, `--pause`/`--resume`) shares the same pause file.

### Lease locks, heartbeat and backoff (10.8.0)
`flock`/`msvcrt` locks (GUARD, ledger flock) vanish with their process, so they cannot go stale. Cross-process read-modify-write state that outlives a call (the file-claim registry `file-locks.json`, the task loop singleton) uses a lease file instead: `{pid, lstart, token, heartbeat, ttl, holder}`, created with `O_EXCL`.
- The holder refreshes `heartbeat` every ttl/3 from a daemon thread (`with lease(path, ttl, holder, timeout)`).
- A lease is reclaimed only when its heartbeat is older than ttl AND `owner_state()` is `dead` (positive evidence), rechecked under the per-lease guard flock (`<lease>.guard`) so a holder that heartbeats meanwhile keeps it. A live holder, even one that stopped heartbeating (hung), an unknown owner (no process visibility, bad pid) and an unreadable fresh file are preserved; the waiter times out with `TimeoutError` instead of stealing.
- Failure modes: SIGKILLed or crashed holder -> reclaimed ttl seconds after its last heartbeat (task loop: up to 30 s before a restarted loop can take over); hung holder -> kept until a human terminates it; unknown owner -> kept, retry with host process access.
- Backoff: waiters sleep `min(cap, base*2^n)` with 50-100 % jitter (`_backoff`, base 0.02 s, cap 0.5 s), so 5-10 parallel agents do not retry in lockstep. The Windows `msvcrt` polling lock uses the same backoff (cap 0.25 s).
- Tests: `tests/test-kit-lock-lease.py` (10 parallel processes, SIGKILL reclaim, live/hung/unknown holders, recheck under guard) and `tests/test-task-loop-check.py`.

## Command output and handover improvements

- **Compact errors**: an unknown command prints ONE line with `Did you mean: ...` (difflib over built-in and plugin commands); known commands with wrong arguments point to `master.py help CMD`. `--help` / `help CMD` still print the full text. New `t-show N` / `q-show N` print one task/question in full (open or done) plus its last 3 ledger events.
- **Slimmer handover-start** (plugin `fast_handover.py`): git status as `N modified, M untracked` + 5 paths (`--git-full` for the old list), one inbox block (the `INBOX:` hint line is suppressed), the `NO STATUS LINE` nag at most once per file per 24 h (`.state/close-nag.json`).
- **Inbox**: the master's own posts are not unread; repetitive posts from one sender (same text apart from `Tn`, 3 or more) fold into one summary line; `inbox --full` shows everything.
- **`post`** defaults `--from` to the verified master name (still accepts `--from`; non-masters must give it).
- **`brief JOB --repo PATH`**: the brief names PATH as the work repo, keeps status file, registry and hard rules in the coordination project (absolute paths) and skips the host project's pitfalls. `brief-check` flags only the skeleton's own placeholder tokens (an email in angle brackets is fine).
- **Watchdog**: a RUNNING registered agent with no status file (or no new line) for `tooling.watchdog_minutes` (default 5) is announced ONCE per state in the master's prompt-hook context and in the task-loop push (`WATCHDOG: agent X ...`). A quiet status file is not announced while the agent shows live signs (a registered live process of the agent, a running command naming `tools/<job>/`, `agents/<job>` or the status file, a changed file under `tools/<job>/` or named in the status file within the window) until `tooling.watchdog_live_minutes` (default 60) have passed; an agent with no status file is always announced.
- **Done reports reach the current master**: when an agent's status file ends with `STATUS: DONE|FAILED`, the first `proc-wait`, `status-all` or master prompt hook that sees it posts the report (the 6 report lines, else the last lines) to the inbox of the current master as sender `agent-report`, once per agent (registry marker `reported`). Nothing is posted when the agent's owner is the current master or when it was closed with `agent-done`.
- **`close-status --auto [--dry]`** closes candidates whose task is done or whose last line starts a report label; a status file ending with the complete 6-line report (DONE..COST) counts as finished.
- **CONTEXT CAP** nag only for Claude sessions (the hook example exists only for Claude Code).
- **Stats**: `codex-auto-review` (approval reviewer) rows get kind `review` and are counted apart from sessions and agents.
- **`installer.py --drift TARGET`** (also `smk --drift TARGET`): compact list of files that differ between this kit and an installed copy (plugins/, briefs/, .state/, session-master-config.json excluded); exit 0 = identical. `search-mcp.py` (MCP search_docs/search_code) is part of the kit.
- **MCP search registration.** Add the server to the project's `.mcp.json` (`smk setup --mcp` merges it idempotently, keeps other servers, backs up the file): `{"mcpServers": {"session-master-search": {"command": "python3", "args": ["-I", "session-master-kit/search-mcp.py"]}}}`. The server runs the CLI with `SESSION_MASTER_SEARCH_VIA=mcp`; the metric row gets `"via": "mcp"` and the dashboard shows "Docs RAG (MCP)" / "Code RAG (MCP)" next to the CLI rows.
- **Nudge TTL**: Antigravity pending nudges store `{ts, msg}`, expire after 2 h and are read-modify-written under a lock; old plain-string entries still work.

## 10.8.1: robustness fixes
PATCH, no state format change. New switches and behaviour:
- **Atomic writes:** shared state is written with `providers.write_atomic` (unique temp file, fsync, `replace_retry`); `replace_retry`, `unlink_retry` and `open_retry` retry Windows sharing violations (`PermissionError`) for up to 2 s. Plugins writing kit state should use them.
- **Corrupt state files:** `claim` moves an unreadable `master.json` to `master.json.corrupt-<time>` and takes the lock; until then hooks and master-only writes stay blocked with a message naming `claim`. An unparseable `procs.json` / `file-locks.json` is copied to `<name>.corrupt-<time>` before it is rewritten; one that cannot be read at all (`OSError`) is not rewritten by that process. Broken inbox lines show as `(unreadable post, inbox line N)`.
- **Token corrections:** `agent-done` skips the tasks-ledger record when the task already holds a `t-tokens --agent` record of the same agent (`job` and `job-YYYYMMDD` match). Fix a wrong record with a negative count after `--`: `master.py t-tokens N --note "REASON" -- -TOKENS` (the note is required; the event has `"correction": true`). `t-done N -- TEXT` takes a result that starts with `-`.
- **Kit checkout guard:** ledger writes are refused when the project is a kit checkout (`tests/test-kit.sh` + `session-master-kit/master.py`), so tests cannot leak tasks into the kit repo's `docs/`. Allowed with `MASTER_LEDGER_FILE`, `tooling.ledger_file` or `SESSION_MASTER_KIT_LEDGER_OK=1`.
- **Environment:** `MASTER_DASHBOARD_TIMEOUT` (seconds, default 120) bounds `dashboard --json/--once/--html`; `MAIN_CONTEXT_POLICY_BUDGET` (seconds, default 3) bounds the provider policy part of the prompt hook; `SMK_QUOTA_CACHE_ONLY=1` makes quota reads use cached values only (no live probes).
- **Dashboard dialogs:** all dialogs are modal (inert page behind, focus kept inside, closed only by their own buttons or Escape; panel settings popovers have a backdrop). Auto-refresh is paused while any dialog is visible. A manual reload with a dialog open shows the browser's leave-page confirmation; the open question or task dialog and its typed input are kept in `sessionStorage` (`smk_open_dialog`) and restored on the next load. Reloads that follow a completed action (answer saved, task added) do not restore the dialog.
- **Process start times:** `ps` runs with `TZ=UTC0 LC_TIME=C`; a stored start time is compared as an epoch (old lock files written in local time or another locale still match).
- **Files:** the ledger lock file is `docs/ledger.jsonl.flock` next to the ledger (name unchanged so old and new writers share it); keep it out of version control (`.gitignore`: `*.flock`).

## 10.7.0 — 11 providers, quota checks, dashboard, fencing, archiver & master notes
MINOR, backward compatible:
- **Expanded coding-agent providers (`providers.py`).** Supports **11 providers** (`claude`, `gemini`, `gpt`, `cursor`, `windsurf`, `cline`, `opencode`, `aider`, `copilot`, `kiro`, `ollama`) with CLI/process/env detection, `PROVIDER_METADATA`, `DEFAULT_MODEL_TIERS`, `$0` local Ollama pricing, tool aliases, and hook wire-protocol adapters (`hooks.cursor.example.json`, `hooks.windsurf.example.json`, `hooks.copilot.example.json`).
- **Restart after edits.** Select **Restart** in the live dashboard header to load the current kit files on the same port. The server first renders a test page. If that fails, check the dashboard log and correct the edit before retrying. Static HTML has no restart control. A server predating this button needs a one-time manual restart.
- **Optional host telemetry.** Copy `examples/plugins/host_telemetry.py` to `session-master-kit/plugins/`. Use `master.py host-telemetry [--json] [--limit N]` to review events or `master.py host-telemetry record` to add a local observation. Events expire after 30 days or 1,000 records on write. Set `SESSION_MASTER_HEALTH_SAMPLES=1` to collect CPU percentage and resident bytes on supported POSIX hosts with an exposed provider PID. Post-tool heartbeats are limited to once a minute per session. No raw prompts, code, process arguments or identifiers are sampled. A missing heartbeat alone cannot identify a termination cause.
- **Restricted hosts.** When process visibility is denied, `who` prints `UNKNOWN` and exits 4. The kit preserves the existing lock. Retry `status` and `claim` with host process access. A session ID alone cannot grant ownership. New locks include process start time, so a reused PID needs a new fence. Codex threads sharing a root cannot use a sibling thread’s lock.
- **Model discovery.** Providers Settings and New Task use the OpenAI catalog from Codex `model/list` and Ollama `GET /api/tags`. These checks do not run inference. The dashboard caches a complete Codex result for 60 seconds and retries failures after 15 seconds. A missing CLI or failed probe shows an availability warning. Other providers support manual model IDs. Configured tiers still guide routing. After upgrading the kit, restart a running dashboard so it loads the new code.
- **One-time task check.** Copy `examples/plugins/task_progress.py` to `session-master-kit/plugins/` and run `python3 -I session-master-kit/master.py task-loop-check` from the verified master session. The JSON lists pending task IDs by priority and stalled tasks with no progress update for five minutes. The command skips the check when the provider disables the task loop or fresh local quota data cannot confirm capacity above the blocking threshold. It starts no worker and makes no provider calls. Use `task-loop-check --pause` to suppress subsequent checks for this master session and `task-loop-check --resume` to clear its pause. A new master claim starts unpaused. Neither switch changes provider preferences or bypasses quota checks.
- **Provider quota checks (`provider_quota.py` + `examples/plugins/provider_quota_plugin.py`).** Run `python3 -I session-master-kit/provider_quota.py status|check <prov>|set <prov> --remaining-pct N [--window weekly|daily|5h] [--resets-at ISO]|clear <prov>` (or `master.py quota ...` with the plugin installed). Sources, first match wins: (1) for GPT/Codex the live account limits through authenticated `codex app-server` (short cache); (2) a manual/dashboard override (`quota set`, expires at its `resets_at`); (3) the optional `provider_quotas.probe_commands.<provider>` command (JSON with `remaining_pct`, or text where the number before `%` is the remaining percentage; string commands run through `sh -c`, on Windows through `cmd`); (4) provider-native signals (Codex rollout rate limits, `agy usage --json` and the Antigravity 429 log for Gemini, Claude rate-limit errors in transcripts, which only ever yield 0% or nothing), then recent transcript rate-limit errors; (5) local 24h/7d budgets (`provider_quotas.budgets`). A Claude percentage such as "1% weekly" therefore comes from a manual override. `main-context-hook.py` automatically surfaces `QUOTA SKIP` / `QUOTA LOW WARNING` when an enabled provider falls below configured thresholds (default: warn <= 20%, skip <= 5%). Since 10.8.1 the hook probes only the enabled providers and reads cached results only (no `codex app-server`, `agy usage` or probe command in the prompt path; the dashboard and `provider_quota.py status|check` refresh the caches), and it emits the context banner even when the policy part does not finish within `MAIN_CONTEXT_POLICY_BUDGET` seconds (default 3). `quota check` without `enabled_providers` suggests only providers installed on this machine.
- **Interactive dashboard (`dashboard.py`).** Context Window shows the first event time (UTC for new records), elapsed span and active time. Codex sums recorded turns through completion, cancellation or the last observed event for an open turn. When turn boundaries are unavailable, the estimate sums gaps of up to five minutes. A dash indicates insufficient history. Open tasks support **`Start`** (`POST /api/t-start`: marks `in_progress` + triggers master inbox/nudge), **`Prioritize`** (`POST /api/t-prioritize`: bumps `low -> medium -> high -> critical`), **`Close`** (`POST /api/t-close`), and **`+ Add Task`** (`POST /api/t-add`). Open questions support inline **Answer** & **Close**. Every panel has a **`⚙`** settings popover (persisted in cookie `smk_panel_settings`), scrollable body; the two Token Usage charts have independent 24h/weekly/2-week/monthly selectors (upper defaults to 24h, lower to weekly). **General Settings** manages allowed session providers, model tiers, provider limits and free-text routing instructions, global delegation instructions, and quota thresholds (`POST /api/general-settings`, `POST /api/provider-quota`; surfaced to the master session via `main-context-hook.py` as `PROVIDER POLICY`, `PROVIDER ROUTING`, and `DELEGATION INSTRUCTIONS`).
- **SQLite RAG metrics.** Docs and Code show successful searches, empty reads, result rows, yield and mean and p95 command latency. Index checks report unchanged files reused, files reindexed, deletions and the latest check and refresh. Metrics omit queries and result text. Reuse divides unchanged files by unchanged plus reindexed files across retained checks. Docs checks on reads and index runs. Code checks on index runs only. A refresh includes additions, changes or removals. Command time includes automatic checks and output.
- **Monotonic fencing tokens & state archiver (`master.py fence`, `master.py archive-state`, `archiver.py`, `ledger.py`).** Rejects stale supplied fences. The ledger uses a platform lock, `fsync` and atomic replacement. The archiver moves old records while preserving `T<n>`/`Q<n>` watermarks and monthly stats rollups.
- **Optional cross-provider master notes (examples/plugins/master_notes.py).** After copying the example to session-master-kit/plugins/master_notes.py, sub-agents use q-request to save a structured question request to shared plugin state and notify the master inbox. The master reviews with q-requests, then q-promote creates a real master-owned Q entry or q-dismiss records the reason. api.ask and q-add stay master-only. The generated per-provider handover skills name `q-requests` and `improvements` only when `plugins/master_notes.py` is present at install time. A known example-plugin command (`improvements`, `q-request`, `q-requests`, `q-promote`, `q-dismiss`) used without its plugin prints `CMD: provided by plugin NAME, not installed` and exits 0.
- **Append-only improvement ledger.** Record fixes with `improvements add --kind bug`, including evidence and the corresponding task ID. The verified master appends to `docs/master-improvement-ledger.jsonl`. Use **Comment** in the live dashboard or `improvements comment MI-0001 --text "…"` for timestamped instructions. When idle, run `improvements queue` and execute the resulting numbered tasks. Existing links and blocked notes are skipped. See [master notes](PLUGINS.md#14-master-notes-and-sub-agent-question-requests).
- **Codex takeover limits.** If the host provides no stable session PID and process-table access is denied, handover-start cannot claim master. The plugin records verification status, refuses writes when an environment-reported session PID differs from the lock, and scopes a validated explicit PID into q-add/t-add only for the corresponding promotion/task call when parent-process detection differs. Do not substitute the short-lived CLI process PID; test process discovery in the actual host.


### Dashboard preferences and progress

**Upgrade** appears when the published `main/VERSION` is newer. The live dashboard checks only that public file on GitHub, caching a valid response for one hour and failures for five minutes. The button queues one pending local upgrade task. It never runs the installer.

**Top Activities** filters by model and the last 24 hours, 7 days, 30 days or all time. New records attribute cost weight to the tool result's UTC hour and observed model. Older records use session start and model. Undated results appear only in All time. Both filters survive page refreshes.

Input dialogs ignore backdrop clicks and ask before discarding edits. Panel display settings save immediately. Use Done, Escape or the gear to close them.

For Codex agents with multiple brief registrations, include the exact path marker `agent_path=/root/worker` in the `agent-add` description. The dashboard matches a recorded launch on the current master's thread and checks registration ownership. Requested models are labeled separately when no observed model is available. Each agent's unread count uses `inbox --for JOB` and the shared acknowledgment cursor.

In the live dashboard, open a pending task and select **Edit** beside **Start**, or choose **Edit** on its card. You can update the title, multiline description, project, priority, category, provider and model, plus the estimate with the progress plugin. The server checks the latest task and its history before saving. Edits preserve the original request and leave the task idle.

Select a task to see up to three recent progress notes or its completion summary. **Reset** under **Recently Completed** reopens the same task ID and keeps its result in history. These controls use the JSONL ledger. Update the project-owned progress plugin from `examples/plugins/task_progress.py` for a fresh elapsed clock and automatic percentage estimates after reopening.

**Context Window** shows each active agent's recorded model and effort when available. The dashboard omits missing values and does not infer effort from routing preferences.

Select a sub-agent row (mouse, or Enter or Space on the focused row) to open a console dialog with that agent's recent output: the newest 200 lines or 64 KB of its transcript, one summarised line per assistant message, tool call and tool result, newest last, plus a status-file fallback when no transcript is bound yet. The Claude, Codex and Antigravity JSONL layouts are read; other formats fall back to the status file. The console reloads every 3 seconds from the read-only `GET /api/agent-output?name=NAME` endpoint while the dialog is open and stops when it closes. The endpoint resolves only the names listed in the Context Window and reads only the tails of the files bound to them (unknown names return 404 with `{"ok": false}`); the page refresh stays paused while the dialog is visible.

Use the two range selectors independently. The upper chart starts at 24 hours and the lower at a week. Provider and series choices apply to both charts. Range cookies survive reloads. Window and panel positions use per-tab storage keyed by checkout. Reset layout clears the saved offsets and chart choices.

**Task projects.** New tasks default to the checkout folder name. In **+ Add Task**, type a target project or choose an existing name. The **Open Tasks** filter shows all projects, one project, or unassigned older tasks. The selection survives refresh in the same browser tab. Display limits apply after filtering. Recently completed tasks stay visible across projects.

For CLI creation, set `MASTER_TASK_PROJECT` for the `t-add` or `t-reg` command. In ledger mode, `master.py t-set 42 --project "Session Master Kit"` assigns or corrects the label without rewriting history. Check `t-list --full` or `t-history 42`. Since 10.9.0 questions carry the label too (`q-add --project NAME`; earlier questions count as the default project), `t-add --project NAME` replaces the environment variable, `t-list|q-list --project NAME` filter the output, and the dashboard project selector hides open tasks, completed tasks and questions of other projects. A project is a label in the current ledger. It does not switch directories or combine other ledgers.

With `examples/plugins/task_progress.py` installed, a percentage reported with `t-est --pct` wins, including zero. Otherwise progress uses active elapsed time divided by the estimate and stops at 99% until completion. Idle and blocked states pause a running estimate. A missing estimate or start leaves progress unestimated. Old databases cannot distinguish a legacy zero report from a default zero.

## 10.5.0: token optimization, orchestration, dashboard
MINOR, backward compatible:
- **Duplicate-read guard (`reread-guard-hook.py`).** Opt-in `PostToolUse` hook (`reread_guard`: `{"enabled": true, "threshold": 3, "search_dir": "session-master-kit"}`; `search_dir` = folder named in the nudges for `code-search.py` / `doc-search.py`, default `session-master-kit`) that nudges agents toward `code-search.py` / `doc-search.py` after repeated unchanged reads of the same file.
- **Per-provider context thresholds.** Optional `by_provider.{claude,gemini,gpt}` inside `main_context` and `context_cap`.
- **Cross-provider mailbox & advisory file locks.** `master.py post --from A --to B "TEXT"` / `master.py inbox --for B`; `master.py lock-files JOB PATH...` / `unlock-files JOB` / `file-locks` (enforced by `master.py hook`, auto-released by `agent-done`). Optional `"antigravity_shell_default": "ask"` guards `run_command` without auto-allowing shell commands.
- **Efficiency scorecard, USD & live dashboard.** `report` adds `efficiency: cache hit X%, re-reads N, est. spend $Y` and `--by provider` (configurable `pricing` table). `master.py dashboard [--port 8765] [--once] [--html FILE] [--json]` serves a zero-dependency live HTML/JSON tracker. `t-done N --auto-size` computes git diff size automatically.

## 10.4.0: multi-provider (Claude Code, Gemini / Antigravity, GPT / Codex)
MINOR, backward compatible: existing Claude Code state, hooks, transcripts, and configs work unchanged.
- **Provider module (`session-master-kit/providers.py`).** Stdlib-only adapter auto-detecting `claude` / `claude-code`, `agy` / `gemini` / `antigravity` (including `--add-dir=<repo>`), and `codex` / `@openai/codex`. Supports neutral env aliases (`$SESSION_MASTER_PROJECT_DIR`, `$SESSION_MASTER_DIR`, `$SESSION_MASTER_PID`, `$SESSION_MASTER_PROVIDER`) alongside `$CLAUDE_*`, `$GEMINI_*`, and `$CODEX_*`.
- **Hook protocols.** All kit hooks auto-detect Antigravity camelCase protojson (`.agents/hooks.json`), Gemini CLI (`.gemini/settings.json`), Codex/GPT (`.codex/hooks.json`), and Claude Code (`.claude/settings.json`). Provider examples ship in `session-master-kit/templates/` (`hooks.antigravity.example.json`, `hooks.gemini-cli.example.json`, `hooks.codex.example.json`, and `hooks.claude.example.json`).
- **Codex tool hooks.** The two Codex examples match the same [native events](https://learn.chatgpt.com/docs/hooks). Shell checks match `Bash`. The patch handler checks each edited path and both sides of a move. Agent checks and registration read `spawn_agent` messages. Merge the example once in a trusted project and review changed commands with `/hooks`. Installing the kit leaves hook trust to the user.
- **Transcript stats & context hooks.** `session-stats.py` (`--provider claude|gemini|gpt|all`), `main-context-hook.py`, `context-cap-hook.py`, and `master.py stop-hook` read Claude JSONL, Antigravity `transcript.jsonl`, Gemini CLI session JSON, and Codex/GPT JSONL transcripts.
- **Model tiering.** Configure `model_tiers` in `session-master-config.json` to map `top` / `mid` / `light` / `deep` per provider (explicit model names pass through unchanged).

## 10.1.0: plugin hooks, events, actions
MINOR, backward compatible: nothing existing changes; projects without the new hook entries see no difference.
- **Hook entries** (optional; copy from `examples/hooks/claude.settings.plugin-hooks.example.json`, Windows `.windows.`): UserPromptSubmit
  `master.py prompt-hook` (plugin `on_prompt` texts -> `additionalContext`), SessionStart `master.py session-hook`
  (`on_session_start` texts), PostToolUse `master.py post-hook` (`on_post_tool`, observe only), SubagentStop/PreCompact/
  Notification/SessionEnd `master.py event-hook`. `stop-hook` fires the `stop` event. All fail open, exit 0. PLUGINS.md section 11.
- **Events** `master_claim`, `inbox_post`, `q_asked`, `brief_written`, `after_demo_queued`, `after_demo_done` and the Claude Code
  events above; existing events gain `*_path` fields (absolute) with `*_size`; string fields over 4096 characters are cut with a
  marker. PLUGINS.md sections 4.3 and 13.
- **Actions** `api.post`, `api.ask`, `api.task` (master-only like the CLI), `api.spawn`, `api.after_demo`, `api.lock`,
  `api.notify`, `api.emit`, `api.run` (short commands, no shell, timeout kill, capped output; optional config key
  `"plugin_command_log": "path/YYYY-MM-DD.jsonl"` logs every call); storage `api.sqlite` (private WAL database per plugin).
  PLUGINS.md section 12.
- Plugin API version 10.1.0 (`requires = ">=10.1"` for plugins that use these calls).

## 10.0.0: one kit folder, install, migrate
MAJOR: the default install location changed (the hook paths in `.claude/settings.json` change); `migrate` moves older installs.
- **Layout.**
  ```
  <project>/session-master-kit/
    master.py, session-stats.py, ... , VERSION   kit files (install/upgrade replaces them)
    templates/            brief-template.md, handover-template.md, hard-rules.md, master-handoff.md, skill-template.md
    plugins/              the project's plugins (never shipped or replaced by the kit)
    briefs/               briefs written by `master.py brief` (default `tooling.briefs_dir`)
    session-master-config.json   the project's config (optional)
  ```
  The kit checkout has the same folder: `<kit>/session-master-kit/` is what gets installed.
- **Install / upgrade.** `python3 -I <kit checkout>/session-master-kit/master.py install <project> [--dry-run]` copies the kit files
  (changed ones replaced atomically, unchanged ones skipped) and never touches `plugins/`, `briefs/`, `session-master-config.json`. It names an
  older `tools/session-master/` install when there is one. Installing into the folder the command runs from is refused (exit 2).
- **Project and config.** A script in `<project>/session-master-kit/` uses `<project>`, whatever the cwd or `$CLAUDE_PROJECT_DIR`, so tools
  that import `master.py` from other folders see the same project. Elsewhere (a kit checkout, a test copy): `$CLAUDE_PROJECT_DIR`, else
  the nearest folder with `.git`/`.claude`, else the cwd. `doc-search.py` and `code-search.py` keep following the cwd (worktrees share
  the main checkout's index). Config: `<project>/.claude/session-master-config.json` is read first, `session-master-kit/session-master-config.json`
  on top (that file wins per key).
- **New config keys.**
  - `state_dir`: the state folder (`~` and paths relative to the project work; env `CLAUDE_MASTER_DIR` still wins). Read by
    `master.py`, `session-stats.py`, `context-cap-hook.py`, `doc-search.py`, `code-search.py` and `write-gate-hook.py` (gate flag default).
  - `messages`: own wording, `{"KEY": "text with {fields}"}`. Keys: `blocked_protected` {file}, `blocked_master_only` {marker} (the
    "(allowed with ...)" suffix is added only to the default text), `blocked_rules`, `stop_hook`, `inbox_act` {n}, `older_session_close`
    {kit} {pid}, `elected` {kit}, `brief_fill`; `brief_hook_blocked` {rules} {template} in `agent-brief-hook.py`. {kit} = the kit folder
    relative to the project. A text with an unknown field falls back to the default.
  - `questions_head` / `tasks_head`: head of a NEW questions/tasks view (an existing file keeps its own head).
  - `tooling.brief_write`: `false` = `brief` prints the skeleton and writes no file. `tooling.handover_template`: the file named in
    `HANDOVER TOO BIG`. Defaults now inside the kit folder: `tooling.template` = `session-master-kit/templates/brief-template.md`,
    `tooling.briefs_dir` = `session-master-kit/briefs`, handover template `session-master-kit/templates/handover-template.md`.
- **Migrate.** Run the INSTALLED copy: `python3 -I session-master-kit/master.py migrate [--from DIR] [--update-settings] [--dry-run]`.
  Default source `tools/session-master/`; `--from DIR` names a forked folder (e.g. `tools/custom-master/`). Steps:
  1. `DIR/plugins/*` move to `session-master-kit/plugins/`; `DIR/briefs/*` too when `tooling.briefs_dir` is unset or points there. A
     different file with the same name already in the kit folder is KEPT where it is and reported.
  2. `.claude/session-master-config.json` and `DIR/session-master-config.json` are merged into `session-master-kit/session-master-config.json` (keys already
     there win); string values that point into DIR are rewritten to `session-master-kit/...`; the old files are removed.
  3. Every kit script in DIR (`*.py`, `*.sh` with a kit name) becomes a forwarder; kit data files (`VERSION`) in DIR are removed; all
     other files in DIR stay (project tools of a fork).
  4. Hook commands in `.claude/settings.json` / `settings.local.json` that name DIR's kit scripts are listed; `--update-settings`
     rewrites them to `session-master-kit/` (only when the result is valid JSON).
  Every changed file is first copied to `<state dir>/migrate-backup/<timestamp>/`. `--dry-run` prints the same list and changes nothing.
  Running it again is safe (forwarders are recognised: "already a forwarder").
- **Forwarders.** `DIR/NAME.py` runs `session-master-kit/NAME.py` in the same process (`runpy`): same arguments, stdin, stdout, exit code,
  and the target's `__file__`, so the project and the state dir stay the same. Imported (`importlib`), it loads the target's names.
  `NAME.sh` forwarders `exec` the target. They are for one transition: switch hooks, docs and scripts to `session-master-kit/`, then
  delete them.
- **Upgrade from 9.10.x.** 1. `python3 -I <kit>/session-master-kit/master.py install <project>`. 2. `python3 -I
  session-master-kit/master.py migrate --dry-run`, then without `--dry-run`. 3. `python3 -I session-master-kit/master.py plugins --check`.
  4. Hook paths: `migrate --update-settings` or by hand from `examples/hooks/claude.settings.hooks.example.json`; then the paths in AGENTS.md / CLAUDE.md, the
  start skill and project scripts. 5. Delete the forwarders once nothing calls them. The plugin API is unchanged (`api.version` 9.10.0).

## 9.10.0: plugins
See "Plugins" above. `master.py plugins [--check]`; new optional config key `plugins`; examples in `examples/plugins/`.
Upgrade from 9.9.x: copy `tools/session-master/` (both `VERSION` files); nothing else is required.

## 9.9.0: long waits, one owner per artifact, stop points, option labels, cap switch, drop folders
- **Long waits.** The harness stops a `run_in_background` command at its default 30-minute background limit, so a plain `proc-wait`
  ends while an agent still runs. Start it as Bash `run_in_background` with `timeout` 7200000 (the maximum); when it ends for any reason
  other than a registered process ending (`nothing to watch`, or a stop by signal, which prints `re-arm: start proc-wait again`), check
  `master.py procs` and start it again.
- **One owner per shared artifact.** While an agent is editing a file or asset (one large picture, one data file), follow-up requests for
  the same artifact go to that running agent (SendMessage), never to a second agent. When two agents must touch the same source file,
  each re-reads the exact lines right before every edit and edits only its own lines.
- **STOP POINT in briefs** (optional field of `session-master-kit/templates/brief-template.md`): an assumption the job rests on, which the agent measures
  first. If the measurement contradicts it, the agent stops before the costly part and reports the measurement and the options to the
  master (a question with options (a)/(b)/(c), costs, default).
- **Option labels.** Label EVERY option of a question, the default too: "(a) keep ... (b) ...". `q-add` warns (the question is still
  added) when option (b) or later is labelled but (a) is not. `q-add --supersedes N` adds the new question and moves Q N to Answered
  as "superseded by Q<new>" (a warning when Q N is not open).
- **Context cap off on purpose.** `"context_cap_hook": "off"` in `session-master-kit/session-master-config.json` (default `"on"`) silences the
  `CONTEXT CAP hook NOT installed` line of `claim` and makes `context-cap-hook.py` do nothing. `"context_cap": false` works the same.
- **Files dropped outside the project folders** (e.g. screenshots on the desktop) make every Read ask for permission. Add the folder to
  `additionalDirectories` in `.claude/settings.json` (or `settings.local.json`), or add an allow rule such as
  `Read(//<home>/Desktop/Screenshot*)` (`//` = absolute path; `<home>` = the user's home folder; on Windows `Read(//C:/Users/<user>/Desktop/Screenshot*)`).
- **Ledger (questions and tasks).** `docs/ledger.jsonl` (config `tooling.ledger_file`, env `MASTER_LEDGER_FILE`; default: next to the
  questions file) is an append-only JSONL log and the source of truth; `docs/open-questions.md` and `docs/open-tasks.md` are views
  regenerated from it after every `q-add|q-asked|q-answer|q-note|q-reopen` and `t-add|t-status|t-done|t-reopen`, in the same layout as
  before. Line format: `{"ts","session","kind":"q"|"t","id","event", ...}`; events `add` (title, board, where, asked, text, default),
  `asked`, `note`, `status`, `answer`, `superseded` (by), `done`, `reopen`; `"imported": true` on seeded events. Why JSONL: text diffs in
  git, greppable, append-safe under one lock, no binary file; a database would only ever be a rebuildable cache.
  - `q-history N` / `t-history N`: the events of one item, oldest first. `ledger-stats`: open and closed counts, median time to close,
    most re-asked questions, closed today (items imported from markdown have no real timestamps and are left out of the median).
  - `q-reopen N` / `t-reopen N`: an answered question or done task goes back to Open.
  - `ledger-import` (once): seeds the ledger from the existing markdown files and keeps `<file>.pre-ledger.bak`; a ledger that already
    has events is left alone. Until then a project with markdown and no ledger runs in legacy mode (the commands edit the markdown) and
    `claim`, `q-list`, `t-list` print `LEDGER: ... run ledger-import`.
  - Do not edit the two markdown files by hand: the next command warns and the next write regenerates them (the edited copy is kept as
    `<file>.hand-edit.bak`). Use the commands. A partial or corrupt ledger line is skipped with a warning and never repaired in place.
  - `docs/ledger.jsonl` is in the default `protected_files` (master-only writes).
- Upgrade from 9.8.x: copy `master.py`, `context-cap-hook.py`, `session-master-kit/templates/brief-template.md`, both `VERSION` files and the example config.
  Nothing is required; run `ledger-import` to move an existing questions/tasks file to the ledger.

## 10.2.0: tokens per task, ledger fields, report
- **Event.** Tokens and time spent on a task are `tokens` events of kind `t` in the ledger: `{"kind": "t", "id": N, "event": "tokens",
  "tokens"?, "seconds"?, "date", "agent"?, "model"?, "model_id"?, "agent_kind"?, "note"?, "total"?, "total_seconds"?, "split"?}`. The
  token ledger (`token-ledger.jsonl`, per agent) stays as it is; its rows get `tasks`, `seconds`, `model_id` when known.
- **Every new event** has `ts` with the UTC offset and `kit` (kit version); new items have `batch` (same session within 20 s = same id;
  `--batch ID` on `q-add`/`t-add`). Not shown in views.
- **Link an agent to tasks** when it starts: `master.py brief JOB --task 3` or `agent-add --from NAME AGENT "WHAT" --status FILE --task 3,5`
  (stored in the agent registry; a later registration of the same agent, e.g. by the Agent-tool hook, keeps the link).
- **Record when it finishes:** `master.py agent-done AGENT --tokens N --model ID --kind K [--seconds S | --duration-ms MS]` (without
  `--tokens`: taken from the stats ledger; without a time: registration -> done of the registry entry; a model alias is resolved to the
  exact id from the stats ledger when possible). `--task N[,N]` wins over the registry link. Every linked task gets a `tokens` event;
  one count over K tasks is split evenly (integer shares, remainder to the first task), so task totals add up to agent totals. Unknown
  task numbers are skipped with a warning. `--files F --plus P --minus M --assets A` write a `size` event on the first linked task.
- **Manual entries:** `master.py t-tokens N[,N] TOKENS [--seconds S] [--model ID] [--agent A] [--kind K] [--note TEXT]`. TOKENS: `1200`,
  `1,200`, `340k`, `1.2M`; S: seconds or `45s`, `30m`, `1.5h`, `2h10m`, `1d4h`. An unknown task is refused.
- **Task fields:** `t-add --category C`, `t-set N --category C` (list: config `task_categories`, default art, board, code, ui, story,
  voice, video, kit, test, docs, ops); `t-done N "RESULT" --outcome done|failed|superseded|cancelled|duplicate [--superseded-by N]
  [--duplicate-of N]`; rework `t-reopen N --reason markup|taste|bug|misread|other [--note T]` or `t-redo N --reason R` (task stays as it
  is); `t-spend N --usd X [--provider P] [--requests R] [--redos K]`; author waits `t-wait N start|end [--reason question|demo|review|other]`
  (automatic for `q-add --blocks N` until `q-answer`); `t-link N [--q N[,N]] [--demo ID] [--review PATH]`; `t-size N [--files F] [--plus P]
  [--minus M] [--assets A]`; `t-check N [--run R] [--passed P] [--failed F] [--recheck yes|no]`.
- **Question fields:** `q-add ... [--task N] [--agent JOB] [--session NAME] [--model ID] [--source chat|demo|review|agent-report]
  [--category taste|story|technical|rules|spend|release] [--blocks N[,N]]` (session from the master lock, model from env `MASTER_MODEL` /
  config `master_model` when not given; `asked_at` recorded); `q-asked N [--reason TEXT]`; `q-answer` records `answered_at` and the
  `answer_type` (default-ok / option / free-text, `--type` overrides); `q-cost N [--tokens T] [--usd X]`; `q-rule N --doc PATH`.
- **Where it shows:** only for items with data, after the Status line: `- Tokens: 1.2M, agent time: 2h10m (3 agents, 1 manual), open 1d4h;
  models: ...` (open tasks: `open since DATE`), `- Ledger: ...` (task and question fields), `- Created: ...` (questions with explicit
  provenance flags). `t-list` / `t-list --all` (`| tokens: ...`), `t-list --full`, `q-list --full`, `t-history N` (totals + open time),
  `q-history N` (`created:` line), `ledger-stats` (tokens per task, unlinked agents), `tokens [--days D]` (`by task:`). Items without
  data look exactly as before.
- **Report:** `master.py report [--days D] [--by task|category|kind|model|kit|activity|tool|file|questions] [--metric tokens|time|usd]
  [--top N] [--md]`: overview, rates (rework, default-OK answers, author wait vs agent time) and ranked tables with share and trend vs
  the previous D days. Activities come from `session-stats.py` (tool calls classified by rules; config `"report": {"activities": [...],
  "activities_add": [...]}`, a rule = `{"name", "tools"?, "tools_match"?, "match"?}`); agent kinds map to task categories (config
  `kind_categories`, `kind_aliases`). `--md` writes a markdown file into config `report_dir` (default `<state dir>/reports`).
- **Master-only:** all new writes are blocked in other sessions like every `t-`/`q-` write. `agent-done` there still marks the agent
  done, writes no task event and prints the `t-tokens ...` line to post to the master. Legacy mode (markdown, no ledger): run
  `ledger-import` first. `report` reads only.
- **Plugins:** events `t_tokens` and `ledger_event` (fields in PLUGINS.md); `agent_add` / `agent_done` payloads carry `tasks` when linked.
  Plugin API 10.2.0 (`requires = ">=10.2"` for the new events).
- Upgrade from 10.1.x: `master.py install PROJECT` from the kit checkout. Nothing else is required.

## 9.8.0: feedback ledger, usage errors, context cap off
- **Feedback ledger.** Copy `session-master-kit/feedback-ledger.py`; add the second Stop hook entry from `examples/hooks/claude.settings.hooks.example.json`
  (Windows: the `.windows.` file). Config key `feedback_ledger` in `session-master-kit/session-master-config.json`: `dir` (feedback JSON files, default
  `.claude/feedback`), `glob`, `target_field` / `saved_field` (dotted JSON paths), `actionable_fields` (lists or numbers, any > 0 = OPEN),
  `question_fields` (only these > 0 = QUESTION), `verify` (command template with `{target}`, `{file}`, `{files}`; exit 0 = pass, optional
  stdout lines `FAIL <item file name> ...` fail single items; a string, or an object mapping target to template with `"*"` as fallback).
  Statuses OPEN, FAIL, PASS, QUESTION, WAIVED, LEGACY, EMPTY. Commands: `scan`, `verify [TARGET...|--open]`, `assign TARGET|FILE JOB`,
  `waive FILE "reason"`, `ack FILE "answer"`, `waive-before "YYYY-MM-DD HH:MM" "reason"`, `baseline "YYYY-MM-DD HH:MM"`, `open [--all]`,
  `report`, `installed TARGET JOB [--superseded=FILE]`, `stop-hook`. The ledger is `<dir>/ledger.json` (atomic save). The Stop hook blocks
  once per new unassigned item (never while `stop_hook_active`), otherwise adds a one-line systemMessage (counts and up to 8 targets
  without a job); it fails open on any error.
- **Short usage errors.** `master.py` subcommands (`claim`, `post`, `proc-add`, `agent-add`, `agent-done`, `ack`, `q-asked`, `q-answer`,
  `t-status`, `t-done`, `brief`, `brief-check`, `archive`) print one usage line plus what is missing or wrong to stderr and exit 2.
- **Context cap off on purpose.** `"context_cap": false` (or `{"enabled": false}`) in `session-master-kit/session-master-config.json` silences the
  `CONTEXT CAP hook NOT installed` line of `claim`; `context-cap-hook.py` treats it as disabled.
- **Haiku tier.** See "Model tiering" below and `session-master-kit/templates/brief-template.md`.
- Upgrade from 9.7.x: copy `master.py`, `context-cap-hook.py`, `feedback-ledger.py`, `session-master-kit/templates/brief-template.md`, both `VERSION` files and the
  example files. Nothing is required.

## 9.7.0: slim handover
Everything auto-loaded at session start (CLAUDE.md chain, handover, start skill, memory index) is re-read on every request of the master and
(CLAUDE.md chain + handover) of every sub-agent. HOW TO slim it:
1. **Measure:** `master.py start-load` (chars, ~tokens, biggest first, total; `claim` prints the total). Extra files via config
   `"start_load": {"files": [...], "memory_index": "path", "token_chars": 4}`.
2. **Keep copies** of every file you will slim: `mkdir /tmp/before && cp AGENTS.md ... /tmp/before/`.
3. **Move, don't delete:** long dated detail goes VERBATIM into a reference doc (`docs/agents-reference.md`, `docs/session-start-reference.md`),
   leaving a pointer line; the rule and the user's key quote stay in the short file. Master-only text goes into `session-master-kit/templates/master-handoff.md`
   style file with a ~1.5k-char "Claim checklist" on top; the start skill reads only that section
   (`doc-search.py section docs/master-handoff.md "Claim checklist"`). Start skill: `session-master-kit/templates/skill-template.md` (< 3.5k chars).
4. **Prove nothing was lost:** `python3 -I session-master-kit/quotes-check.py --before /tmp/before` -> `missing=0` (every `"quoted text"`
   of >= 6 chars and every date of the old copies must still exist in the docs; `--search GLOB` widens where it looks).
5. **Handover <= 60 lines / 5k chars** (`session-master-kit/templates/handover-template.md`): replace, never append; done items one line; `claim` /
   `handover-age` print `HANDOVER TOO BIG` over `"handover": {"max_lines": 60, "max_chars": 5000}`.
6. **TODO file:** the master reads `python3 -I session-master-kit/todo-open.py [--file F] [--all]` (no AUDIT lines; done items one line;
   config `todo_file`); the file itself is never edited by the tool.
7. **Bulk close:** `master.py close-status --all "reason" [--min-hours 24] [--dry]` closes every `close-status --list` row quiet that long.
8. **Compile hint:** no "compile now" while an `UNREGISTERED` status file changed in the last hour; register it (`agent-add`) or wait.
Upgrade from 9.6.0: copy `master.py`, `todo-open.py`, `quotes-check.py`, `session-master-kit/templates/*`, both `VERSION` files. Nothing is required.

## 9.6.0: keep-list, close-status, option defaults, build and context checks
- Cleanups: `master.py keep-list [--names]` = jobs an OPEN question names or whose recent status says NOT installed / ready to install /
  waiting. Any script that deletes agent work folders must skip them (import `keep_match(name)` from master.py, or read `--names`).
  `tooling.agent_cache_dir` (folder with one work folder per job) adds "cache: ..." to the list.
- Option questions: `q-add --default "keep as is"` or `--default b` (picks option "(b) ..." of the question text). `q-list` / `q-asked`
  print `OK = ...`; options without a default print `OK = ?` and `q-add` warns. `q-note 12,14` = one line for demo notes / turn logs.
- Shared builds: `build-stale.py` prints `WAIT for agent X` when a RUNNING agent's status file or brief (`tooling.briefs_dir`) names a newer
  source file: do not compile until it finishes (demo wrappers should show the old build instead of rebuilding). `master.py code-agents
  [FILE...]`. With `tooling.build_check` (argv, exit 1 = stale) and `tooling.build_cmd`, `agent-done` and `claim` print "compile now"
  when no code agent (status/brief names a `tooling.code_exts` file) is RUNNING and the build is stale.
- Context cap: the hook is opt-in and does nothing until merged into `.claude/settings.json`; `claim` prints `CONTEXT CAP hook NOT
  installed` until a settings file names `context-cap-hook.py`. Dry run: `context-cap-hook.py --check TRANSCRIPT`.
- Main-session context: `main-context-hook.py` (UserPromptSubmit, in `examples/hooks/claude.settings.hooks*.example.json`) checks the master's context on EVERY
  user message: >= `main_context.soft` (200000) "suggest a new session at the next break", >= `main_context.hard` (300000) "end every
  output with `TIME FOR NEW SESSION!` and hand over". Sub-agents skipped. Dry run: `main-context-hook.py --check TRANSCRIPT`.
- Status files: `close-status JOB "reason"` appends a dated line + `STATUS: DONE`. `claim` (summary) and `status-all` (newest
  `tooling.close_show`, default 10; `close-status --list` = all) offer it for files changed in the last `tooling.close_scan_days` (14)
  without a STATUS line, not RUNNING, whose task in the tasks file is done or that have been quiet > 24 h. Read the file's end first.

### Upgrade from 9.5.0
Copy `tools/session-master/master.py`, `build-stale.py`, `context-cap-hook.py`, `main-context-hook.py` and both `VERSION` files. Optional
keys above in `.claude/session-master-config.json` under `tooling`. Merge `examples/hooks/claude.settings.context-cap.example.json` if `claim` says the hook is missing,
and the `UserPromptSubmit` entry of `examples/hooks/claude.settings.hooks.example.json` (Windows: `.windows.`) for the main-session check.

## 9.3.0: no invisible agents
- `claim` prints one `UNREGISTERED: ...` line and `status-all` one line per status file in `tooling.status_dir` that changed in the last
  24 h, does not end with `STATUS: DONE|FAILED`, and is named by no registry entry (`UNREGISTERED`) or only by entries marked done
  (`NO STATUS LINE`: the agent never wrote its STATUS line). Not updated for over an hour -> `QUIET > 1 h`.
  Register the live ones with `agent-add`, start a fresh agent for the dead ones, or let them write their final `STATUS:` line.
- `brief JOB` registers the agent itself (status file from the brief, owner = `--from` or the master's name), so a forgotten `agent-add`
  cannot happen; `--no-register` only prints. Running `brief` twice keeps one entry; the Agent-tool hook merges into it.
- `after-demo`, `post`, `q-add`, `t-add` and `brief` refuse text that starts with `-` (unknown flag): usage error, nothing written.
- The after-demo watcher is started DETACHED (middle process, new session, parent = init; Windows: detached process group) with its own
  log and registered as detached: it no longer dies with the session that queued the command. A watcher already running keeps running;
  the new start applies the next time the queue starts.
- Load gate: `brief` and `agent-add` print `WARNING:` lines (they never block) when the 1-minute load is above `tooling.max_load`
  (default 12) or `tooling.max_heavy_agents` (default 4) registered agents are already RUNNING (every RUNNING agent counts). Windows has
  no load average: skipped with a note.

### Upgrade from 9.2.0
Copy `tools/session-master/master.py` and both `VERSION` files. Optional: `tooling.max_load` / `tooling.max_heavy_agents` in
`.claude/session-master-config.json`. Nothing else changes.

## 9.2.0: code search
`python3 -I session-master-kit/code-search.py index` once to build the index; afterwards every query first runs a quiet incremental index when the last one is older than 15 s (`--no-index` skips it; an unbuilt db is not built automatically), then use it BEFORE `grep -rn` over source or
Reading a class > 1k lines:

| Question | Command |
|---|---|
| who calls `foo`? | `callers foo [-n 30] [--module PATH]` (call sites by enclosing method; comments and strings are not calls) |
| where is `Foo` / `Foo.bar` defined? | `def Foo`, `def Foo.bar` |
| what does class `Foo` contain? | `outline Foo [REGEX]` (line + signature per member) |
| what does `Foo.bar` call? | `callees Foo.bar` |
| who uses class `Foo`? | `uses Foo` (`Foo.TYPE`, `new Foo(`, `Foo.member`, plus data-file references) |
| subclasses / interfaces? | `hier Foo` |
| words in names/docs | `q "token ledger"` (lexical; identifier words work, paraphrases do not) |

Configuration (all optional) in `session-master-kit/session-master-config.json`: `"code_search": {"roots": ["src", "services/*/src"], "exclude_regex": ["generated/"],
"skip_fts_owners": ["Strings"], "data_files": {"extensions": [".xml"], "ref_regex": "<plugin>\\s*([A-Z]\\w*)"}}`. Defaults scan the whole project for
java py js jsx ts tsx kt cs go rs c cpp h hpp swift php rb scala and skip `.git`, `node_modules`, `build`, `dist`, `target`, `bin`, `vendor`, venvs.
**Data entries** (opt-in): `"code_search": {"data_entries": {"extensions": [".xml", ".properties", ".json", ".json5", ".yaml"], "roots": ["data"], "skip_name_suffixes": ["-de"], "max_bytes": 2000000, "xml": {"files": {"catalog": "inventory"}, "elements": [{"tag": "item", "name_attr": "id", "ctype": "item", "ctype_attr": "kind"}]}}}` indexes data files as key/value entries (tables `dent`/`dfts`, separate from code symbols; keys documented in `data_index.py`): XML = one entry per file (named by the file stem, type from the root tag via `xml.files`) plus one per configured element; `.properties` = one entry per key; JSON/JSON5/YAML = scalars and top keys by dotted path. `q` and `def` search code and data (`--code` / `--data` restrict), `outline data/file.xml` lists a file's entries. Broken or oversized files are counted in the `index` summary. A change of `code-search.py` or `data_index.py` (meta `parser_sig`) re-parses every file on the next `index`.
**Background index** (`index-watch.py start|stop|status|run [--every 10]`): re-indexes code and docs every 10 s at nice 19 with `SMK_SEARCH_NO_METRICS=1` (no `sqlite-metrics.jsonl` rows from the rounds); state `<state dir>/rag-index-watch.json`, errors `rag-index-watch.log`. The plugin `examples/plugins/rag_index.py` keeps it running (PLUGINS.md section 16). Queries index quietly when the last index is older than 15 s.
Changing the configuration makes the next `index` rebuild. Put in the rules: "`code-search` before grep over source; grep only for text inside bodies or strings".
Weak spots: `callers` is by name (receiver type not resolved); non-Java languages are scanned by keyword and indentation, not parsed.

## 9.1.0: fewer tokens
Aim: fewer tokens in complex multi-file projects that use sub-agents. Most input tokens are cache re-reads, so what matters is the
context size multiplied by the number of requests.
| Saving | Why it matters | Kit part |
|---|---|---|
| Stop long agents | agents with a very large context cause most of the agent input | context-cap hook, "one owner agent while < 150k" |
| Short agent base context | the fixed start context (system prompt, CLAUDE.md, handover, memory index) is paid on every request | see "Short agent base context" below |
| Section search instead of whole-doc reads | whole topic documents are read again and again; section search returns only the best matches and needs fewer round trips (each re-reads the whole context) | `doc-search.py` |
| Small tool outputs | Read and Bash results dominate the cost weight; a result read early in a session is re-read on every later request | `stats` shows the biggest results; read by line range |
| Right model | work that does not need the top model runs on a cheaper tier | brief template, `stats summary` |

- **`master.py stats`** (`session-stats.py`): `stats` = record the newest session and its agents + 3 summary lines; `stats show [SESSION]`,
  `stats record [--all]`, `stats summary [--days N]` (tools by cost weight, biggest results, heaviest agents, base-context share),
  `stats agent-tokens AGENT`. Ledger: `session-stats.jsonl` in the state dir. Runs by itself in `claim` and `agent-done` (best effort,
  `MASTER_NO_STATS=1` = off). `agent-done AGENT` without `--tokens` reads them from the ledger (input + cache creation + output tokens;
  cache re-reads are not counted). Needs the transcripts under `~/.claude/projects/<project path>/` (`$CLAUDE_CONFIG_DIR`, or
  `$CLAUDE_TRANSCRIPTS_DIR` for the exact folder). Look at `stats summary` weekly and change the rules where the weight is.
- **`doc-search.py`**: `index` (build once; `q`/`section`/`toc` then refresh it quietly when the last index is older than 15 s, same root and globs, `--no-index` skips), `q "question" [-k 3] [--cap 1500]`, `section FILE "Heading"`,
  `toc FILE`, `stats`. Put in the rules: "`python3 -I session-master-kit/doc-search.py q "question"` BEFORE reading any doc > 20 KB; use
  `section` for a known heading". Config: `doc_search.globs` / `doc_search.exclude` in `session-master-kit/session-master-config.json`. Weak spots: question
  words that do not occur in the doc (retry with the identifier); one-line table rows come back whole. Paraphrased questions can be
  reranked with the optional helper LLM ("Helper LLM").
- **Context-cap hook (opt-in).** Merge `examples/hooks/claude.settings.context-cap.example.json` (Windows: the `.windows.` file) into `.claude/settings.json`. It runs
  after every tool call; for a SUB-AGENT whose last request context (input + cache read + cache creation) is above the cap it adds a message:
  at the cap "finish the step, write the status file, `STATUS: DONE` or `STATUS: PARTIAL <left>`, report", at 1.5 x the cap "STOP NOW", each
  once per agent (state `context-cap.json`). Cap: `context_cap.tokens` in the config (default 150000), env `CONTEXT_CAP_TOKENS`;
  `CONTEXT_CAP_OFF=1` or `context_cap.enabled=false` turns it off. The main session is never touched. The master then starts a fresh agent
  from the status file.
  - *Verified* (on real transcripts, Claude Code 2.1.x): agents have their own transcript `<session>/subagents/agent-<id>.jsonl`; their
    records carry `isSidechain: true` and `agentId`, the main session's do not; every assistant record has `message.usage`.
  - *Assumed* (not testable without a paid run): the hook input carries `agent_id` for hooks fired inside a sub-agent, and `transcript_path`
    is then either the agent's file or the main file. The hook handles both (agent_id -> looks up the agent's file; an `agent_id` with no
    such file -> silent) and falls back to `isSidechain` in the first record. If none of this applies the hook stays silent (no false
    alarms); check once with a long agent that the message arrives.
- **Short agent base context.** Every sub-agent loads the same CLAUDE.md / AGENTS.md as the master, on every request. Keep that file small
  (< ~5k tokens): rules every agent needs, a map, pointers. Move what only the master uses (memory index, handover text, kit administration:
  master lock, inbox, question and task files, token ledger) into a file agents are not told to read and the project's start skill loads for
  the master only (e.g. `docs/master-handoff.md`), and put "master only: do not read" in the pointer. Hard rules live in one short file
  every brief names. Details in topic docs reached through `doc-search`, not by `@`-includes. The base is paid on every request, so a 50k base
  over 700 requests costs 35M input tokens and every 10k removed saves 7M.
- **Brief template** now has: "`doc-search q` before Read of docs > 20 KB" and "context < 150k tokens: if you get there, write the status
  file with what is left and finish".

## 9.0.0 changes
- **One platform section.** `master.py` "PLATFORM HELPERS": `lock_ex/lock_try/lock_un` (`fcntl.flock` | `msvcrt.locking` on one byte of the
  guard file), `proc_rows/proc_row/ps/alive/proc_start_time/proc_cwd/is_detached/terminate`, `is_claude_cmd`, `detach_kwargs`, `run_shell`,
  `keepawake_argv`. Process data: macOS `ps -axo pid=,ppid=,etime=,lstart=,command=`; Linux `/proc` (works without `ps`, e.g. slim
  containers); Windows ONE PowerShell `Get-CimInstance Win32_Process` call returning JSON, cached for ~1 s.
- **Session detection:** nearest ancestor whose command is `claude` / `claude.exe` (quoted paths with spaces handled) or `node`/`bun`
  running a claude-code script. Fallback: `$CLAUDE_SESSION_PID` (a live PID) when a shell was started outside the session.
- **`session-procs.py`** (same output and exit codes as the zsh script); `session-procs.sh` is a 2-line wrapper.
- **`master.py platform-check`**: self-test of locks, process table, own process, cwd; exit 0 = OK. Run it first on a new machine.
- **`examples/hooks/claude.settings.hooks.windows.example.json`**: `python` instead of `python3`.
- Text files and stdin/stdout are UTF-8 on every OS. The guard file is opened `a+` (not `w`) so Windows byte-range locking never truncates it.
- Queued `after-demo` commands run through `$MASTER_SHELL -c` if set, else `bash` (POSIX) / `cmd.exe` via `shell=True` (Windows).

### Upgrade from 8.0.0
1. Replace `tools/session-master/` with the 9.0.0 folder (adds `session-procs.py`; `master.py` and the hook scripts are drop-in; state files and
   the config are unchanged and keep working). Delete nothing: `session-procs.sh` still works.
2. Windows only: use `examples/hooks/claude.settings.hooks.windows.example.json` (or replace `python3` by `python` / `py -3` in your hook commands) and run
   `python -I tools/session-master/master.py platform-check`.
3. Replace `session-procs.sh` with `session-procs.py` in the project's rules text. Registries written on another OS are not shared: a
   registered PID's start-time token differs per OS (ps text / Linux ticks / Windows epoch), so a copied `procs.json` shows its entries ended.

## 8.0.0 changes
- **Tasks file** (`docs/open-tasks.md`, numbered `### T<n> | title`, sections `## Open` / `## Done`; fields Added, Source, Task, Status,
  Result). The user keeps writing free notes (e.g. a TODO.md); the master copies each item in with `t-add`, keeps `Status` current
  (`t-status N "doing: ... / blocked: ..."`) and closes it with `t-done N "result"`. Handover "Next steps" can then just name T-numbers.
- **Master-only questions + tasks:** default `protected_files` = handover, questions file, tasks file (the PreToolUse `hook` blocks
  Edit/Write and writing Bash commands on them in non-master sessions), and `q-add/q-asked/q-answer/t-add/t-status/t-done` exit with
  "BLOCKED (master lock)" when run from a non-master session (fails open: no lock / dead master = allowed). Non-masters `post` to the
  master instead. Limit: sub-agents run inside the master's own process, so the lock cannot tell them from the master: the brief says
  "agents never edit the questions/tasks files".

### Upgrade from 7.0.0
1. Replace `tools/session-master/master.py` with the 8.0.0 file (state files unchanged).
2. Config: add `"docs/open-questions.md", "docs/open-tasks.md"` to `protected_files` (only if you set the key; the default has them) and
   optionally `"tasks_file"` under `tooling`.
3. Create the tasks file with the first `t-add` (it writes the header), copy your open TODO items in.
4. Brief template / hard rules: "agents never edit the questions or tasks files; report to the master".

## 7.0.0 changes
- **`STATUS: DONE`:** every agent ends its status file with the line `STATUS: DONE` (or `STATUS: FAILED <why>`) as the LAST line (brief
  template). `procs`, `proc-wait` and `status-all` then mark it done ("DONE (status file)") as if `agent-done` ran; `agent-done --tokens`
  is still needed for the token ledger. Before 7.0.0, finished agents stayed RUNNING/QUIET until someone ran agent-done.
- **Auto-register (PostToolUse hook on `Agent`, `master.py agent-hook`):** when a brief names `<status_dir>/<job>.md`, the hook runs
  `agent-add` (name `<job>`, owner = the session's name from the master lock, else `session-pid-N`, agent id from the tool response when
  it carries one). Agents without a status file in the brief are not registered. `agent-add` is idempotent (same name, same agent id, or
  same not-done status file = one entry), so a manual `agent-add` after the hook does not duplicate; `agent-done` accepts the agent id.
  The hook always exits 0 (never blocks the tool call). The Agent tool's response shape is not documented: the id is searched under
  `agentId`/`agent_id`/... keys; check `procs` after the first agent start in a new Claude Code version.
- **`procs` shows `recent:`** for each RUNNING agent: the newest 3 files changed since it was registered, under `tools/<job>/` and among
  the repo files named in its status file (mtime only; `tooling.skip_dirs` never walked). A quiet status file with fresh files = working.
- **`status-all`**, **`archive`**, **`handover-age`**: see the command table. Brief template asks for one dated log line per milestone.
- **Questions:** `q-add` refuses a call without `--title` (and `--help`): before 7.0.0 such a call turned the flag/first words into a broken
  title. Stop hook `master.py stop-hook`: if the last assistant message has a line ending in "?" (outside code blocks/quotes) and no `Q<n>`
  anywhere, it prints a `systemMessage` "q-add before asking". Shown to the user; it does not block. Reads only the transcript's tail.
- **Edit-tool pitfall** in the brief template and in the default `tooling.pitfalls`: source edits through the Edit tool, scripted
  rewrites only for byte-safe data files.
- **Privacy pitfall worth adding to your hard rules:** on the user's own devices (phones, consoles, VMs) grep for the one thing needed,
  never dump user files (for example, do not print a whole configuration file).

### Upgrade from 6.0.0
1. Replace `tools/session-master/master.py` and `tools/session-master/build-stale.py` with the 7.0.0 files (state files in the state dir stay
   compatible: new registry fields `agent_id`, `archived`, `done_by` are optional).
2. Merge into `.claude/settings.json` (keep your existing hooks; validate with `jq -e . .claude/settings.json` - a broken file silently
   disables every hook):
   `"PostToolUse": [{"matcher": "Agent", "hooks": [{"type": "command", "command": "python3 -I \"$CLAUDE_PROJECT_DIR/tools/session-master/master.py\" agent-hook", "timeout": 10}]}]`
   and `"Stop": [{"hooks": [{"type": "command", "command": "python3 -I \"$CLAUDE_PROJECT_DIR/tools/session-master/master.py\" stop-hook", "timeout": 5}]}]`
   (full example `examples/hooks/claude.settings.hooks.example.json`). Sessions started before the change may not run the new hooks.
3. Brief template: copy the new status-file lines (milestone log, `STATUS: DONE`) and the Edit-tool PITFALL from
   `templates/brief-template.md` into your project's template; then `master.py brief JOB` prints them.
4. Optional config: `tooling.skip_dirs` (folders never looked into). Scripts that call `q-add` without `--title` must add one.
5. Tell agents: last line `STATUS: DONE`. Old orphaned agents: `master.py archive --orphaned-before <date>`.

### Upgrade from 9.0.0
Copy the new `tools/session-master/` (9.2.0 adds `code-search.py`; 9.1.0 adds `session-stats.py`, `doc-search.py`, `context-cap-hook.py`, `VERSION`), `VERSION`, `templates/brief-template.md`
and the new example files. Nothing is required: state files, config and hooks stay valid. Opt in to the context cap by merging
`examples/hooks/claude.settings.context-cap.example.json`. `STATUS: PARTIAL ...` is recognised as a final status.

## Session start (paste into the start skill / handover instructions)
- `python3 -I session-master-kit/master.py claim <this session's name>` (name: ListAgents "This session is ..."), then `inbox`/`ack`,
  `procs` + `proc-wait` in the background, then message the busy older sessions that you are master (rules above).
- `master.py claim` also prints the token statistics lines (`stats`); `master.py version` shows the kit version.
- `master.py t-list` (open tasks) and `q-list` (open questions); `todo-open.py` for the user's TODO file; `master.py start-load` = what the start costs.
- `master.py status-all` (one line per running agent); `HANDOVER STALE` in claim/procs = rewrite the handover.
- Read `docs/hard-rules.md` whole. Brief every agent with `master.py brief JOB` (from `session-master-kit/templates/brief-template.md`), then edit it; check `Hard rules read:` in its status file.

## Known limits
- **macOS:** all features. Working folders of other processes come from `lsof` (needs it on PATH; it ships with macOS).
- **Linux:** all features; process data from `/proc` (no `ps` needed). Keep-awake needs `systemd-inhibit` on PATH (not in slim containers:
  then it is a no-op). A zombie counts as ended.
- **Windows:** PowerShell (`powershell`, else `pwsh`) must be available; the process table costs one call (~0.5-1 s, cached 1 s), so loops
  such as `proc-wait` and the after-demo watcher are a bit slower. A process's working folder cannot be read cheaply: session election
  then matches the project path in the `claude` command line, and finds nothing if the path is not there (election fails open; use
  `claim NAME` explicitly, or set `CLAUDE_SESSION_PID`). `session-procs.py` matches DETACHED processes by command line only (no environment
  text). Queued commands run through `cmd.exe` unless `MASTER_SHELL` points to a bash (a `bash` on PATH is NOT used by default: it may be the WSL
  stub). Hook commands run in the shell Claude Code uses on Windows: `$CLAUDE_PROJECT_DIR` works in Git Bash; for PowerShell write
  `$env:CLAUDE_PROJECT_DIR`, for cmd `%CLAUDE_PROJECT_DIR%`. Use `python` or `py -3` (there is often no `python3`). Keep-awake starts a Python
  child that holds `ES_SYSTEM_REQUIRED|ES_DISPLAY_REQUIRED` for the period; `os.kill(pid, SIGTERM)` ends it (TerminateProcess).
  Real-host check on Windows 11 (ARM VM, Python 3.12.8): `python tests\test-kit-windows.py KIT_FOLDER --real` and `python tests\test-kit-features.py KIT_FOLDER` report ALL PASS.
  JSON writes create a missing state folder.
- A process is "the same one" when PID and start-time token match (PIDs get reused); the token format differs per OS.
- Rules are followed by the models; the hook enforces only protected files (by Edit/Write path or a write-looking Bash command mentioning
  them) and master-only commands. An unusual write command can slip through.
- Sessions are identified by their `claude` process PID; election picks the youngest `claude` process whose working folder is in the
  project, including one-off sessions.
- Archiving does not end a process; the user closes tabs.
- Hooks in `.claude/settings.json` may only take effect in sessions started after the change; tell running sessions/agents by message.
- The brief hook checks only that the rules file is NAMED in the brief; the status-file line and the master's re-check catch agents that
  skip reading it. The write gate matches path fragments and common write commands; an unusual write can slip through.


## Caffeine (6.0.0)
The master keeps the machine awake while work is going on: `master.py caffeine [MINUTES|stop|status]` starts ONE detached
keep-awake process (macOS `caffeinate -dimsu -t`; Linux `systemd-inhibit --what=idle:sleep sleep N`; Windows a Python child calling
`SetThreadExecutionState`; no-op where none is available; state in the kit's state dir `caffeine.json`). Every action command
(claim, agent-add, proc-add, after-demo, brief, proc-wait, post) renews it to one hour from now, so the Mac stays awake for an hour
after the last action and then may sleep again. `MASTER_NO_CAFFEINE=1` turns the auto-renew off (tests).
Agents running hidden test windows also keep the display awake for the length of one run (`caffeinate -d -u -t SECONDS`): a sleeping
display makes window creation fail on macOS.
