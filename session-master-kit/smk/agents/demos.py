"""After-demo queue and watcher, busy-process rules."""
import json
import os
import re
import sys
import time

from smk.base.errors import KitError
from smk.base import timefmt
from smk.agents import registry
from smk.agents import workdirs
from smk.session import home
from smk.session import locking
from smk.session import master_lock
from smk.session import processes
from smk.base import signals
from smk.base import platform_compat as PC
open = PC.text_open  # text files are UTF-8 on every OS


# per-project settings of the v5 tooling region below; override in session-master-kit/session-master-config.json under "tooling" (see INSTRUCTIONS.md)


# ==== session tooling v5 (GENERIC region; generic region of the session-master kit) ====
# after-demo queue, open-questions file, brief skeleton. Per-project settings come from the dict TOOLING defined above this region.
AFTER_Q = os.path.join(home.STATE_DIR, "after-demo-queue.json")
AFTER_SEQ = os.path.join(home.STATE_DIR, "after-demo.seq")
AFTER_LOG = os.path.join(home.STATE_DIR, "after-demo.log")
AFTER_DONE = os.path.join(home.STATE_DIR, "after-demo-done.jsonl")
AFTER_WATCH_LOCK = os.path.join(home.STATE_DIR, "after-demo-watcher.lock")
AFTER_WATCH_PID = os.path.join(home.STATE_DIR, "after-demo-watcher.pid.json")	# {"pid", "lstart"} of the watcher that holds the lock


BUSY_RULES = json.loads(os.environ["AFTER_DEMO_BUSY"]) if os.environ.get("AFTER_DEMO_BUSY") else home.TOOLING.get("busy", [])	# env: tests only


def busy_matches(games_only=False):
	"""Live processes that mean 'a demo is open' (TOOLING['busy']: {exe, regex, arg?, scope?}). Matched HERE on parsed `ps` output, never by a
	pgrep pattern inside a shell command line: such a pattern matches the waiting shell itself (the pattern deadlocks). A process that
	belongs to another project (PC.row_in_folders is False) counts only for a rule with "scope": "machine"."""
	found, folders = [], None
	flags = PC.regex_flags()
	for r in processes.proc_rows():
		if r["pid"] == os.getpid() or not r["cmd"]:
			continue
		toks = processes.cmd_tokens(r["cmd"])
		if not toks:
			continue
		exe = processes.exe_name(r["cmd"])
		for b in BUSY_RULES:
			if (games_only and not b.get("game")) or not re.fullmatch(b.get("exe", ".*"), exe, flags):
				continue
			arg = b.get("arg")
			text = " ".join(toks[1:]) if arg is None else (toks[arg] if len(toks) > arg else "")
			if not re.search(b["regex"], text):
				continue
			if b.get("scope") != "machine":
				folders = folders or workdirs.own_folders()
				if PC.row_in_folders(r, folders) is False:
					continue
			found.append((r["pid"], r["cmd"][:110]))
			break
	return found


def _log(msg):
	"""Append a timestamped line to the after-demo log."""
	with open(AFTER_LOG, "a") as f:
		f.write(f"[{timefmt.format_local()}] {msg}\n")


def _watcher_running():
	"""True when the after-demo watcher process holds its lock and the process it recorded (pid + start time) is alive; a probe of
	another command that holds the lock for a moment does not count."""
	fd = open(AFTER_WATCH_LOCK, "a+")
	try:
		if locking.lock_try(fd):
			locking.lock_un(fd)
			return False
	finally:
		fd.close()
	rec = locking.read_json(AFTER_WATCH_PID, {})
	return isinstance(rec, dict) and bool(rec.get("pid")) and processes.proc_alive(rec)


def after_demo_add(cmd, pid=None, owner="master"):
	"""Queue CMD to run when the open demo (or the given PID) is gone, and start the detached watcher."""
	os.makedirs(home.STATE_DIR, exist_ok=True)
	if pid is not None and not processes.alive(pid):
		raise KitError(f"pid {pid} is not running")
	with open(master_lock.GUARD, "a+") as g:
		locking.lock_ex(g)
		q = locking.read_json(AFTER_Q, [])
		try:
			last = int(open(AFTER_SEQ).read().strip() or 0)
		except Exception:
			last = 0
		sf = PC.state_files()
		ids = [x.get("id") for x in q if isinstance(x, dict)] + [r.get("id") for _, r, _ in sf.read_jsonl(AFTER_DONE, sf.is_object, errors="replace") if r]
		seq = max([last] + [i for i in ids if isinstance(i, int)]) + 1	# above every id in use, also when the counter file is damaged
		sf.write_file(AFTER_SEQ, str(seq))
		q.append({"id": seq, "cmd": cmd, "cwd": os.getcwd(), "pid": pid, "lstart": processes.proc_start_time(pid) if pid else None,
		          "from": owner, "added": timefmt.format_local()})
		locking.write_json(AFTER_Q, q)
		pos = len(q)
	spawned = None
	if not _watcher_running():
		# 9.3.0 (kit gap 4): DETACHED (new session, parent = init, own log), so it outlives the session that queued it; registered as
		# detached -> `claim` adopts it like other detached processes
		spawned = processes.spawn_detached([sys.executable, "-I", os.path.join(home.KIT_DIR, "master.py"), "after-demo-watch"], AFTER_LOG)
		time.sleep(0.5)
		try:
			registry.proc_add(owner, spawned, "after-demo queue watcher (runs queued commands when the open demo closes)", log=AFTER_LOG, detached=True)
		except (KitError, SystemExit):
			pass
	wait = f"pid {pid} ends" if pid else "no demo is open (" + ("a demo is open now" if busy_matches() else "none open now: starts at once") + ")"
	print(f"queued #{seq} (position {pos}): {cmd!r}; runs when {wait}; log {AFTER_LOG}; watcher {'started DETACHED pid ' + str(spawned) if spawned else 'already running'}")
	signals.emit("after_demo_queued", id=seq, command=cmd, pid=pid, owner=owner, position=pos, log_path=AFTER_LOG,
	             queue_path=AFTER_Q)	# 10.1.0
	return seq


def after_demo_watch():
	"""Detached watcher: runs queued commands in order. Head entry waits for its PID, else for 'no demo open' for 2 polls in a row.
	No time limit. Ends when the queue is empty (the next `after-demo` starts a new one)."""
	poll = float(os.environ.get("AFTER_DEMO_POLL", "3"))
	wait = float("inf")	# detached, nobody waits for it: a busy lock must not end it with commands left in the queue
	wfd = open(AFTER_WATCH_LOCK, "a+")
	for _ in range(10):
		if locking.lock_try(wfd):
			break
		time.sleep(0.3)
	else:
		return
	locking.write_json(AFTER_WATCH_PID, {"pid": os.getpid(), "lstart": processes.proc_start_time(os.getpid())})
	_log(f"watcher pid {os.getpid()} started")
	while True:
		with open(master_lock.GUARD, "a+") as g:
			locking.lock_ex(g, wait)
			q = locking.read_json(AFTER_Q, [])
			if not q:
				locking.lock_un(wfd)	# released under the guard: an add that comes later starts a new watcher
				wfd.close()
				_log("queue empty, watcher ends")
				return
			e = q[0]
		if e.get("pid"):
			while processes.proc_alive(e):	# 10.8.1: same pid + same start time, TZ-independent
				time.sleep(poll)
		else:
			quiet = 0
			while quiet < 2:
				quiet = 0 if busy_matches() else quiet + 1
				time.sleep(poll)
		with open(master_lock.GUARD, "a+") as g:
			locking.lock_ex(g, wait)
			q = locking.read_json(AFTER_Q, [])
			cur = next((x for x in q if x["id"] == e["id"]), None)
			if cur is None:	# cleared while it waited
				_log(f"#{e['id']} cancelled (removed from the queue), not run")
				continue
			if cur.get("started"):	# a watcher that died while running it already started it
				_log(f"#{e['id']} was started by an earlier watcher, not run again")
				locking.write_json(AFTER_Q, [x for x in q if x["id"] != e["id"]])
				continue
			cur["started"] = timefmt.format_local()
			locking.write_json(AFTER_Q, q)
		_log(f"#{e['id']} start: {e['cmd']}")
		cwd = e["cwd"] if os.path.isdir(e.get("cwd", "")) else home.REPO
		with open(AFTER_LOG, "a") as lf:
			rc = processes.run_shell(e["cmd"], cwd, lf)
		_log(f"#{e['id']} finished rc={rc}")
		with open(master_lock.GUARD, "a+") as g:
			locking.lock_ex(g, wait)
			q = [x for x in locking.read_json(AFTER_Q, []) if x["id"] != e["id"]]
			locking.write_json(AFTER_Q, q)
			PC.state_files().append_jsonl(AFTER_DONE, [{"id": e["id"], "cmd": e["cmd"], "rc": rc, "finished": timefmt.format_local()}])
		signals.emit("after_demo_done", id=e["id"], command=e["cmd"], rc=rc, owner=e.get("from"), log_path=AFTER_LOG,
		             done_path=AFTER_DONE)	# 10.1.0 (in the detached watcher process)


def after_demo_list():
	"""Print the watcher state, the queue and the last log lines."""
	q = locking.read_json(AFTER_Q, [])
	print(f"watcher: {'RUNNING' if _watcher_running() else 'not running'}; demo open now: {'YES ' + str(busy_matches()[:2]) if busy_matches() else 'no'}")
	for e in q:
		print(f"#{e['id']} (added {e['added']}, from {e['from']}) waits for {'pid ' + str(e['pid']) if e.get('pid') else 'no demo open'}: {e['cmd']}")
	if not q:
		print("queue empty")
	for l in registry.tail(AFTER_LOG, 4):
		print(f"    log| {l}")


def after_demo_clear():
	"""Empty the after-demo queue."""
	with open(master_lock.GUARD, "a+") as g:
		locking.lock_ex(g)
		n = len(locking.read_json(AFTER_Q, []))
		locking.write_json(AFTER_Q, [])
	print(f"cleared {n} queued command(s) (a command already running continues)")
