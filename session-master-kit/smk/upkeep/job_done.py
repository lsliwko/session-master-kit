"""What the kit deletes of a closed job, after agent-done and by `outside --apply`: its temporary folder and its copy, each only when it is
certainly the job's own, holds nothing new and no process uses it. Nothing is deleted at once: the folder is renamed into the waiting place
of its project (.smk/waiting), and a later agent-done deletes it 24 hours later at the earliest, after the same checks. In every doubt it
stays, and the line says why and where."""
import hashlib
import json
import os
import re
import stat
import time

from smk.base.binding import for_master
from smk.agents import job_temps, registry, workdirs
from smk.base import platform_compat as PC
from smk.base.flat import submod
from smk.project import folders
from smk.session import home, identity, locking, master_lock, running

_RESULT = re.compile(r"\.(patch|diff|md)$|^report", re.I)	# in a temporary folder: a patch or a report
_RECORD = re.compile(r"(\d+-[0-9a-f]{8})\.json")	# in the waiting place: beside the folder of the name before the suffix
WAIT_SECONDS = 24 * 3600
TIMES = (1704067200, 1e11)	# the times a record can have: from 2024 on, in seconds


def _ended(job):
	"""The record of JOB when it is the only one, is marked done and none of its processes may still run, else None."""
	rows = [e for e in running.read_procs() if e.get("kind") == "agent" and job in (e.get("agent"), e.get("agent_id"))]
	entry = rows[0] if len(rows) == 1 else {}
	if not entry.get("done") or registry.agent_state(entry) == "RUNNING":
		return None
	alive = any(entry.get(who + "_pid") and identity.identity_state(entry[who + "_pid"], entry.get(who + "_lstart")) != "dead"
	            for who in ("launcher", "worker"))
	return None if alive else entry


def _link(path):
	return os.path.islink(path) or os.path.isjunction(path)


def _below(path, top):
	return os.path.realpath(path).startswith(os.path.realpath(top).rstrip(os.sep) + os.sep)


def _entries(top):
	"""(relative path with "/", path) of everything below TOP that is no real folder; OSError when a folder cannot be read."""
	def failed(ex):
		raise ex

	for dp, dirs, files in os.walk(top, onerror=failed):
		linked = [d for d in dirs if _link(os.path.join(dp, d))]
		dirs[:] = [d for d in dirs if d not in linked]
		for name in linked + files:
			path = os.path.join(dp, name)
			yield os.path.relpath(path, top).replace(os.sep, "/"), path


def _temp_holds(temp, old=None):
	"""What in the temporary folder TEMP speaks against its removal, or None. OLD: the name it had, which a link inside may still use."""
	for rel, path in _entries(temp):
		if _RESULT.search(os.path.basename(path)):	# a link of such a name too: what it leads to may be nowhere else
			return "a patch or report: %s" % rel
		if _link(path) and not (_below(path, temp) or old and _below(path, old)):
			return "a link that leads outside: %s" % rel
	return None


def _project(entry):
	"""The folder of the project of the job of ENTRY; KeyError or ValueError for an unknown one."""
	return str(home.PROJECTS.folder(entry.get("project_id") or "home") if home.PROJECTS else home.REPO)


def _own(entry, temp):
	"""True when TEMP is the place that the kit gives the job of ENTRY, and no link leads there."""
	work = entry.get("work_dir") or ""
	try:
		project = _project(entry)
	except (KeyError, ValueError):
		return False
	if not work or temp != job_temps.place(work, project, entry["agent"]) or not os.path.isdir(temp) or _link(temp):
		return False
	base = work if os.path.dirname(temp) == work else project
	return os.path.realpath(temp) == os.path.join(os.path.realpath(base), os.path.relpath(temp, base))


def _set_aside(job, entry, path, still, holds, note):
	"""Rename the folder PATH of the closed job into the waiting place, with a record (NOTE) beside it. It happens under the registry's lock,
	so that a run that starts meanwhile keeps its own. STILL is asked again under that lock, and HOLDS once more of the renamed folder: what
	was added or changed meanwhile keeps the folder, which gets its name back. Return (None, its new place), else (why not, None)."""
	place = os.path.join(folders.project_waiting(_project(entry)), "%d-%s" % (os.getpid(), os.urandom(4).hex()))
	record = place + ".json"
	with open(master_lock.GUARD, "a+") as guard:
		locking.lock_ex(guard)
		if _ended(job) != entry or not still():
			return "the job changed", None
		PC.state_files().write_file(record, json.dumps(dict(note, job=job, path=path, moved=time.time())))
		try:
			os.rename(path, place)
		except OSError:
			os.remove(record)
			raise
	try:
		why = holds(place)
	except Exception as ex:	# whatever cannot be told keeps the folder
		why = str(ex)
	if not why:
		return None, place
	with open(master_lock.GUARD, "a+") as guard:
		locking.lock_ex(guard)
		if os.path.lexists(path):
			return "%s; what was there is in %s" % (why, place), None
		os.rename(place, path)
		os.remove(record)
	return why, None


def _temp(job, entry, temp, apply):
	"""The line about the temporary folder TEMP of ENTRY; APPLY sets it aside when nothing speaks against that."""
	from smk.upkeep import maintenance_files as maintenance_files_module
	maintenance_files = for_master(maintenance_files_module, submod)
	if not _own(entry, temp):
		return "temporary folder kept (not certain that it is this job's own): %s" % temp
	try:
		why = _temp_holds(temp)
		if not why:
			maintenance_files._Guard().check(temp)
			if not apply:
				return "temporary folder would be removed: %s" % temp
			why, place = _set_aside(job, entry, temp, lambda: _own(entry, temp), lambda new: _temp_holds(new, temp), {"kind": "temp"})
	except (maintenance_files._Keep, OSError) as ex:
		why = str(ex)
	if why:
		return "temporary folder kept (%s): %s" % (why, temp)
	return "temporary folder removed: %s (kept 24 hours or longer in %s)" % (temp, place)


def _copy_holds(copies, job, path, files):
	"""What in the copy PATH of JOB is not as it was when the copy was made (FILES of its manifest), or None. Every file is read."""
	if os.path.lexists(copies._next_base_path(job)):
		return "a refresh of it is not finished"
	seen = set()
	for rel, file in _entries(path):
		if _link(file):
			return "a link: %s -> %s" % (rel, os.path.realpath(file))
		if rel not in files:
			return "an added file: %s" % rel
		mode = os.lstat(file).st_mode
		if not stat.S_ISREG(mode):
			return "not a file: %s" % rel
		with open(file, "rb") as f:
			sha = hashlib.file_digest(f, "sha256").hexdigest()
		if sha != files[rel][0] or copies._mode(os.lstat(file)) != files[rel][3]:
			return "a changed file: %s" % rel
		seen.add(rel)
	missing = sorted(set(files) - seen)
	return "a deleted file: %s" % missing[0] if missing else None


def _kept_by_list(name):
	return "; ".join(workdirs.keep_match(name, workdirs.keep_jobs([name], strict=True)))


def _copy_of(copies, job):
	"""The folder of the copy that the registry holds for JOB, or None."""
	path = (copies.read_registry().get(job) or {}).get("path")
	return path if path and os.path.isdir(path) else None


def _copy(job, entry, path, apply):
	"""The line about the copy PATH of the job of ENTRY; APPLY sets it aside when nothing speaks against that."""
	from smk.copies import copies as copies_module
	from smk.upkeep import maintenance_files as maintenance_files_module
	copies, maintenance_files = for_master(copies_module, submod), for_master(maintenance_files_module, submod)
	name = entry["agent"]
	try:
		if _link(path):
			return "copy kept (it is a link): %s" % path
		with copies._copy_lock(name):
			files = copies.copy_info(name)["manifest"]["files"]
			why = _copy_holds(copies, name, path, files) or _kept_by_list(name)
			if not why:
				maintenance_files._Guard().check(path)
				if not apply:
					return "copy would be removed: %s" % path
				why, place = _set_aside(job, entry, path, lambda: _copy_of(copies, name) == path,
				                        lambda new: _copy_holds(copies, name, new, files), {"kind": "copy", "name": name, "files": files})
			if not why:
				for base in copies.base_files(name):
					try:
						os.remove(base)
					except OSError:
						pass
				copies.update_registry(name, {"swept": copies._now()})
	except Exception as ex:	# whatever cannot be told keeps the copy
		why = str(ex)
	if why:
		return "copy kept (%s): %s" % (why, path)
	return "copy removed: %s (kept 24 hours or longer in %s)" % (path, place)


def _read_note(record):
	"""The content of the file RECORD that _set_aside() wrote. ValueError when a field is missing or holds what _set_aside() never writes, or
	when the fields, the path and the registry of copies do not fit together: nothing of such a folder is certain."""
	with open(record, encoding="utf-8") as stream:
		note = json.load(stream)
	kind = note.get("kind") if isinstance(note, dict) else None
	if kind not in ("temp", "copy"):
		raise ValueError("no valid record: kind")
	fields = {"kind": str, "job": str, "path": str, "moved": (int, float), **({"name": str, "files": dict} if kind == "copy" else {})}
	wrong = [name for name, form in fields.items() if not isinstance(note.get(name), form) or name != "files" and not note[name]
	         or name == "path" and not os.path.isabs(note[name]) or name == "moved" and not TIMES[0] <= note[name] <= TIMES[1]]
	wrong += sorted(set(note) - set(fields))	# a field of the other kind
	if not wrong:
		from smk.copies import copies as copies_module
		copies = for_master(copies_module, submod).read_registry()
		owners = [job for job, row in copies.items() if isinstance(row, dict) and row.get("path") == note["path"]]
		if kind == "temp":	# the places of job_temps.place(), and never a copy
			parts = os.path.normpath(note["path"]).split(os.sep)[-2:]
			wrong = ["path"] if folders.TEMP_FILES not in parts or owners else []
		elif note["name"] not in copies or owners not in ([], [note["name"]]):
			wrong = ["name"]
	if wrong:
		raise ValueError("no valid record: %s" % ", ".join(wrong))
	return note


def _purge(record, now):
	"""Delete the waiting folder of the file RECORD when its time has passed and nothing speaks against that; the line about it, or None."""
	place = record[:-len(".json")]
	try:
		note = _read_note(record)
		if not now - note["moved"] >= WAIT_SECONDS:	# also a record whose folder is not renamed yet
			return None
		if not os.path.lexists(place):
			os.remove(record)
			return None
		from smk.upkeep import maintenance_files as maintenance_files_module
		maintenance_files = for_master(maintenance_files_module, submod)
		if note["kind"] == "temp":
			why = _temp_holds(place, note["path"])
		else:
			from smk.copies import copies
			why = _copy_holds(for_master(copies, submod), note["name"], place, note["files"]) or _kept_by_list(note["name"])
		if not why:
			maintenance_files._Guard().check(place)
			# a name that purge_removals() finishes when this process is stopped half way
			tomb = os.path.join(os.path.dirname(place), "%s%d-%s-x" % (workdirs.REMOVING, os.getpid(), os.urandom(4).hex()))
			os.rename(place, tomb)
			os.remove(record)
			maintenance_files._remove(tomb)
			return "waiting folder deleted: %s of %s" % (note["kind"], note["job"])
	except Exception as ex:	# whatever cannot be told keeps the folder
		why = str(ex)
	return "waiting folder kept (%s): %s" % (why, place)


def purge_waiting(now=None):
	"""Check waiting folders in all projects and return the result lines."""
	now = time.time() if now is None else now
	roots = [str(home.REPO)] + ([str(row["folder"]) for row in home.PROJECTS.rows.values()] if home.PROJECTS else [])
	places = []
	for top in dict.fromkeys(os.path.join(os.path.realpath(root), folders.TEMP) for root in roots):
		place = os.path.join(top, folders.WAITING)
		if os.path.isdir(place) and not _link(top) and not _link(place):	# a link leads to a folder that the kit did not make
			places.append(place)
	workdirs.purge_removals(places)
	lines = [_purge(os.path.join(p, n), now) for p in places for n in sorted(os.listdir(p)) if _RECORD.fullmatch(n)]
	return [line for line in lines if line]


def finish(job):
	"""After agent-done of JOB: set aside its temporary folder and its copy below its work folder. A job that is not closed (a handoff, a new
	run) keeps both. A work folder of before (tooling.old_agent_dirs, the state folder) is left to `outside`."""
	entry = _ended(job)
	if not entry:
		return []
	lines, temp, work = [], entry.get("temp"), entry.get("work_dir")
	if temp and os.path.lexists(temp):
		lines.append(_temp(job, entry, temp, True))
	from smk.copies import copies
	path = _copy_of(for_master(copies, submod), entry["agent"])
	if path and work and _below(path, work):
		if workdirs._root_of(work):
			lines.append(_copy(job, entry, path, True))
		else:
			lines.append("copy kept (a work folder from before; see `outside`): %s" % path)
	for line in lines:
		print(line)
	return lines


def old_folder(path, kind, apply):
	"""The lines about the folder PATH of kind KIND which `outside` lists; APPLY sets aside what is certainly a closed job's and holds nothing
	new. The other files of a work folder stay, and with them the folder."""
	from smk.copies import copies as copies_module
	copies = for_master(copies_module, submod)
	path = os.path.realpath(path)
	if kind == "copy":
		job = next((j for j, info in copies.read_registry().items()
		            if isinstance(info, dict) and info.get("path") and os.path.realpath(info["path"]) == path), None)
		entry = job and _ended(job)
		if not entry:
			return ["kept (no record of a closed job that made it)"]
		return [_copy(job, entry, _copy_of(copies, entry["agent"]), apply)]
	job = os.path.basename(path)
	entry = _ended(job) if kind == "old work folder" else None
	if not entry or os.path.realpath(entry.get("work_dir") or os.sep) != path:
		return ["kept (no record of a closed job that started in it)"]
	lines, temp, copy = [], entry.get("temp"), _copy_of(copies, entry["agent"])
	if temp and os.path.lexists(temp) and _below(temp, path):
		lines.append(_temp(job, entry, temp, apply))
	if copy and _below(copy, path):
		lines.append(_copy(job, entry, copy, apply))
	if apply:
		try:
			os.rmdir(path)	# only an empty folder can go this way
			lines.append("empty work folder removed")
		except OSError:
			lines.append("the other files stay")
	else:
		lines.append("the other files would stay")
	return lines
