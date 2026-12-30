"""The compact-ready command."""
import json
import os
import sys
import time

from smk.base.binding import for_master
from smk.agents import registry
from smk.cli import options
from smk.session import handover
from smk.session import home
from smk.session import inbox
from smk.session import processes
from smk.session import running
from smk.session.home import P
from smk.base import platform_compat as PC
from smk.base.flat import submod as _submod
open = PC.text_open  # text files are UTF-8 on every OS


COMPACT_READY_USAGE = "usage: master.py compact-ready [--json] [--self] [--transcript FILE]\n"
GIT_OPERATION_MARKERS = (("MERGE_HEAD", "merge"), ("rebase-merge", "rebase"), ("rebase-apply", "rebase"), ("CHERRY_PICK_HEAD", "cherry-pick"),
                         ("REVERT_HEAD", "revert"), ("index.lock", "git write (index.lock)"))
SPOILED_BY_COMPACTION = ("git_op", "inbox")	# facts that also put off a session that compacts itself: agents and processes go on


def _git_operation():
	"""Return the name of the git merge/rebase/cherry-pick/revert or index write in progress in the project, else None."""
	gd = os.path.join(home.REPO, ".git")
	if os.path.isfile(gd):	# worktree / submodule: ".git" is a file "gitdir: PATH"
		try:
			with open(gd, encoding="utf-8") as f:
				line = f.read().strip()
			if line.startswith("gitdir:"):
				gd = os.path.normpath(os.path.join(home.REPO, line[7:].strip()))
		except OSError:
			return None
	for name, label in GIT_OPERATION_MARKERS:
		if os.path.exists(os.path.join(gd, name)):
			return label
	return None


def compact_ready_facts(transcript=None, now=None):
	"""Return the readiness facts of the master (see context_tuning.compact_readiness): running agents and processes, unread inbox
	posts, handover staleness, git operation in progress and, with a TRANSCRIPT, the seconds since its last model request."""
	facts = {"agents": [], "procs": [], "inbox": 0, "handover": None, "git_op": _git_operation(), "idle_seconds": None}
	for e in running.read_procs():
		if e.get("archived"):
			continue
		if e.get("kind") == "agent":
			if registry.agent_state(e) in registry.execution.RESERVED:
				facts["agents"].append(e.get("agent"))
		elif not e.get("done") and processes.proc_alive(e):
			facts["procs"].append(str(e.get("what") or e.get("pid")))
	posts, cur = inbox.read_inbox()
	facts["inbox"] = sum(not p.get("handled") for p in posts[cur:])
	try:
		a = handover.handover_age()
	except Exception:
		a = None
	if a:
		mins, tracked, _untracked = a
		facts["handover"] = {"minutes": mins, "tracked": tracked, "stale": bool(tracked > handover.STALE_FILES or mins > handover.STALE_HOURS * 60)}
	if transcript and os.path.isfile(transcript):
		ts = P.last_request_timestamp(transcript, main_only=True)
		if ts:
			facts["idle_seconds"] = max(0.0, (time.time() if now is None else now) - ts)
	return facts


def compact_ready_cmd(args):
	"""`compact-ready [--json] [--self] [--transcript FILE]`: print READY or DEFERRED with the reasons the master is not idle yet.

	Checks running sub-agents and registered processes, unread inbox posts, a stale handover, a git merge/rebase in progress and,
	with --transcript (the hook passes the session's), the time since the last model request. `main_context.auto_compact.require_idle`
	false makes it always READY. With --self (a session that compacts itself) only the git operation and the inbox count. Read-only. Returns the exit code: 0 READY, 1 DEFERRED, 2 bad arguments.
	"""
	from smk.usage import context_tuning
	T = for_master(context_tuning, _submod)
	tp = options._opt(args, "--transcript")
	bad = [a for a in args if a.startswith("-") and a not in ("--json", "--self")]
	if bad:
		sys.stderr.write(COMPACT_READY_USAGE + "  unknown option: %s\n" % bad[0])
		return 2
	main_cfg = home.CONFIG.get("main_context") if isinstance(home.CONFIG.get("main_context"), dict) else {}
	cfg = T.compact_config(main_cfg)
	facts = compact_ready_facts(tp) if cfg["require_idle"] else {}
	known = {k: v for k, v in facts.items() if k in SPOILED_BY_COMPACTION} if "--self" in args else facts
	res = T.compact_readiness(known, cfg)
	res["facts"] = facts
	if "--json" in args:
		print(json.dumps(res, indent=1, sort_keys=True))
	elif res["ready"]:
		print("compact-ready: READY" + ("" if cfg["require_idle"] else " (require_idle is off)"))
	else:
		print("compact-ready: DEFERRED: " + "; ".join(res["reasons"]))
	return 0 if res["ready"] else 1
