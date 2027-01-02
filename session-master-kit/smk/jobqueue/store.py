"""The queue's shared files, its settings, and what the page and the command line show and change.

All of it lies in <state root>/machine/queue (mode 0700), the same for every project of the user (only a throwaway state folder, in a
temporary or agent work folder, has its own): queue.json (the jobs), machines.json (the last
look at each machine), runners.json (the machine list of the project that has one), logs/N.log.
SMK_QUEUE_DIR names another folder, SMK_QUEUE_SETTINGS a JSON file with the "machine" settings."""
import hashlib
import collections
import glob
import json
import marshal
import math
import os
import re
import shutil
import sys
import tempfile
import time

from smk.base import platform_compat as PC
from smk.base import timefmt
from smk.base.errors import KitError
from smk.jobqueue import queue_text
from smk.jobqueue import waiters
from smk.jobqueue.plan import STOPPED, STOPPING
from smk.session import home
from smk.session.home import P

FINAL = queue_text.FINAL
ACTIVE = ("copying", "running")
DEFAULTS = {"interval": 12.0, "idle_interval": 60.0, "lost_after": 120.0, "lost_max": 3, "keep_days": 7.0, "keep_jobs": 200,
            "starve_minutes": 10.0, "held_wait_minutes": 10.0, "drain_when_waiting": 8.0, "fair_agents": 1.0, "max_pressure": 50.0, "max_disk_pressure": 40.0,
            "wait_bound_minutes": 60.0, "search_ms": 100.0, "keep_minutes": 0.0, "best_fit": 0.0, "in_order": 0.0, "fresh_seconds": 60.0, "log_mb": 5.0, "minutes": 60.0, "timeout": 30.0, "cache_days": 14.0,
            "require_why_main": True}
AGENTS = {"max": 8, "min_free_mem_pct": 35, "min_disk_gb": 10, "gap_seconds": 90, "settle_seconds": 300, "load_per_agent": 2,
          "mem_per_agent_gb": 0.5, "min_quota_pct": 10}	# "machine": {"agents": {...}}: the start queue of agent jobs (starts.py)


def _throwaway():
	"""The state folder named by the environment when it is a throwaway one (in a temporary or agent work folder, and no state root is
	named): it has a queue of its own and never reaches the queue of the user. Else None."""
	state = P.env_state_dir()
	if not state or os.environ.get("SESSION_MASTER_STATE_ROOT"):
		return None
	real = os.path.realpath(state)
	places = (tempfile.gettempdir(), "/tmp", "/var/tmp", "/var/folders", os.environ.get("SMK_AGENT_WORK"))
	return state if any(P.path_inside(real, os.path.realpath(p)) for p in places if p) else None


def origin(row):
	"""Use the submitting installation even when another kit serves this machine."""
	if "origin_home" in row or "origin_v" in row:
		root = row.get("origin_home")
		if row.get("origin_v") == 1 and isinstance(root, str) and os.path.isabs(root) and os.path.realpath(root) == root:
			return root
		return None
	state = row.get("state_dir")
	owner = P.state_owner(state) if isinstance(state, str) and state else None
	if owner and os.path.isabs(owner) and os.path.isfile(os.path.join(owner, "session-master-kit", "master.py")):
		return os.path.realpath(owner)
	return None


def stop_requested(row):
	"""Ambiguous ownership blocks new starts but never authorizes cancelling a running program."""
	from smk.base import suspension
	root = origin(row)
	return bool(root and os.path.isdir(root) and suspension.active(root))


def blocked(row):
	"""No dispatch on behalf of an unknown installation."""
	from smk.base import suspension
	root = origin(row)
	return not root or not os.path.isdir(root) or suspension.active(root)


def needs_exit(row):
	return unconfirmed(row) or row["state"] in ACTIVE and row.get("why") != STOPPED


def unconfirmed(row):
	"""Giving up a silent machine is not an exit receipt."""
	return row["state"] == "cancelled" and str(row.get("why")).startswith("given up: it may still run on ")


def suspend(row):
	"""Persist cancellation and manual holds using the queue's own fields."""
	if row["state"] in ACTIVE and not row["cancel"] and needs_exit(row) and stop_requested(row):
		row.update(cancel=True, why=STOPPING)
	elif row["state"] == "waiting":
		if "start" in row:
			row["start"]["held"] = {"by": "hand", "why": "emergency stop"}
		else:
			if not row.get("hold") and stop_requested(row):
				row["why"] = STOPPING
			row["hold"] = True


def location():
	"""Resolve without creating or changing the permissions of the queue."""
	return os.environ.get("SMK_QUEUE_DIR") or os.path.join(_throwaway() or P.state_root(), P.MACHINE_FOLDER, "queue")


def folder():
	"""The queue's folder, made when missing; OSError when another user owns it."""
	path = location()
	logs = os.path.join(path, "logs")
	if not os.path.isdir(logs):	# one look in place of makedirs on a folder that is there
		os.makedirs(logs, mode=0o700, exist_ok=True)
	if hasattr(os, "getuid"):
		found = os.stat(path)
		if found.st_uid != os.getuid():
			raise OSError("the queue folder belongs to another user: " + path)
		if found.st_mode & 0o077:
			os.chmod(path, 0o700)
	return path


def path(*parts):
	return os.path.join(folder(), *parts)


def _others():
	"""The other queue folders of this user that are not the one in use: those in the state folder of this process and in the folders
	below the state root. None for a queue folder named by SMK_QUEUE_DIR or a throwaway state folder."""
	if os.environ.get("SMK_QUEUE_DIR") or _throwaway():
		return []
	states = {home.STATE, P.env_state_dir()}
	try:
		states.update(e.path for e in os.scandir(P.state_root()) if e.is_dir())
	except OSError:
		pass
	seen, found = {os.path.realpath(folder())}, []
	for state in sorted(s for s in states if s):
		other = os.path.realpath(os.path.join(state, P.MACHINE_FOLDER, "queue"))
		if other not in seen and os.path.isdir(other) and not (hasattr(os, "getuid") and os.stat(other).st_uid != os.getuid()):
			found.append(other)
		seen.add(other)
	return found


def old_folders():
	"""The queue folders that a service of an earlier version may have used. With a named state root there are none: every version
	used the folder below it."""
	return [] if os.environ.get("SESSION_MASTER_STATE_ROOT") else _others()


def elsewhere():
	"""[{folder, waiting, running}] of the other queue folders that hold jobs that have not ended. Nothing there is changed."""
	found = []
	for other in _others():
		try:
			with open(os.path.join(other, "queue.json"), encoding="utf-8") as f:
				states_of = [j["state"] for j in json.load(f)["jobs"]]
		except (OSError, ValueError, KeyError, TypeError, RecursionError):
			continue
		running = sum(s in ACTIVE for s in states_of)
		if running or "waiting" in states_of:
			found.append({"folder": other, "waiting": states_of.count("waiting"), "running": running})
	return found


def take_over(other):
	"""Move the waiting jobs of the queue folder OTHER, which no service holds, into this queue, each once; return how many. Left there:
	running jobs, jobs that wait for one that has not succeeded or whose command cannot be read, and everything of a paused queue."""
	held = lock_service(other)
	if not held:
		return 0
	moved = []

	def change(old):
		if not isinstance(old.get("jobs"), list) or old.get("paused"):
			return None
		legacy = {id(j): j for j in old["jobs"] if "schema" not in j}
		queue_text.restore(old)
		numbers, done = {}, {j["id"] for j in old["jobs"] if j["state"] == "done"}
		for entry in sorted(old["jobs"], key=lambda j: j["id"]):
			if entry["state"] != "waiting" or any(n not in numbers and n not in done for n in entry["after"]):
				continue
			source = "%s:%d" % (old.get("id"), entry["id"])
			start = entry.get("start")
			refs = [(ref, int(ref[4:])) for ref in (start or {}).get("when", ()) if ref.startswith("job ") and ref[4:].isdigit()]
			if any(n not in numbers and n not in done for _, n in refs):
				continue

			try:	# the long words of its command, before a job names them here
				for word in [entry["argv"][i].partition(":")[2] for i in entry.get("blobs") or ()]:
					os.makedirs(path("blobs"), mode=0o700, exist_ok=True)
					PC.replace_atomic(shutil.copyfile(os.path.join(other, "blobs", word), path("blobs", word + ".part")), path("blobs", word))
			except OSError:
				continue	# it stays there

			def add(state):
				# named by its source: a move that was cut off after this write does not add the job a second time
				there = next((j["id"] for j in state["jobs"] if j.get("taken_from") == source), None)
				if there is not None:
					return there
				number, state["next"] = state["next"], state["next"] + 1
				moved_start = {}
				if refs:	# "job N" means another job here: renumbered; one that has succeeded needs no condition
					named = dict(refs)
					moved_start["start"] = dict(start, passed={}, when=["job %d" % numbers[named[r]] if r in named else r
					                                         for r in start["when"] if r not in named or named[r] in numbers])
				imported = dict(entry, **moved_start, id=number, taken_from=source, waiter=None,
				                after=[numbers[n] for n in entry["after"] if n in numbers])
				if blocked(imported):
					suspend(imported)
				state["jobs"].append(imported)
				return number

			numbers[entry["id"]] = update(add, legacy_transfer=id(entry) in legacy)
			finish(entry, "cancelled", why="taken over as job %d of the shared queue" % numbers[entry["id"]])
			moved.append(entry)
		return queue_text.persist(old, legacy) if moved else None

	try:
		if os.path.exists(os.path.join(other, "queue.json")):
			PC.state_files().update_json(os.path.join(other, "queue.json"), change)
	finally:
		PC.lock_un(held)
		held.close()
	return len(moved)


def elsewhere_line(row):
	return "WARNING: another queue folder holds jobs that have not ended (%d waiting, %d running) and nothing here runs them: %s" % (
		row["waiting"], row["running"], row["folder"])


def read(name):
	return PC.state_files().read_json(path(name), {}, dict)


def write(name, value):
	if name == "runners.json":
		read(name)
		value = dict(value, schema=1)
	PC.state_files().write_file(path(name), json.dumps(value, ensure_ascii=False))


_READ_AGAIN = object()	# no block given: read the settings now; None is a given block: there is none


def _machine_config():
	name = os.environ.get("SMK_QUEUE_SETTINGS")
	if name:
		return PC.state_files().read_json(name, {}, dict).get("machine")
	config = home.CONFIG
	try:
		if home.config_changed():	# the service reads an edited machine list without a restart
			from smk.project import config as project_config
			config = project_config.load_config(home.PROJECT, home.KIT_DIR)
	except Exception:
		pass
	return config.get("machine")


def metrics_settings(block=_READ_AGAIN):
	"""The settings "machine": {"metrics": {...}}: this project's, else those the project with the machine list published."""
	raw = _machine_config() if block is _READ_AGAIN else block
	if isinstance(raw, dict) and raw.get("runners"):
		return raw.get("metrics")
	return read("runners.json").get("metrics")


def metrics_path():
	"""$SMK_METRICS_DB, else metrics.sqlite beside the queue folder: a folder reached by a link keeps it beside the real one."""
	queue = os.path.normpath(folder())	# a link with "/" or "/." after it is not seen as one
	return os.environ.get("SMK_METRICS_DB") or os.path.join(os.path.dirname(os.path.realpath(queue) if os.path.islink(queue) else queue), "metrics.sqlite")


PLACE = "@agents"	# the built-in place of this computer where agent jobs run; no machine of the settings may have this name


def own_settings(block=_READ_AGAIN):
	"""(runners, queue settings) of this project's config, both empty when it names no machine."""
	raw = _machine_config() if block is _READ_AGAIN else block
	raw = raw if isinstance(raw, dict) else {}
	rows = raw.get("runners") if isinstance(raw.get("runners"), list) else []
	runners, seen = [], set()
	for row in rows:
		if not (isinstance(row, dict) and isinstance(row.get("name"), str) and row["name"] and row["name"] != PLACE and row["name"] not in seen):
			continue
		ssh = row.get("ssh")
		if ssh is not None and not (isinstance(ssh, list) and ssh and all(isinstance(a, str) for a in ssh)):
			continue
		if ssh is None and not row.get("local"):
			continue
		seen.add(row["name"])
		runners.append(row)
	runners.sort(key=lambda r: _number(r.get("order"), 100))
	return runners, raw.get("queue") if isinstance(raw.get("queue"), dict) and runners else {}


def _number(value, default):
	return value if type(value) in (int, float) and 0 <= value <= 1e12 else default


def agent_settings(block=_READ_AGAIN):
	"""The settings of the agent rows, of this project only: another project's service does not start this one's agents."""
	raw = _machine_config() if block is _READ_AGAIN else block
	raw = raw.get("agents") if isinstance(raw, dict) else None
	raw = raw if isinstance(raw, dict) else {}
	tooling = home.CONFIG.get("tooling")
	load = _number(tooling.get("max_load") if isinstance(tooling, dict) else None, home.TOOLING["max_load"])
	out = {k: _number(raw.get(k), v) for k, v in AGENTS.items()}
	launchers = raw.get("launchers") if isinstance(raw.get("launchers"), dict) else {}
	return dict(out, max_load=_number(raw.get("max_load"), load), enabled=raw.get("enabled") is True,
	            launchers={k: v for k, v in launchers.items() if isinstance(v, list) and v and all(isinstance(a, str) for a in v)})


def settings(own=None):
	"""(runners, queue settings with defaults): this project's, else those the project with a machine list published."""
	runners, extra = own or own_settings()
	if not runners:
		shared = read("runners.json")
		runners, extra = shared.get("runners") or [], shared.get("queue") or {}
	cfg = {k: _number(extra.get(k), v) for k, v in DEFAULTS.items()}
	return runners, dict(cfg, require_why_main=_why_kinds(extra.get("require_why_main")))


def _why_kinds(value):
	"""The kinds of job that need a reason to be a main job: true (the default) = test, a list of kinds, false = none."""
	if value is False:
		return []
	return value if isinstance(value, list) and all(isinstance(k, str) for k in value) else ["test"]


def main_reasons(ended, since):
	"""(how many main jobs of ENDED ran and ended after SINCE, [[reason, jobs]] of the three most frequent reasons)."""
	ran = [j for j in ended if "start" not in j and j.get("class") != "background" and j["started_ts"] and (j["ended_ts"] or 0) > since]
	said = collections.Counter(j["why_main"] for j in ran if j.get("why_main"))
	return len(ran), [list(row) for row in said.most_common(3)]


# ---- the jobs ----

def _empty():
	return {"id": None, "next": 1, "paused": False, "paused_machines": [], "jobs": []}


def _old_place(state):
	"""STATE with the agent rows of an earlier queue, which named their place "agents", moved to PLACE."""
	for row in state["jobs"]:
		if "start" in row:
			if row["only"] == ["agents"]:
				row["only"] = [PLACE]
			if row["machine"] == "agents":
				row["machine"] = PLACE
	return state


def _whole(state):
	"""ValueError when a row of the job list is no job."""
	if not all(isinstance(row, dict) for row in state["jobs"]):
		raise ValueError("%s holds a row which is no job and is not changed; repair it or move it aside" % path("queue.json"))


def load():
	"""The queue; each caller gets its own copy."""
	def prepared(state):
		_whole(state)
		return _old_place(queue_text.restore(state))

	return queue_text.load(path("queue.json"), prepared) or _empty()


def unfinished(number, seen):
	"""queue_text.unfinished for the queue."""
	return queue_text.unfinished(path("queue.json"), number, seen)


def mark():
	return queue_text.mark(path("queue.json"))


def update(change, *, legacy_transfer=False):
	"""Change the queue under its lock: CHANGE(state) returns a value for the caller; an exception keeps the file as it was."""
	result, ended = [], []

	def apply(state):
		if not isinstance(state.get("jobs"), list):
			if state:
				raise ValueError("%s holds no job list and is not changed; repair it or move it aside" % path("queue.json"))
			state = _empty()
		_whole(state)
		legacy = {id(j): j for j in state["jobs"] if "schema" not in j}
		queue_text.restore(state)
		before = marshal.dumps(state, 2)	# version 2: equal values give equal bytes; many times cheaper than a sorted dump
		_old_place(state)
		state["id"] = state.get("id") or os.urandom(4).hex()
		result.append(change(state))
		if legacy_transfer:
			for row in state["jobs"]:
				if row["id"] == result[-1]:
					legacy[id(row)] = row
		ended[:] = [(j["id"], end_text(j["id"], j) if j["state"] in FINAL else None) for j in state["jobs"] if j.get("waiter")]
		if marshal.dumps(state, 2) != before:
			return queue_text.persist(state, legacy)
		_end_notes(ended)	# nothing to write: repair the notes while the lock is held
		return None

	def written(name, state, text):
		queue_text.Codec.written(name, state, text)
		_end_notes(ended)	# under the lock: an older update never follows a newer one

	codec = type("Codec", (queue_text.Codec,), {"written": staticmethod(written)})
	PC.state_files().update_json(path("queue.json"), apply, codec=codec)
	return result[0]


def job(state, number):
	return next((j for j in state["jobs"] if j["id"] == number), None)


BLOB = 3000	# a word of a command longer than this is kept once beside the queue file, not in every job


def shrink(job):
	"""Keep the long words of JOB's command as files named by their content; the job names them. Nothing while the running service
	is one which does not read them."""
	rec = read("service.json")
	if rec.get("pid") and not rec.get("blobs") and service_alive():
		return
	argv, named = list(job["argv"]), []
	for i, word in enumerate(argv):
		data = word.encode("utf-8", "surrogateescape")
		if len(data) <= BLOB:
			continue
		sha = hashlib.sha256(data).hexdigest()
		name = path("blobs", sha)
		os.makedirs(os.path.dirname(name), mode=0o700, exist_ok=True)
		if not os.path.exists(name):
			handle, part = tempfile.mkstemp(dir=os.path.dirname(name))
			with os.fdopen(handle, "wb") as f:
				f.write(data)
			PC.replace_atomic(part, name)
		os.utime(name)	# the clean-up leaves new ones alone: the job is not in the queue yet
		argv[i] = "@blob:" + sha
		named.append(i)
	if named:
		job.update(argv=argv, blobs=named)


def command(job):
	"""The words of JOB's command, the long ones read back; OSError when a file is gone."""
	argv = list(job["argv"])
	for i in job.get("blobs") or ():
		try:
			with open(path("blobs", argv[i].partition(":")[2]), "rb") as f:
				argv[i] = f.read().decode("utf-8", "surrogateescape")
		except FileNotFoundError as ex:
			raise ValueError("a part of the command is gone: %s" % ex.filename)
	return argv


def drop_blobs():
	"""Remove the files which no job names any more, an hour after their last use."""
	try:
		entries = list(os.scandir(path("blobs")))
	except OSError:
		return
	state = load()
	if not state.get("id"):	# no queue file, or one that cannot be read: nobody knows what is used
		return
	used = {j["argv"][i].partition(":")[2] for j in state["jobs"] for i in j.get("blobs") or ()}
	for entry in entries:
		try:
			if entry.name not in used and entry.stat().st_mtime < time.time() - 3600:
				os.unlink(entry.path)
		except OSError:
			pass	# the worker of another machine removed it, or it is no file


def reservation(job):
	"""True for a job that only holds room for work run outside (QUEUE_HOLD=1)."""
	return job["argv"][:2] == ["env", "QUEUE_HOLD=1"]


def elapsed(job):
	"""Seconds since JOB started, for its time limit: not more than the monotonic clock saw, so that a clock step forward expires
	nothing. A monotonic value of before a restart of this computer is larger than the present one and is not used."""
	since = job.get("started_mono")
	if since is None or time.monotonic() < since:
		return max(0.0, time.time() - (job["started_ts"] or 0))
	return time.monotonic() - since	# the wall clock is larger after a restart, and a smaller one was set back


def bound(job, cfg):
	"""The one rule for a job not seen as ended: True while it stays with its machine although that one may be silent or gone from the list.
	A start without an answer: until the machine answers. A confirmed one: until its time limit plus lost_after, unless it is --repeatable
	(a reservation only when every process waiting for it has ended). `queue cancel ID --give-up` ends both."""
	if "start" in job or job["state"] not in ACTIVE:	# an agent row has a rule of its own (agent_job.py)
		return False
	if job.get("unsure"):
		return True
	if job.get("abandoned") or job["state"] != "running":
		return False
	if job.get("repeatable") and not (reservation(job) and not waiters.abandoned(job, log_file(job["id"]))):
		return False
	return elapsed(job) < job["minutes"] * 60 + cfg["lost_after"]


def leave_works(entry):
	"""The attempt of ENTRY ends without its program having ended its work: the machines end what it declared (queue works). A row is
	[machine, name, declared at, end of the attempt]: what began after that end is other work, whatever its name."""
	if entry.get("started"):
		entry["end_works"] = [*(entry.get("end_works") or ()), *([*row[:3], time.time()] for row in entry.pop("started"))]


LEFT_DAYS = 30	# an ended job stays in the list so long while a machine still has to end its work


def left_works(job, now):
	"""True while a machine still has to end work of the ended JOB."""
	return any(now - row[-1] < LEFT_DAYS * 86400 for row in job.get("end_works") or ())


def finish(entry, state, code=None, why=None):
	# `queue finish`: the job was ended here only because its work, run outside, had ended
	ended = entry.pop("end_code", None)
	if state == "cancelled" and ended is not None:
		state, code, why = "done" if ended == 0 else "failed", ended, None if ended == 0 else "exit code %d" % ended
		if ended and reservation(entry):	# a released reservation: the work outside had its own result
			state, why = "done", "released; the work it held room for ended with exit code %d" % ended
	if entry["state"] == "waiting":
		from smk.jobqueue import plan
		plan.note_wait(entry, None, time.time())
	if ended is None and (state == "cancelled" or why == "time limit" or code is None):	# no exit code: nobody saw its program end
		leave_works(entry)
	entry.pop("started", None)	# ended by its own program: a later attempt has nothing to end
	if state == "cancelled" and entry.get("abandoned"):
		why = why or "the process waiting for it has ended"
	entry.pop("away", None)
	entry.update(state=state, exit_code=code, why=why, ended_ts=time.time(), cancel=False)


def requeue(entry, why):
	"""Put the job back for another attempt at its original queue age."""
	if entry.get("machine") is None:
		entry.pop("copied", None)
	else:
		entry["copied"] = entry["machine"]	# its files are cached there
	entry.pop("away", None)
	entry.pop("started_mono", None)
	entry.pop("works", None)
	entry.pop("hold", None)
	leave_works(entry)
	entry.pop("abandoned", None)
	if "declared" in entry:	# it asks again for what was declared: the measured need is found anew at the next start
		entry["cpus"], entry["mem_gb"] = entry.pop("declared")
	entry.update(state="waiting", machine=None, run=None, unsure=False, exit_code=None, why=why, started_ts=None, ended_ts=None, cancel=False,
	             attempt=entry["attempt"] + 1)


def history():
	"""The run times of earlier jobs (estimate.py)."""
	return read("history.json")


def remember_run(entry, machine):
	"""Add the successful run of ENTRY on MACHINE to the history."""
	from smk.jobqueue import estimate
	if not entry.get("started_ts") or "start" in entry:
		return
	copy = entry.get("copy_s") or 0

	def change(rows):
		estimate.note(rows, entry, machine, max(time.time() - entry["started_ts"], 0), copy, time.time(), entry.get("use"))
		return rows

	PC.state_files().update_json(path("history.json"), change)


def note_file(number):
	return path("logs", "%d.end" % number)


def end_text(number, entry):
	"""(exit code, last line) for the one who waits for job NUMBER; ENTRY None: it is not in the list."""
	if entry is None:
		return 1, "queue job %d is not in the queue" % number
	ended = entry["ended_ts"] or 0
	took = (ended - (entry["started_ts"] or ended)) / 60
	code = 0 if entry["state"] in ("done", "reported") else 130 if entry["state"] == "cancelled" else entry["exit_code"] or 1
	return code, "\nqueue job %d %s on %s, exit code %s, %.1f min%s" % (
		number, entry["state"], entry["machine"], entry["exit_code"], took, " (%s)" % entry["why"] if entry["why"] else "")


def _end_notes(rows):
	"""Keep the notes for smk/cli/queue_waiter.py: ROWS are (number, end_text or None while the job has not ended)."""
	folder_ = path("logs")
	for number, end in rows:
		name = os.path.join(folder_, "%d.end" % number)
		try:
			if end is None:
				if os.path.exists(name):	# started again
					os.remove(name)
			elif not os.path.exists(name):
				PC.state_files().write_file(name, ("%d\n%s" % end).encode("utf-8"), fsync=False)
		except OSError:
			pass	# the waiter asks again


def end_note(number):
	"""Write or remove the note of job NUMBER as its state in the queue asks."""
	with PC.state_files().locked(path("queue.json")):	# the state and its note belong together
		entry = job(load(), number)
		try:
			os.remove(note_file(number))	# a failure may count as done later: written anew
		except OSError:
			pass
		_end_notes([(number, None if entry and entry["state"] not in FINAL else end_text(number, entry))])


def log_file(number):
	return path("logs", "%d.log" % number)


def log_text(number, limit=200000):
	"""The last LIMIT bytes of a job's log as text."""
	try:
		with open(log_file(int(number)), "rb") as f:
			f.seek(max(0, os.fstat(f.fileno()).st_size - limit))
			return f.read().decode("utf-8", "replace")
	except (OSError, ValueError):
		return ""


def needed(state):
	"""The numbers of the jobs that a job which is not finished waits for, by --after or --when."""
	live = [j for j in state["jobs"] if j["state"] not in FINAL]
	return {n for j in live for n in j["after"]} | {int(ref[4:]) for j in live if "start" in j for ref in j["start"]["when"] if ref.startswith("job ")}


def brief_copy(number, name):
	return path("briefs", str(number), name)


RECORD = ("id", "run", "title", "state", "attempt", "added_ts", "started_ts", "ended_ts", "after", "blocked", "tree_digest", "start")
RECORD_DAYS = 8
RECORD_BYTES = 4 * 1024 * 1024


def command_digest(argv):
	return hashlib.sha1(json.dumps(argv).encode("utf-8")).hexdigest()


def keep_record(jobs, now):
	"""Keep what the daily check reads of the jobs which are dropped, for RECORD_DAYS days (ended.jsonl). Never fails the queue."""
	if not jobs:
		return
	try:
		name = path("ended.jsonl")
		from smk.base import local_rows
		local_rows.append(name, ())
		if os.path.exists(name) and (os.path.getsize(name) > RECORD_BYTES or not _recent(_first_line(name), now)):
			with open(name, encoding="utf-8", errors="replace") as f:
				kept = [line for line in f if _recent(line, now)]
			while sum(map(len, kept)) > RECORD_BYTES:
				del kept[:len(kept) // 2 + 1]
			PC.state_files().write_file(name, "".join(kept))
		with open(name, "a", encoding="utf-8") as f:
			for job in jobs:
				row = {k: job[k] for k in RECORD if k in job}
				if job.get("argv"):	# the identity of the command, not its text
					row["command"] = command_digest(job["argv"])
				if "start" in row:
					row["start"] = True
				f.write(json.dumps(dict(row, schema=1)) + "\n")
	except KitError as ex:
		print(f"Queue history unchanged: {ex}", file=sys.stderr)
		return False
	except (OSError, ValueError):
		pass


def _first_line(name):
	with open(name, encoding="utf-8", errors="replace") as f:
		return f.readline()


def _recent(line, now):
	try:
		return (json.loads(line).get("ended_ts") or 0) > now - RECORD_DAYS * 86400
	except (ValueError, AttributeError):
		return False


def tidy(state, cfg):
	"""Drop finished jobs, and their logs, beyond the age and number limits."""
	old = time.time() - cfg["keep_days"] * 86400
	ended = sorted((j for j in state["jobs"] if j["state"] in FINAL), key=lambda j: j["ended_ts"] or 0, reverse=True)
	wanted, now = needed(state), time.time()
	gone = {j["id"] for i, j in enumerate(ended) if (i >= cfg["keep_jobs"] or (j["ended_ts"] or 0) < old) and j["id"] not in wanted
	        and not left_works(j, now) and not ((unconfirmed(j) or j.get("why") == STOPPED or j.get("end_works")) and stop_requested(j))}
	if keep_record([j for j in state["jobs"] if j["id"] in gone], time.time()) is False:
		return	# retain the expired jobs and logs until the history can accept them
	state["jobs"] = [j for j in state["jobs"] if j["id"] not in gone]
	for number in gone:
		for name in (log_file(number), note_file(number), path("logs", "%d.base" % number), *glob.glob(glob.escape(log_file(number)) + ".beat-*")):
			try:
				os.remove(name)
			except OSError:
				pass
		shutil.rmtree(path("briefs", str(number)), ignore_errors=True)


# ---- actions ----

def _move(state, entry, where, other):
	"""Give ENTRY another place among the waiting jobs of its group (agent rows and reminders, or jobs for machines): the pairs of
	priority and rank stay where they are in the list, the jobs move below them."""
	from smk.jobqueue import plan
	if entry["state"] != "waiting":
		raise ValueError("job %d does not wait" % entry["id"])
	group = sorted((j for j in state["jobs"] if j["state"] == "waiting" and ("start" in j) == ("start" in entry)), key=plan.order)
	places, at = [(j["priority"], j.get("rank", j["id"])) for j in group], group.index(entry)
	group.pop(at)
	if where in ("up", "down"):
		at += 1 if where == "down" else -1
		if not 0 <= at <= len(group):
			raise ValueError("job %d is %s already" % (entry["id"], "last" if where == "down" else "first"))
	elif where == "before":
		target = job(state, other)
		if target not in group:
			raise ValueError("no such waiting job beside it: %s" % other)
		at = group.index(target)
	else:
		raise ValueError("move takes up, down, top or before ID")
	group.insert(at, entry)
	for j, (priority, rank) in zip(group, places):
		j.update(priority=priority, rank=rank)
	return "job %d is number %d of %d" % (entry["id"], at + 1, len(group))


def action(name, number=None, machine=None, where=None, other=None, code=None):
	"""cancel, finish (with CODE), give_up, retry, first, move (a job; WHERE: up, down, top, before OTHER); hold, release (a waiting job, by hand);
	pause_machine, resume_machine; pause, resume (the queue). Return a line; ValueError when impossible."""
	if name == "move" and where == "top":
		name = "first"
	old = name in ("finish", "move") and old_service()
	if old:
		raise ValueError(old)

	def change(state):
		if name in ("pause", "resume"):
			state["paused"] = name == "pause"
			return "queue %sd" % name
		if name in ("pause_machine", "resume_machine"):
			if machine not in [r["name"] for r in settings()[0]]:
				raise ValueError("unknown machine: %s" % machine)
			rows = set(state.get("paused_machines") or ()) - {machine}
			state["paused_machines"] = sorted(rows | ({machine} if name == "pause_machine" else set()))
			return "%s %s" % (machine, "paused: it starts no new job" if name == "pause_machine" else "resumed")
		entry = job(state, number) if type(number) is int else None
		if not entry:
			raise ValueError("no such job: %s" % number)
		if name in ("cancel", "finish", "give_up") and entry.get("state_dir", home.STATE) != home.STATE:
			raise ValueError("job %d belongs to another installation. End it there." % number)
		if name == "cancel":
			if entry["state"] in FINAL:
				raise ValueError("job %d has ended" % number)
			if entry.get("merged"):	# another caller waits for the same job: it goes on for that one
				entry["merged"] -= 1
				return "job %d goes on: another caller asked for the same job" % number
			if entry["state"] == "waiting":
				finish(entry, "cancelled")
				return "job %d cancelled" % number
			entry["cancel"] = True
			if entry.get("away") and not entry.get("unsure") and not (entry.get("why") == STOPPED and entry.get("outs")) and bound(entry, settings()[1]):
				if entry.get("why") == STOPPED:
					entry["why"] = None	# this cancellation came after resume
				return "job %d: %s does not answer; it is cancelled when that machine answers or its time limit is over (queue cancel %d --give-up does not wait)" % (
					number, entry["machine"], number)
			if entry.get("unsure"):
				return "job %d: its start on %s is not confirmed; it is cancelled when that machine answers (queue cancel %d --give-up does not wait)" % (
					number, entry["machine"], number)
			return "job %d: being cancelled" % number
		if name == "finish":
			if entry["state"] != "running" or entry["cancel"] or "start" in entry:
				raise ValueError("job %d is not a running job that can be finished" % number)
			entry.update(cancel=True, end_code=code)
			return "job %d: ending with exit code %d" % (number, code)
		if name == "give_up":
			unsure = entry.get("unsure")
			if entry["state"] not in ACTIVE or not (unsure or entry.get("away")):
				raise ValueError("job %d has no unconfirmed start and no silent machine to give up" % number)
			place = entry["machine"]
			finish(entry, "cancelled", why="given up: it may still run on %s" % place)
			entry["unsure"] = False
			return "job %d given up. %s, it may still run there, and a retry can then run it a second time" % (
				number, "If its start reached %s" % place if unsure else "%s does not answer" % place)
		if name == "retry":
			if entry["state"] not in FINAL:
				if entry.get("unsure"):
					raise ValueError("job %d has not ended: its start on %s is not confirmed. Retry when that machine has answered, or give the "
					                 "start up with queue cancel %d --give-up" % (number, entry["machine"], number))
				if entry.get("away") and bound(entry, settings()[1]):
					raise ValueError("job %d has not ended: it is bound to %s until that machine answers or its time limit is over, or give it up "
					                 "with queue cancel %d --give-up" % (number, entry["machine"], number))
				raise ValueError("job %d has not ended" % number)
			if entry["kind"] == "agent" and "start" in entry:
				from smk.jobqueue import starts
				why = starts.second_copy(entry)
				if why:
					raise ValueError("job %d is not retried, %s. A new run: `queue agent`" % (number, why))
			requeue(entry, None)
			waiters.clear(entry)	# else a dead one ends the new attempt
			entry.pop("full", None)
			entry.update(lost=0, tries=0, after=[])
			if "start" in entry:
				from smk.jobqueue import starts
				entry["start"].update(begun=None, told=[], later=None, run_seen=starts.newest_run(entry["start"].get("job")))
			return "job %d waits again" % number
		if name == "move":
			return _move(state, entry, where, other)
		if name == "works":
			there, slash, what = (where or "").rpartition("/")
			if entry["state"] in FINAL or not (slash or reservation(entry)):
				raise ValueError("job %d holds no place" % number)
			if not re.fullmatch(r"pgid:[1-9]\d*|[A-Za-z0-9][A-Za-z0-9_.-]*", what):
				raise ValueError("not the name of a container or pgid:N: %s" % where)
			if slash and there not in [r["name"] for r in settings()[0]]:
				raise ValueError("unknown machine: %s" % there)
			if not (there or entry.get("machine")):
				raise ValueError("job %d has no machine yet: name it as MACHINE/%s" % (number, what))
			row = [there or entry["machine"], what, time.time()]
			entry["started"] = [r for r in entry.get("started") or () if r[:2] != row[:2]] + [row]
			if row[0] == entry.get("machine"):
				entry["works"] = what
			return "job %d: its work runs in %s" % (number, where)
		if name in ("hold", "release"):
			if entry["state"] != "waiting":
				raise ValueError("job %d does not wait" % number)
			if "start" not in entry:	# a command job: its priority, rank and waited time stay, so its place does
				if name == "release" and not entry.get("hold"):
					raise ValueError("job %d is not held" % number)
				entry["hold"] = name == "hold"
				if not entry["hold"] and entry.get("why") == STOPPING:
					entry["why"] = None
				return "job %d %s" % (number, "held" if name == "hold" else "released")
			if name == "release" and entry["state_dir"] != home.STATE:
				raise ValueError("job %d belongs to another installation; release it there" % number)
			held = entry["start"]["held"]
			if name == "release" and (held or {}).get("by") != "hand":
				raise ValueError("the master must release job %d" % number if held else "job %d is not held by hand" % number)
			entry["start"]["held"] = held or {"by": "hand", "why": "by hand"} if name == "hold" else None
			return "job %d %s" % (number, "held" if name == "hold" else "released")
		if name == "first":
			if entry["state"] != "waiting":
				raise ValueError("job %d does not wait" % number)
			others = [j["priority"] for j in state["jobs"] if j is not entry and j["state"] == "waiting"]
			entry["priority"] = max([p + 1 for p in others] + [entry["priority"]])
			return "job %d goes first" % number
		raise ValueError("unknown action: %s" % name)

	return update(change)


# ---- the view ----

def _iso(stamp):
	return timefmt.format_local(stamp) if stamp else None


def view():
	"""The object of `queue status --json` and of GET /api/v2/queue."""
	from smk.jobqueue import plan
	from smk.jobqueue import starts
	runners, cfg = settings()
	state, seen = load(), read("machines.json")
	rows = plan.machines(runners, state, seen.get("machines") or {}, cfg)
	orders = plan.plan(state, rows, cfg, history=history())
	for m in rows:
		if m["name"] in orders["drain"]:
			note = "runs empty for job %d" % orders["drain"][m["name"]]
			m["reason"] = note if m["reason"] == "free" else "%s; %s" % (note, m["reason"])
	waiting = sorted((j for j in state["jobs"] if j["state"] == "waiting" and "start" not in j), key=plan.order)
	running = [j for j in state["jobs"] if j["state"] in ACTIVE]
	ended = sorted((j for j in state["jobs"] if j["state"] in FINAL), key=lambda j: j["ended_ts"] or 0, reverse=True)
	now = time.time()
	jobs = []
	for j in running + waiting + ended[:30]:
		refused = plan.refused(j, rows) if "start" not in j else {}
		tail = log_text(j["id"], 4000).rstrip() if j["state"] != "waiting" else ""
		why = orders["why"].get(j["id"]) if j["state"] == "waiting" else j.get("why")
		jobs.append({"id": j["id"], "title": j["title"], "project": j["project"], "task": j["task"], "agent": j["agent"], "state": j["state"],
		             "machine": j["machine"], "allowed": [m["name"] for m in rows if m["name"] not in refused] if "start" not in j else [starts.PLACE],
		             "refused": [{"machine": k, "why": v} for k, v in refused.items()], "needs": j["needs"], "cpus": j["cpus"],
		             "mem_gb": j["mem_gb"] if math.isfinite(j["mem_gb"]) else None, "priority": j["priority"], "after": j["after"], "waiting_for": why,
		             "position": waiting.index(j) + 1 if j["state"] == "waiting" else None, "attempt": j["attempt"],
		             "class": j.get("class") or "main", "waits": plan.waits_text(j, now), "wait_seconds": plan.waits(j, now), "why_main": j.get("why_main"),
		             "exit_code": j["exit_code"], "moved": j.get("moved"),
		             "give_up": j["state"] in ACTIVE and bool(j.get("unsure") or j.get("away")), "only_why": j.get("only_why"), "added": _iso(j["added_ts"]), "started": _iso(j["started_ts"]), "ended": _iso(j["ended_ts"]),
		             "expected_s": int(j["minutes"] * 60) if math.isfinite(j["minutes"] * 60) else None, "log_tail": "\n".join(tail.split("\n")[-5:]) or None})
	day = now - 86400
	other = elsewhere()
	main_24h, reasons = main_reasons(ended, day)
	return {**({"other_queues": other} if other else {}), "now": _iso(now), "paused": bool(state.get("paused")), "service": service_alive(),
	        "machines": [{k: v for k, v in m.items() if not k.startswith("_")} for m in rows], "jobs": jobs, "agents": starts.section(state),
	        "counts": {"waiting": len(waiting), "running": len(running),
	                   "done_24h": sum(j["state"] == "done" and (j["ended_ts"] or 0) > day for j in ended),
	                   "reported_24h": sum(j["state"] == "reported" and (j["ended_ts"] or 0) > day for j in ended),
	                   "failed_24h": sum(j["state"] == "failed" and (j["ended_ts"] or 0) > day for j in ended), "main_24h": main_24h},
	        "main_reasons": reasons}


def lock_service(other=None):
	"""The held service lock (an open file) of this queue folder or of the folder OTHER, or None while a service runs on it."""
	f = open(os.path.join(other, "service.lock") if other else path("service.lock"), "a+")
	if PC.lock_try(f):
		return f
	f.close()
	return None


def old_service():
	"""The sentence that refuses what the running service would not understand, or None. A service since 15.6.0 names its version."""
	rec = read("service.json")
	if rec.get("version") or not rec.get("pid") or not service_alive():
		return None
	return ("the queue service that runs (pid %s) is of an earlier version, which does not know this: `master.py queue stop`, then "
	        "`master.py queue start`" % rec["pid"])


def service_alive():
	f = lock_service()
	if f:
		PC.lock_un(f)
		f.close()
	return f is None
