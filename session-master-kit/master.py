#!/usr/bin/env python3
"""Provider-neutral master session lock for supported AI coding assistants in one project (see INSTRUCTIONS.md of the session-master kit).

Session identity uses available provider host/session metadata; never substitute a short-lived CLI or helper PID.
Install (10.0.0): this folder is <project>/session-master-kit/ (master.py, tools, templates/, plugins/, session-master.json);
`master.py install PROJECT` copies it there, `master.py migrate` moves an older tools/session-master/ (or a fork) into it.
Project: the folder above <project>/session-master-kit/; other locations: $SESSION_MASTER_PROJECT_DIR and provider-specific compatibility aliases, else the nearest folder with .git/.claude.
State dir: $SESSION_MASTER_DIR (provider-specific compatibility aliases are also accepted), else config "state_dir", else ~/.cache/claude-master/<project folder name>/ (legacy default; lock, inbox, procs registry).
Project config (optional): session-master-kit/session-master.json (older location .claude/session-master.json is read too; the
kit-folder file wins per key), see INSTRUCTIONS.md.

  python3 -I session-master-kit/master.py claim NAME   # this session becomes master (run at session start)
  python3 -I session-master-kit/master.py status       # who is master, alive?, older sessions
  python3 -I session-master-kit/master.py who [--me NAME]  # live master name; no live master -> youngest repo session elected (--me: claim if it is me)
  python3 -I session-master-kit/master.py am-i         # exit 0 = this session is master (or no live master)
  python3 -I session-master-kit/master.py hook         # PreToolUse hook (.claude/settings.json): blocks master-only actions
  python3 -I session-master-kit/master.py post --from NAME "TEXT"   # durable copy of a report/question for the master; prints master name
  python3 -I session-master-kit/master.py inbox        # master: unread posts (numbered); survives master crashes/changes
  python3 -I session-master-kit/master.py ack N        # master: posts up to N are handled (cursor in the state dir)
  python3 -I session-master-kit/master.py proc-add --from NAME PID "WHAT IT DOES" [--log FILE] [--status FILE]
                                                 # register a long-running process (registry procs.json in the state dir)
  python3 -I session-master-kit/master.py agent-add --from NAME AGENT "WHAT IT DOES" --status FILE [--task N[,N]]   # register a sub-agent
                                                 # (10.2.0: --task links it to tasks T<n>; its tokens go to them at agent-done)
  python3 -I session-master-kit/master.py agent-done AGENT [--tokens N --model M --kind K] [--task N[,N]] [--seconds S | --duration-ms MS]
                                                 [--files F --plus P --minus M --assets A]   # finished (+ token ledger line;
                                                 # 10.2.0: + "tokens" events (tokens, time, model id) of the linked tasks, split evenly)
  python3 -I session-master-kit/master.py tokens [--days D]   # token ledger: per kind/model totals, biggest agents (10.2.0: + per task)
  python3 -I session-master-kit/master.py procs [--all] # registered processes + agents: owner, state, what, log tail
  python3 -I session-master-kit/master.py proc-wait [PID ...]  # blocks until one (default: any registered live) process ends; run with
                                                 # Bash run_in_background AND timeout 7200000 (max; the default background limit is 30 min)
                                                 # -> the harness wakes the session when it ends; after a stop by a signal: start it again (9.9.0)

python3 -I session-master-kit/master.py after-demo [--pid N] [--from NAME] "COMMAND"   # queue: runs when the open demo/process (TOOLING busy rules) is gone, or PID N ends
                                               # (9.3.0: the watcher runs DETACHED, own log; a COMMAND starting with "-" is refused)
python3 -I session-master-kit/master.py after-demo-list | after-demo-clear | demo-open [--any]
python3 -I session-master-kit/master.py q-add --title T [--board B] [--where "x,y"] [--asked D] [--default a|TEXT] [--supersedes N] "QUESTION"   # docs/open-questions.md; 9.9.0: label EVERY option "(a) ... (b) ..."; --supersedes N closes Q N as superseded
python3 -I session-master-kit/master.py q-list [--all] [--full] | q-asked N | q-answer N "ANSWER" [--date D]
python3 -I session-master-kit/master.py q-show N | t-show N | q-history N | t-history N | q-reopen N | t-reopen N | ledger-stats | ledger-import   # 9.9.0: append-only ledger (docs/ledger.jsonl) is the source of truth; the .md files are views
python3 -I session-master-kit/master.py t-add --title T [--source S] "TASK"   # tasks file (numbered T<n>, master-only)
python3 -I session-master-kit/master.py t-list [--all] [--full] [--paused] | t-status N "doing: ..." | t-done N "RESULT" [--date D]
python3 -I session-master-kit/master.py t-pause N [REASON] | t-resume N | t-pause --project NAME [REASON] | t-resume --project NAME   # PAUSED task state: stays open, skipped by the task loop
python3 -I session-master-kit/master.py t-tokens N[,N] TOKENS [--seconds S] [--model M] [--agent A] [--kind K] [--note TEXT]   # 10.2.0: tokens + time
                                               # spent on a task (manual entry; split evenly over several tasks); t-list/t-history/ledger-stats/tokens show them
python3 -I session-master-kit/master.py t-set N --category C | t-redo N --reason R [--note T] | t-spend N --usd X [--provider P] [--requests R] [--redos K]
python3 -I session-master-kit/master.py t-wait N start|end [--reason question|demo|review|other] | t-link N [--q N[,N]] [--demo ID] [--review PATH]
python3 -I session-master-kit/master.py t-size N [--files F] [--plus P] [--minus M] [--assets A] | t-check N [--run R] [--passed P] [--failed F] [--recheck yes|no]
python3 -I session-master-kit/master.py q-cost N [--tokens T] [--usd X] | q-rule N --doc PATH   # 10.2.0: ledger fields (views: "- Ledger:" line when present)
                                               # also: t-add --category C --batch ID; t-done --outcome O [--superseded-by N] [--duplicate-of N];
                                               # t-reopen N --reason R; q-add --task N --agent JOB --session NAME --model ID --source S --category C --blocks N
                                               # --batch ID; q-asked N --reason TEXT; q-answer N TEXT --type default-ok|option|free-text|superseded
python3 -I session-master-kit/master.py report [--daily|--weekly|--monthly|--days D] [--by task|category|kind|model|kit|activity|tool|file|questions] [--metric tokens|time|usd] [--top N] [--md]
                                               # 10.2.0: what consumes tokens / time / spend; trend vs the previous D days; --md writes a file
python3 -I session-master-kit/master.py brief JOB [--provider P] [--model M] [--model-reason TEXT] [--fable-reason TEXT] [--board B] [--from OWNER] [--no-register] [--continues JOB2[,JOB3]] [--task N[,N]]   # writes the filled agent-brief skeleton to tooling.briefs_dir/JOB.md
python3 -I session-master-kit/master.py brief-check JOB   # exit 1 while the brief file still has <placeholders>
                                               # from the brief template; 9.3.0: also registers the agent (agent-add) + load WARNING
python3 -I session-master-kit/master.py keep-list [--names]   # 9.6.0: jobs no cleanup may delete (named in an OPEN question; status says NOT installed / ready to install / waiting)
python3 -I session-master-kit/master.py close-status --all "REASON" [--min-hours 24] [--dry]   # 9.7.0: close every --list row quiet that long
python3 -I session-master-kit/master.py close-status JOB "REASON" | close-status --list   # 9.6.0: append a dated line + STATUS: DONE (claim/status-all print it for finished jobs without a STATUS line)
python3 -I session-master-kit/master.py q-note N[,N]   # 9.6.0: demo turn-log text: options + what a bare OK means (q-add --default a|TEXT)
python3 -I session-master-kit/master.py code-agents [FILE ...]   # 9.6.0: RUNNING agents whose status/brief names FILE (build-stale.py prints WAIT for them)
python3 -I session-master-kit/master.py status-all   # every not-done agent: status-file age + last STATUS/log line (1 line each);
                                               # 9.3.0: + UNREGISTERED status files (24 h, no final STATUS line), QUIET > 1 h
python3 -I session-master-kit/master.py archive AGENT... | archive --orphaned-before YYYY-MM-DD   # hide old/orphaned agents (kept; procs --all shows them)
python3 -I session-master-kit/master.py start-load    # 9.7.0: chars / ~tokens of every file loaded at session start (CLAUDE.md chain, handover, hard rules, skills, memory index) + total
python3 -I session-master-kit/master.py handover-age # minutes since the handover changed + files changed after it (HANDOVER STALE)
python3 -I session-master-kit/master.py agent-hook   # PostToolUse hook on the Agent tool: auto agent-add (fails open)
python3 -I session-master-kit/master.py stop-hook    # Stop hook: question to the user without a Q<n> -> reminder (fails open)
python3 -I session-master-kit/master.py prompt-hook  # 10.1.0: UserPromptSubmit hook: plugin on_prompt texts -> additionalContext (fails open)
python3 -I session-master-kit/master.py post-hook    # 10.1.0: PostToolUse hook: plugin on_post_tool + large-output nudge + optional auto-reindex (fails open)
python3 -I session-master-kit/master.py version     # kit version (VERSION file; 9.3.0)
python3 -I session-master-kit/master.py help [CMD]  # focused usage for one subcommand (avoids reading master.py)
python3 -I session-master-kit/master.py plugin-api  # concise Plugin API cheat sheet (events, api.* methods, hooks)
python3 -I session-master-kit/master.py stats [show|record|backfill|summary [--days N]|brief|agent-tokens AGENT]   # 9.1.0: token statistics of sessions + agents (session-stats.py); no args = record + 3-line summary; `claim` and `agent-done` run it automatically
python3 -I session-master-kit/master.py context-tune [--json] [--dry-run] [--ledger FILE] [--apply-claude [--settings FILE]]   # 10.9.0: per-model
                                               # master context limits from the session statistics incl. the restart cost (formula:
                                               # context_tuning.py; opt-in "context_tuning" for the hooks); --apply-claude writes Claude
                                               # Code's per-model autoCompactWindow; `--history [N] [--model M]` prints the recompute trend
python3 -I session-master-kit/master.py platform-check   # v9: self-test of the OS helpers (locks, process table, keep-awake); exit 0 = OK
python3 -I session-master-kit/master.py plugins [--check]   # 9.10.0: loaded/failed/disabled plugins (session-master-kit/plugins/*.py); --check: exit 1 on any problem
python3 -I <kit checkout>/session-master-kit/master.py install PROJECT [--dry-run]   # 10.0.0: install/upgrade into PROJECT/session-master-kit/ (keeps plugins/, briefs/, session-master.json)
python3 -I session-master-kit/master.py migrate [--from DIR] [--update-settings] [--dry-run]   # 10.0.0: move an older install (tools/session-master/ or
                                               # a forked folder) here: plugins, briefs, config; thin forwarders at the old paths
Works on macOS, Linux and Windows (Python 3.8+, stdlib only); all OS differences are in the PLATFORM HELPERS section below.
Agents finish by writing `STATUS: DONE` (or `STATUS: FAILED <why>`) as the LAST line of their status file: procs/proc-wait/status-all
then mark them done ("DONE (status file)") like agent-done.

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


def _include(name):
	"""T62: run the sibling source file <name>.py inside this module's own namespace (master.py is split into master_*.py parts)."""
	path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")
	with open(path, encoding="utf-8") as f:
		src = f.read()
	exec(compile(src, path, "exec"), globals())

# ======================================================================================================================
# PLATFORM HELPERS (v9): every difference between macOS, Linux and Windows lives in this section. Python 3 stdlib only.
#   locks:     lock_ex / lock_try / lock_un          (fcntl.flock | msvcrt.locking)
#   processes: proc_rows / proc_row / ps / alive / proc_start_time / proc_cwd / is_detached / terminate
#              (macOS: `ps`; Linux: /proc; Windows: ONE PowerShell Get-CimInstance Win32_Process call, cached ~1 s)
#   spawn:     detach_kwargs / run_shell / keepawake_argv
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
	try:
		int(v)
		return True
	except (TypeError, ValueError):
		return False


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
		return ("claim NAME", "NAME") if len(a) != 1 else None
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
		u = 'agent-add --from NAME AGENT "WHAT IT DOES" --status FILE [--task N[,N]]'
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
		return ("agent-done AGENT [--tokens N] [--model M] [--kind K] [--task N[,N]] [--seconds S | --duration-ms MS]", "AGENT") if not a else None
	if cmd == "ack":
		return ("ack N", "N (a number)") if len(a) != 1 or not _has_int(a[0]) else None
	if cmd in ("q-asked", "q-answer", "t-status", "t-done"):
		u = {"q-asked": "q-asked N", "q-answer": 'q-answer N "ANSWER" [--date YYYY-MM-DD]', "t-status": 't-status N "STATUS TEXT"',
		     "t-done": 't-done N "RESULT" [--date YYYY-MM-DD]'}[cmd]
		if not a or not _has_int(a[0]):
			return (u, "N (a number)")
		return (u, "the text") if cmd != "q-asked" and len(a) < 2 else None
	if cmd in ("brief", "brief-check"):
		return (cmd + " JOB" + (" [--provider P] [--model M] [--model-reason TEXT] [--fable-reason TEXT] [--board B] [--from OWNER] [--no-register] [--continues JOB2] [--task N[,N]]" if cmd == "brief" else ""), "JOB") \
			if not a or a[0].startswith("-") else None
	if cmd == "archive":
		return ("archive JOB [JOB ...] | archive --orphaned-before DATE", "JOB") if not a else None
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
		hits.append(f"python3 -I {KIT_REL}/master.py {t} {c['args']}   # {c['help']} (plugin {c['rec']['name']})")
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
  api.config(default=None)                                  # plugin config block from session-master.json -> plugins.<name>
  api.state_dir() / api.sqlite(filename="state.db")         # isolated state folder / sqlite3 connection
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
	'report_cmd': 'reporting',
	'report_data': 'reporting',
	'tokens_report': 'reporting',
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
	'_epoch': 'ledger',
	'_field_date': 'ledger',
	'_git_diff_numstat': 'ledger',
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
	'check_choice': 'ledger',
	'fmt_dur': 'ledger',
	'fmt_tokens': 'ledger',
	'item_event': 'ledger',
	'item_history': 'ledger',
	'item_reopen': 'ledger',
	'kind_category': 'ledger',
	'ledger_append': 'ledger',
	'ledger_events': 'ledger',
	'ledger_field_cmd': 'ledger',
	'ledger_hint': 'ledger',
	'ledger_import': 'ledger',
	'ledger_mode': 'ledger',
	'ledger_path': 'ledger',
	'ledger_replay': 'ledger',
	'ledger_stats': 'ledger',
	'master_only_write': 'ledger',
	'parse_count': 'ledger',
	'parse_seconds': 'ledger',
	'parse_tasks': 'ledger',
	'q_add': 'ledger',
	'q_answer': 'ledger',
	'q_asked': 'ledger',
	'q_asked_dates': 'ledger',
	'q_created_text': 'ledger',
	'q_facts': 'ledger',
	'q_facts_text': 'ledger',
	'q_field': 'ledger',
	'q_find': 'ledger',
	'q_list': 'ledger',
	'q_load': 'ledger',
	'q_num': 'ledger',
	'q_path': 'ledger',
	'q_provenance': 'ledger',
	'q_save': 'ledger',
	'q_title': 'ledger',
	'q_unlabelled_default': 'ledger',
	'resolve_model_id': 'ledger',
	'span_text': 'ledger',
	't_add': 'ledger',
	't_done': 'ledger',
	't_find': 'ledger',
	't_list': 'ledger',
	't_load': 'ledger',
	't_num': 'ledger',
	't_path': 'ledger',
	't_save': 'ledger',
	't_status': 'ledger',
	'task_facts': 'ledger',
	'task_facts_text': 'ledger',
	'task_spans': 'ledger',
	'task_token_lines': 'ledger',
	'task_token_rows': 'ledger',
	'task_token_summary': 'ledger',
	'merge_intervals': 'ledger',
	'active_seconds': 'ledger',
	'task_tokens_add': 'ledger',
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
	'install_kit': 'installer',
	'is_forwarder': 'installer',
	'kit_payload': 'installer',
	'migrate': 'installer',
	'platform_check': 'installer',
}


class _SelfProxy:
	def __getattr__(self, name):
		g = globals()
		if name in g:
			return g[name]
		return __getattr__(name)

	def __setattr__(self, name, value):
		globals()[name] = value


_SELF_PROXY = _SelfProxy()


def _submod(name):
	mod = _SUBMODS.get(name)
	if mod is None:
		import importlib.util
		_prev = sys.dont_write_bytecode
		sys.dont_write_bytecode = True
		try:
			spec = importlib.util.spec_from_file_location("session_master_" + name, os.path.join(KIT_DIR, name + ".py"))
			mod = importlib.util.module_from_spec(spec)
			mod.M = sys.modules.get(__name__) or _SELF_PROXY
			spec.loader.exec_module(mod)
		finally:
			sys.dont_write_bytecode = _prev
		_SUBMODS[name] = mod
	return mod


def __getattr__(name):
	mod_name = _SUBMOD_EXPORTS.get(name)
	if mod_name is not None:
		return getattr(_submod(mod_name), name)
	raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

def _epoch(*a, **kw): return _submod('ledger')._epoch(*a, **kw)
def check_choice(*a, **kw): return _submod('ledger').check_choice(*a, **kw)
def install_kit(*a, **kw): return _submod('installer').install_kit(*a, **kw)
def item_event(*a, **kw): return _submod('ledger').item_event(*a, **kw)
def item_history(*a, **kw): return _submod('ledger').item_history(*a, **kw)
def item_reopen(*a, **kw): return _submod('ledger').item_reopen(*a, **kw)
def ledger_append(*a, **kw): return _submod('ledger').ledger_append(*a, **kw)
def ledger_field_cmd(*a, **kw): return _submod('ledger').ledger_field_cmd(*a, **kw)
def ledger_hint(*a, **kw): return _submod('ledger').ledger_hint(*a, **kw)
def ledger_import(*a, **kw): return _submod('ledger').ledger_import(*a, **kw)
def ledger_mode(*a, **kw): return _submod('ledger').ledger_mode(*a, **kw)
def ledger_stats(*a, **kw): return _submod('ledger').ledger_stats(*a, **kw)
def migrate(*a, **kw): return _submod('installer').migrate(*a, **kw)
def parse_count(*a, **kw): return _submod('ledger').parse_count(*a, **kw)
def parse_seconds(*a, **kw): return _submod('ledger').parse_seconds(*a, **kw)
def parse_tasks(*a, **kw): return _submod('ledger').parse_tasks(*a, **kw)
def platform_check(*a, **kw): return _submod('installer').platform_check(*a, **kw)
def q_add(*a, **kw): return _submod('ledger').q_add(*a, **kw)
def q_answer(*a, **kw): return _submod('ledger').q_answer(*a, **kw)
def q_asked(*a, **kw): return _submod('ledger').q_asked(*a, **kw)
def q_field(*a, **kw): return _submod('ledger').q_field(*a, **kw)
def q_list(*a, **kw): return _submod('ledger').q_list(*a, **kw)
def q_load(*a, **kw): return _submod('ledger').q_load(*a, **kw)
def q_num(*a, **kw): return _submod('ledger').q_num(*a, **kw)
def report_cmd(*a, **kw): return _submod('reporting').report_cmd(*a, **kw)
def resolve_model_id(*a, **kw): return _submod('ledger').resolve_model_id(*a, **kw)
def t_add(*a, **kw): return _submod('ledger').t_add(*a, **kw)
def t_done(*a, **kw): return _submod('ledger').t_done(*a, **kw)
def t_list(*a, **kw): return _submod('ledger').t_list(*a, **kw)
def t_load(*a, **kw): return _submod('ledger').t_load(*a, **kw)
def t_num(*a, **kw): return _submod('ledger').t_num(*a, **kw)
def t_status(*a, **kw): return _submod('ledger').t_status(*a, **kw)
def task_tokens_add(*a, **kw): return _submod('ledger').task_tokens_add(*a, **kw)
def tokens_report(*a, **kw): return _submod('reporting').tokens_report(*a, **kw)
# ==== end lazy-loaded submodules ====

def main():
	args = sys.argv[1:]
	if not args:
		sys.exit(usage_text())
	cmd = args[0]
	if cmd in ("-h", "--help"):
		print(usage_text())
		sys.exit(0)
	if cmd == "help":
		sys.exit(help_command(args[1] if len(args) > 1 else None))
	if cmd == "plugin-api":
		sys.exit(plugin_api_cheatsheet())
	if cmd == "install":	# 10.0.0: install PROJECT [--dry-run]
		rest = [a for a in args[1:] if a != "--dry-run"]
		if len(rest) != 1 or rest[0].startswith("-"):
			sys.stderr.write("usage: master.py install PROJECT [--dry-run]\n  missing or wrong: PROJECT (the project folder)\n")
			sys.exit(2)
		sys.exit(install_kit(rest[0], dry="--dry-run" in args))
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
	if cmd not in ("hook", "agent-hook", "stop-hook"):
		plugin_report()	# 9.10.0: one line per failed/skipped plugin (stderr)
	if plugin_command(cmd, args[1:]):
		return
	usage_gate(cmd, args[1:])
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
		lock = live_lock()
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
		tasks = parse_tasks(args[8]) if len(args) == 9 else None	# 10.2.0
		load_warnings(skip_agent=args[3])
		agent_add(args[2], args[3], args[4], args[6], tasks=tasks)
	elif cmd == "agent-done" and len(args) >= 2:
		opts = {}
		rest = args[2:]
		while len(rest) >= 2 and rest[0] in ("--tokens", "--model", "--kind", "--task", "--seconds", "--duration-ms", "--files", "--plus", "--minus", "--assets"):
			opts[rest[0][2:].replace("-", "_")] = rest[1]
			rest = rest[2:]
		agent_done(args[1], **opts)
	elif cmd == "tokens":
		tokens_report(args[args.index("--days") + 1] if "--days" in args else None)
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
		try:
			sys.exit(hook())
		except SystemExit:
			raise
		except Exception:
			sys.exit(0)
	else:
		sys.exit(unknown_command_text(cmd))


if __name__ == "__main__":
	main()
