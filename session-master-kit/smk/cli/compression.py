"""The daily compression of old work files on macOS (smk/base/decmpfs.py does one file). The task loop starts it once a day in a process of its own.

It takes text files in the folders .smk/agents/JOB of ended jobs which no running or waiting job uses, unchanged for some days and open in no program.
A file in any doubt stays as it is. A damaged setting or list of jobs ends the round before a file is touched."""
import collections
import json
import os
import random
import re
import shutil
import subprocess
import time
import unicodedata

from smk.agents import demos, state
from smk.base import decmpfs
from smk.base import platform_compat as PC
from smk.jobqueue import queue_text, store
from smk.project import config, folders
from smk.session import home, inbox, running

DEFAULTS = {"schema": 1, "enabled": True, "folders": [folders.TEMP], "older_than_days": 3, "max_minutes": 60, "at": "03:00"}
MEMORY = os.path.join("state", "compression.jsonl")
FREE = 5_000_000_000	# bytes that must be free on the disk before a file is begun


class Stop(Exception):
	"""The round begins no other file in this project."""


def settings(tops):
	"""The block `compression` with its defaults, read from the files themselves. An error for anything that is not as documented; TOPS: the .smk
	folders that `folders` may name."""
	found = {}
	for path in config.config_paths(home.PROJECT, home.KIT_DIR):
		values = config.json5_load(path)
		if not isinstance(values, dict):
			raise ValueError("%s holds no settings" % path)
		found.update(values)
	block = found.get("compression", {})
	out = {**DEFAULTS, **block} if isinstance(block, dict) else {}
	if not (out.keys() == DEFAULTS.keys() and type(out["schema"]) is int and out["schema"] == 1 and type(out["enabled"]) is bool
	        and type(out["folders"]) is list and all(f == folders.TEMP or f in tops for f in out["folders"])
	        and all(type(out[k]) in (int, float) and least <= out[k] < 1e6 for k, least in (("older_than_days", 3), ("max_minutes", 1)))
	        and type(out["at"]) is str and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", out["at"])):
		raise ValueError("the settings block `compression` is not valid")
	return out


def _plain(name):
	"""NAME as the file system compares it: without case."""
	return unicodedata.normalize("NFD", name).casefold()


def _jobs():
	"""({(name, recorded work folder) of each ended job}, folders of all jobs that run or wait), from the registered agents and the jobs of the queue.
	A damaged row is an error; one whose `done` is not true has not ended."""
	with open(running.PROCS, encoding="utf-8") as f:
		rows = json.load(f)
	try:
		with open(store.path("queue.json"), encoding="utf-8") as f:
			queue = json.load(f)["jobs"]
	except FileNotFoundError:
		queue = []
	if not type(rows) is type(queue) is list or any(type(r.get("agent")) is not str for r in rows if r.keys() & {"agent", "kind", "work_dir", "agent_run"}):
		raise ValueError("the list of agents or of jobs is damaged")
	agents = [(_plain(r["agent"]), r) for r in rows if "agent" in r]	# the others are processes
	queue = [j for j in queue if j["state"] not in store.FINAL]
	names = {name for name, r in agents if r.get("done") is not True or state.may_run(r)} | {_plain(j.get("agent") or "") for j in queue}
	places = [p for name, r in agents if name in names for p in (r.get("work_dir"), (r.get("agent_run") or {}).get("work"))]	# also of an ended run which a waiting job goes on with
	places += [j.get(k) for j in queue for k in ("cwd", "tree", "out_to")]
	ended = {(name, os.path.realpath(r["work_dir"])) for name, r in agents if name not in names and os.path.isabs(r.get("work_dir") or "")}
	return ended, {_plain(os.path.realpath(p)) for p in places if p}


def _open_files():
	"""{(device, inode)} of all files that other programs have open or mapped, as far as macOS shows them to this user. Only a whole answer counts."""
	out = subprocess.run(["/usr/sbin/lsof", "-nPw", "-p", "^%d" % os.getpid(), "-F", "Di"], capture_output=True, timeout=5, text=True, check=True).stdout
	return {(int(device, 16), int(inode)) for device, inode in re.findall(r"^D(0x[0-9a-f]+)\ni(\d+)$", out, re.M)}


def _quiet():
	"""True without a backup, a game and a high load. An unknown answer is no."""
	load = PC.load_average()
	if load is None or load >= home.TOOLING["max_load"] or demos.busy_matches(games_only=True):
		return False
	try:
		return "Running = 0;" in subprocess.run(["/usr/bin/tmutil", "status"], capture_output=True, text=True, timeout=10).stdout
	except (OSError, subprocess.SubprocessError):
		return False


def _memory(path):
	"""{path: row} of the checked files. A damaged line only means that its file is checked again."""
	known = {}
	if os.path.isfile(path):
		with open(path, encoding="utf-8", errors="replace") as f:
			for line in f:
				try:
					row = json.loads(line)
					if row["schema"] == 1:
						known[str(row["path"])] = row
				except (ValueError, KeyError, TypeError, RecursionError):
					pass
	return known


def _enter(folder):
	"""Make FOLDER the current folder; an error when it is a link. A name below it leads nowhere else, whatever is moved or replaced meanwhile."""
	fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
	os.fchdir(fd)
	os.close(fd)


def _replace(new, path):
	"""Put the file NEW in place of PATH; an error when PATH has become a link."""
	if os.path.islink(path):
		raise OSError("%s has become a link and stays as it is" % MEMORY)
	PC.replace_atomic(new, path)


def _git(names):
	return any(n.lower() == ".git" for n in names)


def _own():
	"""True when the current folder is a .smk as the kit makes it: no links, no Git checkout, and hidden from Git by its .gitignore."""
	if not os.path.isfile(".gitignore") or any(map(os.path.islink, (".gitignore", "state", MEMORY))) or _git(os.listdir() + os.listdir(folders.AGENTS)):
		return False
	with open(".gitignore", "rb") as f:
		return f.read(9) in (b"*\n", b"*\n*\n")


class Round:
	"""One daily round."""

	def __init__(self):
		self.totals, self.saved, self.reasons = collections.Counter(), 0, []
		self.looked = self.listed = float("-inf")
		self.mark = self.jobs = self.open = self.after = None

	def start(self, options):
		self.before, self.end = time.time() - options["older_than_days"] * 86400, time.monotonic() + options["max_minutes"] * 60
		self.mac = PC.mac_files()

	def tick(self):
		if time.monotonic() >= self.end:
			raise Stop("time over")

	def failed(self, what, ex):
		reason = "%s: %s" % (what, ex or type(ex).__name__)
		if reason not in self.reasons:
			self.reasons.append(reason)

	def used(self, top, job):
		"""True unless the folder of JOB in TOP is the recorded one of an ended job of that name, and
		while a job that runs or waits has a folder of JOB, or a folder of TOP that holds it."""
		mark = queue_text.mark(running.PROCS), store.mark()
		if mark != self.mark:
			self.jobs, self.mark = _jobs(), mark
		ended, places = self.jobs
		own = _plain(job), os.path.join(top, folders.AGENTS, job)
		top, work = _plain(top), _plain(os.path.join(own[1], ""))
		return own not in ended or any((p + os.sep).startswith(work) or p.startswith(top) and work.startswith(p + os.sep) for p in places)

	def free(self, top, job, st):
		"""True when no job uses JOB and no other program has the file ST open, seen at most one second ago. A failed or slow look is no."""
		if time.monotonic() - self.listed > 1:
			self.listed, begun = float("-inf"), time.monotonic()
			try:
				self.open = _open_files()
				if time.monotonic() - begun > 1:
					raise TimeoutError("lsof takes more than a second")
			except (OSError, subprocess.SubprocessError) as ex:
				self.failed("the open files are not known", ex)
				return False
			self.listed = begun
		return (st.st_dev, st.st_ino) not in self.open and not self.used(top, job) and time.monotonic() - self.listed <= 1

	def file(self, parent, name, old, free):
		"""Compress the file NAME, seen as OLD, in the open folder PARENT; return its result. FREE() tells whether nobody else uses it."""
		try:
			fd = os.open(name, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
		except PermissionError:
			return "write-protected"
		try:
			if self.mac.private(fd) < old.st_size:
				return "shares_space"	# compressed it would need space of its own
			if not PC.lock_try(fd) or not free():
				return "in_use"
			result = decmpfs.compress(self.mac, fd, old, free, self.tick)
			self.after = os.fstat(fd).st_blocks * 512
			return result
		finally:
			os.close(fd)

	def folder(self, top, job, agents, known):
		"""Compress in the work folder JOB in the open folder AGENTS of TOP. KNOWN: {path below TOP: row} of the files checked before."""
		device = os.stat(".").st_dev
		for place, below, names, parent in os.fwalk(job, dir_fd=agents, onerror=lambda ex: isinstance(ex, FileNotFoundError) or self.failed(ex.filename, ex)):
			if _git(below + names) or os.fstat(parent).st_dev != device:
				below.clear()
				continue
			for name in names:
				self.wait()
				key, old = os.path.join(folders.AGENTS, place, name), None
				try:
					old, row = os.stat(name, dir_fd=parent, follow_symlinks=False), known.get(key, {})
					if not decmpfs.fits(old, self.before) or (row.get("result"), row.get("size"), row.get("mtime")) == ("does_not_shrink", old.st_size, old.st_mtime):
						continue
					result = self.file(parent, name, old, lambda: self.free(top, job, old))
				except Stop:
					raise
				except FileNotFoundError:
					continue
				except Exception as ex:
					result = "failed"
					self.failed(os.path.join(top, key), ex)
				self.totals[result] += 1
				if old and result not in ("shares_space", "write-protected"):	# that can change without the file, so it is asked each time
					known[key] = {"schema": 1, "path": key, "size": old.st_size, "mtime": old.st_mtime, "result": result, "at": time.time()}
				if result == "compressed":
					known[key].update(before=old.st_blocks * 512, after=self.after)
					self.saved += old.st_blocks * 512 - self.after

	def wait(self):
		"""Between two files: end in time and with a full disk, and make way for other work."""
		while time.monotonic() - self.looked > 30:
			self.tick()
			if _quiet():
				self.looked = time.monotonic()
			else:
				time.sleep(10)
		self.tick()
		if shutil.disk_usage(".").free < FREE:
			raise Stop("less than 5 GB free")

	def project(self, top):
		"""The jobs of one .smk folder in random order, so that a round which ends early does not leave out the same ones each day."""
		if not os.path.isdir(os.path.join(top, folders.AGENTS)):
			return
		_enter(top)
		if not _own():
			self.totals["projects left out"] += 1
			return
		self.wait()
		decmpfs.try_out(self.mac)
		known = _memory(MEMORY)
		agents = os.open(folders.AGENTS, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
		try:
			with os.scandir(agents) as entries:
				jobs = [e.name for e in entries if e.is_dir(follow_symlinks=False)]
			random.shuffle(jobs)
			for job in jobs:
				self.tick()
				if self.used(top, job):
					self.totals["folders not of an ended job"] += 1
					continue
				try:
					self.folder(top, job, agents, known)
				except FileNotFoundError:
					pass	# deleted meanwhile
				except OSError as ex:
					self.failed(os.path.join(top, folders.AGENTS, job), ex)
		finally:
			os.close(agents)
			if known:
				text = "".join(json.dumps(r) + "\n" for p, r in known.items() if os.path.lexists(p))
				os.makedirs("state", exist_ok=True)
				_enter("state")
				PC.state_files().write_file(os.path.basename(MEMORY), text, fsync=False, replace=_replace)


def main():
	"""The whole round: one line for the log, and a message when something failed."""
	PC.lower_priority()
	rows = [home.PROJECTS.folder(k) for k in home.PROJECTS.rows] if home.PROJECTS else [home.PROJECT]
	tops = list(dict.fromkeys(os.path.join(os.path.realpath(p), folders.TEMP) for p in rows))
	turn = Round()
	try:
		options = settings(tops)
		if not options["enabled"]:
			return
		turn.start(options)
		for top in random.sample(tops, len(tops)):
			if folders.TEMP in options["folders"] or top in options["folders"]:
				try:
					turn.project(top)
				except Stop as ex:
					turn.totals["projects ended early (%s)" % ex] += 1
				except Exception as ex:
					turn.failed(top, ex)
	except Exception as ex:
		turn.failed("nothing was done", ex)
	done, said = turn.totals.pop("compressed", 0), "; ".join(turn.reasons[:3])
	print("%s compressed %d files, %.2f GB freed; not: %s. %s" % (time.strftime("%Y-%m-%d %H:%M"), done, turn.saved / 1e9,
	      ", ".join("%s %d" % item for item in sorted(turn.totals.items())) or "none", said), flush=True)
	if said:
		inbox.post("maintenance", "compression of old work files: %d problem(s); the contents of the files concerned stay as they were. %s"
		           % (len(turn.reasons), said), quiet=True)
