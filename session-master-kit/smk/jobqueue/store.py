"""The queue's shared files, its settings, and what the page and the command line show and change.

All of it lies in <state root>/machine/queue (mode 0700), the same for every project of the user (only a throwaway state folder, in a
temporary or agent work folder, has its own): queue.json (the jobs), machines.json (the last
look at each machine), runners.json (the machine list of the project that has one), logs/N.log.
SMK_QUEUE_DIR names another folder, SMK_QUEUE_SETTINGS a JSON file with the "machine" settings."""
import json
import math
import os
import shutil
import tempfile
import time

from smk.base import platform_compat as PC
from smk.base import timefmt
from smk.session import home
from smk.session.home import P

FINAL = ("done", "failed", "cancelled")
ACTIVE = ("copying", "running")
DEFAULTS = {"interval": 12.0, "idle_interval": 60.0, "lost_after": 120.0, "lost_max": 3, "keep_days": 7.0, "keep_jobs": 200,
            "starve_minutes": 10.0, "max_pressure": 50.0, "max_disk_pressure": 40.0,
            "wait_bound_minutes": 60.0, "search_ms": 100.0, "keep_minutes": 0.0, "best_fit": 0.0, "fresh_seconds": 60.0, "log_mb": 5.0, "minutes": 60.0, "timeout": 30.0, "cache_days": 14.0}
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


def folder():
	"""The queue's folder, made when missing; OSError when another user owns it."""
	path = os.environ.get("SMK_QUEUE_DIR") or os.path.join(_throwaway() or P.state_root(), P.MACHINE_FOLDER, "queue")
	os.makedirs(os.path.join(path, "logs"), mode=0o700, exist_ok=True)
	if hasattr(os, "getuid"):
		if os.stat(path).st_uid != os.getuid():
			raise OSError("the queue folder belongs to another user: " + path)
		if os.stat(path).st_mode & 0o077:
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
	running jobs, jobs that wait for one that has not succeeded, and everything of a paused queue."""
	held = lock_service(other)
	if not held:
		return 0
	moved = []

	def change(old):
		if not isinstance(old.get("jobs"), list) or old.get("paused"):
			return None
		numbers, done = {}, {j["id"] for j in old["jobs"] if j["state"] == "done"}
		for entry in sorted(old["jobs"], key=lambda j: j["id"]):
			if entry["state"] != "waiting" or any(n not in numbers and n not in done for n in entry["after"]):
				continue
			source = "%s:%d" % (old.get("id"), entry["id"])

			def add(state):
				# named by its source: a move that was cut off after this write does not add the job a second time
				there = next((j["id"] for j in state["jobs"] if j.get("taken_from") == source), None)
				if there is not None:
					return there
				number, state["next"] = state["next"], state["next"] + 1
				state["jobs"].append(dict(entry, id=number, taken_from=source, waiter=None,
				                          after=[numbers[n] for n in entry["after"] if n in numbers]))
				return number

			numbers[entry["id"]] = update(add)
			finish(entry, "cancelled", why="taken over as job %d of the shared queue" % numbers[entry["id"]])
			moved.append(entry)
		return old if moved else None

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
	PC.state_files().write_file(path(name), json.dumps(value, ensure_ascii=False))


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


def metrics_settings():
	"""The settings "machine": {"metrics": {...}}: this project's, else those the project with the machine list published."""
	raw = _machine_config()
	if isinstance(raw, dict) and raw.get("runners"):
		return raw.get("metrics")
	return read("runners.json").get("metrics")


def metrics_path():
	return os.environ.get("SMK_METRICS_DB") or os.path.join(os.path.dirname(folder()), "metrics.sqlite")


PLACE = "@agents"	# the built-in place of this computer where agent jobs run; no machine of the settings may have this name


def own_settings():
	"""(runners, queue settings) of this project's config, both empty when it names no machine."""
	raw = _machine_config()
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


def agent_settings():
	"""The settings of the agent rows, of this project only: another project's service does not start this one's agents."""
	raw = _machine_config()
	raw = raw.get("agents") if isinstance(raw, dict) else None
	raw = raw if isinstance(raw, dict) else {}
	tooling = home.CONFIG.get("tooling")
	load = _number(tooling.get("max_load") if isinstance(tooling, dict) else None, home.TOOLING["max_load"])
	out = {k: _number(raw.get(k), v) for k, v in AGENTS.items()}
	launchers = raw.get("launchers") if isinstance(raw.get("launchers"), dict) else {}
	return dict(out, max_load=_number(raw.get("max_load"), load), enabled=raw.get("enabled") is True, hold_on_stop=raw.get("hold_on_stop") is not False,
	            launchers={k: v for k, v in launchers.items() if isinstance(v, list) and v and all(isinstance(a, str) for a in v)})


def settings():
	"""(runners, queue settings with defaults): this project's, else those the project with a machine list published."""
	runners, extra = own_settings()
	if not runners:
		shared = read("runners.json")
		runners, extra = shared.get("runners") or [], shared.get("queue") or {}
	return runners, {k: _number(extra.get(k), v) for k, v in DEFAULTS.items()}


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


def load():
	state = read("queue.json")
	return _old_place(state) if isinstance(state.get("jobs"), list) else _empty()


def update(change):
	"""Change the queue under its lock: CHANGE(state) returns a value for the caller; an exception keeps the file as it was."""
	result = []

	def apply(state):
		if not isinstance(state.get("jobs"), list):
			state = _empty()
		before = json.dumps(state, sort_keys=True)
		_old_place(state)
		state["id"] = state.get("id") or os.urandom(4).hex()
		result.append(change(state))
		return state if json.dumps(state, sort_keys=True) != before else None

	PC.state_files().update_json(path("queue.json"), apply)
	return result[0]


def job(state, number):
	return next((j for j in state["jobs"] if j["id"] == number), None)


def finish(entry, state, code=None, why=None):
	# `queue finish`: the job was ended here only because its work, run outside, had ended
	ended = entry.pop("end_code", None)
	if state == "cancelled" and ended is not None:
		state, code, why = "done" if ended == 0 else "failed", ended, None if ended == 0 else "exit code %d" % ended
	if entry["state"] == "waiting":
		from smk.jobqueue import plan
		plan.note_wait(entry, None, time.time())
	entry.update(state=state, exit_code=code, why=why, ended_ts=time.time(), cancel=False)


def requeue(entry, why):
	"""Put the job back for another attempt."""
	if "declared" in entry:	# it asks again for what was declared: the measured need is found anew at the next start
		entry["cpus"], entry["mem_gb"] = entry.pop("declared")
	entry.update(state="waiting", machine=None, run=None, unsure=False, exit_code=None, why=why, started_ts=None, ended_ts=None, cancel=False,
	             attempt=entry["attempt"] + 1, waiting_since=time.time())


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


def tidy(state, cfg):
	"""Drop finished jobs, and their logs, beyond the age and number limits."""
	old = time.time() - cfg["keep_days"] * 86400
	ended = sorted((j for j in state["jobs"] if j["state"] in FINAL), key=lambda j: j["ended_ts"] or 0, reverse=True)
	wanted = needed(state)
	gone = {j["id"] for i, j in enumerate(ended) if (i >= cfg["keep_jobs"] or (j["ended_ts"] or 0) < old) and j["id"] not in wanted}
	state["jobs"] = [j for j in state["jobs"] if j["id"] not in gone]
	for number in gone:
		for name in (log_file(number), path("logs", "%d.base" % number)):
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
	"""cancel, finish (with CODE), give_up, retry, first, move (a job; WHERE: up, down, top, before OTHER); hold, release (an agent row, by hand);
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
			if entry["state"] not in ACTIVE or not entry.get("unsure"):
				raise ValueError("job %d has no unconfirmed start to give up" % number)
			place = entry["machine"]
			finish(entry, "cancelled", why="given up: it may still run on %s" % place)
			entry["unsure"] = False
			return "job %d given up. If its start reached %s, it may still run there, and a retry can then run it a second time" % (number, place)
		if name == "retry":
			if entry["state"] not in FINAL:
				if entry.get("unsure"):
					raise ValueError("job %d has not ended: its start on %s is not confirmed. Retry when that machine has answered, or give the "
					                 "start up with queue cancel %d --give-up" % (number, entry["machine"], number))
				raise ValueError("job %d has not ended" % number)
			if entry["kind"] == "agent" and "start" in entry:
				from smk.jobqueue import starts
				why = starts.second_copy(entry)
				if why:
					raise ValueError("job %d is not retried, %s. A new run: `queue agent`" % (number, why))
			requeue(entry, None)
			entry.update(lost=0, tries=0, after=[])
			if "start" in entry:
				from smk.jobqueue import starts
				entry["start"].update(begun=None, told=[], later=None, run_seen=starts.newest_run(entry["start"].get("job")))
			return "job %d waits again" % number
		if name == "move":
			return _move(state, entry, where, other)
		if name in ("hold", "release"):
			if "start" not in entry or entry["state"] != "waiting":
				raise ValueError("job %d is no waiting agent job or reminder" % number)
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
		             "class": j.get("class") or "main", "waits": plan.waits_text(j, now), "wait_seconds": plan.waits(j, now),
		             "exit_code": j["exit_code"], "added": _iso(j["added_ts"]), "started": _iso(j["started_ts"]), "ended": _iso(j["ended_ts"]),
		             "expected_s": int(j["minutes"] * 60) if math.isfinite(j["minutes"] * 60) else None, "log_tail": "\n".join(tail.split("\n")[-5:]) or None})
	day = now - 86400
	other = elsewhere()
	return {**({"other_queues": other} if other else {}), "now": _iso(now), "paused": bool(state.get("paused")), "service": service_alive(),
	        "machines": [{k: v for k, v in m.items() if not k.startswith("_")} for m in rows], "jobs": jobs, "agents": starts.section(state),
	        "counts": {"waiting": len(waiting), "running": len(running),
	                   "done_24h": sum(j["state"] == "done" and (j["ended_ts"] or 0) > day for j in ended),
	                   "failed_24h": sum(j["state"] == "failed" and (j["ended_ts"] or 0) > day for j in ended)}}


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
