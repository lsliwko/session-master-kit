# Session-master kit 9.10.1: many Claude Code sessions, one master, sub-agents that follow the rules, fewer tokens

**Why:** long sessions get expensive. Start a NEW session whenever context gets big (~200k tokens), but leave the old one open until its
background agents finish. Without rules, two sessions then act at once: duplicated work, clashing builds, two rewrites of the handover,
lost reports. This kit makes the newest session the **master** and turns older ones into "finish your own work, report, go idle".

**Version numbers (from 9.1.0; file `VERSION`, `master.py version`):** MAJOR.MINOR.PATCH. MAJOR = breaking (state file format, commands or
arguments removed or changed, hook configuration the user must change, a migration step is needed); MINOR = new features, commands or hooks
that are backward compatible (old state + settings keep working); PATCH = fixes and docs only. Earlier releases v1-v9 = 1.0.0-9.0.0.

**9.10.0** adds plugins: project features in `tools/session-master/plugins/*.py` beside an unmodified `master.py`
(`master.py plugins [--check]`). Backward compatible. See "Plugins".

**9.7.0** adds the slim-handover tools (`start-load`, `HANDOVER TOO BIG`, `todo-open.py`, `quotes-check.py`, templates). Backward compatible. See "9.7.0: slim handover".

**9.3.0** closes gaps seen at a master handover: `claim`/`status-all` list UNREGISTERED and QUIET agent status files,
`brief` registers the agent, flag-like text is refused (`after-demo --list`), the after-demo watcher runs detached, `brief`/`agent-add`
warn at high load. Backward compatible. See "9.3.0: no invisible agents".

**9.2.0** adds `code-search.py` (symbol and call-graph search over source code, configured in `.claude/session-master.json` `code_search`; see "9.2.0: code search"). Backward compatible.

**9.1.0** adds token statistics (`stats`), section search for docs (`doc-search.py`), an opt-in context-cap hook for sub-agents
and advice for a short agent base context. Backward compatible. See "9.1.0: fewer tokens".

**9.0.0** makes the kit OS-independent: macOS, Linux and Windows, Python 3.8+ standard library only (no zsh, `lsof`, `psutil`).
All OS differences are in the "PLATFORM HELPERS" section of `master.py`; `session-procs.sh` became `session-procs.py`. See "9.0.0 changes".

**8.0.0** keeps the user's open work in the repo next to the questions: a numbered TASKS file (`T<n>`, `t-add` / `t-list` /
`t-status` / `t-done`), and makes the questions + tasks files master-only (hook + master.py itself). See "8.0.0 changes".

**7.0.0** closes the gaps found in a long master session: finished agents left RUNNING, quiet status files, questions asked
without a number, a stale handover, briefs written from memory. Agents end their status file with `STATUS: DONE`; a hook registers every
agent the master starts; `status-all`, `archive`, `handover-age`; `q-add` needs `--title`; a Stop hook reminds about unnumbered questions.
See "7.0.0 changes" (with the upgrade steps from 6.0.0).

**6.0.0** adds keep-awake: `master.py caffeine [MINUTES|stop|status]`; every master action renews it to one hour, so the
machine sleeps again an hour after the last action. See "Caffeine (6.0.0)".

**5.0.0** adds small tools that remove recurring manual work: an **after-demo queue** (`master.py after-demo "cmd"`: one detached
watcher runs queued commands when the open demo/process is gone), an **open-questions file** (`docs/open-questions.md` + `q-add/q-list/q-asked/q-answer`),
**briefs from a script** (`master.py brief JOB`), and a **build-staleness check** (`tools/session-master/build-stale.py`, pattern below).
See "5.0.0: tools".

**4.0.0** adds debounced batching of user messages before they go to an agent (see "3.0.0: tokens").

**3.0.0** adds token savings that keep decision quality: model tiering, one owner agent per job while its loop lasts,
numbers before pictures, short HOW TOs, a fixed 6-line report and a token ledger (`agent-done --tokens`, `tokens`). See "3.0.0: tokens".

**2.0.0** adds correctness of delegated work: a hard-rules file every agent must read (hook-enforced), a brief template
with verbatim user words, acceptance commands and JUDGEMENT CALLS, master re-checks, a reviewer agent for risky jobs and an optional
install gate. Why: sub-agents sometimes missed absolute rules buried in long docs, and checks passed while the result was still wrong.

Developed with Claude Code on macOS (IntelliJ plugin + CLI); Linux and Windows paths tested by `tests/test-kit.sh`, `tests/test-kit-linux.sh` (Docker) and `tests/test-kit-windows.py` + `tests/test-kit-features.py`. Needs Python 3.8+ only. Cross-session messages need Claude
Code's `ListAgents` / `SendMessage` (sessions on the same machine).

**Option names:** `--board` (in `q-add` and `brief`) is simply an optional label for the work area a question or job is about, and `--where` its location; use them for any named area (a module, a page, a file and line) or leave them out. In the `busy` rules, `"game": true` marks a real running app the user is looking at, as opposed to a script that launches one.

## Install into a project
1. Copy `tools/session-master/` into the project (`master.py`, `session-procs.py`, `session-procs.sh`, `agent-brief-hook.py`, `write-gate-hook.py`) and
   `templates/` (copy `templates/hard-rules.md` to `docs/hard-rules.md` and fill it in; keep `brief-template.md` where briefs can find it,
   e.g. `templates/` or `tools/session-master/`).
2. Optional config `.claude/session-master.json` (copy `session-master.example.json`):
   - `protected_files`: files only the master writes (default `docs/handover.md`).
   - `master_only_commands`: regexes of Bash commands only the master may run (builds into the shared output folder, demos, deploys).
   - `private_marker`: text that makes such a command OK for anyone (e.g. `BUILD_DIR=` = the session's own output folder).
   - `hard_rules_file`: text every agent brief must contain (default `docs/hard-rules.md`); `brief_hook_exempt_types`: read-only agent
     types that need no brief rules.
   - `tooling` (5.0.0): `busy` = rules for "a demo is open": `{"exe": "java|node|...", "regex": "...", "arg": N?, "game": true?}` (`exe` = basename of the
     program, `regex` searched in its arguments, or only in argument N; `game` = a real running app, as opposed to a script that starts them), `template`
     (brief template path), `status_dir`, `questions_file`, `pitfalls` (lines added to every `brief`), see `session-master.example.json`.
   - `gate_dirs` / `gate_install_command`: optional install gate (see below); empty = off.
3. Hooks into `.claude/settings.json` (merge with existing settings; full example `settings.hooks.example.json`):
   `master.py hook` (master-only files/commands) and `write-gate-hook.py` on `Edit|Write|MultiEdit|Bash`, `agent-brief-hook.py` on `Agent`.
   Already-running sessions may not pick the hook up until restarted; tell them the rules by message.
4. Paste "Rules for AGENTS.md / CLAUDE.md" below into the project's AGENTS.md or CLAUDE.md, and the "Session start" lines into the
   project's start skill / handover instructions.
5. State lives in `~/.cache/claude-master/<project folder name>/` (override: `CLAUDE_MASTER_DIR`): `master.json` (lock),
   `master-inbox.jsonl` + `.cursor` (durable inbox), `procs.json` (process/agent registry).
6. Optional (9.10.0): project features as plugins in `tools/session-master/plugins/` instead of edits to `master.py`; see "Plugins".

## Commands (`python3 -I tools/session-master/master.py ...`)
| Command | Who | What |
|---|---|---|
| `claim NAME` | new master | take the lock (NAME = this session's name from ListAgents "This session is ..."); lists older live sessions, unread inbox posts, adopts registered processes/agents |
| `status` | anyone | who is master, alive?, older sessions |
| `who --me NAME` | non-master | name of the live master to SendMessage. No live master -> the YOUNGEST live claude session in the project is elected (written to the lock at once); if that is the caller, it claims. Exit 3 = elected but unnamed: message the youngest ListAgents row to `claim` |
| `am-i` | anyone | exit 0 = I am master (or none alive) |
| `post --from NAME "TEXT"` | non-master | durable copy of a report/question (then SendMessage the same text) |
| `inbox` / `ack N` | master | unread posts / mark handled up to N |
| `proc-add --from NAME PID "what" [--log F] [--status F]` | anyone | register a long-running process (PID + start time, so reused PIDs are detected) |
| `agent-add --from NAME AGENT "what" --status F` / `agent-done AGENT` | anyone | register / finish a sub-agent |
| `agent-done AGENT --tokens N --model M --kind K` / `tokens [--days D]` | master | 3.0.0 token ledger (`token-ledger.jsonl` in the state dir): per kind/model totals and the biggest agents |
| `procs [--all]` | master | RUNNING / DONE / ORPHANED (owner session died first) / QUIET (status file > 1 h old), log tails |
| `proc-wait [PID ...]` | master | blocks until a registered process ends or an agent's session dies; run it with Bash `run_in_background` and `timeout` 7200000 (the default background limit is 30 min) so the harness wakes the master; start it again after any other exit (9.9.0) |
| `after-demo [--pid N] [--from NAME] "COMMAND"` | master | queue a command that runs when the open demo (a process matching the config `tooling.busy` rules) is gone for 2 polls, or when PID N ends; queue order kept; ONE detached watcher (registered with `proc-add`, no time limit, ends when the queue is empty; log `after-demo.log` in the state dir). Matching is done in Python on parsed `ps` output, never with a `pgrep -f` pattern inside a shell command line (the waiting shell matches itself: deadlock) |
| `after-demo-list` / `after-demo-clear` / `demo-open [--any]` | master | show the queue + watcher / empty it / exit 0 when a `game: true` busy rule matches (`--any`: any busy rule) |
| `q-add --title T [--board B --where "x,y" --asked D --default D --supersedes N] "QUESTION"` (7.0.0: `--title` required; 9.9.0: label every option "(a) ... (b) ...", `--supersedes N` closes Q N), `q-list [--all\|--full]`, `q-asked N`, `q-answer N "ANSWER" [--date D]` | master | `docs/open-questions.md`: numbered entries (asked / last asked, board, where = coordinates, question, status), Open + Answered sections. `q-list` ends with `ASK NEXT` = least recently asked; re-ask it after every closed demo, `q-asked N`; when answered `q-answer` moves it to Answered |
| `brief JOB [--model M] [--board B] [--from OWNER] [--no-register]` | master | prints the brief template filled: hard-rules line, status file, own-cache path, earlier status files of the job/board, pitfalls from config, 6-line report; the master then fills in the user's words, goal, checks, out of scope. 9.3.0: also registers the agent (`agent-add`, owner `--from` or the master; `--no-register` = print only) and warns at high load (see "9.3.0"). 9.4.0: writes the skeleton to `tooling.briefs_dir` (default `tools/session-master/briefs`)/JOB.md, never overwrites an existing one; `--continues JOB2` lists JOB2's status file first |
| `brief-check JOB` | master | 9.4.0: exit 1 and lists the `<placeholders>` still in the brief file; run it before starting the agent |
| `status-all` (7.0.0) | master | one line per not-done agent: name, RUNNING/QUIET/ORPHANED, status-file age, last `STATUS:` line or last log line; 9.3.0: also `UNREGISTERED` status files (changed in 24 h, no final `STATUS:` line, in no registry entry) and `NO STATUS LINE` ones (registry says done), `QUIET > 1 h` when not updated for an hour |
| `archive AGENT...` / `archive --orphaned-before YYYY-MM-DD` (7.0.0) | master | hide old/orphaned agents from procs/status-all/proc-wait/claim; kept with an `archived` stamp, `procs --all` shows them; `job` also matches `job-YYYYMMDD` |
| `handover-age` (7.0.0) | master | minutes since the handover (first `protected_files` entry) changed + tracked/untracked files changed after it (`git status`, read-only); `claim`/`procs` print `HANDOVER STALE` when > 25 files or > 3 h |
| `agent-hook` / `stop-hook` (7.0.0) | settings.json | PostToolUse on `Agent`: auto `agent-add`; Stop: reminder when the last message asks an unnumbered question. Both fail open |
| `q-history N`, `t-history N`, `q-reopen N`, `t-reopen N`, `ledger-stats`, `ledger-import` (9.9.0) | master | ledger commands, see "9.9.0" |
| `t-add --title T [--source S] "TASK"` (8.0.0) | master | new numbered task `T<n>` in the tasks file (`tooling.tasks_file`, default `docs/open-tasks.md`; env `MASTER_TASKS_FILE`) |
| `t-list [--all] [--full]` / `t-status N "doing: ..."` / `t-done N "RESULT" [--date D]` (8.0.0) | master | open tasks with status; update status; close (moves to `## Done` with the result) |
| `version` / `stats [show\|record\|summary\|brief\|agent-tokens AGENT]` (9.1.0) | anyone | kit version / token statistics, see "9.1.0: fewer tokens" |
| `hook` | settings.json | blocks non-masters from writing protected files and from master-only commands; fails open when no master is alive; 9.10.0: plus plugin `hook_check` decisions |
| `plugins [--check]` (9.10.0) | anyone | loaded / failed / skipped / disabled plugins with versions and registrations; `--check` exits 1 on any problem. See "Plugins" |

`python3 -I tools/session-master/session-procs.py SESSION_PID [JOB ...]` (or the `session-procs.sh` wrapper): child processes of a session (minus its MCP servers) and detached processes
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
- **Register work:** every long-running process (`proc-add`) and every sub-agent (`agent-add`, `agent-done` when finished). A job that must
  outlive its session is started detached (`nohup ... &`, own log file); sub-agents live inside their session's process and cannot move:
  an ORPHANED agent is restarted by the master as a fresh agent from its status file. Agents write results to status files, not only chat.
- **"SAFE TO CLOSE THIS TAB"**: an old session tells the user exactly this ONLY when (1) all its agents finished and wrote status files,
  (2) `session-procs.py $PPID` exits 0 (registered DETACHED processes are allowed: the master owns them), (3) its summary with EVERY open
  user question went to the master (post + SendMessage), (4) nothing waits for a user answer. After that it never asks the user anything.
  Closing a busy tab did NOT stop the session in the IntelliJ plugin (tested), but the user waits for this line anyway.
- **Closing old sessions (master):** after the summary AND an idle notice: `session-procs.py <PID>` exit 0 -> archive the session
  (session-manager `archive_session`; it marks only, the process stays idle at no token cost). Anything left -> wait or ask; never kill
  another session's work.
- **Master change while old sessions are busy:** before the user opens the next session, the master writes every received summary and open
  question into the handover; a replaced master forwards late messages to the new one and registers its still-running agents.
- **Quiet sessions:** an agent's status file not updated for > 1 h (`procs` shows QUIET) -> ask its owner session.

## 2.0.0: correctness of delegated work (paste and adapt into AGENTS.md / CLAUDE.md)
- **Hard rules file** (`docs/hard-rules.md`, template `templates/hard-rules.md`): the SHORT list of absolute rules (one screen). Every
  session reads it whole at start; every agent brief says "Read docs/hard-rules.md first (whole) and write `Hard rules read: docs/hard-rules.md`
  at the top of your status file". `agent-brief-hook.py` blocks Agent calls whose prompt lacks it; the master checks the status-file line.
  A new absolute rule from the user goes into that file the same day. Running agents: SendMessage them to read it.
- **Brief template** (`templates/brief-template.md`): user's words VERBATIM (+ screenshot/feedback paths), goal + definition of done,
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
Measured in the first project: 10 agents in one morning = 1.7M tokens, ~170k each, mostly re-reading long docs and looking at pictures.
- **Model tiering:** top model = master, design, judgement, user corrections; `sonnet` = reviewers, check runs, translations, scripted
  fixes, demo scripts, doc work, mechanical batches; `haiku` = read-only mechanical sweeps with a clear pass/fail (inventories,
  grep/count/scan reports, log and status summaries, ledger and registry bookkeeping, link and key checks), never judgement, design, code
  edits or questions to the user. The reviewer only checks evidence, so quality holds. `master.py agent-done ... --model haiku` and `tokens` take any model name.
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
- **After-demo queue:** the master often wants "do X when the user closes this demo" (install a picture, rebuild, start the next demo, edit a
  script that is running). `after-demo "cmd"` (or `--pid N` for a specific process) appends to a queue; one detached watcher runs the commands in
  order. Never write your own `until ! pgrep -f ...` loop in a `bash -c`: the loop's own command line contains the pattern and matches itself.
  Don't edit a shell script while it runs (bash reads it incrementally): queue the `cp` instead.
- **Open-questions file:** every question the user has not answered goes into `docs/open-questions.md` (`q-add`), with the place it is about
  (board name + coordinates / file + line) and the date asked. After each closed demo/review the master re-asks the next one (`q-list` -> `ASK NEXT`),
  then `q-asked N`; the user's answer -> `q-answer N "answer"`. Seed it from the handover's open items. Handover then only points at the file.
- **Briefs from a script:** `brief JOB --model sonnet [--board B]` removes the copy/fill chores and the easy-to-forget lines (hard rules, status file,
  own cache, pitfalls, report format, earlier status files). The master fills only what needs judgement: the user's exact words, goal, acceptance
  checks, out of scope.
- **Build staleness pattern (demos must not show an old build):** `python3 -I tools/session-master/build-stale.py --src SRC_DIR [--src ...] --out BUILD_DIR
  [--ext .java,.kt] [--stamp .build-stamp] [--skip bin,vendor] [--list N]` prints `FRESH` (exit 0) or `STALE n source file(s) newer than the build`
  (exit 1; also when BUILD_DIR is missing/empty). Build time = mtime of `BUILD_DIR/<stamp>` (make your build script `touch` a temp file at the START of
  the build and `mv` it to `BUILD_DIR/.build-stamp` when the build succeeded), else the newest file under BUILD_DIR. In every script that opens a demo:
  stale and nothing open -> rebuild first; stale and the demo/app is open (cannot rebuild) -> say "OLD BUILD" in the message the user sees.
  Example wrapper: `build-stale.py --src app/src --out build/classes || ./build.sh`. Reads timestamps only.
- **Board/expensive agents:** the top model keeps the decisions; repeated measuring loops (verify scripts, seam/lint checks after every tweak, contact
  sheets) go to a sonnet helper that reports numbers only (also in `templates/brief-template.md`).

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
  tools/session-master/
    master.py, VERSION, ...         # kit files: replaced as a whole by a kit upgrade
    plugins/                        # project plugins (default folder; not part of the kit, never overwritten by an upgrade)
      deploy_gate.py
      my_feature.py
      _helpers.py                   # names starting with "_" are not loaded as plugins
  .claude/session-master.json       # "plugins": {...} (folders, enabled/disabled lists, one config section per plugin)
~/.cache/claude-master/<project folder name>/   # state dir (CLAUDE_MASTER_DIR overrides)
  plugins/<plugin>/                 # per-plugin state: api.state_path(NAME) files + plugin.log (api.log)
```
The kit ships examples in `examples/plugins/` (not loaded until copied): `deploy_gate.py`, `keep_awake.py`, `activity_log.py`.

### Installing a plugin
1. Create the folder `tools/session-master/plugins/` and copy (or write) a `.py` file there, e.g.
   `cp <kit>/examples/plugins/deploy_gate.py tools/session-master/plugins/`.
2. Configure it in `.claude/session-master.json` (all keys optional):
   ```json
   "plugins": {
     "enabled": ["deploy_gate"],
     "disabled": [],
     "dirs": ["tools/session-master/plugins"],
     "files": [],
     "deploy_gate": {"folders": ["dist"]}
   }
   ```
   - Without `"enabled"` every plugin in the folders loads; with it, only the listed ones. `"disabled"` turns single plugins off
     (never imported). `"dirs"` replaces the default folder (paths relative to the project); `"files"` adds single plugin files.
     `dirs`, `files`, `enabled`, `disabled` are reserved and cannot be plugin names.
   - `"<plugin name>": {...}` is that plugin's config section (`api.config()`).
   - Env `MASTER_NO_PLUGINS=1` loads no plugin (one command, e.g. to rule a plugin out while debugging).
3. Verify: `python3 -I tools/session-master/master.py plugins --check` (exit 0 = every plugin loaded; exit 1 lists each problem) and
   `master.py plugins` (one line per plugin: `LOADED name version | commands, claim/status/brief/hook counts, events`, `FAILED`,
   `SKIPPED`, `DISABLED`, `WARNING`). `--check` imports the plugins and calls `register(api)`; it runs no plugin command or callback.
4. Plugin commands appear at the end of `master.py --help`. Hook checks need the existing `master.py hook` PreToolUse entry from
   `settings.hooks.example.json` (no new hook entry).

### Migrating a forked master.py to plugins
For a project whose `master.py` was edited locally (own commands, extra claim warnings, extra hook checks):
1. List the local changes: `diff -u <kit>/tools/session-master/master.py tools/session-master/master.py` (or `git diff` against the
   commit that installed the kit). Write down each change as one line.
2. Map each change to a plugin hook:
   | Local change in master.py | Plugin API |
   |---|---|
   | new subcommand (`elif cmd == "x"`) | `api.command("x", func, help, args, min_args)` |
   | extra lines/warnings printed by `claim` | `api.on_claim(func)` |
   | extra lines in `status` / `status-all` | `api.on_status(func)` |
   | code added after `agent-add`, `agent-done`, `proc-add`, `proc-wait`, `q-add`, `q-answer`, `t-add`, `t-done`, handover check | `api.on(event, func)` (events table below) |
   | extra pitfall lines in briefs | `api.brief_pitfalls(func)` (or config `tooling.pitfalls` for fixed lines) |
   | extra allow/deny rules in `hook` | `api.hook_check(func)` |
   | own state/flag files | `api.state_path(name)` |
   | own config keys | `"plugins": {"<plugin>": {...}}` + `api.config()` |
3. Move ONE change at a time into a plugin file in `tools/session-master/plugins/`; keep the plugin command's name and arguments the
   same as the fork's command, so scripts and docs that call it keep working.
4. After each move: `master.py plugins --check`, then the project's own tests or a manual run of the moved command, comparing its
   output with the fork's.
5. When every change is moved: replace `tools/session-master/master.py` with the kit copy (unmodified) and run `plugins --check` and
   the tests again. Changes that no plugin hook can express are kit feature requests, not fork edits.

### Upgrading the kit with plugins installed
- Copy the new kit's `tools/session-master/` over the installed one: the `plugins/` folder is not part of the kit and is left as it is.
- Each plugin may declare `requires` (e.g. `">=9.10"` or `">=9.10, <10"`). A plugin whose `requires` does not match the plugin API
  version (`api.version`, currently 9.10.0) is SKIPPED with a message; the other plugins keep working. Run `plugins --check` after
  every upgrade.
- The plugin API follows the kit versioning: MINOR releases only add to it; a MAJOR release may change it (the CHANGELOG lists what to
  adapt). A new built-in command with the same name as a plugin command takes precedence; the plugin command is refused with a
  warning (`plugins --check` exit 1) and needs a new name.

### API reference
A plugin is a module with an optional docstring (first line shown by `plugins`), optional `version = "1.0.0"`, optional
`requires = ">=9.10"`, and `register(api)`. `register` only registers; if it raises, nothing of that plugin stays registered.
| Call | What |
|---|---|
| `api.command(name, func, help="", args="", min_args=0)` | subcommand `master.py name ...`; `func(args_list)` returns the exit code (None = 0); fewer than `min_args` arguments -> one usage line, exit 2; an exception -> one line, exit 1. Names: lower-case letters, digits, `-`. A built-in name or one taken by an earlier plugin is refused with a warning (returns False; the rest of the plugin loads) |
| `api.on_claim(func)` | `func()` returns a string or a list of lines; printed by `claim` with a `[plugin]` prefix |
| `api.on_status(func)` | the same for `status` and `status-all` |
| `api.on(event, func)` | `func(payload)` for a lifecycle event; unknown event names raise (plugin FAILED) |
| `api.brief_pitfalls(func)` | `func(job, model, board)` returns lines appended to the PITFALLS block of `brief JOB` (after `tooling.pitfalls`) |
| `api.hook_check(func)` | `func(tool_name, tool_input, data)` in `master.py hook` returns None, `("deny", reason)`, `("allow", reason)` or `{"decision": ..., "reason": ...}`. Any deny -> exit 2, `BLOCKED (plugin): <plugin>: <reason>` (for every session, master or not). Deny wins over allow and runs before the built-in master-lock checks. An allow (and no built-in block) prints the PreToolUse JSON `permissionDecision: "allow"`, which skips the permission prompt: use it only for narrowly matched calls |
| `api.config(section=None)` | copy of `"plugins": {section: {...}}` (default: the plugin's own name); `{}` when missing |
| `api.state_path(name)` | `<state dir>/plugins/<plugin>/<name>` (folder created) |
| `api.log(*parts)` | appends a timestamped line to `<state dir>/plugins/<plugin>/plugin.log` |
| `api.name`, `api.version`, `api.kit_version`, `api.project_dir`, `api.state_dir`, `api.platform` | plugin name, plugin API version, kit `VERSION`, project folder, state dir, `sys.platform` |

Payloads are read-only mappings; every payload has `event` and `time` (`YYYY-MM-DD HH:MM:SS`). Callbacks run after the action
succeeded; an exception is reported in one stderr line (`plugin NAME: event X failed: ...`) and never changes the command's result.
| Event | Fired by | Payload fields |
|---|---|---|
| `agent_add` | `agent-add`, `brief` (registration), `agent-hook` | `agent`, `owner`, `what`, `status`, `agent_id`, `replaced` |
| `agent_done` | `agent-done` | `agent`, `tokens`, `model`, `kind` |
| `proc_add` | `proc-add` | `pid`, `owner`, `what`, `log`, `status` |
| `proc_end` | `proc-wait` (a process ended, an agent stopped running or its status file says DONE) | `kind` (`proc`/`agent`), `pid`, `agent`, `owner`, `what`, `state`, `status`, `log` or `final` |
| `q_add` | `q-add` | `id`, `title`, `board`, `where`, `asked`, `text`, `default`, `supersedes` |
| `q_answer` | `q-answer` | `id`, `title`, `date`, `text` |
| `t_add` | `t-add` | `id`, `title`, `source`, `added`, `text` |
| `t_done` | `t-done` | `id`, `title`, `date`, `text` |
| `handover_check` | `claim`, `procs`, `handover-age` | `file`, `minutes`, `tracked`, `untracked`, `stale` |

Minimal plugin:
```python
"""Release notes: master.py release-note TEXT."""
version = "1.0.0"
requires = ">=9.10"

def register(api):
	def note(args):
		with open(api.state_path("notes.txt"), "a") as f:
			f.write(" ".join(args) + "\n")
		print("noted")
	api.command("release-note", note, help="append a release note", args="TEXT", min_args=1)
	api.on("t_done", lambda p: api.log("task done", p["id"], p["title"]))
```
Plugins are loaded with `python3 -I` (isolated mode: the plugin folder is not on `sys.path`); a plugin that imports a helper module
adds its own folder to `sys.path`. Plugins must stay OS-neutral like `master.py` (stdlib only; check `api.platform` for OS paths).

### Troubleshooting
- **`plugin NAME: failed: <error>`** (stderr of every command, `FAILED` in `plugins`): the file raised while loading (syntax error,
  import error, exception in `register`), has no `register(api)`, uses an unknown event, or its name is invalid/reserved. Fix the file
  and run `plugins --check`. `master.py` works without it meanwhile.
- **`command 'x' refused: ...`** (`WARNING` in `plugins`): the name belongs to a built-in command or to a plugin loaded earlier (name
  order), or is not a valid name. Rename the plugin command.
- **`plugin NAME: skipped: requires ..., plugin API is ...`** (`SKIPPED`): `requires` does not match this kit; upgrade the kit or adapt
  the plugin and its `requires`.
- **`DISABLED`**: listed in `"disabled"` or missing from `"enabled"`.
- **Nothing listed**: wrong folder (the first line of `plugins` shows the folders and `(missing)`), or `MASTER_NO_PLUGINS=1` is set.
- **A callback error** (`plugin NAME: on_claim failed: ...`, `event X failed`, `hook_check failed`): the command itself still worked;
  fix the plugin.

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
- **STOP POINT in briefs** (optional field of `templates/brief-template.md`): an assumption the job rests on, which the agent measures
  first. If the measurement contradicts it, the agent stops before the costly part and reports the measurement and the options to the
  master (a question with options (a)/(b)/(c), costs, default).
- **Option labels.** Label EVERY option of a question, the default too: "(a) keep ... (b) ...". `q-add` warns (the question is still
  added) when option (b) or later is labelled but (a) is not. `q-add --supersedes N` adds the new question and moves Q N to Answered
  as "superseded by Q<new>" (a warning when Q N is not open).
- **Context cap off on purpose.** `"context_cap_hook": "off"` in `.claude/session-master.json` (default `"on"`) silences the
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
- Upgrade from 9.8.x: copy `master.py`, `context-cap-hook.py`, `templates/brief-template.md`, both `VERSION` files and the example config.
  Nothing is required; run `ledger-import` to move an existing questions/tasks file to the ledger.

## 9.8.0: feedback ledger, usage errors, context cap off
- **Feedback ledger.** Copy `tools/session-master/feedback-ledger.py`; add the second Stop hook entry from `settings.hooks.example.json`
  (Windows: the `.windows.` file). Config key `feedback_ledger` in `.claude/session-master.json`: `dir` (feedback JSON files, default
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
- **Context cap off on purpose.** `"context_cap": false` (or `{"enabled": false}`) in `.claude/session-master.json` silences the
  `CONTEXT CAP hook NOT installed` line of `claim`; `context-cap-hook.py` treats it as disabled.
- **Haiku tier.** See "Model tiering" below and `templates/brief-template.md`.
- Upgrade from 9.7.x: copy `master.py`, `context-cap-hook.py`, `feedback-ledger.py`, `templates/brief-template.md`, both `VERSION` files and the
  example files. Nothing is required.

## 9.7.0: slim handover
Everything auto-loaded at session start (CLAUDE.md chain, handover, start skill, memory index) is re-read on every request of the master and
(CLAUDE.md chain + handover) of every sub-agent. HOW TO slim it:
1. **Measure:** `master.py start-load` (chars, ~tokens, biggest first, total; `claim` prints the total). Extra files via config
   `"start_load": {"files": [...], "memory_index": "path", "token_chars": 4}`.
2. **Keep copies** of every file you will slim: `mkdir /tmp/before && cp AGENTS.md ... /tmp/before/`.
3. **Move, don't delete:** long dated detail goes VERBATIM into a reference doc (`docs/agents-reference.md`, `docs/session-start-reference.md`),
   leaving a pointer line; the rule and the user's key quote stay in the short file. Master-only text goes into `templates/master-handoff.md`
   style file with a ~1.5k-char "Claim checklist" on top; the start skill reads only that section
   (`doc-search.py section docs/master-handoff.md "Claim checklist"`). Start skill: `templates/skill-template.md` (< 3.5k chars).
4. **Prove nothing was lost:** `python3 -I tools/session-master/quotes-check.py --before /tmp/before` -> `missing=0` (every `"quoted text"`
   of >= 6 chars and every date of the old copies must still exist in the docs; `--search GLOB` widens where it looks).
5. **Handover <= 60 lines / 5k chars** (`templates/handover-template.md`): replace, never append; done items one line; `claim` /
   `handover-age` print `HANDOVER TOO BIG` over `"handover": {"max_lines": 60, "max_chars": 5000}`.
6. **TODO file:** the master reads `python3 -I tools/session-master/todo-open.py [--file F] [--all]` (no AUDIT lines; done items one line;
   config `todo_file`); the file itself is never edited by the tool.
7. **Bulk close:** `master.py close-status --all "reason" [--min-hours 24] [--dry]` closes every `close-status --list` row quiet that long.
8. **Compile hint:** no "compile now" while an `UNREGISTERED` status file changed in the last hour; register it (`agent-add`) or wait.
Upgrade from 9.6.0: copy `master.py`, `todo-open.py`, `quotes-check.py`, `templates/*`, both `VERSION` files. Nothing is required.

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
- Main-session context: `main-context-hook.py` (UserPromptSubmit, in `settings.hooks*.example.json`) checks the master's context on EVERY
  user message: >= `main_context.soft` (200000) "suggest a new session at the next break", >= `main_context.hard` (300000) "end every
  output with `TIME FOR NEW SESSION!` and hand over". Sub-agents skipped. Dry run: `main-context-hook.py --check TRANSCRIPT`.
- Status files: `close-status JOB "reason"` appends a dated line + `STATUS: DONE`. `claim` (summary) and `status-all` (newest
  `tooling.close_show`, default 10; `close-status --list` = all) offer it for files changed in the last `tooling.close_scan_days` (14)
  without a STATUS line, not RUNNING, whose task in the tasks file is done or that have been quiet > 24 h. Read the file's end first.

### Upgrade from 9.5.0
Copy `tools/session-master/master.py`, `build-stale.py`, `context-cap-hook.py`, `main-context-hook.py` and both `VERSION` files. Optional
keys above in `.claude/session-master.json` under `tooling`. Merge `settings.context-cap.example.json` if `claim` says the hook is missing,
and the `UserPromptSubmit` entry of `settings.hooks.example.json` (Windows: `.windows.`) for the main-session check.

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
`.claude/session-master.json`. Nothing else changes.

## 9.2.0: code search
`python3 -I tools/session-master/code-search.py index` once per session (0.2 s when nothing changed), then use it BEFORE `grep -rn` over source or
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

Configuration (all optional) in `.claude/session-master.json`: `"code_search": {"roots": ["src", "services/*/src"], "exclude_regex": ["generated/"],
"skip_fts_owners": ["Strings"], "data_files": {"extensions": [".xml"], "ref_regex": "<plugin>\\s*([A-Z]\\w*)"}}`. Defaults scan the whole project for
java py js jsx ts tsx kt cs go rs c cpp h hpp swift php rb scala and skip `.git`, `node_modules`, `build`, `dist`, `target`, `bin`, `vendor`, venvs.
Changing the configuration makes the next `index` rebuild. Put in the rules: "`code-search` before grep over source; grep only for text inside bodies or strings".
Weak spots: `callers` is by name (receiver type not resolved); non-Java languages are scanned by keyword and indentation, not parsed.

## 9.1.0: fewer tokens
Aim: fewer tokens in complex multi-file projects that use sub-agents. Numbers are from the project the kit grew out of (547 transcripts:
29 sessions, 518 sub-agents; most input tokens are cache re-reads, so what matters is context size x number of requests).
| Saving | What it is worth (measured) | Kit part |
|---|---|---|
| Stop long agents | agents past 200k context = 47 % of agents, 84 % of all agent input; worst ones 770k-970k context, 770 requests | context-cap hook, "one owner agent while < 150k" |
| Short agent base context | the fixed start context was ~50k tokens per request = 22 % of all input (system prompt + CLAUDE.md + handover + memory index) | see "Short agent base context" below |
| Section search instead of whole-doc reads | whole topic docs of 130-200 KB (35-50k tokens) were read again and again; 20 real lookups: whole-doc 500k tokens, own greps 26k, `doc-search q` 21k; needed rule in the top 3 for 18-19 of 20; fewer round trips (each re-reads the whole context) | `doc-search.py` |
| Small tool outputs | Read and Bash results were ~95 % of the "cost weight"; one 8k-token file read at request 4 of 186 cost 1.5M re-read tokens; a start-up `cat` of three files (2.9k) was re-read 224 times | `stats` shows the biggest results; read by line range |
| Right model | 94 % of the input ran on the top model, 2 % on the cheaper one | brief template, `stats summary` |

- **`master.py stats`** (`session-stats.py`): `stats` = record the newest session and its agents + 3 summary lines; `stats show [SESSION]`,
  `stats record [--all]`, `stats summary [--days N]` (tools by cost weight, biggest results, heaviest agents, base-context share),
  `stats agent-tokens AGENT`. Ledger: `session-stats.jsonl` in the state dir. Runs by itself in `claim` and `agent-done` (best effort,
  `MASTER_NO_STATS=1` = off). `agent-done AGENT` without `--tokens` reads them from the ledger (input + cache creation + output tokens;
  cache re-reads are not counted). Needs the transcripts under `~/.claude/projects/<project path>/` (`$CLAUDE_CONFIG_DIR`, or
  `$CLAUDE_TRANSCRIPTS_DIR` for the exact folder). Look at `stats summary` weekly and change the rules where the weight is.
- **`doc-search.py`**: `index` (also automatic, 0.01 s when nothing changed), `q "question" [-k 3] [--cap 1500]`, `section FILE "Heading"`,
  `toc FILE`, `stats`. Put in the rules: "`python3 -I tools/session-master/doc-search.py q "question"` BEFORE reading any doc > 20 KB; use
  `section` for a known heading". Config: `doc_search.globs` / `doc_search.exclude` in `.claude/session-master.json`. Weak spots: question
  words that do not occur in the doc (retry with the identifier); one-line table rows come back whole. Embeddings or graph search did not
  look worth it for this data (the waste is whole-doc reads and long histories, not finding code); revisit if recall on paraphrased questions
  drops below ~80 % on a larger test.
- **Context-cap hook (opt-in).** Merge `settings.context-cap.example.json` (Windows: the `.windows.` file) into `.claude/settings.json`. It runs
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
  every brief names. Details in topic docs reached through `doc-search`, not by `@`-includes. A 50k base x 700 requests = 35M tokens; every 10k
  removed from the base saves ~7M in that project.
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
- **`settings.hooks.windows.example.json`**: `python` instead of `python3`.
- Text files and stdin/stdout are UTF-8 on every OS. The guard file is opened `a+` (not `w`) so Windows byte-range locking never truncates it.
- Queued `after-demo` commands run through `$MASTER_SHELL -c` if set, else `bash` (POSIX) / `cmd.exe` via `shell=True` (Windows).

### Upgrade from 8.0.0
1. Replace `tools/session-master/` with the 9.0.0 folder (adds `session-procs.py`; `master.py` and the hook scripts are drop-in; state files and
   the config are unchanged and keep working). Delete nothing: `session-procs.sh` still works.
2. Windows only: use `settings.hooks.windows.example.json` (or replace `python3` by `python` / `py -3` in your hook commands) and run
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
  never dump user files (a `strings` of a config file once printed the user's whole game library).

### Upgrade from 6.0.0
1. Replace `tools/session-master/master.py` and `tools/session-master/build-stale.py` with the 7.0.0 files (state files in the state dir stay
   compatible: new registry fields `agent_id`, `archived`, `done_by` are optional).
2. Merge into `.claude/settings.json` (keep your existing hooks; validate with `jq -e . .claude/settings.json` - a broken file silently
   disables every hook):
   `"PostToolUse": [{"matcher": "Agent", "hooks": [{"type": "command", "command": "python3 -I \"$CLAUDE_PROJECT_DIR/tools/session-master/master.py\" agent-hook", "timeout": 10}]}]`
   and `"Stop": [{"hooks": [{"type": "command", "command": "python3 -I \"$CLAUDE_PROJECT_DIR/tools/session-master/master.py\" stop-hook", "timeout": 5}]}]`
   (full example `settings.hooks.example.json`). Sessions started before the change may not run the new hooks.
3. Brief template: copy the new status-file lines (milestone log, `STATUS: DONE`) and the Edit-tool PITFALL from
   `templates/brief-template.md` into your project's template; then `master.py brief JOB` prints them.
4. Optional config: `tooling.skip_dirs` (folders never looked into). Scripts that call `q-add` without `--title` must add one.
5. Tell agents: last line `STATUS: DONE`. Old orphaned agents: `master.py archive --orphaned-before <date>`.

### Upgrade from 9.0.0
Copy the new `tools/session-master/` (9.2.0 adds `code-search.py`; 9.1.0 adds `session-stats.py`, `doc-search.py`, `context-cap-hook.py`, `VERSION`), `VERSION`, `templates/brief-template.md`
and the new example files. Nothing is required: state files, config and hooks stay valid. Opt in to the context cap by merging
`settings.context-cap.example.json`. `STATUS: PARTIAL ...` is recognised as a final status.

## Session start (paste into the start skill / handover instructions)
- `python3 -I tools/session-master/master.py claim <this session's name>` (name: ListAgents "This session is ..."), then `inbox`/`ack`,
  `procs` + `proc-wait` in the background, then message the busy older sessions that you are master (rules above).
- `master.py claim` also prints the token statistics lines (`stats`); `master.py version` shows the kit version.
- `master.py t-list` (open tasks) and `q-list` (open questions); `todo-open.py` for the user's TODO file; `master.py start-load` = what the start costs.
- `master.py status-all` (one line per running agent); `HANDOVER STALE` in claim/procs = rewrite the handover.
- Read `docs/hard-rules.md` whole. Brief every agent with `master.py brief JOB` (from `templates/brief-template.md`), then edit it; check `Hard rules read:` in its status file.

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
  Tested for real on Windows 11 (ARM VM, Python 3.12.8): `python tests\test-kit-windows.py KIT_FOLDER --real` and `python tests\test-kit-features.py KIT_FOLDER` = ALL PASS.
  (9.0.0 fix found there: a state folder that does not exist yet made `caffeine` fail; JSON writes now create it.)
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
