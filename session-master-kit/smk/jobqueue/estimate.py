"""How long a job will take, from the runs before it. No files: the history goes in as {key: [[run s, copy s, stamp], ...]}."""
import hashlib
import json
import statistics

LAST = 5	# the median of this many latest successful runs
KEYS = 500	# keys kept; the longest unused go first


def signature(job):
	"""What makes two jobs "the same command": --key when given, else the command itself."""
	return job.get("key") or hashlib.sha256(json.dumps(job.get("argv") or [job.get("title")]).encode()).hexdigest()[:16]


def keys(job, machine):
	"""The history keys of JOB on MACHINE, the closest first."""
	project = job.get("project") or ""
	return ["%s|%s|%s" % (project, signature(job), machine)] + (["%s|kind:%s|%s" % (project, job["kind"], machine)] if job.get("kind") else [])


HEAVY_MB_S = 1.0	# written per second of run time: from this on a job counts as a disk job
DISK_SHARE = 0.6	# the part of a disk job's time taken to follow the machine's synced writes


def note(history, job, machine, run_s, copy_s, stamp, use=None):
	"""Add one successful run to HISTORY; USE = {cpu_s, mem_gb, read_mb, write_mb} as measured, where it was."""
	row = [round(run_s, 1), round(copy_s or 0, 1), int(stamp)]
	if use:
		row += [use.get(k) for k in ("cpu_s", "mem_gb", "read_mb", "write_mb")]
	for key in keys(job, machine):
		history[key] = (history.pop(key, []) + [row])[-LAST:]
	while len(history) > KEYS:
		del history[next(iter(history))]


def _median(rows, column):
	return statistics.median(r[column] for r in rows)


def speed_ratio(history, machine, other):
	"""Median run time on MACHINE over that on OTHER, from the commands that ran on both; None when none did."""
	ratios = []
	for key, rows in history.items():
		head, _, name = key.rpartition("|")
		there = history.get(head + "|" + other) if name == machine else None
		if rows and there and _median(there, 0) > 0:
			ratios.append(_median(rows, 0) / _median(there, 0))
	return statistics.median(ratios) if ratios else None


def weights(history, job):
	"""What the last runs of this command really used: {cpus, mem_gb, read_mb, write_mb, run_s}, a key missing where not measured."""
	head = "%s|%s|" % (job.get("project") or "", signature(job))
	rows = sorted((r for key, found in history.items() if key.startswith(head) for r in found), key=lambda r: r[2])[-LAST:]
	out = {}
	if rows:
		out["run_s"] = _median(rows, 0)
	for column, name in ((3, "cpus"), (4, "mem_gb"), (5, "read_mb"), (6, "write_mb")):
		values = [r[column] / max(r[0], 1) if name == "cpus" else r[column] for r in rows if len(r) > column and r[column] is not None]
		if values:
			out[name] = statistics.median(values)
	return out


def heavy(history, job):
	"""True for a job that leans on the disk: said with --disk, else measured."""
	if job.get("disk"):
		return job["disk"] == "heavy"
	found = weights(history, job)
	return found.get("write_mb", 0) / max(found.get("run_s", 1), 1) >= HEAVY_MB_S


def _scaled(history, job, seconds, machine, other, speeds, disks):
	"""SECONDS of JOB measured on OTHER, predicted for MACHINE from the processor speeds and, for a disk job, the synced writes."""
	ratio = speed_ratio(history, machine, other)
	if ratio:
		return seconds * ratio
	cpu = (speeds.get(other) or 1) / (speeds.get(machine) or 1)
	if not (heavy(history, job) and disks.get(machine) and disks.get(other)):
		return seconds * cpu
	return seconds * ((1 - DISK_SHARE) * cpu + DISK_SHARE * disks[machine] / disks[other])


def estimate(history, job, machine, speeds, disks=None):
	"""(seconds of JOB on MACHINE with the copy, True when it comes from runs, not from the declared minutes). SPEEDS = {machine:
	the "speed" setting, 1 = the reference}: used where no command ran on both."""
	for index, key in enumerate(keys(job, machine)):
		if history.get(key):
			return _median(history[key], 0) + _median(history[key], 1), True
		for other in speeds:
			rows = history.get(keys(job, other)[index])
			if other != machine and rows:
				return _scaled(history, job, _median(rows, 0), machine, other, speeds, disks or {}) + _median(rows, 1), True
	minutes = job.get("minutes") or 60
	return minutes * 60 / (speeds.get(machine) or 1), False
