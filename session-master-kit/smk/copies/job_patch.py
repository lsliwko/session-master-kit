"""The patch a job hands over from its work folder: base/ (the start), tree/ (the work) and a patch file (command `job-patch`).

`job-patch base` makes base/ and tree/ and records a fingerprint of base/ outside the work folder; `job-patch make` writes the patch.
merge-copies and agent-done refuse a hand-over whose base/ changed after the copy, or whose patch is missing, empty, does not apply
to base/, does not give tree/ or is not the one that `make` checked (problem()). Where a fingerprint is recorded, the patch of the last
`make` is the only hand-over."""
import argparse
import contextlib
import difflib
import hashlib
import json
import os
from pathlib import Path
import shutil

from smk.base.binding import for_master
from smk.base import flat
from smk.base import platform_compat as PC
from smk.copies import patches as P

USAGE = ("usage: master.py job-patch base JOB SOURCE | job-patch make JOB [FILE.patch] | job-patch check JOB\n"
         "       base/ and tree/ are in the work folder of JOB; FILE.patch is a name in that folder")
SKIP_DIRS = (".git", "__pycache__", ".smk", ".claude", "pycache")	# "pycache": the kit's .state/pycache
SKIP_FILES = (".DS_Store", "*.pyc", "*.pyo")
SHOWN = 5
RESERVED = "unmerged.patch"	# written by the kit before it removes a copy


def _skip(folder, names):
	"""The names in FOLDER that are no part of a job's copy (also the `ignore` of copytree)."""
	ignored = set(shutil.ignore_patterns(*SKIP_FILES)(folder, names))
	return ignored | {n for n in names if n in SKIP_DIRS and os.path.isdir(os.path.join(folder, n))
	                  and (n != "pycache" or os.path.basename(folder) == ".state")}


def snapshot(top):
	"""{relative path: sha256, or "link:TARGET"} of the files below TOP; OSError when TOP or a folder in it cannot be read. An executable
	file has its bits behind the sha256: "SHA+111" (not on Windows)."""
	def stop(error):
		raise error

	found = {}
	for folder, dirs, files in os.walk(top, onerror=stop):
		links = [d for d in dirs if P.is_link(os.path.join(folder, d))]
		skip = _skip(folder, dirs + files)
		dirs[:] = [d for d in dirs if d not in skip and d not in links]
		for name in [n for n in files if n not in skip] + links:
			path = os.path.join(folder, name)
			rel = os.path.relpath(path, top).replace(os.sep, "/")
			if P.is_link(path):
				found[rel] = "link:" + os.readlink(path)
			else:
				with open(path, "rb") as stream:
					found[rel] = hashlib.file_digest(stream, "sha256").hexdigest()
					bits = 0 if PC.is_windows() else os.fstat(stream.fileno()).st_mode & 0o111
					if bits:
						found[rel] += "+%o" % bits
	return found


def _differing(one, two):
	return sorted(rel for rel in one.keys() | two.keys() if one.get(rel) != two.get(rel))


def _bits(value):
	"""The executable bits in a value of snapshot()."""
	return 0 if value.startswith("link:") else int(value.partition("+")[2] or "0", 8)


def _content(value):
	return value if value.startswith("link:") else value.partition("+")[0]


def _named(paths):
	return ", ".join(paths[:SHOWN]) + (" and %d more" % (len(paths) - SHOWN) if len(paths) > SHOWN else "")


def _record_path(job):
	from smk.copies import copies
	return os.path.join(for_master(copies, flat.submod).copies_dir(), "patch", job + ".json")


def record(job, work):
	"""The fingerprint recorded for the base/ of JOB in the folder WORK, or None; ValueError when the record cannot be read. A run that ended
	while it replaced the patch left "next": it counts when that patch is in its place, else the former one does."""
	path = _record_path(job)
	try:
		with open(path, encoding="utf-8") as stream:
			data = json.load(stream)
		if not (isinstance(data, dict) and isinstance(data.get("files"), dict) and all(isinstance(v, str) for v in data["files"].values())
		        and all(isinstance(data.get(k), str) for k in ("work", "source"))
		        and all(isinstance(data.get(k, ""), str) for k in ("patch", "sha"))
		        and ("next" not in data or isinstance(data["next"], dict) and all(isinstance(data["next"].get(k), str) for k in ("patch", "sha")))):
			raise ValueError("not a fingerprint record")
	except FileNotFoundError:
		return None
	except (OSError, ValueError) as ex:
		raise ValueError("the recorded fingerprint %s cannot be read (%s)" % (path, ex))
	if data["work"] != os.path.realpath(work):
		return None
	coming = data.pop("next", None)
	if coming and _sha_of(os.path.join(work, coming["patch"])) == coming["sha"]:
		data.update(coming)
	return data


def _sha_of(path):
	"""The checksum of the file PATH, None when it cannot be read."""
	try:
		return hashlib.sha256(Path(path).read_bytes()).hexdigest()
	except OSError:
		return None


def _latest(job, field, rows=None):
	"""The latest registry entry of JOB that has FIELD, or None; ROWS: the registry, when the caller has read it."""
	from smk.copies import copies
	rows = for_master(copies, flat.submod).M.read_procs() if rows is None else rows
	return next((e for e in reversed(rows) if e.get("kind") == "agent" and e.get("agent") == job and e.get(field)), None)


def work_of(job, rows=None):
	"""The work folder of JOB: of its latest registry entry, else by its name. ROWS as in _latest()."""
	entry = _latest(job, "work_dir", rows)
	from smk.copies import copies
	return entry["work_dir"] if entry else for_master(copies, flat.submod).M.job_folder(job)


def applied(patch, base):
	"""{relative path: (bytes, mode of the header or None), None for a deleted file} of the files that PATCH (its bytes) changes in the folder BASE;
	PatchError when it does not apply."""
	result, modes = {}, {}
	for old, new, mode, hunks in P._file_patches(patch):
		rel = old or new
		path = P._target_file(Path(base), rel)
		if rel not in result:
			current = P._read(path)
			result[rel] = current and current[0]
		data = result[rel]
		if (data is None) != (old is None or (data is None and bool(hunks) and hunks[0][0] == 0 and not hunks[0][1])):
			raise P.PatchError("%s %s in base/" % (rel, "is missing" if data is None else "already exists"))
		try:
			data = P._apply(data or b"", hunks)
		except P.PatchError as ex:
			raise P.PatchError("%s: %s" % (rel, ex))
		if new is None and data:
			raise P.PatchError("%s: deleted by the patch but lines are left" % rel)
		result[rel] = data if new is not None else None
		if mode is not None:
			modes[rel] = mode
	return {rel: None if data is None else (data, modes.get(rel)) for rel, data in result.items()}


def _fault(patch, base, start, goal):
	"""Why PATCH (its bytes) on base/ (fingerprint START) does not give the fingerprint GOAL of tree/; None when it does."""
	if not patch:
		return "is empty"
	try:
		changed = applied(patch, base)
	except (OSError, UnicodeError, P.PatchError) as ex:
		return "does not apply to base/ (%s)" % ex
	def state(value):
		"""Content, and whether the owner may run it: what a patch can say about a file."""
		return _content(value), bool(_bits(value) & 0o100)

	got = {rel: state(value) for rel, value in start.items()}
	for rel, change in changed.items():
		before = got.pop(rel, None)
		if change is not None:
			data, mode = change
			runs = bool(mode & 0o100) if mode is not None else bool(before and before[1])
			got[rel] = hashlib.sha256(data).hexdigest(), runs and not PC.is_windows()
	left = _differing(got, {rel: state(value) for rel, value in goal.items()})
	return "applied to base/ does not give tree/: %s" % _named(left) if left else None


def _mode_fault(start, goal):
	"""Why the executable bits of tree/ cannot be handed over, or None. A new file carries its bit in the patch, a changed one cannot."""
	changed = sorted(rel for rel in start.keys() & goal.keys() if _bits(start[rel]) != _bits(goal[rel]))
	if changed:
		return ("the executable bit changed: %s. A patch cannot carry it: set it in tree/ as in base/ and report the chmod beside "
		        "the patch" % _named(changed))
	return None


def problem(job, work):
	"""Why the patch hand-over of JOB from the folder WORK is refused, with the next step; None when it is in order or there is none.
	A folder without a record is a hand-over only when it holds base/, tree/ and a *.patch file."""
	if not work:
		return None
	try:
		return _problem(job, work)
	except (OSError, ValueError) as ex:
		return "the hand-over of %s cannot be checked: %s" % (job, ex)


def _problem(job, work):
	known = record(job, work)
	base, tree = os.path.join(work, "base"), os.path.join(work, "tree")
	if not (os.path.isdir(base) and os.path.isdir(tree)):
		return "base/ or tree/ of %s is gone. Restore the folder, or check the patch against its source yourself" % work if known else None
	if not known:
		patches = sorted(str(p) for p in Path(work).glob("*.patch") if p.is_file() and p.name != RESERVED)
		if not patches:
			return None
		return ("no fingerprint of %s was recorded, so a change of base/ after the copy cannot be seen. Jobs make their folders "
		        "with `master.py job-patch base %s SOURCE`; here compare the patch with the source yourself" % (base, job))
	start, goal = snapshot(base), snapshot(tree)
	moved = _moved(known, start)
	if moved:
		return ("base/ changed after the copy: %s. Restore these files from %s (nothing may run or write inside base/), "
		        "then `master.py job-patch make %s`" % (_named(moved), known["source"], job))
	why = _mode_fault(start, goal)
	if why:
		return why
	patch = os.path.join(work, known.get("patch") or "")
	if not os.path.isfile(patch):
		return "tree/ has changes (%s) but there is no patch of `job-patch make`. Run `master.py job-patch make %s`" % (
			_named(_differing(start, goal)), job) if start != goal else None
	data = Path(patch).read_bytes()
	if start == goal and not data:
		return None
	why = _fault(data, base, start, goal)
	if not why and known.get("sha") and known["sha"] != hashlib.sha256(data).hexdigest():
		why = "is not the file that `job-patch make` checked"
	return "%s %s. Run `master.py job-patch make %s`" % (os.path.basename(patch), why, job) if why else None


def _moved(known, start):
	"""The files of base/ (fingerprint START) that differ from the record KNOWN. A record of an older version holds no executable bits."""
	if not known.get("modes"):
		start = {rel: _content(value) for rel, value in start.items()}
	return _differing(known["files"], start)


def _diff(base, tree):
	"""The patch (-p1) from the folder BASE to the folder TREE; ValueError for what a text patch cannot carry."""
	start, goal = snapshot(base), snapshot(tree)
	out = []
	for rel in _differing(start, goal):
		sides = []
		for top, files in ((base, start), (tree, goal)):
			if files.get(rel, "").startswith("link:"):
				raise ValueError("%s is a symlink: a patch cannot carry it" % rel)
			sides.append(Path(top, rel).read_bytes() if rel in files else None)
		old, new = sides
		if b"\0" in (old or b"") + (new or b""):
			raise ValueError("%s is a binary file: a patch cannot carry it; hand it over beside the patch and leave it out of tree/" % rel)
		name = rel.encode("utf-8")
		runs = old is None and not PC.is_windows() and os.stat(Path(tree, rel)).st_mode & 0o100
		out.append(b"diff --git a/%s b/%s\n" % (name, name))	# parts a file without lines from the next one
		if runs or (old is None and not new) or (new is None and not old):
			out.append(b"deleted file mode 100644\n" if new is None else b"new file mode 100%s\n" % (b"755" if runs else b"644"))
		lines = difflib.diff_bytes(difflib.unified_diff, P._lines(old or b""), P._lines(new or b""),
		                           b"/dev/null" if old is None else b"a/" + name, b"/dev/null" if new is None else b"b/" + name)
		out.extend(line if line.endswith(b"\n") else line + b"\n\\ No newline at end of file\n" for line in lines)
	return b"".join(out)


def make_base(job, source, work):
	"""Copy SOURCE to WORK/base and WORK/tree and record the fingerprint of base/."""
	source, work = os.path.realpath(source), os.path.realpath(work)
	base, tree = os.path.join(work, "base"), os.path.join(work, "tree")
	if not os.path.isdir(source):
		raise ValueError("source %s is not a folder" % source)
	there = [p for p in (base, tree) if os.path.lexists(p)]
	if there:
		raise ValueError("%s exists: a base is made once. Keep working in tree/; to start again move base/ and tree/ away yourself" % there[0])
	os.makedirs(work, exist_ok=True)

	def skip(folder, names):
		return _skip(folder, names) | {n for n in names if os.path.realpath(os.path.join(folder, n)) in (work, base, tree)}

	shutil.copytree(source, base, ignore=skip, symlinks=True)
	shutil.copytree(base, tree, symlinks=True)
	os.makedirs(os.path.dirname(_record_path(job)), exist_ok=True)
	PC.state_files().write_file(_record_path(job), json.dumps({"work": work, "source": source, "modes": True, "files": snapshot(base)}))


def make_patch(job, work, name):
	"""Write the checked patch NAME into WORK and return (path, number of files); an existing file is replaced only by a good patch."""
	if os.path.basename(name) != name or not name.endswith(".patch"):
		raise ValueError("FILE.patch is a file name in the work folder, ending in .patch")
	if name.lower() == RESERVED:
		raise ValueError("%s is a name of the kit; choose another" % RESERVED)
	known = record(job, work)
	if not known:
		raise ValueError("no fingerprint of base/ is recorded for %s; its folders are made with `master.py job-patch base %s SOURCE`" % (job, job))
	base, tree = os.path.join(work, "base"), os.path.join(work, "tree")
	if not (os.path.isdir(base) and os.path.isdir(tree)):
		raise ValueError("base/ or tree/ of %s is gone; no file was changed" % work)
	start, goal = snapshot(base), snapshot(tree)
	moved = _moved(known, start)
	if moved:
		raise ValueError("base/ changed after the copy: %s. Restore these files from %s, then run this again" % (_named(moved), known["source"]))
	why = _mode_fault(start, goal)
	if why:
		raise ValueError(why)
	if start == goal:
		raise ValueError("tree/ equals base/: there is nothing to write, no file was changed")
	target = os.path.join(work, name)
	data = _diff(base, tree)
	why = _fault(data, base, start, goal)
	if why:
		raise ValueError("the patch %s; no file was changed" % why)
	new = os.path.join(work, ".job-patch-%s.new" % os.urandom(6).hex())	# short for any NAME; its mode follows the umask
	coming = {"patch": name, "sha": hashlib.sha256(data).hexdigest()}
	save = PC.state_files().write_file
	try:
		with open(new, "xb") as stream:	# never a file that is there
			stream.write(data)
		# the record names both patches until the new one is in its place: record() tells which counts, whenever this program ends
		save(_record_path(job), json.dumps(dict(known, next=coming)))
		try:
			PC.replace_atomic(new, target)
		except BaseException:
			if os.path.lexists(new):	# not placed
				save(_record_path(job), json.dumps(known))
			raise
		with contextlib.suppress(OSError):	# the patch is in its place, and the record says so already
			save(_record_path(job), json.dumps(dict(known, **coming)))
	finally:
		if os.path.lexists(new):
			os.remove(new)
	return target, len(_differing(start, goal))


def cli(_name, args):
	"""job-patch base JOB SOURCE | make JOB [FILE.patch] | check JOB."""
	from smk.copies import copies as copies_module
	copies = for_master(copies_module, flat.submod)
	parser = argparse.ArgumentParser(prog="master.py job-patch", add_help=False)
	verb, rest = (args[0], args[1:]) if args else ("", [])
	if not (rest and copies.JOB_NAME.match(rest[0])) or len(rest) not in {"base": (2,), "make": (1, 2), "check": (1,)}.get(verb, ()):
		parser.exit(2, USAGE + "\n")
	job = rest[0]
	from smk.session import agent_commands
	if verb != "check" and job != os.environ.get("SMK_AGENT_JOB") and agent_commands.started_agent():
		parser.exit(1, "job-patch: BLOCKED (agent): `job-patch %s` only for your own job, not %s\n" % (verb, job))
	rows = copies.M.read_procs()	# one look: the run that is checked is the one whose folder is used
	run, newest = os.environ.get("SMK_AGENT_RUN"), _latest(job, "run_id", rows)
	if verb != "check" and job == os.environ.get("SMK_AGENT_JOB") and run and newest and newest["run_id"] != run:
		parser.exit(1, "job-patch: BLOCKED (agent): a newer run of %s has the work folder now; this run changes nothing there\n" % job)
	work = work_of(job, rows)
	try:
		if verb == "base":
			make_base(job, rest[1], work)
			print("job-patch: %s/base and %s/tree made from %s; work only in tree/, never run or write anything in base/" % (work, work, rest[1]))
		elif verb == "make":
			path, files = make_patch(job, work, rest[1] if len(rest) > 1 else job + ".patch")
			print("job-patch: %s (-p1, %d file(s), applies to base/ and gives tree/)" % (path, files))
		else:
			why = problem(job, work)
			if why:
				raise ValueError(why)
			print("job-patch: %s: %s" % (job, "in order" if record(job, work) else "no patch hand-over in " + work))
	except (OSError, ValueError) as ex:
		parser.exit(1, "job-patch: %s\n" % ex)
