#!/usr/bin/env python3
"""Provider-neutral master session lock for supported AI coding assistants in one project (see INSTRUCTIONS.md of the session-master kit).

Session identity uses available provider host/session metadata; never substitute a short-lived CLI or helper PID.
Install (10.0.0): this folder is <project>/session-master-kit/ (master.py, tools, templates/, plugins/, session-master-config.json);
`master.py install PROJECT` copies it there, `master.py migrate` moves an older tools/session-master/ (or a fork) into it.
Project: the folder above <project>/session-master-kit/; other locations: $SESSION_MASTER_PROJECT_DIR and provider-specific compatibility aliases, else the nearest folder with .git/.claude.
State dir: $SESSION_MASTER_DIR (provider-specific compatibility aliases are also accepted), else config "state_dir", else ~/.cache/claude-master/<project folder name>/, or <name>-<hash>/ when another project of that name owns the first one ( lock, inbox, procs registry).
Project config (optional): session-master-kit/session-master-config.json (older location .claude/session-master-config.json is read too; the
kit-folder file wins per key), see INSTRUCTIONS.md.

  python3 -I session-master-kit/master.py claim NAME   # become master and show unhandled answers
  python3 -I session-master-kit/master.py status       # who is master, alive?, older sessions
  python3 -I session-master-kit/master.py who [--me NAME]  # live master name; no live master -> youngest repo session elected (--me: claim if it is me)
  python3 -I session-master-kit/master.py projects     # local registry, including home
  python3 -I session-master-kit/master.py am-i         # exit 0 = this session is master (or no live master)
  python3 -I session-master-kit/master.py hook         # PreToolUse hook (.claude/settings.json): blocks master-only actions
  python3 -I session-master-kit/master.py post --from NAME "TEXT"   # durable copy of a report/question for the master; prints master name
  python3 -I session-master-kit/master.py inbox        # master: unread posts (numbered); survives master crashes/changes
  python3 -I session-master-kit/master.py ack N        # master: mark inbox posts up to N as read
  python3 -I session-master-kit/master.py proc-add --from NAME PID "WHAT IT DOES" [--log FILE] [--status FILE]
                                                 # register a long-running process (registry procs.json in the state dir)
  python3 -I session-master-kit/master.py agent-add --from NAME AGENT "WHAT IT DOES" --status FILE [--task N[,N]] [--est DURATION] [--work-dir DIR | --no-work-dir]   # register a sub-agent (--est: estimate for the linked tasks that have none)
  python3 -I session-master-kit/master.py agent-message send JOB "TEXT" | list [JOB] | forward N | forwarded N | failed N "REASON"
                                                 # (10.2.0: --task links it to tasks T<n>; its tokens go to them at agent-done)
  python3 -I session-master-kit/master.py index-use [JOB] [--json]   # search and whole-file read counts from agent transcripts
  python3 -I session-master-kit/master.py agent-run JOB BRIEF_FILE [--provider P] [--model M] [--effort LEVEL] [--root DIR]
  python3 -I session-master-kit/master.py agent-done AGENT [--tokens N --model M --kind K] [--task N[,N]] [--seconds S | --duration-ms MS] [--result good|fixed|partial|bad] [--rework N] [--note TEXT]
                                                 [--files F --plus P --minus M --assets A]   # finished (+ token ledger line;
                                                 # 10.2.0: + "tokens" events (tokens, time, model id) of the linked tasks, split evenly)
  python3 -I session-master-kit/master.py models [--kind K] [--json]   # agent results by provider, model and kind, with medians and recent notes
  python3 -I session-master-kit/master.py tokens [--days D]   # token ledger: per kind/model totals, biggest agents (10.2.0: + per task)
  python3 -I session-master-kit/master.py procs [--all] # registered processes + agents: owner, state, what, log tail
  python3 -I session-master-kit/master.py proc-wait [PID ...]  # blocks until one (default: any registered live) process ends; run with
                                                 # Bash run_in_background AND timeout 7200000 (max; the default background limit is 30 min)
                                                 # -> the harness wakes the session when it ends; after a stop by a signal: start it again (9.9.0)

python3 -I session-master-kit/master.py after-demo [--pid N] [--from NAME] "COMMAND"   # queue: runs when the open demo/process (TOOLING busy rules) is gone, or PID N ends
                                               # (9.3.0: the watcher runs DETACHED, own log; a COMMAND starting with "-" is refused)
python3 -I session-master-kit/master.py after-demo-list | after-demo-clear | demo-open [--any]
python3 -I session-master-kit/master.py q-add --title T [--topic LABEL] [--approval] [--picture PATH ...] [--board B] [--where "x,y"] [--asked D] [--default a|TEXT] [--supersedes N] "QUESTION"   # docs/open-questions.md; 9.9.0: label EVERY text option "(a) ... (b) ..."; --supersedes N closes Q N as superseded
python3 -I session-master-kit/master.py q-picture N PATH [PATH ...]  # attach pictures to an open question without sending a notification
python3 -I session-master-kit/master.py q-edit N [--title T] [--default D] [--project NAME] [--text "QUESTION"] [--picture PATH ...] [--add-picture PATH ...]  # edit supplied fields of an open question; --picture replaces its pictures, --add-picture adds; both count as new in this round
python3 -I session-master-kit/master.py q-list [--all|--master] [--full] | q-asked N | q-answer N "ANSWER" [--date D] | q-done N [REASON]  # REASON is stored as "Closed by the master: REASON"
                                               # q-list shows unhandled answers; an answer entered by the master is marked handled
python3 -I session-master-kit/master.py q-ask [--project NAME] [--topic LABEL] "QUESTION"  # start a question from the author
python3 -I session-master-kit/master.py q-review N approve A|B|C [--note TEXT] | q-review N redo --note TEXT
python3 -I session-master-kit/master.py q-handled N[,N] [NOTE]   # acknowledge answers after acting on them
python3 -I session-master-kit/master.py q-topic N LABEL | q-export N [--auto on|off]  # set the topic (empty clears it), export once, or turn automatic export on or off
python3 -I session-master-kit/master.py q-reply N [--project NAME] [--ask [--default a|TEXT]] [--picture PATH ...] "RESPONSE"  # --ask waits for the author's answer; --picture names pictures new in this round
python3 -I session-master-kit/master.py q-reopen N [--default a|TEXT] [--picture PATH ...] ["MORE DETAILS?"]  # ask the author again on the same number; --picture names pictures new in this round
python3 -I session-master-kit/master.py q-read N [--undo]  # mark the latest master message read or unread
python3 -I session-master-kit/master.py q-show N | t-show N | q-history N | t-history N | t-reopen N | t-trace N [--md|--json] | ledger-stats | ledger-import   # 9.9.0: append-only ledger (docs/ledger.jsonl) is the source of truth; the .md files are views
python3 -I session-master-kit/master.py t-add --title T [--source S] [--only-provider P] [--after "T271, version 11.5.0"] "TASK"
python3 -I session-master-kit/master.py t-list [--all] [--full | --flat] [--paused] [--only-provider P] | t-status N "doing: ..." | t-done N "RESULT" [--date D]
python3 -I session-master-kit/master.py t-amend N "EXTRA INSTRUCTIONS"   # append to an open or paused task that is not started (original text kept); use it instead of a second t-add
python3 -I session-master-kit/master.py t-pause N [REASON] | t-resume N | t-pause --project NAME [REASON] | t-resume --project NAME   # PAUSED task state: stays open, skipped by the task loop
python3 -I session-master-kit/master.py t-block N --on "Q416,T271,version 11.5.0" [NOTE]   # waits for each dependency; t-resume N ends the wait by hand
python3 -I session-master-kit/master.py t-prerelease N [NOTE] | t-postrelease N [NOTE] | t-release [--project NAME | --all-projects] [--dry-run] [N[,N...]] [NOTE]   # Close pre-release tasks and reopen post-release tasks in the current project by default. --dry-run previews both actions.
python3 -I session-master-kit/master.py t-list|q-list|t-pause|t-resume ... --unassigned | t-project N[,N] NAME | q-project N[,N] NAME | t-project|q-project --unassigned NAME   # 10.10.0: entries without a project label
python3 -I session-master-kit/master.py t-tokens N[,N] TOKENS [--seconds S] [--model M] [--agent A] [--kind K] [--note TEXT]   # 10.2.0: tokens + time
                                               # spent on a task (manual entry; split evenly over several tasks); t-list/t-history/ledger-stats/tokens show them
python3 -I session-master-kit/master.py t-set N --category C | t-set N --only-provider P|none | t-set N --after DEPENDENCIES|none | t-provider-check --provider P N[,N] | t-redo N --reason R [--note T] | t-spend N --usd X [--provider P] [--requests R] [--redos K]
python3 -I session-master-kit/master.py t-wait N start|end [--reason question|demo|review|other] | t-link N [--q N[,N]] [--demo ID] [--review PATH]
python3 -I session-master-kit/master.py t-size N [--files F] [--plus P] [--minus M] [--assets A] | t-check N [--run R] [--passed P] [--failed F] [--recheck yes|no]
python3 -I session-master-kit/master.py q-cost N [--tokens T] [--usd X] | q-rule N --doc PATH   # 10.2.0: ledger fields (views: "- Ledger:" line when present)
                                               # also: t-add --category C --batch ID; t-done --outcome O [--superseded-by N] [--duplicate-of N];
                                               # t-reopen N --reason R; q-add --task N[,N] --agent JOB --session NAME --model ID --source S --category C --blocks N
                                               # --batch ID; q-asked N --reason TEXT; q-answer N TEXT --type default-ok|option|free-text|superseded
python3 -I session-master-kit/master.py report [--daily|--weekly|--monthly|--days D] [--by task|category|kind|model|kit|activity|tool|file|questions|estimates] [--metric tokens|time|usd] [--top N] [--md]
                                               # 10.2.0: what consumes tokens / time / spend; trend vs the previous D days; --md writes a file
python3 -I session-master-kit/master.py brief JOB [--provider P] [--model M] [--effort LEVEL] [--context-limit TOKENS] [--model-reason TEXT] [--fable-reason TEXT] [--board B] [--from OWNER] [--no-register] [--continues JOB2[,JOB3]] [--task N[,N]] [--register-only | --write FILE] [--work-dir DIR | --no-work-dir] [--kind K[,K]] [--copy [SOURCE] | --no-copy]   # Takes an open task number or creates a task for a new job label. Use the resulting tN-prefixed name for agent commands. Without --provider, recommend by kind and cached quota. --write FILE writes the skeleton to FILE (never overwrites). --kind: the agent reads only the hard rules of these kinds
                                               # --copy: prepare or reuse the job's copy; SOURCE defaults to copies.source or the project. Config brief.auto_copy_kinds enables copies by kind with brief.auto_copy_max_bytes (default 2 GiB). --no-copy skips the automatic copy.
python3 -I session-master-kit/master.py brief JOB --continue [--model M] [--effort LEVEL] [--context-limit TOKENS] [--model-reason TEXT] [--provider P] [--kind K[,K]] [--from OWNER] [--task N[,N]] [--write FILE] [--no-register]   # the short brief of the agent that continues JOB after `STATUS: HANDOFF` (same status file, work folder, copy, tasks)
python3 -I session-master-kit/master.py rules [--kind K[,K]] [--list]   # the hard rules for these kinds of job, word for word (tag `[for: art, board]` on a
                                               # rule or heading; kinds = task_categories); --list: one line per rule with its kinds
python3 -I session-master-kit/master.py brief-check JOB [--file FILE]   # exit 1 for <placeholders>; warn about missing copies and Git blocked for agents
python3 -I session-master-kit/master.py brief-launch JOB [--file FILE] [--provider P]   # run brief-check, register a ready brief, print Agent input
python3 -I session-master-kit/master.py keep-list [--names]   # 9.6.0: jobs no cleanup may delete (named in an OPEN question; status says NOT installed / ready to install / waiting)
python3 -I session-master-kit/master.py close-status --all "REASON" [--min-hours 24] [--dry]   # 9.7.0: close every --list row quiet that long
python3 -I session-master-kit/master.py close-status JOB "REASON" | close-status --list   # append a dated line + STATUS: DONE (claim/status-all --full show candidates)
python3 -I session-master-kit/master.py q-note N[,N] | q-note N --picture PATH [--picture PATH ...]   # print demo turn-log text or attach pictures to one open question
python3 -I session-master-kit/master.py code-agents [FILE ...]   # 9.6.0: RUNNING agents whose status/brief names FILE (build-stale.py prints WAIT for them)
python3 -I session-master-kit/master.py status-all [--full]   # agents that need attention, blocked tasks, unhandled answers and counts of finished and unregistered reports
                                               # --full shows individual unregistered reports, handoffs and manual close suggestions
python3 -I session-master-kit/master.py archive AGENT... | archive --orphaned-before YYYY-MM-DD   # hide old/orphaned agents (kept; procs --all shows them)
python3 -I session-master-kit/master.py start-load [--agents] [--days N]    # 9.7.0: chars / ~tokens of every file loaded at session start (CLAUDE.md chain, handover, hard rules, skills, memory index) + total
python3 -I session-master-kit/master.py handover-age # minutes since the handover changed + files changed after it (HANDOVER STALE)
python3 -I session-master-kit/master.py handover-refresh [--preview] # generate Running, Waiting and Next from current project state
python3 -I session-master-kit/master.py ci-timings-import JOBS.json [JOBS.json ...] # add exported CI job durations to the dashboard
python3 -I session-master-kit/master.py archive-state [--older-than DAYS] [--dry-run] [--only inbox,ledger,stats,procs,files]   # master-only: move old closed records into archive/
python3 -I session-master-kit/master.py agent-hook   # PostToolUse hook on the Agent tool: auto agent-add (fails open)
python3 -I session-master-kit/master.py stop-hook    # Stop hook: question to the user without a Q<n> -> reminder (fails open)
python3 -I session-master-kit/master.py prompt-hook  # 10.1.0: UserPromptSubmit hook: plugin on_prompt texts -> additionalContext (fails open)
python3 -I session-master-kit/master.py post-hook    # 10.1.0: PostToolUse hook: plugin on_post_tool + large-output nudge + optional auto-reindex (fails open)
python3 -I session-master-kit/master.py session-hook | event-hook   # 10.1.0: SessionStart hook / observe-only lifecycle events (PreCompact, PostCompact, SessionEnd ...) for plugins and compaction (fail open)
python3 -I session-master-kit/master.py lock-files JOB PATH... [--session ID] | unlock-files JOB [PATH...] | file-locks   # 10.5.0: advisory file claims between agents; agent-done releases them
python3 -I session-master-kit/master.py fence   # 10.5.0: the current fencing token of the master lock
python3 -I session-master-kit/master.py caffeine [MINUTES|stop|status]   # keep-awake process of the master (one per project)
python3 -I session-master-kit/master.py dashboard [--port N] [--json]   # 10.5.0: web dashboard server; --json prints one snapshot and ends
python3 -I session-master-kit/master.py after-demo-watch   # internal: the detached watcher that after-demo starts
python3 -I session-master-kit/master.py version     # kit version (VERSION file; 9.3.0)
python3 -I session-master-kit/master.py help [CMD]  # focused usage for one subcommand (avoids reading master.py)
python3 -I session-master-kit/master.py plugin-api  # concise Plugin API cheat sheet (events, api.* methods, hooks)
python3 -I session-master-kit/master.py stats [show|record|backfill|summary [--days N]|brief|agent-tokens AGENT]   # 9.1.0: token statistics of sessions + agents (session-stats.py); no args = record + 3-line summary; `claim` and `agent-done` run it automatically
python3 -I session-master-kit/master.py push-record HASH | push-check [--limit N]   # 10.10.0: daily push counter (ledger events; config push_limit_per_day, default 3, 0 = off); push-check exits 1 when the next push would exceed the limit
python3 -I session-master-kit/master.py context-tune [--json] [--dry-run] [--ledger FILE] [--apply MODEL] [--apply-claude [--settings FILE]]   # 10.9.0: per-model
                                               # master context limits from the session statistics incl. the restart cost (formula:
                                               # context_tuning.py; opt-in "context_tuning" for the hooks); --apply-claude writes Claude
                                               # Code's per-model autoCompactWindow; --apply MODEL makes the recommendation active; `--history [N] [--model M]` prints the trend
python3 -I session-master-kit/master.py compact-ready [--json] [--transcript FILE]   # 10.10.0: READY / DEFERRED + reasons (running agents or processes,
                                               # unread inbox, stale handover, git merge in progress, recent activity) for the hard-limit compaction
python3 -I session-master-kit/master.py copy JOB [--source DIR] [--dest DIR] | copies [--overlap]   # 10.10.0: own local copy per agent (any
                                               # folder, no git; registry <state>/copies.json; config "copies": source, dir, test, ignore,
                                               # keep_both); --overlap: files changed in more than one open copy
python3 -I session-master-kit/master.py copy-refresh JOB [--target DIR] [--keep-both] [--write-markers]
                                               # brings the newer state of the target into an open copy and makes it the copy's base;
                                               # conflicts are listed and nothing is written, unless --write-markers
python3 -I session-master-kit/master.py merge-copies JOB... [--target DIR] [--test CMD | --no-test] [--test-end] [--dry-run] [--force] [--keep-both] [--verbose]
                                               # 10.10.0: each copy's changes -> three-way merge into the target, in order (no git);
                                               # tests after each; stops at the first conflict/failure; rerun = resume; no commit
python3 -I session-master-kit/master.py sweep-work [--dry-run] [--grace-hours H]
                                               # removes work folders and project copies of finished agents (also at agent-done and once per
                                               # interval by the master's task loop); --dry-run lists every folder with size and reason;
                                               # config "work_sweep": enabled, interval_hours (24), grace_hours (24); master-only unless --dry-run
python3 -I session-master-kit/master.py results [JOB] [--run N]     # list saved job results and dated runs, or show one run
python3 -I session-master-kit/master.py recurring [list] | recurring dry-run [ID] | recurring run ID
                                               # opt-in recurring tasks of the task loop (config task_loop.recurring: id, every_hours or window, text, project,
                                               # priority, kind, ask_providers, mode, or presets "kit-enhancements", "question-review"): list = last and next run; dry-run = what would be
                                               # added; run = add the task now (master-only). Preset "question-review" posts one inbox nudge
                                               # (open questions older than 24 h: close answered or obsolete ones with q-done N "reason")
python3 -I session-master-kit/master.py maintenance [--dry-run] [--part NAME[,NAME]]
                                               # runs the maintenance parts now (hooks, archive including status closure, logs, temp, stale, health); the master's task loop
                                               # runs them once per interval; --dry-run lists what would be done and changes nothing;
                                               # config "maintenance": enabled, interval_hours (24), parts, limits; master-only unless --dry-run
python3 -I session-master-kit/master.py heavy run [--what TEXT] [--minutes N] [--quiet] [--wait SECONDS | --no-wait] -- COMMAND...
                                               # runs a long test or benchmark in a machine-wide slot shared with the sessions of all projects:
                                               # waits for its turn (first come first served), passes the exit code on, 75 = not free in time;
                                               # one argument = a shell command line; --quiet: alone, and no agent starts of other projects
python3 -I session-master-kit/master.py heavy start --what TEXT [--minutes N] [--quiet] [--wait SECONDS] | heavy end [ID] | heavy list [--json]
                                               # holds the slot for this session until `heavy end`; after twice its announced time (60 min) it may be taken
python3 -I session-master-kit/master.py machine [--json]   # live masters of all projects on this machine, their running agents and the heavy runs;
                                               # config "machine": max_heavy_runs (1), max_agents (0 = off), heavy_commands (regexes for the hook)
python3 -I session-master-kit/master.py helper status [--json] | helper ask [--backend auto|B] [--model M] [--timeout S] [--system TEXT] [--json] PROMPT|- | helper index [--docs] [--code] [--limit N]
                                               # 10.10.0: optional local helper LLM (Ollama-compatible, "helper_llm", on when a backend is available):
                                               # status + latencies, one chat answer (auto uses cached quota), embedding cache for search reranking (helper_llm.py)
python3 -I session-master-kit/master.py platform-check   # v9: self-test of the OS helpers (locks, process table, keep-awake); exit 0 = OK
python3 -I session-master-kit/master.py plugins [--check]   # 9.10.0: loaded/failed/disabled plugins (session-master-kit/plugins/*.py); --check: exit 1 on any problem
python3 -I <kit checkout>/session-master-kit/master.py install PROJECT [--dry-run] [--prune]   # 10.0.0: install/upgrade into PROJECT/session-master-kit/ (keeps plugins/, briefs/, session-master-config.json); files that left the kit are listed, --prune moves them to .state/
                                               # the installed kit is tested (--no-self-test skips it); a failure puts the previous version back,
                                               # `install PROJECT --rollback` does so on request; exit 1 = failed, previous version back; 3 = incomplete
python3 -I session-master-kit/master.py migrate [--from DIR] [--update-settings] [--dry-run]   # 10.0.0: move an older install (tools/session-master/ or
                                               # a forked folder) here: plugins, briefs, config; thin forwarders at the old paths
Works on macOS, Linux and Windows (Python 3.8+, stdlib only); all OS differences are in platform_compat.py.
Agents finish by writing `STATUS: DONE` (or `STATUS: FAILED <why>`) as the LAST line of their status file: procs/proc-wait/status-all
then mark them done ("DONE (status file)") like agent-done. `STATUS: HANDOFF` = stopped at the context limit: neither done nor
failed, the job stays open for its successor (brief JOB --continue).

Master-only (v8): the protected files (default handover, questions file, tasks file) and master.py's q-/t- writes.
Master-only (blocked for other sessions while the master's process lives):
  - Edit/Write of docs/handover.md; Bash commands that write it (>, sed -i, open(...,'w'), write)
  - Bash commands matching "master_only_commands" of the project config (unless they contain "private_marker")
Fails open: no lock, dead master, unreadable lock or any hook error -> allowed.
"""
import glob
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time


def _kit_loader():
	"""Return kit_loader.py (module loader with the compiled-code cache) of this folder, run once per process."""
	mod = sys.modules.get("smk_kit_loader")
	if mod is None:
		path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kit_loader.py")
		mod = type(sys)("smk_kit_loader")
		mod.__file__ = path
		with open(path, encoding="utf-8") as f:
			exec(compile(f.read(), path, "exec"), mod.__dict__)
		sys.modules["smk_kit_loader"] = mod
	return mod


_KL = _kit_loader()
if __name__ == "__main__" and sys.argv[1:2] == ["t-release"]:
	_KL.CACHE_WRITES = False  # Dry runs and rejected selections leave a cold cache untouched.


def _include(name):
	"""T62: run the sibling source file <name>.py inside this module's own namespace (master.py is split into master_*.py parts)."""
	path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")
	doc = globals().get("__doc__")	# a part's own module docstring must not replace the help text
	exec(_KL.code(path), globals())
	globals()["__doc__"] = doc

# ======================================================================================================================
# OS DIFFERENCES: every difference between macOS, Linux and Windows lives in platform_compat.py (Python 3 stdlib only); master_lock.py
# re-exports its names (lock_ex / lock_try / lock_un, proc_rows / proc_row / ps / alive / proc_start_time / proc_cwd / is_detached /
# terminate, detach_kwargs / run_shell / keepawake_argv) for the plugin API.
# ======================================================================================================================
_include("master_lock")
_include("master_state")
_include("master_hooks")
_include("master_tooling")
_include("master_plugins")
def usage_text():
	"""Module help plus the commands of the loaded plugins."""
	try:
		load_plugins()
	except Exception:
		pass
	rows = ["python3 -I session-master-kit/master.py %s%s   # %s (plugin %s)" % (n, (" " + c["args"]) if c["args"] else "", c["help"] or "-",
	        c["rec"]["name"]) for n, c in sorted(_PLUGIN_CMDS.items())]
	return __doc__ + (("\nPlugin commands:\n" + "\n".join(rows) + "\n") if rows else "")
# ==== end plugins ====


# ==== short usage errors (9.8.0) ====
def _has_int(v):
	"""True when V parses as an integer."""
	try:
		int(v)
		return True
	except (TypeError, ValueError):
		return False


def _has_num(v):
	"""True when V parses as a number (int or float)."""
	try:
		float(v)
		return True
	except (TypeError, ValueError):
		return False


def item_number(v):
	"""Number of a question/task reference written `12`, `Q12` or `T12` (None when it is no such reference)."""
	t = str(v).lstrip("QqTt")
	return int(t) if t.isdigit() else None


def _opt_value_missing(a, name, check):
	"""True when option NAME is present in A without a value accepted by CHECK."""
	return name in a and (a.index(name) + 1 >= len(a) or not check(a[a.index(name) + 1]))


def _default_sender():
	"""T80: name of the live, verified master when THIS process is it (else None: `post` keeps requiring --from)."""
	try:
		lock = read_lock()
		if lock and lock.get("name") and owner_state(lock) == "alive" and lock.get("pid") == session_pid() and not _owner_mismatch(lock, session_pid()):
			return lock["name"]
	except Exception:
		pass
	return None


def _usage_missing(cmd, a):
	"""(usage line, what is missing) when the arguments of a subcommand are incomplete or wrong, else None."""
	if cmd == "claim":
		return ("claim NAME", "NAME") if len(a) != 1 or a[0].startswith("-") else None
	if cmd == "post":
		u = 'post --from NAME "TEXT"'
		if a[:1] != ["--from"]:
			return (u, "--from NAME")
		if len(a) < 2:
			return (u, "NAME")
		return (u, "TEXT") if len(a) < 3 else None
	if cmd == "proc-add":
		u = 'proc-add --from NAME PID "WHAT IT DOES" [--log FILE] [--status FILE]'
		for i, w in enumerate(("--from", "NAME", "PID", "WHAT IT DOES")):
			if len(a) <= i or (i == 0 and a[0] != "--from"):
				return (u, w)
		return (u, "PID must be a number, got " + a[2]) if not _has_int(a[2]) else None
	if cmd == "agent-add":
		u = 'agent-add --from NAME AGENT "WHAT IT DOES" --status FILE [--task N[,N]] [--est DURATION] [--work-dir DIR | --no-work-dir]'
		if a[:1] != ["--from"]:
			return (u, "--from NAME")
		for i, w in ((1, "NAME"), (2, "AGENT"), (3, "WHAT IT DOES")):
			if len(a) <= i:
				return (u, w)
		if len(a) < 5 or a[4] != "--status":
			return (u, "--status FILE")
		if len(a) < 6:
			return (u, "FILE after --status")
		if len(a) == 6:
			return None
		if a[6] == "--task":	# 10.2.0
			return (u, "N[,N] after --task") if len(a) == 7 else (None if len(a) == 8 else (u, "too many arguments (quote the text)"))
		return (u, "too many arguments (quote the text)")
	if cmd == "agent-done":
		return ("agent-done AGENT [--tokens N] [--model M] [--kind K] [--task N[,N]] [--seconds S | --duration-ms MS] [--result good|fixed|partial|bad] [--rework N] [--note TEXT]", "AGENT") if not a else None
	if cmd == "ack":
		return ("ack N", "N (a number)") if len(a) != 1 or not _has_int(a[0]) else None
	if cmd == "proc-wait":
		bad = [x for x in a if not _has_int(x)]
		return ("proc-wait [PID ...]", "PIDs must be numbers, got " + bad[0]) if bad else None
	if cmd == "caffeine":
		return ("caffeine [MINUTES|stop|status]", "MINUTES must be a number, got " + a[0]) if a and a[0] not in ("stop", "status") and not _has_num(a[0]) else None
	if cmd == "after-demo" and _opt_value_missing(a, "--pid", _has_int):
		return ('after-demo [--pid N] [--from NAME] "COMMAND"', "a numeric PID after --pid")
	if cmd == "tokens" and _opt_value_missing(a, "--days", _has_num):
		return ("tokens [--days D]", "a number after --days")
	if cmd == "close-status" and a[:1] == ["--all"] and _opt_value_missing(a, "--min-hours", _has_num):
		return ('close-status --all "REASON" [--min-hours H] [--dry]', "a number after --min-hours")
	if cmd == "q-ask" and not a:
		return ('q-ask [--project NAME] [--topic LABEL] "QUESTION"', "the question")
	if cmd in ("q-reply", "q-reopen") and (not a or not re.fullmatch(r"[Qq]?[1-9][0-9]*", a[0]) or (cmd == "q-reply" and len(a) < 2)):
		return (cmd + (' N [--project NAME] [--ask [--default a|TEXT]] [--picture PATH ...] "RESPONSE"' if cmd == "q-reply" else ' N [--default TEXT] [--picture PATH ...] ["DETAILS"]'), "question number or text")
	if cmd in ("q-asked", "q-answer", "q-done", "t-status", "t-done"):
		u = {"q-asked": "q-asked N", "q-answer": 'q-answer N "ANSWER" [--date YYYY-MM-DD]', "t-status": 't-status N "STATUS TEXT"',
		     "q-done": 'q-done N [REASON]',
		     "t-done": 't-done N "RESULT" [--date YYYY-MM-DD]'}[cmd]
		if not a or item_number(a[0]) is None:
			return (u, "N (a number, e.g. 12 or %s12)" % cmd[0].upper())
		return (u, "the text") if cmd not in ("q-asked", "q-done") and len(a) < 2 else None
	if cmd == "t-amend":
		return ('t-amend N "EXTRA INSTRUCTIONS"', "a task number and the text") if len(a) < 2 or item_number(a[0]) is None else None
	if cmd in ("t-show", "q-show"):
		return (cmd + " N", "N (a number, e.g. 12 or %s12)" % cmd[0].upper()) if len(a) != 1 or item_number(a[0]) is None else None
	if cmd == "q-picture" and (len(a) < 2 or not re.fullmatch(r"[Qq]?[0-9]+", a[0])):
		return ("q-picture N PATH [PATH ...]", "a question number and at least one picture path")
	if cmd in ("brief", "brief-check", "brief-launch"):
		options = {"brief": " [--provider P] [--model M] [--effort LEVEL] [--context-limit TOKENS] [--model-reason TEXT] [--fable-reason TEXT] [--board B] [--from OWNER] [--no-register] [--continues JOB2] [--task N[,N]] [--register-only | --write FILE] [--kind K[,K]] [--copy [SOURCE] | --no-copy] [--continue]",
		           "brief-check": " [--file FILE]", "brief-launch": " [--file FILE] [--provider P]"}
		return (cmd + " JOB" + options[cmd], "JOB") \
			if not a or a[0].startswith("-") else None
	if cmd == "archive":
		return ("archive JOB [JOB ...] [--keep-dir] | archive --orphaned-before DATE [--keep-dir]", "JOB") if not a else None
	return None


def usage_gate(cmd, args):
	"""Wrong or missing arguments: ONE usage line plus what is missing, exit 2 (not the whole module help)."""
	m = _usage_missing(cmd, list(args))
	if m:
		sys.stderr.write("usage: master.py %s\n  missing or wrong: %s (full help: master.py --help)\n" % m)
		sys.exit(2)
# ==== end short usage errors ====


def unknown_command_text(cmd):
	"""T80: one compact line (+ did-you-mean) instead of the whole help dump for an unknown command or wrong arguments."""
	import difflib
	try:
		load_plugins()
	except Exception:
		pass
	known = sorted(set(BUILTIN_COMMANDS) | set(_PLUGIN_CMDS) | {"help"})
	if cmd in known:
		return "master.py %s: missing or wrong arguments. Try: master.py help %s   (all commands: master.py --help)" % (cmd, cmd)
	close = difflib.get_close_matches(cmd, known, n=3, cutoff=0.6)
	return "master.py: unknown command '%s'.%s All commands: master.py --help" % (cmd, (" Did you mean: " + ", ".join(close) + "?") if close else "")


def help_command(topic=None):
	"""Print focused usage for TOPIC (one subcommand) without dumping full help or forcing agents to read master.py."""
	if not topic:
		print(usage_text())
		return 0
	t = topic.strip().lstrip("-")
	full = usage_text().splitlines()
	hits = []
	capture = False
	for line in full:
		if "master.py " in line and re.search(r"(?:master\.py\s+|\|\s+)" + re.escape(t) + r"(?:\b|\s|$)", line):
			hits.append(line)
			capture = True
		elif capture and (line.startswith(" " * 20) or line.startswith("\t")):
			hits.append(line)
		else:
			capture = False
	load_plugins()
	if t in _PLUGIN_CMDS:
		c = _PLUGIN_CMDS[t]
		line = f"python3 -I {KIT_REL}/master.py {t} {c['args']}   # {c['help']} (plugin {c['rec']['name']})"
		if line not in hits:	# usage_text() already lists the commands of loaded plugins
			hits.append(line)
	if not hits:
		print(f"no help entry for '{topic}'. Run `python3 -I {KIT_REL}/master.py --help` or `plugin-api`.")
		return 1
	print("\n".join(hits))
	return 0


def plugin_api_cheatsheet():
	"""Print a concise plugin API reference so agents never need to open the 245 KB master.py file."""
	print(f"""session-master-kit Plugin API {PLUGIN_API_VERSION} (place *.py with `def register(api):` in {KIT_REL}/plugins/)

Registration methods on `api`:
  api.command(name, func, help="", args="", min_args=0)     # CLI subcommand: func(args_list) -> int|None
  api.on(event, func)                                       # lifecycle callback: func(payload_ro)
  api.emit(event, payload=None, **fields)                   # fire custom event plugin.<name>.<event>
  api.hook_check(func)                                      # PreToolUse: func(tool, tool_input, data) -> ("deny"|"allow", reason) | None
  api.on_prompt(func)                                       # UserPromptSubmit: func(prompt, data) -> str | None
  api.on_post_tool(func)                                    # PostToolUse (observe): func(tool, tool_input, data)
  api.on_claim(func) / api.on_status(func)                  # 1-line summary printed on claim / status / status-all
  api.brief_pitfalls(func)                                  # func(job, model, board) -> str | list[str] added to brief
  api.config(default=None)                                  # plugin config block from session-master-config.json -> plugins.<name>
  api.state_dir / api.sqlite(filename="state.db")         # isolated state folder / sqlite3 connection
  api.project_dir / api.kit_dir / api.state_root            # paths

Kit events (PLUGIN_EVENTS):
  {", ".join(PLUGIN_EVENTS)}

CLI inspection:
  python3 -I {KIT_REL}/master.py plugins [--check]
  python3 -I {KIT_REL}/master.py help <subcommand>""")
	return 0



# ==== lazy-loaded submodules (reporting.py, ledger.py, installer.py) ====
_SUBMODS = {}
_SUBMOD_EXPORTS = {
	'METRIC_NOTE': 'reporting',
	'REPORT_SECTIONS': 'reporting',
	'REPORT_TITLES': 'reporting',
	'_STATS_MOD': 'reporting',
	'_classify': 'reporting',
	'_fmt_val': 'reporting',
	'_jsonl': 'reporting',
	'_trend': 'reporting',
	'_utc_epoch': 'reporting',
	'report': 'reporting',
	'report_data': 'reporting',
	'infer_category': 'reporting',
	'ANSWER_TYPES': 'ledger',
	'BATCH_SECONDS': 'ledger',
	'KIND_ALIASES': 'ledger',
	'LEDGER_FIELD_CMDS': 'ledger',
	'Q_CATEGORIES': 'ledger',
	'Q_HEAD': 'ledger',
	'Q_PROV_FIELDS': 'ledger',
	'Q_SOURCES': 'ledger',
	'REWORK_REASONS': 'ledger',
	'T_CATEGORIES': 'ledger',
	'T_HEAD': 'ledger',
	'T_OUTCOMES': 'ledger',
	'WAIT_REASONS': 'ledger',
	'_INT': 'ledger',
	'_LEDGER_WARNED': 'ledger',
	'_QIDS': 'ledger',
	'_USD': 'ledger',
	'_YN': 'ledger',
	'_bad_value': 'ledger',
	'_field_date': 'ledger',
	'_insert_after_status': 'ledger',
	'_legacy_q_load': 'ledger',
	'_legacy_t_load': 'ledger',
	'_num': 'ledger',
	'_q_block': 'ledger',
	'_qt_paths': 'ledger',
	'_raw_open_form': 'ledger',
	'_sha_file': 'ledger',
	'_t_block': 'ledger',
	'_view_head': 'ledger',
	'_views_file': 'ledger',
	'answer_type': 'ledger',
	'fmt_dur': 'ledger',
	'fmt_tokens': 'ledger',
	'kind_category': 'ledger',
	'ledger_events': 'ledger',
	'ledger_path': 'ledger',
	'ledger_replay': 'ledger',
	'master_only_write': 'ledger',
	'q_asked_dates': 'ledger',
	'q_created_text': 'ledger',
	'q_facts': 'ledger',
	'q_facts_text': 'ledger',
	'q_find': 'ledger',
	'q_path': 'ledger',
	'q_provenance': 'ledger',
	'q_save': 'ledger',
	'q_title': 'ledger',
	'q_unlabelled_default': 'ledger',
	'span_text': 'ledger',
	't_find': 'ledger',
	't_path': 'ledger',
	't_save': 'ledger',
	'task_facts': 'ledger',
	'task_facts_text': 'ledger',
	'task_spans': 'ledger',
	'task_token_lines': 'ledger',
	'task_token_rows': 'ledger',
	'task_token_summary': 'ledger',
	'merge_intervals': 'ledger',
	'active_seconds': 'ledger',
	'task_wait_seconds': 'ledger',
	'tokens_note': 'ledger',
	'ts_now': 'ledger',
	'view_check': 'ledger',
	'write_view': 'ledger',
	'FORWARDER_MARK': 'installer',
	'_NOT_PAYLOAD': 'installer',
	'_PROJECT_OWNED': 'installer',
	'_atomic_write': 'installer',
	'_read_text': 'installer',
	'_same_file': 'installer',
	'_settings_files': 'installer',
	'forwarder_text': 'installer',
	'is_forwarder': 'installer',
	'kit_payload': 'installer',
}


class _SelfProxy:
	"""Stand-in for the master module handed to lazily loaded submodules; reads and writes this module's globals."""
	def __getattr__(self, name):
		"""Look the name up in this module's globals, then in the lazy exports."""
		g = globals()
		if name in g:
			return g[name]
		return __getattr__(name)

	def __setattr__(self, name, value):
		"""Store the value as a global of the master module."""
		globals()[name] = value


_SELF_PROXY = _SelfProxy()


def _submod(name):
	"""Load (once) and return the submodule NAME (reporting, ledger, installer, ...), bound to this module as M."""
	mod = _SUBMODS.get(name)
	if mod is None:
		import importlib.util
		_prev = sys.dont_write_bytecode
		sys.dont_write_bytecode = True
		try:
			spec = _KL.spec("session_master_" + name, os.path.join(KIT_DIR, name + ".py"))
			mod = importlib.util.module_from_spec(spec)
			mod.M = sys.modules.get(__name__) or _SELF_PROXY
			spec.loader.exec_module(mod)
		finally:
			sys.dont_write_bytecode = _prev
		_SUBMODS[name] = mod
	return mod


def __getattr__(name):
	"""Resolve a lazily exported name from its submodule (PEP 562 module __getattr__)."""
	mod_name = _SUBMOD_EXPORTS.get(name)
	if mod_name is not None:
		return getattr(_submod(mod_name), name)
	raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

# Lazy forwarders: each call loads the submodule on first use and calls the function of the same name there.
_LAZY_FUNCS = {
	'_epoch': 'ledger',
	'check_choice': 'ledger',
	'install_kit': 'installer',
	'item_event': 'ledger',
	'item_history': 'ledger',
	'item_reopen': 'ledger',
	'ledger_append': 'ledger',
	'ledger_field_cmd': 'ledger',
	'ledger_hint': 'ledger',
	'ledger_import': 'ledger',
	'ledger_mode': 'ledger',
	'ledger_stats': 'ledger',
	'migrate': 'installer',
	'parse_count': 'ledger',
	'parse_seconds': 'ledger',
	'parse_tasks': 'ledger',
	'platform_check': 'installer',
	'q_add': 'ledger',
	'q_answer': 'ledger',
	'q_asked': 'ledger',
	'q_field': 'ledger',
	'q_list': 'ledger',
	'q_load': 'ledger',
	'q_num': 'ledger',
	'report_cmd': 'reporting',
	'resolve_model_id': 'ledger',
	't_add': 'ledger',
	't_done': 'ledger',
	't_list': 'ledger',
	't_load': 'ledger',
	't_num': 'ledger',
	't_status': 'ledger',
	'task_tokens_add': 'ledger',
	'tokens_report': 'reporting',
}


def _lazy_forwarder(mod_name, name):
	"""Return a function that forwards to `name` in the lazily loaded submodule `mod_name`."""
	def forward(*a, **kw):
		"""Call the function in the submodule (loaded on first use) with the same arguments."""
		return getattr(_submod(mod_name), name)(*a, **kw)
	forward.__name__ = name
	forward.__doc__ = "Forward to %s.%s (loaded on first use)." % (mod_name, name)
	return forward


for _n, _m in _LAZY_FUNCS.items():
	globals()[_n] = _lazy_forwarder(_m, _n)
# ==== end lazy-loaded submodules ====

_HELP_SKIP = ("hook", "agent-hook", "stop-hook", "prompt-hook", "post-hook", "session-hook", "event-hook", "help", "post")


def main():
	"""Dispatch the command line: hooks, plugin commands, then built-in commands; exit with the command's status."""
	args = sys.argv[1:]
	if not args:
		sys.exit(usage_text())
	cmd = args[0]
	if cmd in ("-h", "--help"):
		print("Session Master Kit " + kit_version())
		print(usage_text())
		sys.exit(0)
	if cmd == "help":
		sys.exit(help_command(args[1] if len(args) > 1 else None))
	if len(args) > 1 and args[1] in ("-h", "--help") and cmd not in _HELP_SKIP:	# T319: `COMMAND --help` prints the help, runs nothing
		import contextlib, io
		buf = io.StringIO()
		with contextlib.redirect_stdout(buf):
			rc = help_command(cmd)
		if rc == 0:
			sys.stdout.write(buf.getvalue())
			sys.exit(0)
	if cmd == "projects":
		print(json.dumps(PROJECTS.rows if PROJECTS else {"home": {"folder": PROJECT}}, indent=2))
		return
	if cmd in ("post", "proc-add", "agent-add", "agent-run", "brief", "lock-files", "unlock-files", "tokens") and "--project" in args:
		key = _opt(args, "--project")
		if not PROJECTS or key not in PROJECTS.rows:
			sys.exit("unknown project: " + str(key))
		PROJECTS.selected = key
	if cmd == "plugin-api":
		sys.exit(plugin_api_cheatsheet())
	if cmd == "install":	# 10.0.0: install PROJECT [--dry-run] [--prune] [--no-self-test] [--rollback]
		rest = [a for a in args[1:] if a not in ("--dry-run", "--prune", "--no-self-test", "--rollback")]
		if len(rest) != 1 or rest[0].startswith("-"):
			sys.stderr.write("usage: master.py install PROJECT [--dry-run] [--prune] [--no-self-test] [--rollback]\n  missing or wrong: PROJECT (the project folder)\n")
			sys.exit(2)
		sys.exit(install_kit(rest[0], dry="--dry-run" in args, prune="--prune" in args,
		                     self_test="--no-self-test" not in args, rollback="--rollback" in args))
	if cmd == "migrate":	# 10.0.0: migrate [--from DIR] [--update-settings] [--dry-run]
		rest = [a for a in args[1:] if a not in ("--dry-run", "--update-settings")]
		src = None
		if rest[:1] == ["--from"] and len(rest) == 2:
			src = rest[1]
		elif rest:
			sys.stderr.write("usage: master.py migrate [--from DIR] [--update-settings] [--dry-run]\n  missing or wrong: %s\n" % " ".join(rest))
			sys.exit(2)
		sys.exit(migrate(src, update_settings="--update-settings" in args, dry="--dry-run" in args))
	if cmd == "plugins":	# 9.10.0: plugins [--check]
		sys.exit(plugins_cmd("--check" in args[1:]))
	if cmd in ("hook", "agent-hook", "stop-hook", "prompt-hook", "post-hook", "session-hook", "event-hook"):
		global LOCK_WAIT
		LOCK_WAIT = PC.state_files().HOOK_WAIT	# a hook never waits long: it skips its write
	if cmd in ("prompt-hook", "post-hook", "session-hook", "event-hook"):	# 10.1.0: plugin hooks; fail open, always exit 0
		try:
			{"prompt-hook": prompt_hook, "post-hook": post_hook, "session-hook": session_hook, "event-hook": event_hook}[cmd]()
		except Exception:
			pass
		sys.exit(0)
	if cmd == "post" and len(args) >= 2 and args[1] != "--from":	# T80: --from defaults to the verified master name
		me = _default_sender()
		if me:
			args[1:1] = ["--from", me]
	if cmd not in ("hook", "agent-hook", "stop-hook", "t-release"):
		plugin_report()	# 9.10.0: one line per failed/skipped plugin (stderr)
	if plugin_command(cmd, args[1:]):
		return
	notice = known_plugin_command_notice(cmd)
	if notice:
		print(notice)
		return
	wd_opts = {}
	if cmd == "agent-add":	# work-dir options are taken out before the positional parse
		wd_opts["no_work_dir"] = "--no-work-dir" in args
		args[:] = [a for a in args if a != "--no-work-dir"]
		wd_opts["work_dir"] = _opt(args, "--work-dir")
		wd_opts["est"] = _opt(args, "--est")
		if wd_opts["est"] and not re.fullmatch(r"[0-9][0-9a-zA-Z.]*", wd_opts["est"]):
			sys.exit("agent-add: --est needs a duration such as 30m or 2h")
	usage_gate(cmd, args[1:])
	if cmd == "agent-run":
		sys.exit(_submod("agent_run").main(args[1:]))
	if cmd == "agent-message":
		return _submod("agent_messages").cli(args[1:])
	if tooling_main(cmd, args[1:]):
		return
	if cmd == "claim" and len(args) == 2:
		claim(args[1])
	elif cmd == "status":
		status()
		plugin_print("status")
	elif cmd == "who":
		# who [--me NAME]: live master's name. No live master -> youngest repo session is elected; if that is the
		# caller and --me is given, it claims at once. Exit 0 = name printed, 3 = elected but unnamed, 1 = no session.
		me_name = args[2] if len(args) == 3 and args[1] == "--me" else None
		lock = live_lock(record=False)	# read-only: the election is recorded by `claim` or a protected write
		if not lock:
			print("NONE")
			sys.exit(1)
		if owner_state(lock) != "alive":
			print("UNKNOWN (cannot verify master process, retry with host process access)")
			sys.exit(4)
		if not lock.get("name") and me_name and lock["pid"] == session_pid():
			claim(me_name)
			return
		print(lock_label(lock))
		if not lock.get("name"):
			print("-> SendMessage the ListAgents row with the most recent 'started' (youngest): "
			      + msg("elected"))
			sys.exit(3)
	elif cmd == "post" and len(args) >= 4 and args[1] == "--from":
		rest = list(args[3:])
		to_target = None
		if len(rest) >= 2 and rest[0] == "--to":
			to_target = rest[1]
			rest = rest[2:]
		if not rest or rest[0].startswith("-"):	# 9.3.0: an unknown flag is a usage error, not the post text
			sys.exit('usage: master.py post --from NAME [--to TARGET] "TEXT"  (unknown flag ' + (rest[0] if rest else "--to") + '; nothing posted)')
		post(args[2], " ".join(rest), to=to_target)
	elif cmd == "proc-add" and len(args) >= 5 and args[1] == "--from":
		opts = {}
		rest = args[5:]
		while len(rest) >= 2 and rest[0] in ("--log", "--status"):
			opts[rest[0][2:]] = rest[1]
			rest = rest[2:]
		proc_add(args[2], int(args[3]), args[4], **opts)
	elif cmd == "agent-add" and len(args) in (7, 9) and args[1] == "--from" and args[5] == "--status" and (len(args) == 7 or args[7] == "--task"):
		check_job_name(args[3])
		tasks = parse_tasks(args[8]) if len(args) == 9 else None	# 10.2.0
		load_warnings(skip_agent=args[3])
		wdir = make_work_dir(args[3], wd_opts.get("work_dir"), wd_opts.get("no_work_dir"))
		agent_add(args[2], args[3], args[4], args[6], tasks=tasks, work_dir=wdir, est=wd_opts.get("est"))
		if wdir:
			print(f"work dir: {wdir}")
	elif cmd == "index-use":
		_submod("index_use").cli(args[1:])
	elif cmd == "agent-done" and len(args) >= 2:
		opts = {}
		rest = args[2:]
		while len(rest) >= 2 and rest[0] in ("--tokens", "--model", "--kind", "--task", "--seconds", "--duration-ms", "--files", "--plus", "--minus", "--assets", "--result", "--rework", "--note"):
			opts[rest[0][2:].replace("-", "_")] = rest[1]
			rest = rest[2:]
		if rest:
			sys.stderr.write("agent-done: unknown or incomplete option %s; nothing was changed\n" % " ".join(rest))
			sys.exit(2)
		agent_done(args[1], **opts)
	elif cmd == "models":
		opts = args[1:]
		kind = _opt(opts, "--kind")
		if opts not in ([], ["--json"]):
			sys.exit("usage: master.py models [--kind K] [--json]")
		_submod("model_feedback").show(kind, bool(opts))
	elif cmd == "tokens":
		tokens_report(args[args.index("--days") + 1] if "--days" in args else None, project_id=PROJECTS.selected if PROJECTS else None)
	elif cmd == "procs":
		procs_list("--all" in args)
	elif cmd == "proc-wait":
		proc_wait([int(a) for a in args[1:]])
	elif cmd == "inbox":
		rec = args[args.index("--for") + 1] if "--for" in args and args.index("--for") + 1 < len(args) else None
		inbox(recipient=rec, full="--full" in args)
	elif cmd == "ack" and len(args) == 2:
		ack(int(args[1]))
	elif cmd == "am-i":
		owner = master_blocks(session_pid())
		print("yes" if not owner else f"no, master is {owner}")
		sys.exit(0 if not owner else 1)
	elif cmd == "hook":
		import io
		payload = sys.stdin.read()	# kept, so that a retry during an install sees the same payload
		for attempt in range(10):
			sys.stdin = io.StringIO(payload)
			try:
				sys.exit(hook())
			except SystemExit:
				raise
			except Exception:
				if attempt == 9 or not install_pending():	# fail open, but not while the kit files are being replaced
					sys.exit(0)
				time.sleep(0.3)
	else:
		sys.exit(unknown_command_text(cmd))


if __name__ == "__main__":
	try:
		main()
	except PC.state_files().LockTimeout as ex:
		sys.exit("ERROR: %s" % ex)
