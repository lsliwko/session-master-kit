"""True disk use of the .smk folders: what deleting a folder would free, per project and job; what lies outside.

A file counts with the blocks that only it holds (APFS: its private size), so shared copies are not counted twice; blocks shared only
between files of one folder are not counted, the number is a lower bound. A file with hard links counts nothing. The sizes of each folder
are kept with its time stamp; a folder that changed within the last hour is read again."""
import json
import os
import tempfile
import threading
import time

from smk.base.binding import for_master
from smk.base import platform_compat as PC
from smk.base import reuse
from smk.project import folders
from smk.session import home, locking

CACHE = "disk-use.json"	# in the state folder: {"at", "full", "projects": {key: {name: bytes}}, "folders": {path: [mtime_ns, bytes, [subfolders]]}}
RECENT_S = 3600
FULL_S = 86400
STALE_S = 900
_BUSY = threading.Lock()


_SIZES = {}	# file -> (its identity, size and times, private bytes): a folder read again asks only about the files that changed
_SIZES_MOST = 200000


def _size(entry):
	st = entry.stat(follow_symlinks=False)
	if st.st_nlink > 1:
		return 0
	stamp = st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns
	known = _SIZES.get(entry.path)
	if known and known[0] == stamp:
		return known[1]
	if len(_SIZES) >= _SIZES_MOST:
		_SIZES.clear()
	size = PC.private_bytes(entry.path, st)
	_SIZES[entry.path] = stamp, size
	return size


def folder_bytes(top, old, new, now):
	"""The bytes below TOP that deleting it would free; OLD is the last run's folder table, NEW is filled."""
	total, todo = 0, [top]
	while todo:
		path = todo.pop()
		try:
			stamp = os.stat(path, follow_symlinks=False).st_mtime_ns
			known = old.get(path)
			if known and known[0] == stamp and now - stamp / 1e9 > RECENT_S:
				own, subs = known[1], known[2]
			else:
				own, subs = 0, []
				with os.scandir(path) as entries:
					for entry in entries:
						try:
							if entry.is_dir(follow_symlinks=False) and not os.path.isjunction(entry.path):
								subs.append(entry.name)
							else:
								own += _size(entry)
						except OSError:	# gone meanwhile: the others count, and the next run reads the folder again
							stamp = 0
		except OSError:
			continue
		new[path] = [stamp, own, subs]
		total += own
		todo += [os.path.join(path, name) for name in subs]
	return total


def _projects():
	if home.PROJECTS:
		return {key: str(home.PROJECTS.folder(key)) for key in home.PROJECTS.rows}
	return {"home": str(home.PROJECT)}


def smk_folders():
	"""The .smk folder of every project that has one: the one list of where the kit keeps work files. A link in its place does not count."""
	return [p for p in (os.path.join(root, folders.TEMP) for root in _projects().values())
	        if os.path.isdir(p) and not os.path.islink(p) and not os.path.isjunction(p)]


def _children(path):
	try:
		with os.scandir(path) as entries:
			return sorted((e for e in entries if e.is_dir(follow_symlinks=False) and not os.path.isjunction(e.path)), key=lambda e: e.name)
	except OSError:
		return []


def read():
	"""The last scan, {} before the first one."""
	data = locking.read_json(os.path.join(home.STATE, CACHE), {})
	return data if isinstance(data, dict) else {}


def scan(full=False):
	"""Measure .smk of every project and save the result; return it. FULL, and once a day: nothing is taken from the last run, because a file
	that grew does not change the time stamp of its folder."""
	now, last = time.time(), read()
	full = full or now - (last.get("full") or 0) > FULL_S
	if full:
		_SIZES.clear()	# a clone takes bytes from a file without changing it
	old = {} if full else last.get("folders") or {}
	new, projects = {}, {}
	keys = {os.path.join(root, folders.TEMP): key for key, root in _projects().items()}
	for top in smk_folders():
		key, rows = keys[top], {}
		for part in _children(top):
			if part.name == folders.AGENTS:
				for job in _children(part.path):
					rows["agents/" + job.name] = folder_bytes(job.path, old, new, now)
			else:
				rows[part.name] = folder_bytes(part.path, old, new, now)
		if rows:
			projects[key] = rows
	data = {"at": now, "full": now if full else last["full"], "projects": projects, "folders": new}
	os.makedirs(home.STATE, exist_ok=True)
	locking.write_json(os.path.join(home.STATE, CACHE), data)
	return data


def _summary():
	"""(time, {project: total and largest folders}) of the last scan; the dashboard keeps it while the file is unchanged."""
	path = os.path.join(home.STATE, CACHE)

	def compute():
		"""The numbers of the file; LookupError without any, so that a failed read is not kept."""
		data = read()
		if not data.get("at"):
			raise LookupError(path)
		return data["at"], {key: {"total": sum(rows.values()), "largest": sorted(rows.items(), key=lambda r: -r[1])[:10]}
		                    for key, rows in (data.get("projects") or {}).items()}
	try:
		return reuse.kept(("disk-use", path), reuse.stamp(path), compute)
	except LookupError:
		return None, {}


def panel():
	"""The last numbers for the dashboard; a scan starts in the background when they are old, so a page never waits."""
	at, projects = _summary()
	if time.time() - (at or 0) > STALE_S and _BUSY.acquire(blocking=False):
		def run():
			try:
				scan()
			except OSError:
				pass
			finally:
				_BUSY.release()
		threading.Thread(target=run, name="disk-use", daemon=True).start()
	return {"at": at, "projects": {key: dict(numbers, largest=list(numbers["largest"])) for key, numbers in projects.items()}}


def _mb(n):
	return "%.1f MB" % (n / 1048576)


def disk_use(as_json=False):
	"""`disk-use`: print the true disk use per project and job."""
	data = scan(full=True)
	if as_json:
		print(json.dumps(data["projects"]))
		return
	for key, rows in data["projects"].items():
		print("%s: %s" % (key, _mb(sum(rows.values()))))
		for name, size in sorted(rows.items(), key=lambda r: -r[1]):
			print("  %10s  %s" % (_mb(size), name))


def outside_rows():
	"""[(bytes, path, kind)] of the work files that lie outside .smk, largest first."""
	from smk.agents import workdirs
	from smk.base.flat import submod
	from smk.session import work_zone

	found = {}
	for root in workdirs._work_roots():
		if not work_zone.in_smk(root):
			for entry in _children(root):
				found[os.path.realpath(entry.path)] = "old work folder"
	from smk.copies import copies
	for info in for_master(copies, submod).read_registry().values():
		path = info.get("path") if isinstance(info, dict) else None
		if path and os.path.isdir(path) and not work_zone.in_smk(path):
			path = os.path.realpath(path)
			if not any(path.startswith(known + os.sep) for known in found):
				found[path] = "copy"
	prefixes = tuple("smk-%s-" % folders.project_id(root) for root in _projects().values())
	for entry in _children(tempfile.gettempdir()):
		if entry.name.startswith(prefixes):
			found[os.path.realpath(entry.path)] = "system temp folder"
	rows = [(folder_bytes(path, {}, {}, time.time()), path, kind) for path, kind in found.items()]
	return sorted(rows, reverse=True)


def outside(apply=False):
	"""`outside [--apply]`: print what lies outside .smk, by size, and what may go of it; APPLY (master only) deletes that."""
	from smk.session import git_gate
	from smk.upkeep import job_done

	rows = outside_rows()
	if apply:
		with git_gate.master_only("outside --apply"):	# the check only: each removal takes this lock itself
			pass
	for size, path, kind in rows:
		print("%10s  %-18s %s" % (_mb(size), kind, path))
		for line in job_done.old_folder(path, kind, apply):
			print("              %s" % line)
	if rows and not apply:
		print("plan only, nothing was changed; --apply deletes what would be removed")
	print("outside .smk: %d folder(s), %s" % (len(rows), _mb(sum(r[0] for r in rows))))
