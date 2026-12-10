# Session-master kit

Coordination for many Claude Code sessions and sub-agents working on one project: one master session, older sessions that finish their own work and stand down, sub-agents that follow the project's rules, and fewer tokens spent.

**Version 10.3.0** (see `VERSION`; `CHANGELOG.md` explains the numbering). Download: every version is tagged `v<VERSION>` and published as a GitHub release with `session-master-kit-<VERSION>.zip` attached (Releases page). Python 3 only (no extra packages). Works on macOS, Linux and Windows. Developed with Claude Code on macOS (CLI and the IntelliJ plugin); the Linux and Windows code paths are covered by the test scripts, which GitHub Actions runs on every push (Ubuntu with Python 3.12 and 3.8, real Windows, and an optional macOS job whose failures show as warnings only).

## Quick install

Ask your agent: "Install the session-master kit from https://github.com/lsliwko/session-master-kit."

The agent follows "Install into a project" in `INSTRUCTIONS.md`: `python3 -I <kit>/session-master-kit/master.py install <project>` puts the whole kit into ONE folder, `<project>/session-master-kit/` (next to `docs/`, `tools/`), then it merges the hooks into `.claude/settings.json` and pastes the rules into your `AGENTS.md` or `CLAUDE.md`. A project with an older install in `tools/session-master/` runs `python3 -I session-master-kit/master.py migrate` afterwards.

## Why

Long Claude Code sessions get expensive, so it pays to start a new session once the context grows large. But the old session usually still has background agents running. Without rules, two sessions then act at once. Work is duplicated, builds clash, the handover file is rewritten twice and reports go missing.

This kit makes the newest session the **master**. Older sessions finish their own work, report to the master and go idle. Rules for sub-agents are enforced by hooks, not left to the model to remember.

<!-- token-stats:start -->
## Measured token savings
Measured on a real multi-module project (many sessions, hundreds of sub-agents); updated with every kit release. Input tokens include cache reads.

| | before the kit's token rules | since (9.1.0) |
|---|---|---|
| sessions / sub-agents measured | 31 / 537 | 39 / 342 |
| average input per sub-agent | 15,614k | 10,410k |
| median peak context of a sub-agent | 195k | 159k |
| share of agent input from agents past 200k context | 84 % | 66 % |
| fixed start context x requests, share of all input | 22 % | 31 % |
| input on the top model | 97 % | 94 % |

Doc search instead of reading whole docs (20 real lookups from agent work): whole-doc reads 500k tokens, the agents' own grep 26k (first step only, then more reads), `doc-search.py q` top-3 sections 21k (**-96 %** vs whole docs); the needed rule was in the top 3 in 19/20.
Code search instead of grep and whole-file reads (20 real lookups): whole-file reads (capped at 25k per file) 227k tokens, the agents' own grep 18k, `code-search.py` 7k (**-61 %** vs grep); the needed symbol or file was in the output in 20/20.
Biggest levers found: long-running sub-agents (context cap + fresh agent), whole-doc reads (doc search), big early outputs (re-read on every later request), top model for routine checks (tiering). `master.py stats` measures your own project.
<!-- token-stats:end -->

## What it does

**Coordination**
- **One folder per project (10.0.0).** The kit lives in `<project>/session-master-kit/` (scripts, `templates/`, and the project's own `plugins/`, `briefs/`, `session-master.json`). `master.py install <project>` installs and upgrades it (project files are never touched); the project is found from the script's location, so any cwd works. `master.py migrate` moves an older `tools/session-master/` (or a forked copy, `--from DIR`) into it and leaves thin forwarders at the old paths; `--update-settings` rewrites the hook paths in `.claude/settings.json`.
- **Master lock and election.** The newest session claims the master lock. If no master is alive, the youngest live session in the project is elected.
- **Durable inbox.** Older sessions post their reports and questions to a file-backed inbox as well as by message, so nothing is lost when a session closes.
- **Process and agent registry.** Long-running processes and sub-agents are registered by PID plus start time, so the master can see which are running, finished, orphaned (their owner session died) or quiet (no status update for over an hour). Reused PIDs are detected.
- **Safe close.** `session-procs.py` lists what a session still has running, so it only reports "safe to close this tab" when nothing is left.
- **Finished agents are noticed.** Agents end their status file with `STATUS: DONE`; a hook registers every agent the master starts, and `status-all` gives one line per running agent.
- **No invisible agents (9.3.0).** `brief` registers the agent it writes the brief for; `claim` and `status-all` also list recent status files without a final `STATUS:` line that nobody registered (`UNREGISTERED`) or that were marked done without one (`NO STATUS LINE`), and `QUIET > 1 h` when such an agent went silent. `brief` and `agent-add` warn when the machine's load or the number of running agents is already high.
- **Clean handover between sessions (9.4.0).** `claim` records each session's Claude Code session id and messaging socket, so an older session is found and archived exactly, even when it now appears under another name. `brief` writes the brief file itself (`brief-check` refuses a half-filled one; `--continues JOB` puts the job being continued first), and every brief carries a showcase rule: screenshots and demos show only what a real user can do. Agent search indexes are safe to share (SQLite WAL).
- **Slim handover (9.7.0).** Everything loaded at session start is paid on every request, so the kit now measures and trims it. `master.py start-load` prints characters and ~tokens of every file auto-loaded at start (the `CLAUDE.md` `@`-chain, handover, hard rules, skills, memory index) with a total, and `claim` shows the total. `claim` and `handover-age` warn `HANDOVER TOO BIG` over ~60 lines / 5k chars. New: `session-master-kit/templates/handover-template.md`, a `templates/master-handoff.md` whose "Claim checklist" section is all a new master reads, a trimmed `templates/skill-template.md` (start steps + pointers), `todo-open.py` (the user's TODO file without AUDIT lines, finished items as one line) and `quotes-check.py` (proves that no quoted rule or date was lost when text moved to a reference doc). `close-status --all` closes every finished status file in one call, and the compile hint also waits for recently active unregistered agents.
- **Keep-list, close-status, build and context checks (9.6.0).** `keep-list` names every job an open question or a "NOT installed" status still waits on, so cleanup tools never delete that work. `close-status JOB "why"` closes a status file whose agent never wrote its last line, and `claim`/`status-all` offer it when the job's task is done or the file has been quiet for a day. `q-add --default` records what a bare "OK" means for a question with options (`q-list`, `q-asked` and `q-note` for demo notes show it). `build-stale.py` names the running agent still editing the newer sources ("WAIT for agent X"), and `agent-done` says "compile now" once the last code agent is done. `claim` warns while the opt-in context-cap hook is not installed.
- **One search index for everyone (9.5.0).** The master and every agent use the same SQLite search indexes per project (`~/.cache/claude-master/<project>/rag/`, outside the repo; `CLAUDE_RAG_DIR` overrides). Agents in a git worktree use the main checkout's index, `index` only re-reads changed files, and indexing a different folder into the shared index is refused, so a test or a stray run can't wipe it.

**Rules that are enforced**
- **Master-only files and commands.** A PreToolUse hook stops non-master sessions from writing protected files (by default the handover, the open-questions file and the tasks file) or running commands reserved for the master (shared builds, demos, deploys). The question and task commands refuse to write from a non-master session too.
- **Numbered questions.** A Stop hook reminds the master when it asks the user a question that has no `Q<n>` number in the open-questions file.
- **Hard rules in every agent brief.** A hook blocks any sub-agent whose brief doesn't tell it to read the project's hard-rules file first. Each agent confirms in its status file that it read them.
- **Optional install gate.** Writes into important output folders are allowed only through the project's install script, which can back up, verify and log.

**Token controls**
- **Fresh sessions** once context passes about 200k tokens, with a hand-over through status files.
- **One owner agent per job** while its history stays under about 150k tokens, so corrections don't pay for re-reading the docs.
- **Model tiering.** The top model for the master, design, judgement and user corrections; Sonnet for reviewers, checks, translations and scripted fixes; Haiku for read-only mechanical sweeps with a clear pass/fail (inventories, grep/count/scan reports, log and status summaries, ledger and registry bookkeeping, link and key checks), never for judgement, design, code edits or questions to the user. Fable (10.3.0) is an exception tier, never a default: only where extended thinking is clearly needed and the top model is not enough; `brief --model fable` is refused without `--fable-reason "..."`. The default stays the top model (Opus).
- **Debounced batching.** Related user messages wait 20 seconds, and each new related message resets the timer, so they reach an agent as one message. Stop and cancel messages go out at once.
- **Six-line reports** (done, checks, judgement calls, rules, questions, cost), because reports stay in the master's context for the rest of the session.
- **Token ledger.** Each finished agent's token count is recorded, and `master.py tokens` shows totals by kind and model and the biggest agents.
- **Token statistics (9.1.0).** `master.py stats` reads the session and sub-agent transcripts and shows where tokens go: base context, peak context, which tools return the costly results, files read again and again. `claim` and `agent-done` run it automatically.
- **Section search (9.1.0).** `doc-search.py q "question"` returns the 3 best matching doc sections instead of a whole file (SQLite full-text search, no server). In a 20-lookup test it used about 4 % of the tokens of whole-file reads.
- **Code search (9.2.0).** `code-search.py q|def|outline|callers|callees|uses|hier` answers "who calls X", "where is Y defined", "what are the members of class Z" from a local SQLite index (Java, Python, and a generic scanner for TypeScript/JavaScript/Kotlin/C#/Go/Rust/C/C++ and more) instead of grep output and whole-file reads. No server, no packages; project specifics (source roots, excluded folders, files to leave out of free-text search, data-file references) are configuration in `session-master-kit/session-master.json` under `code_search`. In a 20-lookup test it used 39 % of the tokens of the agents' own grep and found the answer 20 times out of 20.
- **Context cap for sub-agents (9.1.0, opt-in).** A hook tells a sub-agent to write its status file and finish when its context passes 150k tokens, so a fresh agent continues instead of re-reading a huge history on every request. It only works once merged into `.claude/settings.json` (`settings.context-cap.example.json`); `claim` says so while it is missing (silent when the config has `"context_cap": false`), and `context-cap-hook.py --check TRANSCRIPT` shows whether it would fire (9.6.0).

**Smaller tools**
- **After-demo queue.** Commands that run automatically once the user closes the open demo or app (one detached watcher that outlives the session that queued it).
- **Open-questions file.** Unanswered questions for the user are kept in one place, with the next one to ask.
- **Tasks file.** The user's open work, numbered `T1`, `T2`… in `docs/open-tasks.md`, with status kept current by the master (`t-add`, `t-list`, `t-status`, `t-done`).
- **Stale handover warning.** `handover-age` (also shown by `claim` and `procs`) says when the handover is older than the work done since.
- **Brief generator.** `master.py brief JOB` fills in the brief template with the rules, status file and known pitfalls.
- **Feedback ledger (9.8.0).** `feedback-ledger.py` tracks every feedback item (one JSON file each) until a configured check proves it was respected: statuses OPEN, FAIL, PASS, QUESTION, WAIVED, LEGACY, EMPTY; commands `scan`, `verify`, `assign`, `waive`, `ack`, `waive-before`, `baseline`, `open`, `report`, `installed`; a Stop hook blocks once per new unassigned item and otherwise adds a one-line summary. Config key `feedback_ledger`.
- **Short usage errors (9.8.0).** `master.py` subcommands with missing or wrong arguments print one usage line and what is missing, exit 2.
- **Question hygiene (9.9.0).** `q-add` warns when option `(b)` is labelled but option `(a)` is not (label every option, the default too, so a reply "a" is unambiguous); `q-add --supersedes N` closes Q N as "superseded by Q<new>".
- **Long waits (9.9.0).** Start `proc-wait` with Bash `run_in_background` and `timeout 7200000`; the harness stops a background command at its default 30-minute limit. A stop by signal prints a re-arm hint.
- **Ledger (9.9.0).** Questions and tasks are an append-only JSONL log (`docs/ledger.jsonl`, one event per line: add, asked, note, status, answer, superseded, done, reopen); `open-questions.md` and `open-tasks.md` are views regenerated from it in the previous layout. JSONL because it gives readable diffs in git, can be searched with grep and is safe to append under one lock; no binary file is stored. Commands `q-history`, `t-history`, `q-reopen`, `t-reopen`, `ledger-stats`, `ledger-import`. Projects with markdown only keep working until `ledger-import` is run.
- **Context cap off on purpose.** `"context_cap_hook": "off"` (or `"context_cap": false`) in `session-master-kit/session-master.json` silences the `claim` warning and disables the hook.
- **Plugins (9.10.0).** Project features in `session-master-kit/plugins/*.py` beside an unmodified `master.py`; `master.py plugins [--check]`. See "Plugins" below.
- **Plugin hooks, events and actions (10.1.0).** Plugins add text to the session context on every user prompt and at session start (`master.py prompt-hook`, `session-hook`), observe finished tool calls (`post-hook`) and the Stop, SubagentStop, PreCompact, Notification and SessionEnd events (`event-hook`), receive new kit events (master claim, inbox post, brief written, after-demo queued/done, question asked), and call kit actions (`api.post`, `api.ask`, `api.task`, `api.spawn`, `api.after_demo`, `api.lock`, `api.sqlite`, `api.notify`, `api.emit`, `api.run`). Large data travels as `*_path` fields. Hook entries: `settings.plugin-hooks.example.json`.
- **Reporting (10.2.0).** `brief JOB --task N` / `agent-add ... --task N[,N]` link an agent to tasks; `agent-done` then appends tokens, time and the exact model id to the tasks ledger (split evenly over several tasks); `t-tokens N TOKENS --seconds S` records master-session work. Further ledger fields: task category, outcome, rework reasons, external spend (`t-spend`), author waits (`t-wait`, automatic for blocking questions), links, change size, checks; question provenance (task, agent, session, model, source), answer type, preparation cost, the rule an answer became; UTC offset, kit version and batch id on every new event. Task entries show `- Tokens: 1.2M, agent time: 2h10m (3 agents), open 1d4h` and a `- Ledger:` line only when they have such data. `master.py report [--days D] [--by ...] [--metric tokens|time|usd] [--md]` ranks tasks, categories, agent kinds, models, kit versions, activities (reading docs, reading code, compile/test runs, image work, waiting, editing, agent spawning, ...), tools and files with share and trend, plus rework, default-OK and author-wait rates.
- **Build staleness check.** `build-stale.py` reports whether sources are newer than the last build, so a demo never shows an old build.
- **Keep-awake.** The machine stays awake for an hour after the master's last action (macOS `caffeinate`, Linux `systemd-inhibit`, Windows `SetThreadExecutionState`; skipped where no tool exists).

## Reporting (10.2.0+)
The kit answers "where do the tokens, time and money go?" from three append-only sources: the task and question ledger
(`docs/ledger.jsonl`), the agent token ledger, and per-transcript session statistics (`session-stats.py`).

- **Daily, weekly and monthly reports.** `master.py report --daily`, `--weekly`, `--monthly` (or `--days D`) cover the last 1, 7 or
  30 days; every ranked row shows its share of the total and the trend against the previous period of the same length.
  `--md` writes the report as a Markdown file in the state folder, ready to keep or share.
- **Grouping.** `--by task | category | kind | model | kit | activity | tool | file | questions`: per task (T-number), per task
  category (fixed configurable list, free agent kinds mapped onto it), per agent kind, per exact model id, per kit version (compare
  token use between kit releases), per activity (reading docs, reading code, compile/test runs, image work, waiting/monitoring,
  editing, agent spawning; configurable classification), per tool, per file read.
- **Metrics.** `--metric tokens | time | usd`: Claude tokens, agent wall time, external spend (`t-spend`, e.g. image or voice APIs).
- **Rates.** Rework rate (reopened/redone tasks and their reasons), default-OK rate of questions (how often a bare "OK" answered
  a question), author-wait share (time blocked on the user versus working time), questions per task.
- **Detailed tracing.** Every ledger event carries a timestamp with UTC offset, the session, the kit version and a batch id;
  `t-history N` / `q-history N` replay one item event by event (who created it, which agents worked on it with which model,
  tokens, time, spend, checks, rework, links to questions, demos and review folders). Questions record how they were created
  (task, agent, session, model, source) and how they were answered (answer type, asked/answered times, re-ask reasons, the rule
  an answer became). `master.py stats` and `tokens [--days D]` give the per-transcript and per-agent views (base and peak
  context, requests, biggest results, re-reads).
- **Linking work to tasks.** `brief JOB --task N`, `agent-add ... --task N`, `agent-done AGENT --tokens N --model ID --task N`,
  `t-tokens N TOKENS --seconds S` for master-session work.

## Plugins (9.10.0)

A plugin is a Python file that adds a project's own features (commands, `claim`/`status` lines, lifecycle event handlers, brief pitfalls, PreToolUse allow/deny checks; 10.1.0: prompt and session-start context, PostToolUse and other Claude Code hook events, kit actions) beside an unmodified `master.py`, so a kit upgrade never has to be merged into a fork. Plugins are local project code with the same trust as `master.py`; the kit never downloads them.

- Folder: `session-master-kit/plugins/` (a fresh install has none; create it). Every `*.py` there with a `register(api)` function is loaded in name order. Other folders or single files: `"plugins": {"dirs": [...], "files": [...]}` in `session-master-kit/session-master.json`.
- A plugin that fails to load is reported in one line and skipped; `master.py` keeps working.

Add your first plugin:
```bash
mkdir -p session-master-kit/plugins
cp <kit>/examples/plugins/deploy_gate.py session-master-kit/plugins/
# session-master-kit/session-master.json: "plugins": {"enabled": ["deploy_gate"], "deploy_gate": {"folders": ["dist"]}}
python3 -I session-master-kit/master.py plugins           # LOADED deploy_gate 1.0.0 | commands: deploy-gate; ...
python3 -I session-master-kit/master.py plugins --check   # exit 0 = every plugin loads
```
The `"enabled"` list is optional (without it every plugin in the folder loads; `"disabled"` turns single plugins off). Examples in `examples/plugins/`: `deploy_gate` (blocks writes into configured folders until opened), `keep_awake` (keep-awake process, claim/status line), `activity_log` (records lifecycle events). Complete guide (folder layout, API reference, events, worked examples, testing, moving commands out of a forked `master.py`, troubleshooting): [PLUGINS.md](PLUGINS.md); short summary: [INSTRUCTIONS.md "Plugins"](INSTRUCTIONS.md#plugins).

## Requirements

- Claude Code with hooks, and `ListAgents` / `SendMessage` for messages between sessions on the same machine.
- Python 3.8 or newer, standard library only. macOS, Linux or Windows 10/11 (Windows uses PowerShell, which ships with it). `zsh`, `lsof` and `psutil` are not needed.
- Keep-awake needs `caffeinate` (macOS), `systemd-inhibit` (Linux) or nothing extra (Windows); it is skipped where unavailable.
- Windows: use `python` (or `py -3`) instead of `python3` in commands, and `settings.hooks.windows.example.json` for the hooks. See `INSTRUCTIONS.md` "Known limits".

## Install

1. `python3 -I <kit>/session-master-kit/master.py install <project>` (add `--dry-run` to see the file list first). Everything goes into `<project>/session-master-kit/`: the scripts, `VERSION` and `templates/`. Run the same command from a newer kit to upgrade; `plugins/`, `briefs/` and `session-master.json` in that folder belong to the project and are never replaced. Copy `session-master-kit/templates/hard-rules.md` to `docs/hard-rules.md` and fill in your project's rules.
2. Optionally copy `session-master.example.json` to `session-master-kit/session-master.json` and set protected files, master-only commands, the hard-rules file and the install gate. (`.claude/session-master.json`, the 9.x location, is still read; the kit-folder file wins per key.)
3. Merge the hooks (optional, 9.1.0: also `settings.context-cap.example.json`) from `settings.hooks.example.json` (Windows: `settings.hooks.windows.example.json`) into `.claude/settings.json`. Sessions that are already running may not pick up new hooks until restarted.
4. Paste the rules from `INSTRUCTIONS.md` into your project's `AGENTS.md` or `CLAUDE.md`, and the session-start lines into your start routine.
5. Older install in `tools/session-master/` (9.x) or a forked copy elsewhere: `python3 -I session-master-kit/master.py migrate [--from DIR] [--dry-run]`, see `INSTRUCTIONS.md` "10.0.0".

State is kept in `~/.cache/claude-master/<project folder name>/`. Set `"state_dir"` in the config or `CLAUDE_MASTER_DIR` to change it.

## Quick start

```bash
# In the new session: become master, read the inbox, check running work
python3 -I session-master-kit/master.py claim <this-session-name>
python3 -I session-master-kit/master.py inbox
python3 -I session-master-kit/master.py procs
python3 -I session-master-kit/master.py t-list
python3 -I session-master-kit/master.py q-list

# In an older session: find the master and report to it
python3 -I session-master-kit/master.py who --me <own-name>
python3 -I session-master-kit/master.py post --from <own-name> "3-line summary"

# Token use
python3 -I session-master-kit/master.py agent-done <agent> --tokens 120000 --model sonnet --kind review
python3 -I session-master-kit/master.py tokens --days 7
```

`INSTRUCTIONS.md` has the full command list and the rules to paste into your project.

## Contents

| Path | What it is |
|---|---|
| `INSTRUCTIONS.md` | Full guide: commands, rules to paste, token practices, known limits |
| `CHANGELOG.md` | What each version added |
| `LICENSE` | MIT licence |
| `session-master-kit/` | The folder that installs into `<project>/session-master-kit/` (10.0.0) |
| `session-master-kit/master.py` | Master lock, election, inbox, registry, ledger, queue, briefs, hook, `install`, `migrate` |
| `session-master-kit/agent-brief-hook.py` | Blocks sub-agents whose brief omits the hard-rules file |
| `session-master-kit/write-gate-hook.py` | Optional install gate for important output folders |
| `session-master-kit/build-stale.py` | Reports whether a build is older than its sources |
| `VERSION`, `session-master-kit/VERSION` | Kit version (`master.py version`) |
| `session-master-kit/session-stats.py` | Token statistics from the transcripts (`master.py stats`) |
| `session-master-kit/doc-search.py` | Section search over the project's markdown docs |
| `session-master-kit/code-search.py` | Symbol and call-graph search over the project's source code (9.2.0) |
| `session-master-kit/feedback-ledger.py` | Feedback item ledger with verify command and Stop hook (9.8.0) |
| `session-master-kit/context-cap-hook.py` | Opt-in hook: sub-agent context cap |
| `session-master-kit/todo-open.py` | The TODO file without AUDIT lines, done items as one line (9.7.0) |
| `session-master-kit/quotes-check.py` | Checks that quotes and dates of old file copies still exist after slimming (9.7.0) |
| `PLUGINS.md` | Plugin development and adoption guide (9.10.2) |
| `examples/plugins/` | Example plugins: `deploy_gate`, `keep_awake`, `activity_log` (9.10.0) |
| `tests/` | Test scripts for macOS, Linux (Docker) and Windows |
| `session-master-kit/session-procs.py` | Lists what a session still has running (`session-procs.sh` is a thin wrapper) |
| `session-master-kit/templates/hard-rules.md` | Template for the project's short list of absolute rules |
| `session-master-kit/templates/brief-template.md` | Template for sub-agent briefs and the six-line report |
| `session-master-kit/templates/handover-template.md`, `master-handoff.md`, `skill-template.md` | Slim handover, claim checklist and start skill (9.7.0) |
| `session-master.example.json` | Example configuration |
| `settings.hooks.example.json` | Example hook settings for `.claude/settings.json` |
| `settings.hooks.windows.example.json` | The same with `python` instead of `python3` |
| `settings.context-cap.example.json` (+ `.windows.`) | Opt-in context-cap hook to merge into `.claude/settings.json` |
| `settings.plugin-hooks.example.json` (+ `.windows.`) | Optional plugin hook entries: `prompt-hook`, `post-hook`, `session-hook`, `event-hook` (10.1.0) |

## Known limits

- Rules are followed by the models. The hooks enforce only protected files, master-only commands, the hard-rules line in briefs and the optional install gate. An unusual write command can slip past them.
- Sessions are identified by their `claude` process. Election picks the youngest live session whose working folder is in the project, including one-off sessions.
- Archiving a session doesn't end its process. The user closes the tab.
- Windows: a process's working folder cannot be read cheaply, so session election matches the project path in the `claude` command line and may find no session (the lock then fails open). More per-OS limits in `INSTRUCTIONS.md`.
- The brief hook only checks that the hard-rules file is named in the brief. The status-file line and the master's own checks catch agents that skip reading it.
