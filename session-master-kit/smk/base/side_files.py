"""Side files of project files: locks, hashes, settings and backups that the kit keeps outside the projects. Standard library only.

A side file of DIR/NAME lies in kit_loader.side_folder(DIR), a folder named after the real path of DIR, so every process finds the same
one, whatever its own state folder is. Kits before 15.1.0 kept them beside the file:
- lock() also holds the lock file beside the file, where an old kit or a process with another state root looks. It is a hard link of the lock file
  in the side folder and goes with the lock; what a killed process left is taken over by the next lock. An old kit that already waits on it
  still excludes every new kit. On another file system there is no hard link: a plain lock file stays beside the file.
- a lock file of an old kit stays, with its owner record, until that owner has ended and its use is RETIRE_SECONDS old. Then it
  becomes the lock file in the side folder, and the files listed with it are moved there.
- clean_project() moves the old backups and removes what a killed process left (install and maintenance call it).
- settle() finds the side files of a renamed or moved project again."""
import glob
import hashlib
import os
import re
import shutil
import sys
import time

from smk.base import platform_compat as PC
try:
	import smk_kit_loader as _KL
except ImportError:
	import kit_loader as _KL

RETIRE_SECONDS = 3600.0	# far above the longest wait for a lock: nobody waits any more on a lock file that is removed
_TEMP = re.compile(r"\.tmp\.(\d+)\.(\d{15,17})\.\d+$")	# the temp names of state_files.write_file
TEMP_SECONDS = 3600.0
_MADE_AGAIN = re.compile(r".*\.(lock|flock|pid|pid\.json|log|views\.json|origin\.json)|temps-[\d-]+\.json|server\.(key|curl)|server-start|dashboard\.stopped|install\.pending|"
                         r"pycache|python|\.gitignore")


def path(file, suffix=""):
	"""The place of the side file SUFFIX of the project file FILE."""
	file = os.path.realpath(file)
	return os.path.join(_KL.side_folder(os.path.dirname(file)), os.path.basename(file) + suffix)


def old_in_use(lock_path):
	"""True while a process of an old kit may still use the lock file LOCK_PATH: its last owner runs, used it within RETIRE_SECONDS, or is
	not recorded (lock() then records itself, which starts the time)."""
	sf = PC.state_files()
	try:
		with open(lock_path, "rb", buffering=0) as f:
			info = sf.lock_details(sf.lock_record(f))
	except FileNotFoundError:
		return False
	except OSError:
		return True
	return info["owner_state"] == "alive" or not info["acquired"] or info["held_seconds"] < RETIRE_SECONDS


def _recorded(lock_path):
	"""True when the lock file LOCK_PATH names its last owner."""
	sf = PC.state_files()
	with open(lock_path, "rb", buffering=0) as f:
		return bool(sf.lock_details(sf.lock_record(f))["acquired"])


def _same(a, b):
	"""True when the paths or open files A and B are one file."""
	try:
		return os.path.samestat(*(os.stat(x if isinstance(x, str) else x.fileno()) for x in (a, b)))
	except OSError:
		return False


class lock:
	"""Context manager: the exclusive lock of the project file FILE, waited for at most WAIT seconds. SUFFIX names the lock file, here and
	beside FILE for kits before 15.1.0; OLD lists the hash lists beside FILE that move to the side folder with the old lock."""

	def __init__(self, file, wait=None, suffix=".lock", old=()):
		"""Remember the file and the wait time."""
		self.file, self.wait, self.suffix, self.old = str(file), wait, suffix, old
		self.held, self.linked = [], False

	def __enter__(self):
		"""Take the lock, then the one beside FILE."""
		sf = PC.state_files()
		place, beside = path(self.file, self.suffix), self.file + self.suffix
		self.limit = time.monotonic() + (sf.COMMAND_WAIT if self.wait is None else self.wait)
		try:
			while not self._take(place):
				pass
		except sf.LockTimeout:
			raise
		except OSError as ex:
			raise OSError("cannot open the lock %s (%s): %s is not changed. This process needs write access to that folder, or set "
			              "SESSION_MASTER_STATE_ROOT to another one for every process that uses this file." % (place, ex, self.file)) from ex
		self.began, self.acquired = self.held[0].began, self.held[0].acquired
		try:
			while not self._take_beside(place, beside):
				pass
			if self.linked:
				for suffix in self.old:	# their old lock is gone
					adopt_hashes(self.file, suffix)
		except BaseException:
			self.__exit__()
			raise
		return self

	def _take(self, name, record=True):
		"""Add the lock file NAME to the held ones -> False when it was moved or removed while this process waited for it."""
		new = PC.state_files().locked(name, max(0.0, self.limit - time.monotonic()), "", record=record).__enter__()
		if _same(new.f, name):
			self.held.append(new)
			return True
		new.__exit__()
		return False

	def _take_beside(self, place, beside):
		"""Hold the lock file BESIDE too: a link of the held PLACE, else the file that lies there -> False to try again."""
		try:
			PC.hard_link(place, beside)
		except FileExistsError:
			pass
		except OSError:	# another file system: a lock file as in older kits
			try:
				open(beside, "x").close()
			except FileExistsError:
				pass
			except OSError:	# no write access: nobody else can make it either
				return True
		self.linked = _same(place, beside)	# also the link that a killed process left
		if self.linked or os.path.lexists(beside) and not os.path.isfile(beside):
			return True
		try:
			retire = not old_in_use(beside)
			if not self._take(beside, not _recorded(beside)):
				return False
		except FileNotFoundError:	# released meanwhile
			return False
		self.acquired = time.monotonic()
		return not (retire and not old_in_use(beside) and self._retire(place, beside))

	def _retire(self, place, beside):
		"""Make the old lock file BESIDE the one at PLACE, so a process that still waits on it excludes every other -> True when it is moved."""
		for suffix in self.old:
			adopt_hashes(self.file, suffix)
		try:
			if PC.PLATFORM.startswith("win"):	# a file that another process has open cannot be removed there
				self.held.pop().__exit__()
				os.remove(beside)
			else:
				PC.replace_atomic(beside, place)
		except OSError:
			return len(self.held) < 2 and not self._take(beside, False)
		return True

	def __exit__(self, *exc):
		"""Remove the link beside FILE and release the locks, the old one first."""
		beside = self.file + self.suffix
		linked, self.linked = self.linked and any(_same(h.f, beside) for h in self.held), False
		windows = PC.PLATFORM.startswith("win")	# an open file cannot be removed there
		if linked and not windows:
			_remove(beside)
		while self.held:
			self.held.pop().__exit__()
		if linked and windows:
			_remove(beside)


def _remove(name):
	"""Remove the file NAME -> False when it stays."""
	try:
		os.remove(name)
	except OSError:
		return False
	return True


def keep(file, kind, data=None, source=None):
	"""Keep the content of SOURCE (default FILE), or DATA that was read from it, as FILE.KIND-<time>.bak in the side folder of FILE and return that
	path; an equal copy is used again. The copy never has more access rights than its source."""
	source = source or file
	if data is None:
		with open(source, "rb") as f:
			data = f.read()
	mode = _mode(source)
	place = path(file, "." + kind)
	for name in glob.glob(glob.escape(place) + "-*.bak"):
		if os.path.getsize(name) == len(data) and _digest(name) == hashlib.sha256(data).digest():
			if _mode(name) & ~mode:
				os.chmod(name, _mode(name) & mode)
			return name
	first = name = "%s-%s" % (place, time.strftime("%Y%m%d-%H%M%S"))
	n = 1
	while os.path.exists(name + ".bak"):
		n += 1
		name = "%s-%d" % (first, n)
	PC.state_files().write_file(name + ".bak", data, mode=mode)
	return name + ".bak"


def _mode(name):
	"""The access rights of the file NAME; those of a private file when it is missing."""
	try:
		return os.stat(name).st_mode & 0o666
	except OSError:
		return 0o600


def _digest(name):
	"""SHA-256 of the file NAME."""
	with open(name, "rb") as f:
		return hashlib.sha256(f.read()).digest()


def adopt(file, suffix):
	"""The place of the side file SUFFIX of FILE, after moving the one of a kit before 15.1.0 there. When both exist (an old kit wrote again),
	the newer one counts and the other one is kept as a backup. A file that cannot be removed stays; its copy is used."""
	place, beside = path(file, suffix), str(file) + suffix
	if os.path.isfile(beside):
		with PC.state_files().locked(place):
			if os.path.isfile(beside):	# not moved by another process meanwhile
				with open(beside, "rb") as f:
					data = f.read()
				if not os.path.exists(place):
					PC.state_files().write_file(place, data, mode=_mode(beside))
				elif _digest(place) != hashlib.sha256(data).digest():
					if os.stat(beside).st_mtime_ns <= os.stat(place).st_mtime_ns:	# same clock step: the one in use stays
						keep(file, suffix.strip("."), data, beside)
					else:
						kept = keep(file, suffix.strip("."), source=place)
						PC.state_files().write_file(place, data, mode=_mode(beside))
						print("%s is newer than the settings in use and replaces them; those are kept as %s" % (beside, kept), file=sys.stderr)
				_remove(beside)
	return place


def adopt_hashes(file, suffix):
	"""Move the hash list SUFFIX ({path: SHA-256}) of a kit before 15.1.0 from beside FILE into the one in the side folder, under the caller's lock:
	the hash of the present content of a path counts, else the one of the newer list."""
	place, beside = path(file, suffix), str(file) + suffix
	if not os.path.isfile(beside):
		return
	hashes = {}
	for name in sorted(filter(os.path.isfile, (place, beside)), key=os.path.getmtime):
		for key, value in PC.state_files().read_json(name, {}, dict).items():
			if key not in hashes or not os.path.isfile(key) or _digest(key).hex() != hashes[key]:
				hashes[key] = value
	PC.state_files().write_json(place, hashes, fsync=False)
	_remove(beside)


def settle(file, identity, suffixes):
	"""Bring the side files SUFFIXES of the project file FILE along after its folder was renamed or moved.

	IDENTITY(path) names the content of a project file, the same at every place, '' for none. The first use at a place notes it beside the side files. Without that note
	the files come from the last place of the same content, unless it still lies there (then FILE is a copy). The side files of
	another project that lay at this place before wait under its identity."""
	ident, note = identity(file), path(file, ".origin.json")
	if not ident or PC.state_files().read_json(note, {}, dict).get("id") == ident:
		return
	with PC.state_files().locked(note):
		before = PC.state_files().read_json(note, {}, dict).get("id")
		if before == ident:
			return
		if before:
			for suffix in (*suffixes, ".origin.json"):
				if os.path.exists(path(file, suffix)):
					PC.replace_atomic(path(file, suffix), path(file, suffix) + "." + before)
		found = []
		for other in glob.glob(os.path.join(glob.escape(os.path.dirname(os.path.dirname(note))), "*", glob.escape(os.path.basename(note)) + "*")):
			rec = PC.state_files().read_json(other, {}, dict)
			if rec.get("id") == ident and identity(str(rec.get("path"))) != ident:
				found.append((os.path.getmtime(other), other))
		if found:
			other = max(found)[1]
			start, end = other.rsplit(".origin.json", 1)
			for suffix in suffixes:
				if os.path.isfile(start + suffix + end):
					if os.path.exists(path(file, suffix)):
						keep(file, suffix.strip("."), source=path(file, suffix))
					shutil.copy(start + suffix + end, path(file, suffix))
			os.remove(other)
		PC.state_files().write_json(note, {"id": ident, "path": os.path.realpath(file)})


def move_backups(file, kinds=("hand-edit", "pre-ledger")):
	"""Move the backups that kits before 15.1.0 left beside FILE to its side folder; return their old paths. A backup is removed only
	after its copy was written. KINDS () = the plain .bak and .bak.<number> of a settings file."""
	moved, pattern = [], r"\.(%s)\.bak" % "|".join(kinds) if kinds else r"\.(bak)(?:\.\d+)?"
	for beside in glob.glob(glob.escape(str(file)) + ".*"):
		m = re.fullmatch(pattern, beside[len(str(file)):])
		if m and os.path.isfile(beside) and not os.path.islink(beside):
			with open(beside, "rb") as f:
				data = f.read()
			keep(file, m.group(1) if kinds else "old", data, beside)
			os.remove(beside)
			moved.append(beside)
	return moved


def clean_temps(folder, now=None):
	"""Remove the temp files of state_files.write_file that a killed process left in FOLDER: a minute old when the process has ended, else an hour.
	Return their paths."""
	removed, now = [], time.time() if now is None else now
	try:
		names = os.listdir(folder)
	except OSError:
		return removed
	for name in names:
		m = _TEMP.search(name)
		if m and (now - int(m.group(2)) / 1e6 > (TEMP_SECONDS if PC.pid_running(int(m.group(1))) else 60)):
			try:
				os.remove(os.path.join(folder, name))
				removed.append(os.path.join(folder, name))
			except OSError:
				pass
	return removed


def note(root, folders=(), stage=""):
	"""Note that this process writes temp files in FOLDERS and the temp folder STAGE below ROOT -> the note's path. The caller removes it at the
	end; clean_noted() uses the note of a killed process."""
	place = path(os.path.join(root, "temps"), "-%d-%d.json" % (os.getpid(), time.time_ns()))
	PC.state_files().write_json(place, {"folders": sorted(folders), "stage": str(stage)}, fsync=False)
	return place


def clean_noted(root):
	"""Remove the temp files below ROOT that note() names for ended processes, and move their temp folders (they can hold the only copy of a
	replaced file) to the side folder of ROOT -> the old paths."""
	gone = []
	for place in glob.glob(glob.escape(path(os.path.join(root, "temps"))) + "-*.json"):
		if PC.pid_running(int(place.rsplit("-", 2)[1])):
			continue
		noted = PC.state_files().read_json(place, {}, dict)
		for folder in noted.get("folders", ()):
			gone += clean_temps(folder, time.time() + 61)	# the owner has ended: no need to wait a minute
		if noted.get("stage") and os.path.isdir(noted["stage"]):
			shutil.move(noted["stage"], path(os.path.join(root, os.path.basename(noted["stage"]))))
			gone.append(noted["stage"])
		os.remove(place)
	return gone


def clean_project(files, locks=(), folders=(), settings=()):
	"""Bring the old side files of a project to their new place and remove leftovers -> the old paths that are gone.

	FILES, SETTINGS: project files and host settings whose backups are moved. LOCKS: (file, suffix, old side files) as for lock(): the old lock goes when no old kit
	uses it. FOLDERS: folders in which killed writers may have left temp files. A busy or unwritable file is left for the next run."""
	gone = []
	for file, suffix, old in locks:
		names = [n for n in [str(file) + suffix] + [str(file) + s for s in old] if os.path.lexists(n)]
		try:
			if names:
				with lock(file, 0, suffix, old):
					pass
		except OSError:
			continue
		gone += [n for n in names if not os.path.lexists(n)]
	for file, kinds in [(f, ("hand-edit", "pre-ledger")) for f in files] + [(f, ()) for f in settings]:
		try:
			gone += move_backups(file, kinds)
		except OSError:
			continue
	for folder in dict.fromkeys(folders):
		gone += clean_temps(folder)
	return gone


def clean_side_folders(root=None, now=None, days=30):
	"""Remove the side folders of folders that no longer exist (deleted work copies) and were not used for DAYS -> the removed paths.
	A side folder with anything but locks, hash lists and running files of the kit stays: it can hold the only copy of something."""
	removed, now = [], time.time() if now is None else now
	root = root or os.path.dirname(_KL.side_folder(os.sep))
	for entry in os.scandir(root) if os.path.isdir(root) else ():
		if "+" not in entry.name or not entry.is_dir(follow_symlinks=False):
			continue
		names = os.listdir(entry.path)
		if not all(map(_MADE_AGAIN.fullmatch, names)):
			continue
		newest = max([entry.stat().st_mtime] + [os.path.getmtime(os.path.join(entry.path, n)) for n in names if os.path.exists(os.path.join(entry.path, n))])
		if now - newest > days * 86400 and not _source_exists(entry.name):
			shutil.rmtree(entry.path, ignore_errors=True)
			removed.append(entry.path)
	return removed


def _source_exists(name):
	"""True unless the folder that the side folder NAME stands for is certainly gone (a shortened name cannot be told)."""
	if re.search(r"\+[0-9a-f]{16}$", name) or PC.PLATFORM.startswith("win"):
		return True
	try:
		os.lstat("/" + name.replace("+", "/"))
	except (FileNotFoundError, NotADirectoryError):
		return False
	except OSError:	# a folder on the way that this user cannot enter
		pass
	return True
