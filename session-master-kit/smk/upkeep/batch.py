"""`master.py batch`: finished changes of one project wait on a batch list, so that they are tested and reviewed together.

<state>/batches.json holds the batches. A project has at most one waiting batch; a change added after its start opens the next one.
`master.py batch run N` (batch_run.py) then joins, tests, reviews and installs it; `batch check JOB` is batch_check.py.

A waiting batch starts `batch.quiet_minutes` after the last change was added or the last coding agent of the project ended, while
none is still working, and at the latest `batch.max_minutes` after its first change. An urgent change starts it at once. The master
may start it at once or put the start off (also past the latest time). A start closes the list of that batch.
"""
import os
import subprocess
import sys
import time

from smk.agents import registry
from smk.agents import state as agent_states
from smk.base import flat
from smk.base import platform_compat as PC
from smk.base.errors import KitError
from smk.project import settings
from smk.session import git_gate
from smk.session import home
from smk.session import locking
from smk.session import master_lock
from smk.session import running

USAGE = ("usage: master.py batch [--project KEY] | batch add JOB [--task N[,N]] [--patch FILE] [--urgent] | "
         "batch start --now | batch delay MINUTES [REASON] | batch run N [--again] | batch test N [--all] | batch review N | "
         "batch review N --done JOB=PLANTED/CAUGHT... | batch fault N JOB PLACE TEXT | batch fault N --file FILE | batch drop N FAULT REASON | batch repair N | batch fixed N FAULT... | batch passed N [--full CMD] | batch install N | "
         "batch add JOB ... [--test CMD] | batch check JOB [--harmless ID REASON] | batch fit [PATCH...]")
LOCK_WAIT = 10
# job kinds of agents that only read: nothing of theirs is waited for
READ_ONLY_KINDS = ("review", "audit", "research", "lookup")


def _path():
	"""Path of the batch records in the state folder."""
	return os.path.join(home.STATE, "batches.json")


def read():
	"""{"next": N, "batches": {"N": batch}}; an empty record when there is none."""
	data = locking._read_state_json(_path(), dict)
	data.setdefault("next", 1)
	data.setdefault("batches", {})
	return data


def _update(change):
	"""Run CHANGE(record) under the lock of the batch list and save the record; return what CHANGE returns."""
	os.makedirs(home.STATE, exist_ok=True)
	with PC.state_files().locked(_path() + ".batch", LOCK_WAIT):
		data = read()
		result = change(data)
		locking._write_state_json(_path(), data)
		return result


def setting(name, key):
	"""Setting batch.NAME of project KEY."""
	if home.PROJECTS and key != "home":
		return settings.own("batch." + name, key, home.PROJECTS.rows[key])
	return settings.checked("batch." + name, (home.CONFIG.get("batch") or {}).get(name))


def _clock(stamp):
	"""Format a timestamp as local date and time."""
	return time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp))


def _epoch(text):
	"""Seconds of a local time of the agent registry, 0 when there is none."""
	try:
		return time.mktime(time.strptime(str(text)[:19], "%Y-%m-%d %H:%M:%S"))
	except (ValueError, OverflowError):
		return 0


def start_time(batch, procs):
	"""(time, reason) at which the waiting BATCH starts on its own; PROCS is the process registry."""
	changes = batch["changes"]
	urgent = [c["added"] for c in changes if c.get("urgent")]
	if urgent:	# a delay does not hold an urgent fix
		return min(urgent), "urgent change"
	if batch.get("delay_until"):
		return batch["delay_until"], "delayed by %s%s" % (batch.get("delay_by"), ": " + batch["delay_reason"] if batch.get("delay_reason") else "")
	key = batch["project"]
	quiet, latest = setting("quiet_minutes", key), changes[0]["added"] + 60 * setting("max_minutes", key)
	listed = {c["job"] for c in changes}
	busy, last = [], max(c["added"] for c in changes)
	for row in procs:
		if (row.get("kind") != "agent" or row.get("project_id", "home") != key or row.get("job_kind") in READ_ONLY_KINDS
		    or row.get("agent") in listed):
			continue
		if not (row.get("done") or row.get("archived")) and registry.agent_state(row) in agent_states.RESERVED:
			busy.append(row["agent"])
		else:
			last = max(last, _epoch(row.get("ended")))
	if busy:
		return latest, "latest start; still working: " + ", ".join(sorted(busy))
	at = last + 60 * quiet
	return (at, "%g minutes without a new change" % quiet) if at < latest else (latest, "latest start")


def _waiting(data, key):
	"""(number, batch) of the waiting batch of project KEY, else (None, None)."""
	return next(((n, b) for n, b in data["batches"].items() if b["state"] == "waiting" and b["project"] == key), (None, None))


def _start(batch, why, told=True):
	"""Mark a batch as started, with the reason."""
	batch.update(state="started", started=time.time(), start_why=why, told=told)


def start_due(told=True):
	"""Start every waiting batch whose time has come; return their numbers. TOLD: the caller says so itself."""
	if not any(b["state"] == "waiting" for b in read()["batches"].values()):
		return []
	procs = running.read_procs()

	def change(data):
		"""Start every waiting batch whose start time has come."""
		started = []
		for number, batch in data["batches"].items():
			if batch["state"] != "waiting":
				continue
			at, why = start_time(batch, procs)
			if at <= time.time():
				_start(batch, why, told)
				started.append(int(number))
		return started

	return _update(change)


def task_states():
	"""{task number: {"batch": N, "state": "waiting" | "running" | "repair" | "passed", "start": seconds}} of the newest batch of each task."""
	data, out, procs = read(), {}, None
	for number, batch in sorted(data["batches"].items(), key=lambda x: int(x[0])):
		faulty = {f["job"] for f in batch.get("faults", ()) if f["open"]}
		if batch["state"] == "waiting":
			procs = running.read_procs() if procs is None else procs
			start = start_time(batch, procs)[0]
		else:
			start = batch["started"]
		for change in batch["changes"]:
			if batch["state"] in ("waiting", "passed"):
				state = batch["state"]
			elif batch["state"] == "installed":
				state = "passed"
			elif batch["state"] == "repair" and (change["job"] in faulty or "?" in faulty):
				state = "repair"
			else:
				state = "running"
			for task in change["tasks"]:
				out[task] = {"batch": int(number), "state": state, "start": start}
	return out


def task_notes():
	"""{task number: the text of its task_states() row as t-list shows it}."""
	return {task: "joint review: %s (batch %d, %s %s)" % (row["state"], row["batch"], "starts" if row["state"] == "waiting" else "since",
	                                                      _clock(row["start"])) for task, row in task_states().items()}


def pending():
	"""Start what is due; return the numbers of the started batches that were not announced yet, and mark them announced."""
	start_due(told=False)
	if all(b.get("told", True) for b in read()["batches"].values()):
		return []

	def change(data):
		"""Mark the started batches as announced and return their numbers."""
		numbers = [n for n, b in data["batches"].items() if b["state"] == "started" and not b.get("told", True)]
		for n in numbers:
			data["batches"][n]["told"] = True
		return [int(n) for n in numbers]

	return _update(change)


def loop_lines():
	"""The lines of the task loop."""
	from smk.upkeep import batch_fit
	return ["batch %d started: run `master.py batch run %d`" % (n, n) for n in pending()] + batch_fit.loop_lines()


def add(key, job, tasks, patch, urgent, test=None):
	"""Put the finished change of JOB (its registered copy, or the file PATCH) on the waiting batch of project KEY."""
	change = {"job": job, "tasks": tasks, "added": time.time(), "urgent": urgent, "patch": patch, "test": test}

	def put(data):
		"""Add or replace the change of this job in the waiting batch, opening a batch if none waits."""
		number, batch = _waiting(data, key)
		if batch is None:
			number = str(data["next"])
			data["next"] += 1
			batch = data["batches"][number] = {"project": key, "state": "waiting", "changes": []}
		old = next((c for c in batch["changes"] if c["job"] == job), None)
		if old:	# the same job again: the newer change takes its place, the waiting limit still counts from the first
			change["added"] = old["added"]
			batch["changes"][batch["changes"].index(old)] = change
		else:
			batch["changes"].append(change)
		return int(number)

	return _update(put)


def show(key=None):
	"""Print the batches of project KEY (None: all), the newest last."""
	data, procs = read(), running.read_procs()
	rows = [(int(n), b) for n, b in data["batches"].items() if key in (None, b["project"])]
	if not rows:
		print("no batch")
	for number, batch in sorted(rows):
		if batch["state"] == "waiting":
			at, why = start_time(batch, procs)
			head = "waiting, starts %s (%s)" % (_clock(at), why)
		else:
			head = "%s %s (%s)" % (batch["state"], _clock(batch["started"]), batch["start_why"])
		print("batch %d [%s] %s" % (number, batch["project"], head))
		for f in batch.get("faults", ()):
			if f["open"]:
				print("  fault %d [%s] %s: %s" % (f["id"], f["job"], f["place"], f["text"].splitlines()[0]))
		for c in batch["changes"]:
			print("  %s%s%s%s%s%s" % (c["job"], "".join(" T%d" % t for t in c["tasks"]), " patch " + c["patch"] if c["patch"] else " copy",
			                        " urgent" if c["urgent"] else "", " (set aside: %s)" % c["note"] if c.get("note") else "",
			                          " check: %d break(s) not noticed" % data["checks"][c["job"]] if data.get("checks", {}).get(c["job"]) else ""))


def _take(args, flag):
	"""Remove FLAG and its value from ARGS; return the value or None."""
	if flag not in args:
		return None
	i = args.index(flag)
	if i + 1 >= len(args) or args[i + 1].startswith("--"):
		raise KitError(USAGE)
	value = args[i + 1]
	del args[i:i + 2]
	return value


def _report(numbers):
	"""Print one line per started batch."""
	for number in numbers:
		print("batch %d started" % number)


def _add_command(args):
	"""Handle `batch add`: check the patch and record it in the waiting batch."""
	task, patch, test, urgent = _take(args, "--task"), _take(args, "--patch"), _take(args, "--test"), "--urgent" in args
	args = [a for a in args if a != "--urgent"]
	if len(args) != 1 or args[0].startswith("-"):
		raise KitError(USAGE)
	job = args[0]
	rows = [r for r in running.read_procs() if r.get("kind") == "agent" and r.get("agent") == job]
	try:
		tasks = sorted({int(t.lstrip("Tt")) for t in task.split(",")}) if task else sorted(set((rows and rows[-1].get("tasks")) or ()))
	except ValueError:
		raise KitError(USAGE) from None
	if patch:
		patch = os.path.abspath(patch)
		if not os.path.isfile(patch):
			raise KitError("batch add: no such patch: " + patch)
	elif job not in locking._read_state_json(os.path.join(home.STATE, "copies.json"), dict):
		raise KitError("batch add: %s has no registered copy; give --patch FILE" % job)
	key = registry.project_for_tasks(tasks, rows[-1].get("project_id", "home") if rows else None)
	from smk.upkeep import batch_run
	try:
		batch_run.files_of({"job": job, "patch": patch}, batch_run.source_of(key))
	except Exception as ex:	# an unsafe or broken patch, a copy that is gone
		raise KitError("batch add: %s: %s" % (job, ex)) from ex
	number = add(key, job, tasks, patch, urgent, test)
	print("%s is in batch %d" % (job, number))
	_on_add(key, number, job)
	_report(start_due())


def _on_add(key, number, job):
	"""Try the merge with the other changes of the batch at once and start the check of the new lines in the background."""
	from smk.upkeep import batch_run
	for line in batch_run.trial(key, str(number)):
		print(line)
	if setting("auto_check", key):
		os.makedirs(os.path.join(home.STATE, "batch-check"), exist_ok=True)
		log = os.path.join(home.STATE, "batch-check", job + ".log")
		with open(log, "ab") as out:	# ends by itself: the check has a time limit
			subprocess.Popen([sys.executable, "-I", os.path.join(flat.KIT, "master.py"), "batch", "check", job] + ([] if key == "home" else ["--project", key]),
			                 stdout=out, stderr=out, stdin=subprocess.DEVNULL, **PC.detach_kwargs())
		print("check of the new lines runs: " + log)


def _on_waiting(verb, key, change):
	"""Run CHANGE(batch) on the waiting batch of KEY; return its number."""
	def run(data):
		"""Apply CHANGE to the waiting batch and return its number."""
		number, batch = _waiting(data, key)
		if batch is None:
			raise KitError("batch %s: no waiting batch for %s" % (verb, key))
		change(batch)
		return int(number)

	return _update(run)


def cli(_name, args):
	"""Entry of `master.py batch`: run the given subcommand."""
	from smk.upkeep import batch_check
	from smk.upkeep import batch_run
	args = list(args)
	selected = home.PROJECTS.selected if home.PROJECTS else None
	_take(args, "--project")
	if not args:
		_report(start_due())
		show(selected)
		return
	verb = args.pop(0)
	if verb == "check":
		return batch_check.cli(args)	# no master lock: the writer of the change runs it too and marks harmless breaks
	if verb == "fit":	# no master lock: it only reads
		from smk.upkeep import batch_fit
		return batch_fit.cli(selected or (home.PROJECTS.current() if home.PROJECTS else "home"), args)
	if verb not in ("add", "start", "delay") and verb not in batch_run.VERBS:
		raise KitError(USAGE)
	if verb in batch_run.VERBS:
		with git_gate.master_only("batch " + verb):
			pass	# the check only: a join, a test run and a merge take the same lock themselves and run for long
		return batch_run.cli(verb, args)
	with git_gate.master_only("batch " + verb):
		if verb == "add":
			return _add_command(args)
		key = selected or (home.PROJECTS.current() if home.PROJECTS else "home")
		who = (master_lock.read_lock() or {}).get("name")
		if verb == "start":
			if args != ["--now"]:
				raise KitError(USAGE)
			_report([_on_waiting(verb, key, lambda batch: _start(batch, "started by %s" % who))])
			return
		try:
			minutes = float(args[0])
		except (IndexError, ValueError):
			raise KitError(USAGE) from None
		if not 0 < minutes <= 525600:
			raise KitError("batch delay: MINUTES must be above 0 and at most a year")
		until, reason = time.time() + 60 * minutes, " ".join(args[1:])
		number = _on_waiting(verb, key, lambda batch: batch.update(delay_until=until, delay_reason=reason, delay_by=who))
		print("batch %d starts %s (delayed by %s%s)" % (number, _clock(until), who, ": " + reason if reason else ""))
