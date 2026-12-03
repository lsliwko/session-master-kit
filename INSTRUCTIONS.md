# Session-master kit v6: many Claude Code sessions, one master, sub-agents that follow the rules, fewer tokens

**Why:** long sessions get expensive. Start a NEW session whenever context gets big (~200k tokens), but leave the old one open until its
background agents finish. Without rules, two sessions then act at once: duplicated work, clashing builds, two rewrites of the handover,
lost reports. This kit makes the newest session the **master** and turns older ones into "finish your own work, report, go idle".

**v5 (2026-12-02)** adds small tools that remove recurring manual work: an **after-demo queue** (`master.py after-demo "cmd"`: one detached
watcher runs queued commands when the open demo/process is gone), an **open-questions file** (`docs/open-questions.md` + `q-add/q-list/q-asked/q-answer`),
**briefs from a script** (`master.py brief JOB`), and a **build-staleness check** (`tools/session-master/build-stale.py`, pattern below).
See "v5: tools".

**v3 (2026-12-02)** adds token savings that keep decision quality: model tiering, one owner agent per job while its loop lasts,
numbers before pictures, short HOW TOs, a fixed 6-line report and a token ledger (`agent-done --tokens`, `tokens`). See "v3: tokens".

**v2 (2026-12-02)** adds correctness of delegated work: a hard-rules file every agent must read (hook-enforced), a brief template
with verbatim user words, acceptance commands and JUDGEMENT CALLS, master re-checks, a reviewer agent for risky jobs and an optional
install gate. Why: sub-agents sometimes missed absolute rules buried in long docs, and checks passed while the result was still wrong.

Tested with Claude Code on macOS (IntelliJ plugin + CLI), 2026-12-01/02. Needs python3, zsh, ps, lsof. Cross-session messages need Claude
Code's `ListAgents` / `SendMessage` (sessions on the same machine).

**Terms from the first project:** the kit grew out of a project whose work items were image "boards" addressed by x,y coordinates. `--board` (in `q-add` and `brief`) is simply an optional label for the work area a question or job is about, and `--where` its location; use them for any named area (a module, a page, a file and line) or leave them out. In the `busy` rules, `"game": true` marks a real running app the user is looking at, as opposed to a script that launches one.

## Install into a project
1. Copy `tools/session-master/` into the project (`master.py`, `session-procs.sh`, `agent-brief-hook.py`, `write-gate-hook.py`) and
   `templates/` (copy `templates/hard-rules.md` to `docs/hard-rules.md` and fill it in; keep `brief-template.md` where briefs can find it,
   e.g. `templates/` or `tools/session-master/`).
2. Optional config `.claude/session-master.json` (copy `session-master.example.json`):
   - `protected_files`: files only the master writes (default `docs/handover.md`).
   - `master_only_commands`: regexes of Bash commands only the master may run (builds into the shared output folder, demos, deploys).
   - `private_marker`: text that makes such a command OK for anyone (e.g. `BUILD_DIR=` = the session's own output folder).
   - `hard_rules_file`: text every agent brief must contain (default `docs/hard-rules.md`); `brief_hook_exempt_types`: read-only agent
     types that need no brief rules.
   - `tooling` (v5): `busy` = rules for "a demo is open": `{"exe": "java|node|...", "regex": "...", "arg": N?, "game": true?}` (`exe` = basename of the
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
| `agent-done AGENT --tokens N --model M --kind K` / `tokens [--days D]` | master | v3 token ledger (`token-ledger.jsonl` in the state dir): per kind/model totals and the biggest agents |
| `procs [--all]` | master | RUNNING / DONE / ORPHANED (owner session died first) / QUIET (status file > 1 h old), log tails |
| `proc-wait [PID ...]` | master | blocks until a registered process ends or an agent's session dies; run it with Bash `run_in_background` so the harness wakes the master |
| `after-demo [--pid N] [--from NAME] "COMMAND"` | master | queue a command that runs when the open demo (a process matching the config `tooling.busy` rules) is gone for 2 polls, or when PID N ends; queue order kept; ONE detached watcher (registered with `proc-add`, no time limit, ends when the queue is empty; log `after-demo.log` in the state dir). Matching is done in Python on parsed `ps` output, never with a `pgrep -f` pattern inside a shell command line (the waiting shell matches itself: deadlock) |
| `after-demo-list` / `after-demo-clear` / `demo-open [--any]` | master | show the queue + watcher / empty it / exit 0 when a `game: true` busy rule matches (`--any`: any busy rule) |
| `q-add [--board B --where "x,y" --title T --asked D] "QUESTION"`, `q-list [--all\|--full]`, `q-asked N`, `q-answer N "ANSWER" [--date D]` | master | `docs/open-questions.md`: numbered entries (asked / last asked, board, where = coordinates, question, status), Open + Answered sections. `q-list` ends with `ASK NEXT` = least recently asked; re-ask it after every closed demo, `q-asked N`; when answered `q-answer` moves it to Answered |
| `brief JOB [--model M] [--board B]` | master | prints the brief template filled: hard-rules line, status file, own-cache path, earlier status files of the job/board, pitfalls from config, 6-line report; the master then fills in the user's words, goal, checks, out of scope |
| `hook` | settings.json | blocks non-masters from writing protected files and from master-only commands; fails open when no master is alive |

`tools/session-master/session-procs.sh SESSION_PID [JOB ...]`: child processes of a session (minus its MCP servers) and detached processes
(parent 1) of the project; exit 0 = nothing left. SESSION_PID = the `claude` process (in a session's own Bash: `$PPID`; in a cross-session
message: the number in `/tmp/cc-socks/<PID>.sock`). It skips its own process chain, so a session can check itself.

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
  (2) `session-procs.sh $PPID` exits 0 (registered DETACHED processes are allowed: the master owns them), (3) its summary with EVERY open
  user question went to the master (post + SendMessage), (4) nothing waits for a user answer. After that it never asks the user anything.
  Closing a busy tab did NOT stop the session in the IntelliJ plugin (tested), but the user waits for this line anyway.
- **Closing old sessions (master):** after the summary AND an idle notice: `session-procs.sh <PID>` exit 0 -> archive the session
  (session-manager `archive_session`; it marks only, the process stays idle at no token cost). Anything left -> wait or ask; never kill
  another session's work.
- **Master change while old sessions are busy:** before the user opens the next session, the master writes every received summary and open
  question into the handover; a replaced master forwards late messages to the new one and registers its still-running agents.
- **Quiet sessions:** an agent's status file not updated for > 1 h (`procs` shows QUIET) -> ask its owner session.

## v2: correctness of delegated work (paste and adapt into AGENTS.md / CLAUDE.md)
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

## v3: tokens (paste and adapt into AGENTS.md / CLAUDE.md)
Measured in the first project: 10 agents in one morning = 1.7M tokens, ~170k each, mostly re-reading long docs and looking at pictures.
- **Model tiering:** master + design / user-correction / judgement agents on the top model; reviewers, check runs, translations, demo
  scripts, doc work and mechanical batches on `sonnet` (`haiku` for pure scripted runs). The reviewer only checks evidence, so quality holds.
- **One owner agent per job** while the user's feedback loop on it lasts: corrections go to that agent by SendMessage while its history
  is < ~150k tokens; above that, orphaned, or a different job -> fresh agent from the status file. (Five fresh agents on one board = five
  times the doc reading.)
- **Batch user messages, debounced per group (v4):** when a user message arrives that will be forwarded to an agent (or acted on), wait 20 s; every further RELATED message (same agent/job/topic) RESETS that group's 20 s timer; when 20 s pass with no new related message, send the whole group as ONE message. Each group has its own timer (an unrelated message starts its own group and never delays or resets another group). Urgent stop/cancel messages go out at once.
- **Numbers first:** automatic checks before looking; look only at flagged parts.
- **Short HOW TOs:** a short rule list at the top of each topic doc, details below (verify nothing was lost with a line-presence check
  against git HEAD); briefs: "read the HOW TO section, grep the details for your topic".
- **6-line reports** (DONE / CHECKS / JUDGEMENT CALLS / RULES / QUESTIONS / COST): reports stay in the master's context for good.
- **Token ledger:** record every finished agent (`agent-done --tokens`), look at `master.py tokens` weekly and tune where it is big.

## v5: tools (2026-12-02)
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

## Session start (paste into the start skill / handover instructions)
- `python3 -I tools/session-master/master.py claim <this session's name>` (name: ListAgents "This session is ..."), then `inbox`/`ack`,
  `procs` + `proc-wait` in the background, then message the busy older sessions that you are master (rules above).
- Read `docs/hard-rules.md` whole. Brief every agent from `templates/brief-template.md`; check `Hard rules read:` in its status file.

## Known limits
- Rules are followed by the models; the hook enforces only protected files (by Edit/Write path or a write-looking Bash command mentioning
  them) and master-only commands. An unusual write command can slip through.
- Sessions are identified by their `claude` process PID; election picks the youngest `claude` process whose working folder is in the
  project, including one-off sessions.
- Archiving does not end a process; the user closes tabs.
- Hooks in `.claude/settings.json` may only take effect in sessions started after the change; tell running sessions/agents by message.
- The brief hook checks only that the rules file is NAMED in the brief; the status-file line and the master's re-check catch agents that
  skip reading it. The write gate matches path fragments and common write commands; an unusual write can slip through.


## Caffeine (v6)
The master keeps the Mac awake while work is going on: `master.py caffeine [MINUTES|stop|status]` starts ONE detached
`caffeinate -dimsu -t` (macOS only, no-op elsewhere; state in the kit's state dir `caffeine.json`). Every action command
(claim, agent-add, proc-add, after-demo, brief, proc-wait, post) renews it to one hour from now, so the Mac stays awake for an hour
after the last action and then may sleep again. `MASTER_NO_CAFFEINE=1` turns the auto-renew off (tests).
Agents running hidden test windows also keep the display awake for the length of one run (`caffeinate -d -u -t SECONDS`): a sleeping
display makes window creation fail on macOS.
