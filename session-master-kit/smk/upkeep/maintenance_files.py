"""File parts of the automatic maintenance (session-master kit submodule, lazy-loaded by master.py; maintenance.py calls the parts).

  part_logs   rotates the kit's log files above "log_max_mb": the old content goes to NAME.1.gz (NAME.2.gz is older, ...), "log_keep"
              generations stay.
  part_temp   removes the project's abandoned temp folders, dashboard restart folders and state left by ended test fixtures ("temp_days"),
              and state folders of projects that no longer exist ("state_days"); cleans the temporary folder inside every project
              (folders.TEMP: closed jobs, files older than PROJECT_TEMP_S); counts work folders that no registry knows (never deleted).
  part_stale  removes leases, locks and pid records of ended processes, marks ended processes in the registry, and names agents and kit
              processes without an owner (never stopped).

Every part is `part_X(conf, dry, now) -> (actions, warnings)`, two lists of short lines. CONF is the "maintenance" config block, DRY changes
nothing and lists what would be done, NOW is the time in epoch seconds. A part never prints, posts or exits.

Rules of every delete: only what carries a proof that the kit made it; a folder that cannot be read, checked or scanned to the end is kept;
symlinks are neither followed nor deleted as folders; a folder that holds the project, the kit, the state folder, the home folder, the working
folder of a process, a live pid record or a held lock is kept. A part stops after PART_SECONDS and goes on with the rest in the next run.
Python standard library only."""
import glob
import gzip
import json
import os
import re
import shutil
import stat
import tempfile
import time
from smk.agents.state import LIVE, RESERVED
from smk.base import side_files
from smk.base import timefmt
from smk.project import folders
from smk.session import home
from smk.upkeep import perf
from smk.upkeep import side_cleanup

M = globals().get("M")	# injected by master._submod()

PART_SECONDS = 30.0	# time limit of one part; the rest follows in the next run
SCAN_LIMIT = 100000	# entries scanned per folder; a larger folder is kept
EXAMPLES = 10	# folders named one by one in a dry run
SETTLE_S = 0.5	# a log is cut only after it did not change for this long
BUSY_S = 5.0	# a log that keeps changing for this long is left for the next run
PID_MIN_AGE_S = 600	# a pid record without a lock of its own is judged only when it is at least this old
ORPHAN_S = 86400	# agents without a live owner are reported after this time
RUN_KEEP = 100	# run-*.stdout.txt / run-*.stderr.txt files kept per plugin, newest first
RUN_MIN_AGE_S = 3600	# a newer one is always kept: the plugin may still read it
PROJECT_TEMP_S = 14 * 86400	# files in the temporary folder of a project go after this time
KIT_PROC_AGE_S = 3600	# kit processes without an owner are reported from this age on

_LOCK_SUFFIXES = (".lock", ".flock", ".guard")
_RECORD_SUFFIXES = (".pid", ".pid.json", ".lease")


# ---- shared helpers ----

def _mb(nbytes):
	"""Return NBYTES as 'X.X MB'."""
	return "%.1f MB" % (nbytes / 1048576.0)


def _num(conf, key, default):
	"""Return the non-negative number CONF[key], or DEFAULT."""
	val = (conf or {}).get(key)
	return val if isinstance(val, (int, float)) and not isinstance(val, bool) and 0 <= val < float("inf") else default


def _load(path):
	"""Return the JSON value of the file PATH, or None when it is missing or unreadable."""
	try:
		with open(path, encoding="utf-8") as f:
			return json.load(f)
	except (OSError, ValueError):
		return None


def _why(ex):
	"""Return the short text of the exception EX."""
	return getattr(ex, "strerror", None) or str(ex) or type(ex).__name__


def _holds(folder, path):
	"""Return True when PATH is the folder FOLDER or lies inside it (real paths)."""
	a, b = M.PC.path_key(os.path.realpath(path)), M.PC.path_key(os.path.realpath(folder))
	return a == b or a.startswith(b.rstrip("/") + "/")


def _unsafe_root(path):
	"""Return True when PATH is the file-system root or a folder that holds the home folder (never a place to clean)."""
	return _holds(path, os.path.expanduser("~"))


def _plain_pid(path):
	"""Return the pid in the text file PATH (one number), or None."""
	try:
		with open(path, encoding="utf-8") as f:
			pid = int(f.read(64).strip())
		return pid if pid > 0 else None
	except (OSError, ValueError):
		return None


def _ended(pid, marker):
	"""Return True only when process PID is known to be gone, or its command line is known and lacks MARKER (a reused pid).
	MARKER is a text or a function of the command line."""
	if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
		return False
	state = M.PC.pid_alive(pid)
	if state is None:
		return False
	if state is False:
		return True
	cmd = (M.PC.command_line_of(pid) or "").replace("\0", " ").strip()
	return bool(cmd) and not (marker(cmd) if callable(marker) else marker in cmd)


def _record_alive(path):
	"""Return True when the pid record or lease PATH names a process that runs or cannot be checked."""
	if path.endswith(".pid"):
		pid = _plain_pid(path)
		return pid is not None and not _ended(pid, "dashboard.py")
	rec = _load(path)
	if not isinstance(rec, dict) or not rec.get("pid"):
		return False
	return M.owner_state(rec) != "dead"


def _lock_held(path):
	"""Return True when another process holds the lock file PATH, or when that cannot be found out. Writes nothing."""
	try:
		with open(path, "rb") as f:	# opened for writing, some systems would note a change of the file
			if not M.PC.lock_try(f):
				return True
			M.PC.lock_un(f)
		return False
	except FileNotFoundError:
		return False
	except OSError:
		return True


class _Keep(Exception):
	"""A folder must stay; the text is the reason."""


def _scan(path, limit):
	"""Return (bytes, lock files, pid records) of the folder PATH without following symlinks. Raises _Keep when something inside is newer than
	the time LIMIT, cannot be read, or when there are more than SCAN_LIMIT entries."""
	size, count, locks, records, todo = 0, 0, [], [], [path]
	while todo:
		folder = todo.pop()
		try:
			with os.scandir(folder) as it:
				for e in it:
					count += 1
					if count > SCAN_LIMIT:
						raise _Keep("more than %d entries" % SCAN_LIMIT)
					st = e.stat(follow_symlinks=False)
					if max(st.st_mtime, st.st_ctime) > limit:
						raise _Keep("changed recently")
					if e.is_dir(follow_symlinks=False):
						todo.append(e.path)
					elif stat.S_ISREG(st.st_mode):
						size += st.st_size
						if e.name.endswith(_LOCK_SUFFIXES):
							locks.append(e.path)
						elif e.name.endswith(_RECORD_SUFFIXES):
							records.append(e.path)
		except OSError as ex:
			raise _Keep("cannot be read (%s)" % _why(ex))
	return size, locks, records


class _Guard:
	"""What must not be deleted, read once per run: protected folders and the working folders and command lines of all processes."""

	def __init__(self):
		"""Read the process table and the working folders."""
		self.paths = [M.PC.path_key(os.path.realpath(p)) for p in (M.REPO, M.KIT_DIR, M.STATE, os.path.expanduser("~"), os.getcwd())]
		rows = M.proc_rows()
		self.cmds = "\n".join(M.PC.path_key(r.get("cmd")) for r in rows)
		self.cwds = []
		self.blind = not rows
		if M.PC.cwd_known():
			self.cwds = [M.PC.path_key(c) for c in M.PC.process_cwds([r["pid"] for r in rows])]
			self.blind = self.blind or not self.cwds

	def check(self, path):
		"""Raise _Keep when PATH holds a protected folder or is in use by a process."""
		if self.blind:
			raise _Keep("the process table cannot be read")
		real = M.PC.path_key(os.path.realpath(path))
		if any(p == real or p.startswith(real + "/") for p in self.paths):
			raise _Keep("holds the project, the kit or a protected folder")
		keys = {M.PC.path_key(path), real}
		keys |= {k[len("/private"):] for k in list(keys) if k.startswith("/private/")}	# macOS: /var and /tmp are links to /private
		for c in self.cwds:
			if any(c == k or c.startswith(k + "/") for k in keys):
				raise _Keep("a process runs in it")
		if any(k in self.cmds and re.search(re.escape(k) + r"(?![^/\s\"'])", self.cmds) for k in keys):
			raise _Keep("a process uses it")


def _deletable(path, limit, guard):
	"""Return the size of the folder PATH when nothing speaks against its removal; raise _Keep with the reason otherwise."""
	size, locks, records = _scan(path, limit)
	guard.check(path)
	if any(_record_alive(p) for p in records):
		raise _Keep("a recorded process is alive")
	if any(_lock_held(p) for p in locks):
		raise _Keep("a lock in it is held")
	return size


def _remove(path):
	"""Delete the folder PATH. On Windows it is renamed first: that fails as a whole while any process has a file in it open, so a folder in use
	is never half deleted."""
	if M.PC.is_windows() and not path.endswith(".del"):
		os.rename(path, path + ".del")
		path += ".del"

	def retry(func, entry, _exc):
		"""rmtree error handler: make the folder of ENTRY (and ENTRY itself) writable, never anything outside PATH, and try once more."""
		if not os.path.lexists(entry):
			return
		for p in ((os.path.dirname(entry), entry) if entry != path else (entry,)):
			if not os.path.islink(p) and (os.path.isdir(p) or M.PC.is_windows()):	# POSIX: a file mode may be shared by hard links
				os.chmod(p, stat.S_IRWXU)
		if os.path.isdir(entry) and not os.path.islink(entry):
			shutil.rmtree(entry)
		else:
			os.unlink(entry)
	shutil.rmtree(path, onerror=retry)


def _clean(label, paths, limit, dry, deadline):
	"""Remove the folders PATHS that `_deletable` allows, until the time DEADLINE. Return (actions, warnings) with one summary line each."""
	done, total, kept, failed, left = [], 0, {}, [], 0
	guard = _Guard() if paths else None
	for i, path in enumerate(paths):
		if time.monotonic() > deadline:
			left = len(paths) - i
			break
		try:
			size = _deletable(path, limit, guard)
			if not dry:
				_remove(path)
		except _Keep as ex:
			kept[str(ex)] = kept.get(str(ex), 0) + 1
			continue
		except OSError as ex:
			failed.append("%s (%s)" % (path, _why(ex)))
			continue
		done.append((path, size))
		total += size
	actions, warnings = [], []
	if done or (dry and kept):
		actions.append("%s: %s %d folder(s), %s%s%s" % (label, "would remove" if dry else "removed", len(done), _mb(total),
			"; kept %s" % ", ".join("%d: %s" % (n, r) for r, n in sorted(kept.items())) if kept else "",
			"; time limit reached, %d folder(s) left for the next run" % left if left else ""))
		if dry:
			actions += ["  %s (%s)" % (p, _mb(s)) for p, s in done[:EXAMPLES]]
			if len(done) > EXAMPLES:
				actions.append("  ... and %d more" % (len(done) - EXAMPLES))
	elif left:
		warnings.append("%s: time limit reached before a folder could be removed, %d folder(s) not checked" % (label, left))
	if failed:
		warnings.append("%s: %d folder(s) could not be deleted, for example %s" % (label, len(failed), failed[0]))
	return actions, warnings


# ---- part logs ----

def _log_files():
	"""Return the log files of the kit, by exact name: text written for people that no part of the kit reads back as data."""
	state = glob.escape(M.STATE)
	out = [M.AFTER_LOG]
	for name in ("plugin.log", "spawn.log"):
		out += glob.glob(os.path.join(state, "plugins", "*", name))
	out += [p for p in glob.glob(os.path.join(glob.escape(home.KIT_STATE), "dashboard-*.log"))
	        if re.match(r"dashboard-\d+\.log$", os.path.basename(p))]
	try:
		out += glob.glob(os.path.join(glob.escape(M._submod("copies").copies_dir()), "logs", "*-test.log"))
	except Exception:	# a damaged copies setting: its logs stay as they are
		pass
	return sorted(set(out))


def _shift(path, keep):
	"""Make room for a new PATH.1.gz: every generation moves up by one, the one above KEEP is replaced."""
	for n in range(keep - 1, 0, -1):
		if os.path.exists("%s.%d.gz" % (path, n)):
			M.PC.replace_atomic("%s.%d.gz" % (path, n), "%s.%d.gz" % (path, n + 1))


def _copy_settled(path, dst):
	"""Compress PATH into DST and follow its growth until it stays unchanged for SETTLE_S. Return the number of bytes copied, or None when
	the file was still written to after BUSY_S."""
	end = time.monotonic() + BUSY_S
	with open(path, "rb") as src, gzip.open(dst, "wb") as out:
		while True:
			shutil.copyfileobj(src, out)
			before = os.fstat(src.fileno())
			time.sleep(SETTLE_S)
			after = os.fstat(src.fileno())
			if (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns) and after.st_size == src.tell():
				return src.tell()
			if after.st_size < src.tell() or time.monotonic() > end:	# cut by its writer, or busy
				return None


def _rotate(path, keep):
	"""Move the content of the log PATH to PATH.1.gz. Return False when the log is in use and stays for the next run.

	POSIX: writers keep the file open for append, so the file is compressed and then cut to zero in place; their next line lands in the same
	file. It is cut only after a quiet time, and what was added since is appended to the archive directly before the cut.
	Windows: a writer that holds the file would go on at its old position, so the file is renamed instead. The rename fails while the file is
	open; then the log stays until its writer has ended."""
	tmp, first = path + ".rotate.gz", path + ".1.gz"
	mode = stat.S_IMODE(os.stat(path).st_mode)
	if M.PC.is_windows():
		side = path + ".rotating"
		if not os.path.exists(side):	# else: left by an interrupted run, finished now
			try:
				os.rename(path, side)
			except PermissionError:
				return False
		with open(side, "rb") as src, gzip.open(tmp, "wb") as out:
			shutil.copyfileobj(src, out)
		_shift(path, keep)
		M.PC.replace_atomic(tmp, first)
		os.remove(side)
	else:
		try:
			done = _copy_settled(path, tmp)
			if done is None:
				os.remove(tmp)
				return False
		except OSError:
			if os.path.exists(tmp):
				os.remove(tmp)
			raise
		M.PC.apply_mode(tmp, mode)
		_shift(path, keep)
		M.PC.replace_atomic(tmp, first)
		with open(path, "r+b") as f:
			while os.fstat(f.fileno()).st_size > done:
				f.seek(done)
				more = f.read()
				with gzip.open(first, "ab") as out:
					out.write(more)
				done += len(more)
			f.truncate(0)
	with open(path, "ab") as f:
		f.write(("--- %s log rotated, older lines: %s ---\n" % (timefmt.format_local(), os.path.basename(first))).encode("utf-8"))
	return True


def _old_run_outputs(now):
	"""Return the output files of plugin commands (Api.run) beyond the newest RUN_KEEP of each plugin that are older than RUN_MIN_AGE_S."""
	out = []
	for folder in glob.glob(os.path.join(glob.escape(M.STATE), "plugins", "*", "")):
		files = []
		for name in os.listdir(folder):
			if re.match(r"run-\d{8}-\d{6}-\d+\.(?:stdout|stderr)\.txt$", name):
				try:
					files.append((os.lstat(folder + name).st_mtime, folder + name))
				except OSError:
					pass
		out += [p for t, p in sorted(files, reverse=True)[RUN_KEEP:] if now - t >= RUN_MIN_AGE_S]
	return out


def part_logs(conf, dry, now):
	"""Rotate the kit's log files above log_max_mb; keep log_keep compressed generations next to each file. Remove old output files of
	plugin commands."""
	actions, warnings = [], []
	dropped = perf.prune(M.STATE, now, dry)
	if dropped:
		actions.append("%s %d old day(s) of the speed log" % ("would remove" if dry else "removed", len(dropped)))
	old, failed = _old_run_outputs(now), []
	for path in [] if dry else old:
		try:
			os.remove(path)
		except OSError as ex:
			failed.append("%s: %s" % (path, _why(ex)))
	if len(old) > len(failed):
		actions.append("%s %d output file(s) of plugin commands" % ("would remove" if dry else "removed", len(old) - len(failed)))
	if failed:
		warnings.append("logs: %d output file(s) of plugin commands cannot be removed, for example %s" % (len(failed), failed[0]))
	limit, keep = _num(conf, "log_max_mb", 5) * 1048576, max(1, int(_num(conf, "log_keep", 3)))
	big = []
	for path in _log_files():
		try:
			st = os.lstat(path)
		except OSError:
			continue
		if stat.S_ISREG(st.st_mode) and st.st_size > limit:
			big.append((path, st.st_size))
	if dry or not big:
		return actions + ["would rotate %s (%s)" % (p, _mb(s)) for p, s in big], warnings
	deadline = time.monotonic() + PART_SECONDS
	with open(os.path.join(M.STATE, "log-rotate.lock"), "a+b") as guard:	# two runs never shift the same generations
		if not M.PC.lock_try(guard):
			return actions, warnings + ["logs: another maintenance run rotates them now"]
		for i, (path, size) in enumerate(big):
			if time.monotonic() > deadline:
				warnings.append("logs: time limit reached, %d log(s) left for the next run" % (len(big) - i))
				break
			try:
				if _rotate(path, keep):
					actions.append("rotated %s (%s)" % (path, _mb(size)))
				else:
					warnings.append("log %s (%s) is in use and was not rotated" % (path, _mb(size)))
			except OSError as ex:
				warnings.append("log %s (%s) cannot be rotated: %s" % (path, _mb(size), _why(ex)))
	return actions, warnings


# ---- part temp ----

def _gone(path):
	"""Return True only when nothing exists at PATH while its parent folder is there and not empty (an empty parent can be the mount point of
	a disk that is not connected)."""
	try:
		os.lstat(path)
		return False
	except (FileNotFoundError, NotADirectoryError):
		pass
	except OSError:
		return False
	try:
		return bool(os.listdir(os.path.dirname(path)))
	except OSError:
		return False


def _temp_folders(root, limit, pattern):
	"""Return folders with names matching PATTERN directly under ROOT that belong to this user and are older than LIMIT, oldest first."""
	uid = getattr(os, "getuid", lambda: None)()
	own = re.compile(pattern)
	found = []
	with os.scandir(root) as it:
		for e in it:
			try:
				if not e.is_dir(follow_symlinks=False) or not own.fullmatch(e.name):
					continue
				st = e.stat(follow_symlinks=False)
			except OSError:
				continue
			if max(st.st_mtime, st.st_ctime) <= limit and (uid is None or st.st_uid == uid):
				found.append((st.st_mtime, e.path))
	return [p for _, p in sorted(found)]


def _state_live(folder):
	"""Return True when the state folder FOLDER names a master session or a registered process that runs or cannot be checked."""
	lock = os.path.join(folder, "master.json")
	procs = os.path.join(folder, "procs.json")
	entries = []
	for path, kind in ((lock, dict), (procs, list)):
		data = _load(path)
		if not isinstance(data, kind):
			if os.path.lexists(path):
				return True
			continue
		entries += [data] + list(data.get("previous") or []) if kind is dict else data
	return any(isinstance(e, dict) and e.get("pid") and not e.get("ended") and M.owner_state(e) != "dead" for e in entries)


def _vanished_test(owner, temp):
	"""Recognise an ended runner sandbox or a known legacy fixture below the system temp folder."""
	# The runner also accepts a custom temporary root. Its full sandbox path identifies the fixture there.
	owner = os.path.realpath(owner)
	runner_name = r"smkt-[0-9a-f]{8}-[a-z0-9_]{8}"
	run, worker = os.path.split(os.path.dirname(owner))
	if (os.path.basename(owner) == "kit" and re.fullmatch(r"w[a-z0-9_]{8}", worker)
	        and re.fullmatch(runner_name, os.path.basename(run))):
		while run != os.path.dirname(run):  # an outer runner may have removed a nested run's parent too
			if re.fullmatch(runner_name, os.path.basename(run)) and _gone(run):
				return True
			run = os.path.dirname(run)
	try:
		parts = os.path.relpath(owner, temp).split(os.sep)
	except ValueError:  # different drives on Windows
		return False
	if len(parts) < 2:
		return False
	run = parts[0]
	if not (re.fullmatch(r"smkt-(?:[0-9a-f]{8}|direct)-[a-z0-9_]{8}", run)
	        or (len(parts) == 2 and parts[1] == "proj" and re.fullmatch(r"kit(?:watch|plug|1080)-[a-z0-9_]{8}", run))):
		return False
	return _gone(os.path.join(temp, run))


def _state_folders(root, test_temp=None):
	"""Return the state folders in ROOT whose owner (providers.state_owner) is gone and that name no live process. A folder without an owner
	file is never returned. With TEST_TEMP, select only state belonging to a vanished test fixture there."""
	out = []
	try:
		names = sorted(os.listdir(root))
	except OSError:
		return out
	for name in names:
		path = os.path.join(root, name)
		if os.path.islink(path) or not os.path.isdir(path):
			continue
		owner = M.P.state_owner(path)
		if not owner or not os.path.isabs(owner) or (_load(os.path.join(path, M.P.OWNER_FILE)) or {}).get("mount"):	# a disk may be unplugged
			continue
		if test_temp is not None:
			if (os.path.islink(os.path.join(path, M.P.OWNER_FILE)) or name not in (os.path.basename(owner), M.P.project_id(owner))
			        or name == M.P.MACHINE_FOLDER or not _vanished_test(owner, test_temp)):
				continue
		elif not _gone(owner):
			continue
		if not _state_live(path):
			out.append(path)
	return out


def _unknown_work_dirs(deadline):
	"""Return a warning line with number and size of the folders in the agents' work root that no registry knows, or None."""
	root = M._work_root()
	if not root or not os.path.isdir(root):
		return None
	known = {os.path.realpath(root)}
	for e in _load(M.PROCS) or []:
		if isinstance(e, dict) and e.get("agent"):
			known |= {os.path.realpath(p) for p in (e.get("work_dir"), os.path.join(root, e["agent"])) if p}
	for job, c in M._submod("copies").read_registry().items():
		known |= {os.path.realpath(p) for p in ((c or {}).get("path"), os.path.join(root, job)) if p}
	unknown = [e.path for e in os.scandir(root) if e.is_dir(follow_symlinks=False) and os.path.realpath(e.path) not in known]
	if not unknown:
		return None
	size, part = 0, ""
	for path in unknown:
		for dp, _dn, fn in os.walk(path):
			if time.monotonic() > deadline:
				part = "more than "
				break
			for f in fn:
				try:
					size += os.lstat(os.path.join(dp, f)).st_size
				except OSError:
					pass
	return "%d folder(s) in the agents' work folder are in no registry (%s%s), they are never deleted: %s; list: master.py sweep-work --dry-run" % (
		len(unknown), part, _mb(size), root)


def _jobs(now):
	"""({name: start} of the running jobs, names of the closed ones). A job without a verified worker counts as running until its entry and
	its status file are PROJECT_TEMP_S old."""
	active, closed = {}, set()
	for e in _load(M.PROCS) or []:
		if not isinstance(e, dict) or e.get("kind") != "agent" or not e.get("agent"):
			continue
		state, start = M.agent_state(e), timefmt.parse_local(e.get("added"), "%Y-%m-%d %H:%M:%S") or 0
		seen = start
		if state in RESERVED and state not in LIVE:
			try:
				seen = max(start, os.path.getmtime(M.status_abspath(e) or ""))
			except OSError:
				pass
		if state in LIVE or state in RESERVED and now - seen < PROJECT_TEMP_S:
			active[e["agent"]] = min(start, active.get(e["agent"], start))
		elif e.get("done") or e.get("archived"):
			closed.add(e["agent"])
	return active, closed - set(active)


def _content(path):
	"""([(file or link, time of its last change, size)], [(folder, time)] with every parent before what it holds) of PATH; no link is followed."""
	files, dirs, todo = [], [], [path]
	while todo:
		path = todo.pop()
		st = os.lstat(path)
		if stat.S_ISDIR(st.st_mode) and not os.path.isjunction(path):
			dirs.append((path, max(st.st_mtime, st.st_ctime)))
			todo += [e.path for e in os.scandir(path)]
		else:
			files.append((path, max(st.st_mtime, st.st_ctime), st.st_size))
	return files, dirs


def _clean_temp_entry(path, limit, since, dry):
	"""Remove the files of PATH that were last changed up to the time LIMIT and before SINCE, and the folders that are empty then.
	Return (number, bytes)."""
	files, dirs = _content(path)
	old = [(p, size) for p, at, size in files if at <= limit and at < since and not (p.endswith(_LOCK_SUFFIXES) and _lock_held(p))]
	if not dry:
		for p, _ in old:
			os.unlink(p)
		for p, at in reversed(dirs):
			if at <= limit and at < since and not os.listdir(p):
				os.rmdir(p)
	return len(old), sum(size for _, size in old)


def _temp_entries(top):
	"""The entries of the folder for temporary files in TOP (folders.TEMP of a project), and loose ones beside it. The databases stay out."""
	own = (".gitignore", folders.TEMP_FILES, folders.DATABASES)
	out = [os.path.join(top, name) for name in os.listdir(top) if name not in own]
	place = os.path.join(top, folders.TEMP_FILES)
	if os.path.isdir(place) and not os.path.islink(place) and not os.path.isjunction(place):
		out += [os.path.join(place, name) for name in os.listdir(place)]
	return sorted(out)


def _project_temps(dry, now, deadline):
	"""Clean the temporary folder of every project: what a closed job left there (<job>/ and <job>.*) and files that were not changed for
	PROJECT_TEMP_S. What a running job uses stays: everything under its name, other files changed since its start, and whatever a process
	names or works in. A folder of a letter-case change can hold the only copy of a file and is only reported."""
	actions, warnings, guard = [], [], None
	for key, root in [(k, r["folder"]) for k, r in home.PROJECTS.rows.items()] if home.PROJECTS else [("home", home.PROJECT)]:
		place = os.path.join(root, folders.TEMP)
		try:
			if not dry:
				side_files.clean_noted(root)	# what a killed merge had set aside moves out first
			if not os.path.isdir(place) or os.path.islink(place) or os.path.isjunction(place):
				continue
			if not dry and not folders.temp_hidden(place):
				folders.project_temp(root)	# the folder was made by hand, or its first use was cut off
			entries = _temp_entries(place)
		except OSError as ex:
			warnings.append("%s cannot be read (%s)" % (place, _why(ex)))
			continue
		count = size = 0
		for path in entries:
			if time.monotonic() > deadline:
				warnings.append("%s: time limit reached, the rest follows in the next run" % place)
				break
			name = os.path.basename(path)
			if name.startswith(M.PC.CASE_PREFIX):
				warnings.append("%s can hold the only copy of a file: move it to its place, then delete the folder" % path)
				continue
			if guard is None:
				guard, (active, closed) = _Guard(), _jobs(now)
				active.update({folders.short_job_name(j): at for j, at in list(active.items())})	# a long job's folder has its short name
				closed |= {folders.short_job_name(j) for j in closed}
			owners = {name, *(name[:i] for i, c in enumerate(name) if c == ".")}
			if owners & set(active):
				continue
			try:
				guard.check(path)
				n, b = _clean_temp_entry(path, *((now, now + 1) if owners & closed else (now - PROJECT_TEMP_S, min([now, *active.values()]))), dry)
			except _Keep:
				continue
			except OSError as ex:
				warnings.append("%s cannot be removed (%s)" % (path, _why(ex)))
				continue
			count, size = count + n, size + b
		if count:
			actions.append("%s of project %s: %s %d file(s), %s" % (folders.TEMP, key, "would remove" if dry else "removed", count, _mb(size)))
	return actions, warnings


def part_temp(conf, dry, now):
	"""Remove old temp folders of the kit and state folders of vanished projects, clean the temporary folders of the projects; count
	unknown work folders."""
	actions, warnings = [], []
	temp = os.path.realpath(tempfile.gettempdir())
	deadline = time.monotonic() + PART_SECONDS
	limit = now - _num(conf, "temp_days", 2) * 86400
	if not _holds(temp, M.REPO) and not _unsafe_root(temp):	# a test project in the temp folder never cleans the folders of other runs
		own = r"smk-%s-[a-z]+-[A-Za-z0-9_]{8}(?:\.del)?" % re.escape(M.P.project_id(M.REPO))
		a, w = _clean("temp folders", _temp_folders(temp, limit, own), limit, dry, deadline)
		actions, warnings = actions + a, warnings + w
		root = M.P.state_root()
		test_states = _state_folders(root, test_temp=temp)
		a, w = _clean("stale test state", test_states, limit, dry, deadline)
		actions, warnings = actions + a, warnings + w
		a, w = _clean("state of vanished projects", [p for p in _state_folders(root) if p not in test_states],
		              now - _num(conf, "state_days", 30) * 86400, dry, deadline)
		actions, warnings = actions + a, warnings + w
	if os.path.isdir(M.STATE) and not _unsafe_root(M.STATE):
		restart_limit = min(limit, now - PID_MIN_AGE_S)	# allow a handoff to finish even when temp_days is zero
		restarts = _temp_folders(M.STATE, restart_limit, r"dashboard-restart-[A-Za-z0-9_]{8}(?:\.del)?")
		a, w = _clean("dashboard restart folders", restarts, restart_limit, dry, deadline)
		actions, warnings = actions + a, warnings + w
	a, w = _project_temps(dry, now, deadline)
	actions, warnings = actions + a, warnings + w
	line = _unknown_work_dirs(time.monotonic() + PART_SECONDS / 3)
	return actions, warnings + ([line] if line else [])


# ---- part stale ----

def _old_enough(path, now):
	"""Return True when PATH exists and was not changed in the last PID_MIN_AGE_S seconds."""
	try:
		return now - os.path.getmtime(path) >= PID_MIN_AGE_S
	except OSError:
		return False


def _drop_lease(path, dry):
	"""Remove the lease PATH when its owner is gone, under the guard its owners use. Return True when it was (or would be) removed."""
	if M.lease_state(path) != "stale":
		return False
	if dry:
		return True
	with M._LeaseGuard(path):
		if M.lease_state(path) != "stale":
			return False
		M._unlink_retry(path)
	return True


def _drop_helper_lock(path, dry):
	"""Remove the lock of the helper model when its holder is gone, with the take-over of the helper itself."""
	H = M._submod("helper_llm")
	if not os.path.exists(path) or not H._lock_expired(path):
		return False
	if not dry:
		token = H.try_lock(os.path.dirname(path), 5)
		H.unlock(token)
		return token is not None
	return True


def _drop_pid_record(path, gone, dry, lock=None):
	"""Remove the pid record PATH when GONE(record) is true, checked again while the lock file LOCK of its owners is held."""
	def stale():
		"""Read the record and decide."""
		rec = _plain_pid(path) if path.endswith(".pid") else _load(path)
		return bool(rec) and gone(rec)
	if not stale():
		return False
	if dry:
		return True
	if lock is None:
		M._unlink_retry(path)
		return True
	with open(lock, "a+") as g:
		if not M.PC.lock_try(g) or not stale():
			return False
		M._unlink_retry(path)
	return True


def _drop_loop_record(path, dry):
	"""Remove the pid record of an ended task loop while holding the loop's own lease (no loop can start or run meanwhile)."""
	def stale():
		"""Read the record and compare pid and start time."""
		rec = _load(path)
		return isinstance(rec, dict) and bool(rec.get("pid")) and bool(rec.get("lstart")) and M.owner_state(rec) == "dead"
	if not stale():
		return False
	lease = os.path.join(os.path.dirname(path), "task-loop.lease")
	if dry:
		return M.lease_state(lease) in ("free", "stale")
	try:
		token = M.lease_acquire(lease, 30, "maintenance", timeout=0)
	except (OSError, TimeoutError):
		return False
	try:
		if not stale():
			return False
		M._unlink_retry(path)
		return True
	finally:
		M.lease_release(lease, token)


def _stale_records(dry, now):
	"""Remove leases, locks and pid records of ended processes. Return (paths removed, warning lines)."""
	plug = os.path.join(M.STATE, "plugins")
	loop, awake, caff, watch, index = (os.path.join(plug, "task_progress", "task-loop.pid.json"), os.path.join(plug, "keep_awake", "keep-awake.json"),
		M.CAFFEINE, M.AFTER_WATCH_PID, os.path.join(M.STATE, "rag-index-watch.json"))
	is_awake = M.PC.is_keepawake_cmd
	awake_gone = lambda rec: M.owner_state(rec) == "dead" if isinstance(rec, dict) and rec.get("lstart") else gone_by(is_awake)(rec)
	gone_by = lambda marker: lambda rec: _ended(rec.get("pid") if isinstance(rec, dict) else rec, marker)
	jobs = [(loop, lambda: _drop_loop_record(loop, dry)),
	        (os.path.join(M.STATE, "helper-llm.lock"), lambda: _drop_helper_lock(os.path.join(M.STATE, "helper-llm.lock"), dry)),
	        (watch, lambda: _drop_pid_record(watch, lambda r: M.owner_state(r) == "dead", dry, M.AFTER_WATCH_LOCK)),
	        (caff, lambda: _drop_pid_record(caff, awake_gone, dry, caff + ".lock")),
	        (index, lambda: _drop_pid_record(index, lambda r: not r.get("generation") and gone_by("index-watch.py")(r), dry, index + ".lock"))]
	for path in (M.FILE_LOCKS + ".lease", os.path.join(plug, "task_progress", "task-loop.lease")):
		jobs.append((path, lambda p=path: _drop_lease(p, dry)))
	if _old_enough(awake, now):
		jobs.append((awake, lambda: _drop_pid_record(awake, awake_gone, dry, awake + ".lock")))
	for path in glob.glob(os.path.join(glob.escape(home.KIT_STATE), "dashboard-*.pid")):
		if _old_enough(path, now):
			jobs.append((path, lambda p=path: _drop_pid_record(p, lambda pid: not os.path.exists(p + ".json") and gone_by("dashboard.py")(pid),
			                                                   dry, os.path.join(os.path.dirname(p), "dashboard.lock"))))
	done, warnings = [], []
	for path, job in jobs:
		try:
			if not os.path.islink(path) and job():
				done.append(path)
		except OSError as ex:
			warnings.append("stale: %s cannot be checked or removed (%s)" % (path, _why(ex)))
	return done, warnings


def _is_ended(e):
	"""Return True when the registry entry E is a process (no agent) that ended without being marked."""
	return isinstance(e, dict) and e.get("kind") != "agent" and bool(e.get("pid")) and not e.get("ended") and M.owner_state(e) == "dead"


def _mark_ended(dry):
	"""Mark registry entries of ended processes like `claim` does, under the state lock. Return the number."""
	n = sum(1 for e in _load(M.PROCS) or [] if _is_ended(e))
	if dry or not n:
		return n
	with open(M.GUARD, "a+") as g:
		M.lock_ex(g)
		procs = M.read_procs()
		hit = [e for e in procs if _is_ended(e)]
		for e in hit:
			e["ended"] = timefmt.format_local()
		if hit:
			M.write_procs(procs)
	return len(hit)


def _orphan_agents(now):
	"""Return the names of agents whose owner session ended and whose status file (or registration) is older than ORPHAN_S."""
	out = []
	for e in _load(M.PROCS) or []:
		if not isinstance(e, dict) or e.get("kind") != "agent" or e.get("archived") or M.agent_state(e) != "ORPHANED":
			continue
		times = []
		added = timefmt.parse_local(e.get("added"), "%Y-%m-%d %H:%M:%S")
		if added is not None:
			times.append(added)
		try:
			times.append(os.path.getmtime(M.status_abspath(e) or ""))
		except OSError:
			pass
		if times and now - max(times) > ORPHAN_S:
			out.append(e.get("agent") or "?")
	return out


def _ownerless_processes():
	"""Return the pids of long-running kit scripts of this project whose parent is gone and that no pid record or registry entry names.
	A dashboard is a service that people start by hand, so it is not reported."""
	rows = M.proc_rows()
	by_pid = {r["pid"]: r for r in rows}
	known = {os.getpid()}
	for e in _load(M.PROCS) or []:
		if isinstance(e, dict):
			known.add(e.get("pid"))
	for path in (M.AFTER_WATCH_PID, os.path.join(M.STATE, "rag-index-watch.json"), os.path.join(M.STATE, "plugins", "task_progress", "task-loop.pid.json")):
		known.add((_load(path) or {}).get("pid"))
	kit = M.PC.path_key(M.KIT_DIR) + "/"
	out = []
	for r in rows:
		cmd = M.PC.posix_path(r.get("cmd"))
		if r["pid"] in known or (r.get("age") or 0) < KIT_PROC_AGE_S or "dashboard.py" in cmd or not M.PC.is_orphan(r, by_pid):
			continue
		if kit in M.PC.path_key(cmd) or (re.search(r"(^|\s)session-master-kit/[\w-]+\.py\b", cmd) and _holds(M.REPO, M.PC.proc_cwd(r["pid"]) or os.sep)):
			out.append(r["pid"])
	return out


def _some(items, limit=8):
	"""Return ITEMS as a comma list with at most LIMIT entries."""
	return ", ".join(str(i) for i in items[:limit]) + (" ... (+%d)" % (len(items) - limit) if len(items) > limit else "")


def _side_files():
	"""Clean the project's old side files and the side folders of deleted work copies. Return what was done."""
	if home.install_pending():
		return []
	ledger, quality = M._submod("ledger"), M.CONFIG.get("model_quality")
	quality = os.path.join(M.PROJECT, (quality.get("file") if isinstance(quality, dict) else None) or "docs/model-quality.jsonl")
	out, gone = [], side_cleanup.clean(M.PROJECT, home.KIT_DIR, ledger.ledger_path(), quality, (ledger.q_path(), ledger.t_path()), M.P.providers(), home.STATE)
	if gone:
		out.append("moved or removed %d side file(s) of the project: %s" % (len(gone), _some([os.path.basename(p) for p in gone])))
	folders = side_files.clean_side_folders()
	if folders:
		out.append("removed %d side folder(s) of deleted folders" % len(folders))
	return out


def part_stale(conf, dry, now):
	"""Remove records of ended processes, mark them in the registry, and name agents and kit processes without an owner."""
	actions = []
	with M.proc_table_snapshot():
		done, warnings = _stale_records(dry, now)
		if done:
			actions.append("%s %d record(s) of ended processes: %s" % ("would remove" if dry else "removed", len(done), ", ".join(os.path.basename(p) for p in done)))
		from smk.agents import external
		recovered, uncertain = external.recover(dry)
		actions.extend(recovered)
		warnings.extend(uncertain)
		n = _mark_ended(dry)
		if n:
			actions.append("%s %d ended process(es) in the registry" % ("would mark" if dry else "marked", n))
		if not dry:
			actions.extend(_side_files())
		agents = _orphan_agents(now)
		if agents:
			warnings.append("%d agent(s) without a live owner for more than 24 h: %s; check their results, then `master.py archive JOB`" % (len(agents), _some(agents)))
		pids = _ownerless_processes()
		if pids:
			warnings.append("%d kit process(es) without an owner: pid %s; stop them by hand when they are not needed" % (len(pids), _some(pids)))
	return actions, warnings
