"""`master.py batch`: finished changes of one project wait on a batch list, so that they are tested and reviewed together.

<state>/batches.json holds the batches. A project has at most one waiting batch; a change added after its start opens the next one.
`master.py batch run N` (batch_run.py) then joins, tests, reviews and installs it; `batch check JOB` is batch_check.py.

With joint reviews on (`batch.review`) a waiting batch starts at the next multiple of `batch.review_every_minutes` since midnight
(default 60; 0: at once), earlier at 4 changes or 300 KB of changes, and a finished coding agent's
change goes on the list by itself (job_ended). A pre-release change (`--release X.Y.Z`) and an urgent one start it at once.

Without joint reviews a waiting batch starts `batch.quiet_minutes` after the last change was added or the last coding agent of the project ended, while
none is still working, and at the latest `batch.max_minutes` after its first change. An urgent change starts it at once. The master
may start it at once or put the start off (also past the latest time). A start closes the list of that batch.
"""
import difflib
import hashlib
import math
import os
import re
import subprocess
import sys
import time

from smk.base.binding import for_master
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

USAGE = ("usage: master.py batch [--project KEY] | batch add JOB [--task N[,N]] [--patch FILE] [--urgent] [--release X.Y.Z] | batch add JOB JOB... --release X.Y.Z | "
         "batch start --now | batch delay MINUTES [REASON] | batch run N [--again] | batch test N [--all] | batch review N [--split] | "
         "batch close N REASON | batch review N --done [JOB[=PLANTED/CAUGHT]...] [--accept \"JOB=fault | why\"]... | batch fault N [--grade GRADE] JOB PLACE TEXT | batch fault N --file FILE | batch drop N FAULT REASON | batch repair N | batch fixed N FAULT... | batch passed N [--full CMD] | batch install N | "
         "batch add JOB ... [--test CMD] | batch check JOB [--harmless ID REASON] | batch fit [PATCH...]")
LOCK_WAIT = 10
# a waiting batch with joint reviews on starts before its time when it holds this much
EARLY_CHANGES, EARLY_KB = 4, 300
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


def every(key):
	"""Setting batch.review_every_minutes of project KEY, read from the files now: a long running listener follows a change."""
	config = home.load_config()
	if key != "home":
		config = (config.get("projects") or {}).get(key) or {}
	values = config.get("batch")
	value = values.get("review_every_minutes") if isinstance(values, dict) else None
	return settings.checked("batch.review_every_minutes", value, "" if key == "home" else "projects.%s." % key)


def _boundary(stamp, minutes):
	"""The first local time at or after STAMP that is a multiple of MINUTES after midnight, by the clock on the wall."""
	at = time.localtime(stamp)
	since = at.tm_hour * 3600 + at.tm_min * 60 + at.tm_sec + stamp % 1
	due = minutes * math.ceil(since / (60 * minutes))
	found = time.mktime((at.tm_year, at.tm_mon, at.tm_mday, 0, due, 0, 0, 0, -1))	# also over a change of the clocks
	return found if found >= stamp else stamp - since + 60 * due	# an hour that comes twice was read as the earlier one


def _joint_start(changes, key):
	"""(time, reason) of a waiting batch of CHANGES of project KEY with joint reviews on."""
	minutes = every(key)
	if not minutes:
		return changes[0]["added"], "at once"
	size = 0
	due = _boundary(changes[0]["added"], minutes)
	for number, change in enumerate(changes, 1):
		size += change.get("bytes", 0)
		if number >= EARLY_CHANGES or size >= EARLY_KB * 1024:
			early = max(c["added"] for c in changes[:number])
			if early < due:
				return early, "%d changes" % number if number >= EARLY_CHANGES else "%d KB of changes" % (size // 1024)
	return due, "every %d minutes" % minutes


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
	release = [c for c in changes if c.get("release")]
	if release:
		return min(c["added"] for c in release), "pre-release %s" % release[0]["release"]
	if batch.get("delay_until"):
		return batch["delay_until"], "delayed by %s%s" % (batch.get("delay_by"), ": " + batch["delay_reason"] if batch.get("delay_reason") else "")
	key = batch["project"]
	if setting("review", key):
		return _joint_start(changes, key)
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
	from smk.base import suspension
	if suspension.active():
		return []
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


def blocking(fault):
	"""Only an explicitly minor fault can stay open through a pass, including on older records."""
	return fault["open"] and fault.get("grade", "major") != "minor"


def task_states(batch_faults=None):
	"""Newest joint review per task. The dashboard also requests the open review faults once per batch."""
	data, out, procs = read(), {}, None
	for number, batch in sorted(data["batches"].items(), key=lambda x: int(x[0])):
		faulty = {f["job"] for f in batch.get("faults", ()) if blocking(f)}
		if batch_faults is not None:
			rows = [dict(id=f["id"], job=f["job"], place=f["place"], text=f["text"], grade=f.get("grade", "major"))
			        for f in batch.get("faults", ()) if f["open"] and f["source"] == "review"]
			if rows:
				batch_faults[number] = rows
		if batch["state"] == "closed":
			start = batch["closed"]
		elif batch["state"] == "waiting":
			procs = running.read_procs() if procs is None else procs
			start = start_time(batch, procs)[0]
		else:
			start = batch["started"]
		for change in batch["changes"]:
			if batch["state"] in ("waiting", "passed", "closed"):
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


def _digest(job, patch):
	"""What the change holds: of a patch its content, of a copy its base and what changed since."""
	if patch:
		with open(patch, "rb") as f:
			return hashlib.sha256(f.read()).hexdigest()
	from smk.upkeep import batch_run
	return batch_run._sha(job)


def _bytes(key, job, patch):
	"""About the size of the diff of a change, for the size that starts a joint review early."""
	if patch:
		return os.path.getsize(patch)
	from smk.upkeep import batch_run
	texts, _ = batch_run.measure(batch_run.source_of(key), {"job": job, "patch": None})
	return sum(len(line) for pair in texts.values()
	           for line in difflib.unified_diff(*[data.decode("utf-8", "replace").splitlines(True) for data in pair]))


def _change_of(key, job, tasks, patch, urgent, test=None, release=None):
	"""The record of the finished change of JOB (its registered copy, or the file PATCH) for a batch of project KEY."""
	change = {"job": job, "tasks": tasks, "added": time.time(), "urgent": urgent, "patch": patch, "test": test}
	if release:
		change["release"] = release
	if setting("review", key):
		change.update(bytes=_bytes(key, job, patch), digest=_digest(job, patch))
	return change


def add(changes, by_itself=False):
	"""Put CHANGES [(project key, record of _change_of())] on the waiting batches of their projects in one write, so that no batch starts with
	a part of them; return the numbers of the batches. BY_ITSELF: the kit adds a job that ended (again), so what was given by hand for its
	waiting change stays."""
	def put(data):
		"""Add or replace the changes in the waiting batches, opening a batch where none waits."""
		numbers = []
		for key, change in changes:
			number, batch = _waiting(data, key)
			if batch is None:
				number = str(data["next"])
				data["next"] += 1
				batch = data["batches"][number] = {"project": key, "state": "waiting", "changes": []}
			old = next((c for c in batch["changes"] if c["job"] == change["job"]), None)
			if old:	# the same job again: the newer change takes its place, the waiting limit still counts from the first
				change["added"] = old["added"]
				if by_itself:
					change.update({name: old[name] for name in ("test", "urgent", "release") if old.get(name)},
					              tasks=sorted({*old["tasks"], *change["tasks"]}))
				batch["changes"][batch["changes"].index(old)] = change
			else:
				batch["changes"].append(change)
			numbers.append(int(number))
		return numbers

	return _update(put)


def _checked(found):
	"""The result of `batch check` in words: a number of breaks, or why nothing was checked."""
	return found if isinstance(found, str) else "%d break(s) not noticed" % found


def show(key=None):
	"""Print the batches of project KEY (None: all), the newest last."""
	data, procs = read(), running.read_procs()
	rows = [(int(n), b) for n, b in data["batches"].items() if key in (None, b["project"])]
	if not rows:
		print("no batch")
	for number, batch in sorted(rows):
		if batch["state"] == "closed":
			head = "closed %s (%s)" % (_clock(batch["closed"]), batch["close_reason"])
		elif batch["state"] == "waiting":
			at, why = start_time(batch, procs)
			head = "waiting, starts %s (%s)" % (_clock(at), why)
		else:
			head = "%s %s (%s)" % (batch["state"], _clock(batch["started"]), batch["start_why"])
		print("batch %d [%s] %s" % (number, batch["project"], head))
		for f in batch.get("faults", ()):
			if f["open"]:
				print("  fault %d [%s] %s %s: %s" % (f["id"], f["job"], f.get("grade", "major"), f["place"], f["text"].splitlines()[0]))
		for c in batch["changes"]:
			print("  %s%s%s%s%s%s" % (c["job"], "".join(" T%d" % t for t in c["tasks"]), " patch " + c["patch"] if c["patch"] else " copy",
			                        " urgent" if c["urgent"] else "", " (set aside: %s)" % c["note"] if c.get("note") else "",
			                          " check: %s" % _checked(data["checks"][c["job"]]) if data.get("checks", {}).get(c["job"]) else ""))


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
	release = _take(args, "--release")
	args = [a for a in args if a != "--urgent"]
	if not args or any(a.startswith("-") for a in args) or len(args) > 1 and (not release or task or patch):
		raise KitError(USAGE)
	if release and not re.fullmatch(r"\d+\.\d+\.\d+", release):
		raise KitError("batch add: --release takes the number of the release, X.Y.Z")
	changes = [_checked_change(job, task, patch, test, urgent, release) for job in dict.fromkeys(args)]	# all of them, before one is listed
	numbers = add(changes)
	for (key, change), number in zip(changes, numbers):
		print("%s is in batch %d" % (change["job"], number))
	for (key, change), number in zip(changes, numbers):
		_on_add(key, number, change["job"])
	_report(start_due())


def _checked_change(job, task, patch, test, urgent, release):
	"""(project key, record) of the change of JOB for `batch add`; KitError when it cannot be listed."""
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
	return key, _change_of(key, job, tasks, patch, urgent, test, release)


def _handover(job):
	"""(patch of the last `job-patch make` of JOB, its checksum), ("", None) for a registered copy with changes, (None, None) when JOB handed
	over neither. KitError when the patch is not the one that `make` checked."""
	from smk.copies import job_patch
	work = job_patch.work_of(job)
	known = job_patch.record(job, work)
	if known and known.get("patch"):
		why = job_patch.problem(job, work)
		if why:
			raise KitError(why)
		path = os.path.join(work, known["patch"])
		if os.path.isfile(path) and os.path.getsize(path):
			return os.path.abspath(path), known.get("sha")
	if job in locking._read_state_json(os.path.join(home.STATE, "copies.json"), dict):
		from smk.copies import copies
		C = for_master(copies, flat.submod)
		if C.scan_changes(C.copy_info(job)):
			return "", None
	return None, None


def job_ended(row, status_path=None):
	"""Put the change of a coding agent that ended well on the list (joint reviews on). ROW: its run; STATUS_PATH: its status file."""
	kinds = set(str(row.get("kind") or "code").split(","))
	key, job = row.get("project_id") or "home", row["job"]
	if row.get("status") != "SUCCESS" or row.get("exit") or kinds & set(READ_ONLY_KINDS) or job.startswith("batch-") or not setting("review", key):
		return
	try:
		with open(status_path, encoding="utf-8", errors="replace") as f:
			if re.findall(r"(?m)^STATUS: *(\w+)", f.read())[-1:] in (["FAILED"], ["HANDOFF"]):
				return
	except (OSError, TypeError):
		pass
	patch, digest = _handover(job)
	if patch is None:
		return
	digest = digest or _digest(job, patch or None)
	if any(c["job"] == job and c.get("digest") == digest for b in read()["batches"].values()
	       if b["state"] != "waiting" and b["project"] == key for c in b["changes"]):
		return
	from smk.upkeep import batch_run
	batch_run.files_of({"job": job, "patch": patch or None}, batch_run.source_of(key))
	change = _change_of(key, job, sorted(set(row.get("tasks") or ())), patch or None, False)
	if patch:	# batch_run.apply() takes only these bytes
		change.update(digest=digest, checked=True)
	number = add([(key, change)], by_itself=True)[0]
	print("%s is in batch %d" % (job, number))
	_on_add(key, number, job)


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
