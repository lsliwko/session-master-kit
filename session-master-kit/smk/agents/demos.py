"""After-demo queue and watcher, busy-process rules."""
import json
import os
import re
import subprocess
import sys
import time

from smk.base.errors import KitError
from smk.project import agent_env
from smk.base import timefmt
from smk.agents import registry
from smk.agents import workdirs
from smk.session import home
from smk.session import locking
from smk.session import master_lock
from smk.session import processes
from smk.base import signals
from smk.project import settings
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


BUSY_RULES = json.loads(os.environ["AFTER_DEMO_BUSY"]) if os.environ.get("AFTER_DEMO_BUSY") else home.TOOLING.get("busy", [])	# rules of the home; env: tests only


def demo_project():
	"""Project whose demos the running command asks about: the selected one, else that of the working folder or working copy. None = the demos
	of every project: a home without added projects, or a command that runs at the home or outside every project without a selected one."""
	key = home.asked_project()
	return key if key != "home" or home.PROJECTS.selected else None


def _busy_rules(key):
	"""[(project, rule)]: the `tooling.busy` rules of project KEY, None = of every project. The rules of the test variable are those of each."""
	home_rules, same = settings.checked("tooling.busy", BUSY_RULES), os.environ.get("AFTER_DEMO_BUSY")
	if not home.PROJECTS:
		return [("home", b) for b in home_rules]
	return [(k, b) for k in home.PROJECTS.rows if key in (None, k) for b in (home_rules if k == "home" or same else home.tooling("busy", k))]


def _of_project(row, key):
	"""False when the process ROW belongs to another project than KEY; True or None (its folder cannot be read) when it counts for KEY."""
	if home.PROJECTS:
		if PC.row_in_folders(row, workdirs.project_folders(key)):
			return True
		if PC.row_in_folders(row, [f for k in home.PROJECTS.rows if k != key for f in workdirs.project_folders(k)]):
			return False
	return PC.row_in_folders(row, workdirs.own_folders())


def busy_matches(games_only=False, key=None):
	"""Live processes that mean 'a demo is open' (`tooling.busy`: {exe, regex, arg?, scope?}). Matched HERE on parsed `ps` output, never by a
	pgrep pattern inside a shell command line: such a pattern matches the waiting shell itself (the pattern deadlocks). The rules are those
	of project KEY, or of every project (None). A process that belongs to another project than its rule (_of_project is False) counts only
	for a rule with "scope": "machine"."""
	found, rules = [], _busy_rules(key)
	flags = PC.regex_flags()
	for r in processes.proc_rows():
		if r["pid"] == os.getpid() or not r["cmd"]:
			continue
		toks = processes.cmd_tokens(r["cmd"])
		if not toks:
			continue
		exe = processes.exe_name(r["cmd"])
		for project, b in rules:
			if (games_only and not b.get("game")) or not re.fullmatch(b.get("exe", ".*"), exe, flags):
				continue
			arg = b.get("arg")
			text = " ".join(toks[1:]) if arg is None else (toks[arg] if -len(toks) <= arg < len(toks) else "")
			if not re.search(b["regex"], text):
				continue
			if b.get("scope") != "machine" and _of_project(r, project) is False:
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


def _environment(key=None):
	"""Environment of the watcher or of a queued command: SESSION_MASTER_PROJECT_ID names the project KEY of the command or is absent, whatever
	project the session that started the watcher had selected. None = unchanged (no added projects)."""
	if not home.PROJECTS:
		return None
	env = {k: v for k, v in os.environ.items() if k != "SESSION_MASTER_PROJECT_ID"}
	return dict(env, SESSION_MASTER_PROJECT_ID=key) if key else env


def _start_watcher(owner):
	"""Start the detached watcher of the queue and register it for OWNER; return its pid."""
	# 9.3.0 (kit gap 4): DETACHED (new session, parent = init, own log), so it outlives the session that queued it; registered as
	# detached -> `claim` adopts it like other detached processes
	from smk.base import suspension
	if suspension.active():
		return None
	spawned = processes.spawn_detached([sys.executable, "-I", os.path.join(home.KIT_DIR, "master.py"), "after-demo-watch"], AFTER_LOG, _environment())
	deadline = time.monotonic() + 3
	while time.monotonic() < deadline:
		rec = locking.read_json(AFTER_WATCH_PID, {})
		if isinstance(rec, dict) and rec.get("pid") == spawned and processes.identity_state(spawned, rec.get("lstart")) == "alive":
			try:
				registry.proc_add(owner, spawned, "after-demo queue watcher (runs queued commands when the open demo closes)", log=AFTER_LOG, detached=True)
			except (KitError, SystemExit):
				pass
			break
		if PC.pid_alive(spawned) is False or not locking.read_json(AFTER_Q, []):
			break
		time.sleep(0.05)
	return spawned


def _queue():
	"""The queued commands; [] only without a queue file, or for a damaged one, which is copied aside first. OSError when it cannot be read."""
	sf = PC.state_files()
	status, q, why = sf.load_json(AFTER_Q, list)
	if status == "unreadable":
		raise OSError("%s could not be read (%s)" % (AFTER_Q, why))
	if status == "damaged":
		sf.backup_damaged(AFTER_Q, why)
	return q if status == "ok" else []


def after_demo_add(cmd, pid=None, owner="master"):
	"""Queue CMD to run when the open demo (or the given PID) is gone, and start the detached watcher."""
	_command_timeout()
	key = demo_project()
	os.makedirs(home.STATE_DIR, exist_ok=True)
	if pid is not None and not processes.alive(pid):
		raise KitError(f"pid {pid} is not running")
	with open(master_lock.GUARD, "a+") as g:
		locking.lock_ex(g)
		q = _queue()
		try:
			with open(AFTER_SEQ) as counter:
				last = int(counter.read().strip() or 0)
		except Exception:
			last = 0
		sf = PC.state_files()
		ids = [x.get("id") for x in q if isinstance(x, dict)] + [r.get("id") for _, r, _ in sf.read_jsonl(AFTER_DONE, sf.is_object, errors="replace") if r]
		seq = max([last] + [i for i in ids if isinstance(i, int)]) + 1	# above every id in use, also when the counter file is damaged
		sf.write_file(AFTER_SEQ, str(seq))
		q.append({"id": seq, "cmd": cmd, "cwd": os.getcwd(), "pid": pid, "lstart": processes.proc_start_time(pid) if pid else None,
		          "from": owner, "added": timefmt.format_local(), **({"project_id": key} if key else {})})
		locking.write_json(AFTER_Q, q)
		pos = len(q)
	spawned = None if _watcher_running() else _start_watcher(owner)
	wait = f"pid {pid} ends" if pid else "no demo is open (" + ("a demo is open now" if busy_matches(key=key) else "none open now" + (": starts at once" if pos == 1 else "")) + ")"
	if pos > 1:
		wait += f" and the {pos - 1} command(s) before it are done"
	print(f"queued #{seq} (position {pos}): {cmd!r}; runs when {wait}; log {AFTER_LOG}; watcher {'started DETACHED pid ' + str(spawned) if spawned else 'already running'}")
	signals.emit("after_demo_queued", id=seq, command=cmd, pid=pid, owner=owner, position=pos, log_path=AFTER_LOG,
	             queue_path=AFTER_Q)	# 10.1.0
	return seq


def _command_timeout():
	"""Reject invalid limits before queuing or claiming a command."""
	value = home.TOOLING.get("after_demo_timeout_seconds", 3600)
	if type(value) not in (int, float) or not 0 < value < float("inf"):
		raise KitError("tooling.after_demo_timeout_seconds must be positive and finite")
	return value


def _watch_guard(g, stop):
	"""Keep retrying a busy registry lock while allowing shutdown between attempts."""
	while not PC.lock_ex(g, timeout=0.25):
		stop()


def _finish(e, q, rc, reason=None):
	"""Write the result before dropping the durable start marker. Caller holds the guard."""
	sf = PC.state_files()
	if e.get("started") and reason == "watcher interrupted" and any(
	        row and row.get("id") == e["id"] for _, row, _ in sf.read_jsonl(AFTER_DONE, sf.is_object, errors="replace")):
		locking.write_json(AFTER_Q, q[1:])
		return
	row = dict(id=e["id"], cmd=e["cmd"], rc=rc, finished=timefmt.format_local())
	if reason:
		row.update(outcome="uncertain", reason=reason)
		_log(f"#{e['id']} outcome uncertain ({reason}), review before retrying")
	else:
		_log(f"#{e['id']} finished rc={rc}")
	sf.append_jsonl(AFTER_DONE, [row], fsync=True)
	locking.write_json(AFTER_Q, [x for x in q if x["id"] != e["id"]])


def after_demo_watch():
	"""Run each command at most once. A cleared head or stop request cancels an outstanding wait."""
	from smk.base import suspension
	poll = min(1, float(os.environ.get("AFTER_DEMO_POLL", "3")))
	timeout, successor = _command_timeout(), None
	with open(AFTER_WATCH_LOCK, "a+") as wfd, PC.stop_requests() as requested:
		def stop():
			requested()
			if suspension.active():
				raise PC.StopRequested(15)
		try:
			for _ in range(10):
				stop()
				if locking.lock_try(wfd):
					break
				time.sleep(0.3)
			else:
				return
			locking.write_json(AFTER_WATCH_PID, {"pid": os.getpid(), "lstart": processes.proc_start_time(os.getpid())})
			_log(f"watcher pid {os.getpid()} started")
			successor = _watch_queue(wfd, stop, poll, timeout)
		except PC.StopRequested:
			_log("watcher stopped")
	if successor:
		_start_watcher(successor)


def _queued_project(entry):
	"""(project whose demos the queued command ENTRY waits for, None = every project; False when that project is not registered)."""
	key = entry.get("project_id")
	return key, key in (None, "home") or bool(home.PROJECTS and key in home.PROJECTS.rows)


def _watch_queue(wfd, stop, poll, timeout):
	"""Recheck the queue head under the guard at every poll, including the claim. Return None at the end of the queue, else (the settings in
	the configuration files changed) the owner of the head: a new watcher, which reads them, goes on."""
	head, quiet, stamp, held, ends = None, 0, None, None, PC.EndWatch()
	while True:
		stop()
		now = home.config_stamp()
		changed = now != stamp and home.config_changed()
		stamp = now
		with open(master_lock.GUARD, "a+") as g:
			_watch_guard(g, stop)
			try:
				q = _queue()
			except OSError:
				q = None
			if q is not None and not q:
				locking.lock_un(wfd)	# released under the guard: an add that comes later starts a new watcher
				_log("queue empty, watcher ends")
				return
			if q is not None:
				e = q[0]
				if changed:
					_log("configuration changed, a new watcher goes on")
					return e.get("from") or "master"
				if e.get("started"):
					_finish(e, q, None, "watcher interrupted")
					continue
				key, known = _queued_project(e)
				if e["id"] != head:
					head, quiet = e["id"], 0
				if quiet >= 2:
					stop()
					e["started"] = timefmt.format_local()
					locking.write_json(AFTER_Q, q)
		if q is None:	# the queue cannot be read now: ask again
			stop()
			time.sleep(poll)
			continue
		if quiet < 2:
			if not known:	# nobody knows its demos: it waits until the project is registered or the queue is cleared
				if held != head:
					_log(f"#{e['id']} waits: project {key} is not registered")
				held = head
			elif e.get("pid"):
				if processes.proc_ended(e):
					quiet = 2
					continue
			else:
				quiet = 0 if busy_matches(key=key) else quiet + 1
			stop()
			ends.wait([e["pid"]] if known and e.get("pid") else [], poll)
			continue
		_log(f"#{e['id']} start: {e['cmd']}")
		cwd = e.get("cwd") or home.REPO
		rc, reason = None, None
		try:
			stop()
			if not os.path.isdir(cwd):
				raise OSError("command not run, its working directory is gone: " + cwd)
			with open(AFTER_LOG, "a") as lf:
				rc = processes.run_shell(e["cmd"], cwd, lf, timeout=timeout, stop=stop,
				                         env=agent_env.clean(_environment(key) or os.environ, agent_env.allowed(home.CONFIG, home.PROJECTS, key))[0])
		except subprocess.TimeoutExpired:
			rc, reason = 124, "command timeout"
		except PC.StopRequested as exc:
			rc, reason = exc.code, "stop requested"
		except OSError as exc:
			reason = str(exc)
		while True:
			with open(master_lock.GUARD, "a+") as g:
				_watch_guard(g, stop)
				try:
					q = _queue()
				except OSError:	# not readable now: the result is kept until it is
					q = None
				if q is not None:
					_finish(e, q, rc, reason)
					break
			stop()
			time.sleep(poll)
		signals.emit("after_demo_done", id=e["id"], command=e["cmd"], rc=rc, owner=e.get("from"), log_path=AFTER_LOG,
		             done_path=AFTER_DONE)	# 10.1.0 (in the detached watcher process)


def after_demo_list():
	"""Print the watcher state, whether a demo is open (of the project that `demo-open` would answer for), the queue and the last log lines."""
	q, asked = locking.read_json(AFTER_Q, []), demo_project()
	busy = busy_matches(key=asked)
	print(f"watcher: {'RUNNING' if _watcher_running() else 'not running'}; demo open now{' in ' + asked if asked else ''}: {'YES ' + str(busy[:2]) if busy else 'no'}")
	for e in q:
		key, known = _queued_project(e)
		wait = "project %s, which is not registered" % key if not known else "pid %s" % e["pid"] if e.get("pid") else "no demo open" + (" in " + key if key else "")
		print(f"#{e['id']} (added {e['added']}, from {e['from']}) waits for {wait}: {e['cmd']}")
	if not q:
		print("queue empty")
	for l in registry.tail(AFTER_LOG, 4):
		print(f"    log| {l}")


def after_demo_clear():
	"""Empty the after-demo queue."""
	with open(master_lock.GUARD, "a+") as g:
		locking.lock_ex(g)
		q = _queue()
		started = [e for e in q if e.get("started")]
		n = len(q) - len(started)
		locking.write_json(AFTER_Q, started)
	print(f"cleared {n} queued command(s) (a command already running continues)")
