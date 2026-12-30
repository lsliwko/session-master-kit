"""Agent status files: last lines, final state, hand-off hint and the report text."""
import glob
import hashlib
import os
import re
import sys
import time

from smk.ledger import access
from smk.agents.state import continued_by_name
from smk.base import once
from smk.base import reuse
from smk.base import timefmt
from smk.base.errors import KitError
from smk.base.flat import submod as _submod
from smk.session import handover
from smk.session import home
from smk.session import running
from smk.project import folders
from smk.project.registry import respelled
from smk.base import platform_compat as PC
open = PC.text_open  # text files are UTF-8 on every OS


def _norm_status(p, strict=False):
	"""Absolute normalised place of a status file (P and STRICT as in status_abspath): its live path, also when the file was archived. Files and
	entries are compared by it; the file to read is status_abspath."""
	path = _located(p, strict)[1]
	return os.path.normpath(path) if path else None


def continued(e):
	"""Places (as in _norm_status) of the status files that the registry entry E continues; they can be archived while E runs."""
	prior = e.get("continues")
	return {_norm_status(dict(e, status=p, archived=True)) for p in (prior if isinstance(prior, list) else ()) if isinstance(p, str) and p.strip()}


# ---- status-file driven state (a finished agent is detected from its status file) ----
STATUS_FINAL = re.compile(r"^STATUS: (DONE|FAILED|PARTIAL|BLOCKED|CANCELLED|STOPPED)\b.*$")


def registered_status(path, entry):
	"""Match the job's exact status destination or its registered work-folder default."""
	registered = clean_status_path(entry.get("status"))
	if not registered and entry.get("work_dir"):
		registered = os.path.join(entry["work_dir"], "status.md")
	registered = _norm_status(dict(entry, status=registered), strict=True)
	if not registered or os.path.normcase(_norm_status(path)) != os.path.normcase(registered):
		raise KitError("status file conflicts with registered job")
	return PC.checked_write_path(registered)


def _append_agent_restart(path, entry=None):
	"""Supersede the prior run's status by appending the follow-up marker, preserving its report and line endings."""
	if entry is None:
		matches = _status_entries(running.read_procs()).get(_norm_status(path), [])
		if len(matches) != 1:
			raise KitError("expected one registered status file")
		entry = matches[0]
	with PC.protected_append(registered_status(path, entry)) as status:
		newline = b"\n"
		if status.seek(0, os.SEEK_END):
			status.seek(max(0, status.tell() - 8192))
			if b"\r\n" in status.read(8192):
				newline = b"\r\n"
		status.write(newline + (timefmt.format_local() + " Follow-up started.").encode() + newline)


_OWNERS = None	# (the ledger file as it was, its owner of each item): a list asks for the tasks of every registry entry


def _task_owner(tasks):
	"""Key of the one registered project that the ledger gives TASKS, else None (unknown tasks, tasks of several projects)."""
	known = once.listed("task owners", _owners)	# one ledger check per request, not one per registry entry
	keys = {known.get(("t", str(n))) for n in tasks} - {None}
	return keys.pop() if len(keys) == 1 and keys <= set(home.PROJECTS.rows) else None


def _owners():
	"""Project of each ledger item, read again only for a changed ledger file."""
	global _OWNERS
	ledger = access.current(_submod)
	path = ledger.ledger_path()
	try:
		s = os.stat(path)
		at = (path, s.st_ino, s.st_size, s.st_mtime_ns)
	except OSError:
		at = None
	known = _OWNERS	# other threads replace it as a whole
	if known is None or known[0] != at:
		known = _OWNERS = (at, ledger.project_ids(ledger.ledger_events(False)))
	return known[1]


def _base_key(e):
	"""Key of the project whose folder was the home when the relative status path of the entry E was registered, None when nobody noted it."""
	base = e.get("status_base")
	return next((k for k, row in home.PROJECTS.rows.items() if PC.path_key(row["folder"]) == PC.path_key(base)), None) if base else None


def _owner(e):
	"""Project key of the registry entry E when the entry tells it, else None. An entry recorded for the home can be older than the move of
	its project: its tasks count, then the folder that was the home at that time."""
	key = e.get("project_id") or "home"
	return key if key != "home" else (_task_owner(e["tasks"]) if e.get("tasks") else None) or _base_key(e)


def entry_key(e):
	"""Project key of the registry entry E (as in _owner), else of the project whose status folder holds its file, else the home."""
	if not _added():
		return e.get("project_id") or "home"
	owner = _owner(e)
	path = None if owner else status_abspath(e)
	return owner or (file_project(path) if path and once.isfile(path) else None) or "home"


def same_status(a, b):
	"""True when the registry entries A and B name the same status file."""
	return bool(a.get("status") and b.get("status")) and (a["status"] == b["status"] or (bool(_added()) and _norm_status(a) == _norm_status(b)))


def status_names(e):
	"""The status path of the entry E as commands name it: as registered, in an added project also relative to that project."""
	path, key = e.get("status"), entry_key(e)
	names = [path] if path else []
	if path and os.path.isabs(path) and key in _added() and home.under(path, home.PROJECTS.folder(key)):
		names.append(PC.posix_path(os.path.relpath(path, home.PROJECTS.folder(key))))
	return names


def _added():
	"""Keys of the registered projects besides the home."""
	return [k for k in home.PROJECTS.rows if k != "home"] if home.PROJECTS else []


_PLACES = {}	# (registry of this process, key, kind) -> folder: checking the links of the path for every entry of the registry is slow


def _place(key, kind):
	"""Absolute folder of KIND in project KEY; the home follows the tooling settings of this process unless its "folders" name the kind.
	KitError when the folder of an added project cannot be used (a link to a place outside its repo)."""
	if key == "home" and kind not in (home.CONFIG.get("folders") or {}):
		return os.path.join(home.REPO, briefs_dir() if kind == "briefs" else home.TOOLING.get("status_dir", "docs/agent-status"))
	if key == "home":
		return folders.folder(key, kind, home.PROJECT_RECORD)
	at = (home.PROJECTS, key, kind)
	if at not in _PLACES:
		try:
			_PLACES[at] = folders.folder(key, kind, home.PROJECT_RECORD)
		except ValueError as ex:
			raise KitError("project %s: %s" % (key, ex))
	return _PLACES[at]


def status_dir(key="home"):
	"""Absolute folder of the agent status files of project KEY."""
	return _place(key, "agent-status")


def _status_rel():
	"""The status folder of the home as registered paths name it: relative to the home (absolute when it is configured so)."""
	return os.path.relpath(status_dir(), home.REPO) if "agent-status" in (home.CONFIG.get("folders") or {}) else home.TOOLING.get("status_dir", "docs/agent-status")


def status_rel(key="home"):
	"""Status folder of project KEY relative to its root, as a copy of the project has it (absolute when it lies elsewhere)."""
	if key not in _added():
		return os.path.normpath(_status_rel())
	try:
		return os.path.relpath(status_dir(key), home.PROJECTS.folder(key))
	except ValueError:	# another drive
		return status_dir(key)


def briefs_folder(key="home"):
	"""Absolute folder of the briefs of project KEY."""
	return _place(key, "briefs")


_WARNED = set()


def _warn_once(text, about=None):
	"""Print a warning line once per process: once for the same text, or for the same subject ABOUT."""
	if (about or text) not in _WARNED:
		_WARNED.add(about or text)
		print("WARNING: " + text, file=sys.stderr)


def _present(kind):
	"""[(key, absolute folder of KIND)] of the home and of every added project that can be used; a missing repo or a folder outside its
	repo is one warning line."""
	out = [("home", _place("home", kind))]
	for key in _added():
		try:
			if once.isdir(home.PROJECTS.folder(key)):
				out.append((key, _place(key, kind)))
			else:
				_warn_once("project %s: no folder %s: its agent files are skipped" % (key, home.PROJECTS.folder(key)), key)
		except KitError as ex:
			_warn_once("%s: its agent files are skipped" % ex, key)
	return out


def status_dirs():
	"""Status folders of all projects: [(project key, absolute folder)], the home first."""
	return _present("agent-status")


def briefs_dirs():
	"""Brief folders of all projects: [(project key, absolute folder)], the home first."""
	return _present("briefs")


def status_globs(archive=False):
	"""Paths of the status files (*.md) of all projects, with ARCHIVE also those in the archives."""
	return [p for _, folder in status_dirs() for where in (("*.md",), ("archive", "*", "*.md"))[:2 if archive else 1]
	        for p in glob.glob(os.path.join(glob.escape(folder), *where))]


def project_files(key):
	"""Status files of project KEY: its status folder, for an added project also the files that its registered jobs have elsewhere."""
	paths = glob.glob(os.path.join(glob.escape(status_dir(key)), "*.md"))
	if key != "home":
		for e in running.read_procs():
			path = _norm_status(e) if e.get("kind") == "agent" and entry_key(e) == key else None
			if path and path not in paths and os.path.isfile(path):
				paths.append(path)
	return paths


def file_project(path):
	"""Key of the project whose status folder holds PATH, else None."""
	return next((k for k, folder in status_dirs() if home.under(path, folder)), None)


def path_project(path):
	"""Key of the project whose status folder holds PATH, else of the added project whose repo holds it, else None."""
	key, repo = file_project(path), home.PROJECTS.of(path) if _added() else None
	return key or (repo if repo != "home" else None)


def report_folders(key="home"):
	"""Folders of project KEY for the report of a native agent: its status folder, in an added project also the one that the home's setting
	names there, because a brief can say it as at the home."""
	same = _status_rel() if key in _added() else None
	return [status_dir(key)] + ([os.path.normpath(os.path.join(home.PROJECTS.folder(key), same))] if same and not os.path.isabs(same) else [])


def native_status(path, cwd):
	"""The status file PATH of a brief as the native agent that starts in the folder CWD understands it: a relative path starts there. In an
	added project the result is the full path; KitError when that lies in none of its report_folders. A registered job keeps its path."""
	job = os.path.splitext(os.path.basename(path))[0]
	key = home.PROJECTS.of(cwd) if _added() and cwd and not os.path.isabs(path) else None
	if key in (None, "home") or any(e.get("kind") == "agent" and e.get("agent") == job for e in running.read_procs()):
		return path
	full = os.path.normpath(os.path.join(cwd, path))
	if PC.path_key(os.path.dirname(full)) not in map(PC.path_key, report_folders(key)):
		raise KitError("the agent starts in %s, so its status file %s would be %s, outside the status folder of project %s: name the full path %s in the brief"
		               % (cwd, path, full, key, PC.posix_path(os.path.join(status_dir(key), job + ".md"))))
	return PC.posix_path(full)


def project_tag(path):
	"""`[KEY] ` for a status file of an added project, else an empty text."""
	key = file_project(path) if _added() else None
	return "[%s] " % key if key and key != "home" else ""


def _in_status_folder(p):
	"""True when the relative path P names a file directly in the status folder as the home configures it."""
	return os.path.normpath(os.path.dirname(p)) == os.path.normpath(_status_rel())


def _in_project(key, p, archive, dirs):
	"""(file, its live place) that the relative status path P means in project KEY: live, with ARCHIVE else in the archive of its status folder,
	else None. DIRS() = {project key: status folder}."""
	if key == "home":
		first, folder = os.path.join(home.REPO, p), status_dir()
	else:
		first, folder = os.path.join(home.PROJECTS.folder(key), p), dirs().get(key)

	def places():
		"""The places in their order; the months of the archive are listed only when the live ones miss."""
		yield first, first
		if folder and _in_status_folder(p):
			live = os.path.join(folder, os.path.basename(p))
			if live != first:
				yield live, live
			if archive:
				yield from ((path, live) for path in _archive_places(live))
	return next((found for found in places() if once.isfile(found[0])), None)


def _archive_places(live):
	"""Paths that the status file LIVE can have in the archive of its folder, the newest month first."""
	folder, name = os.path.split(live)
	archive = os.path.join(folder, "archive")
	return [os.path.join(archive, month, name) for month in once.shared(("archive-months", archive), lambda: _months(archive))]


def _months(archive):
	"""The month folders of the ARCHIVE folder, the newest first; listed once per dashboard collection."""
	try:
		return sorted(os.listdir(archive), reverse=True)
	except OSError:
		return []


def _archived(p):
	"""The archived file of the absolute status path P when P itself is gone from a project's status folder, else None."""
	if once.isfile(p, link=True) or PC.path_key(os.path.dirname(p)) not in [PC.path_key(folder) for _, folder in status_dirs()]:
		return None
	return next(filter(once.isfile, _archive_places(p)), None)


def _default_path(key, p, dirs):
	"""Where the relative status path P would lie in project KEY."""
	folder = dirs().get(key) if key != "home" and _in_status_folder(p) else None
	return os.path.join(folder, os.path.basename(p)) if folder else os.path.join(home.PROJECTS.folder(key) if key in _added() else home.REPO, p)


def _found(e, archive):
	"""([(key, file, its live place)], default path) of the relative status path of the registry entry E: one file, unless its project is unknown.
	The folder noted at the registration decides, then the live file at the home, then the project of the entry, then the home's archive.
	Only an entry that does not tell its project is looked for in the other projects."""
	p, base, owner = e["status"], _base_key(e), _owner(e)
	if base is None and once.isfile(os.path.join(home.REPO, p)):
		base = "home"
	known = []

	def dirs():
		"""The status folders, built at most once for this lookup."""
		if not known:
			known.append(dict(status_dirs()))
		return known[0]
	keys = [base] if base else [k for k in dict.fromkeys((owner, "home")) if k in home.PROJECTS.rows]
	for key in keys:
		found = _in_project(key, p, archive, dirs)
		if found:
			return [(key, *found)], found[1]
	if not base and owner is None:
		return [(key, *found) for key in _added() for found in [_in_project(key, p, archive, dirs)] if found], _default_path("home", p, dirs)
	return [], _default_path(keys[0], p, dirs)


def successors(entry, rows):
	"""Find same-project successors, live or archived: those that name the predecessor's status path in `continues`, and later agents of
	a shared task whose job name continues its name. A job that works on the same status file is no successor."""
	path = entry.get("status")
	key = PC.path_key(_norm_status(entry)) if path else None
	names = {other.get("agent") for other in rows}
	return [other for other in rows if other.get("kind") == "agent" and other.get("agent") != entry.get("agent")
	        and (path and (path in (other.get("continues") or []) or other.get("continues") and key in map(PC.path_key, continued(other)))
	             or continued_by_name(entry, other, names))
	        and entry_key(other) == entry_key(entry) and (not path or _norm_status(other) != _norm_status(entry))]


def open_successors(entry, rows):
	"""The successors that take the job over: registered ones, unless the attempt failed or was cancelled, also when it is archived by now."""
	from smk.agents import registry
	from smk.session import processes

	def state(other):
		if not other.get("archived"):
			return registry.agent_state(other)
		return registry.execution.resolve(dict(other, archived=False), home.REPO, home.STATE, probe=processes.owner_state, locate=lambda _: status_abspath(other))["state"]
	return [other for other in successors(entry, rows) if state(other) not in ("FAILED", "CANCELLED")]


def status_abspath(p, strict=False):
	"""Absolute path of a status file, or None. P is a path or a registry entry.
	A relative path is one of the home. That of an entry can be older than the move of its project (see _found): it is found in the
	project of the entry. The file of an ended entry is also looked for in the archive of its status folder. Found nowhere = the path in the project of the entry. A name that
	several projects have is never guessed: one warning and the path at the home. STRICT (the caller changes the file): then it is an
	error, and an archived file does not count."""
	return _located(p, strict)[0]


def _located(p, strict):
	"""(file, its live place) of the path or registry entry P as status_abspath describes them; both differ only for an archived file."""
	e = p if isinstance(p, dict) else None
	p = e.get("status") if e else p
	if not p:
		return None, None
	if strict:
		return _resolve_place(e, p, strict)
	key = p if e is None else (p, e.get("project_id"), str(e.get("tasks")), e.get("status_base"),
	                           bool(e.get("done") or e.get("archived") or e.get("ended")))
	return once.listed(("status", e is None, key), lambda: _placed(e, p, key))


_PLACED = (None, {})	# (what the found places depend on, place by entry): a long-running reader keeps them between its reads


def _placed(e, p, key):
	"""_resolve_place() of the entry E; in a long-running reader the same answer while no status folder gained or lost a name."""
	global _PLACED
	if not reuse.active() or e is None or os.path.isabs(p) or not _added() or not _in_status_folder(p):
		return _resolve_place(e, p, False)
	state = once.listed("status places", _places_state)	# taken before the first lookup: a later change is seen by the next read
	kept = _PLACED	# other threads replace it as a whole
	if kept[0] is not state:	# compared once per read, not once per entry
		kept = _PLACED = (state, kept[1] if kept[0] == state else {})
	found = kept[1].get(key)
	if found is None:
		found = kept[1][key] = _resolve_place(e, p, False)
	return found


def _places_state():
	"""All that _resolve_place() of a relative status path reads besides the entry: the names in the status folders and their archives
	(a folder's time changes with them), the projects and the task owners of the ledger."""
	folders = [os.path.join(home.PROJECTS.folder(key) if key != "home" else home.REPO, _status_rel()) for key in ["home", *_added()]]
	for _, folder in status_dirs():
		archive = os.path.join(folder, "archive")
		folders += [folder, archive, *(os.path.join(archive, month) for month in once.shared(("archive-months", archive), lambda: _months(archive)))]
	return (tuple((folder, *reuse.stamp(folder)) for folder in folders), tuple((k, row["folder"]) for k, row in home.PROJECTS.rows.items()),
	        home.REPO, once.listed("task owners", _owners))


def _resolve_place(e, p, strict):
	"""_located() of the path P of the entry E (None: a plain path)."""
	archive = e is not None and not strict and bool(e.get("done") or e.get("archived") or e.get("ended"))
	if os.path.isabs(p):
		return (archive and _archived(p) or p), p
	if e is None or not _added():
		path = os.path.join(home.REPO, p)
		return (archive and _archived(path) or path), path
	found, path = _found(e, archive)
	if len(found) > 1:
		text = "status file %s is in the projects %s" % (p, ", ".join(key for key, _, _ in found))
		if strict:
			raise KitError(text + ": name the project of the job with --task N")
		_warn_once(text + ": none is used")
		return path, path
	return found[0][1:] if found else (path, path)


def shown(path):
	"""PATH as briefs and the registry name it: relative inside the home, absolute in an added project."""
	key = path_project(path)
	return home.rel_repo_path(path) if key in (None, "home") else PC.posix_path(path)


def job_entries(job, key=None):
	"""Registry entries of JOB (of project KEY when given): those with that job name or agent id, else those whose status file is called so;
	archived ones only when no other one fits."""
	name = job[:-3] if job.endswith(".md") else job
	rows = [(e, name in (e.get("agent"), e.get("agent_id"))) for e in running.read_procs()
	        if e.get("kind") == "agent" and (name in (e.get("agent"), e.get("agent_id")) or os.path.basename(e.get("status") or "") == name + ".md")
	        and key in (None, entry_key(e))]
	rows = [(e, named) for e, named in rows if not e.get("archived")] or rows
	return [e for e, named in rows if named] or [e for e, _ in rows]


def find_status(job, key=None):
	"""Status file of JOB (a job name, a file name or the full path of the file), never an archived one. The registered job decides
	(job_entries): its own file, whatever that is called. Else project KEY, else the one project that has a file of that name; the path where
	it would lie when there is none. A name of registered jobs or of files in several projects is an error."""
	name = job if job.endswith(".md") else job + ".md"
	if os.path.isabs(job):
		return name
	if not _added():
		return os.path.join(status_dir(), name)
	paths = {}
	for e in job_entries(job, key):
		k, status = entry_key(e), e.get("status")
		if status and not os.path.isabs(status):
			found, path = _found(e, False)
			paths.update({at: file for at, file, _ in found} or {k: path})
		elif status and not e.get("status_root"):
			paths[k] = status
		else:	# a job that writes in a copy has its file in the project as soon as the report is collected
			paths[k] = os.path.join(status_dir(k if k in _added() else "home"), os.path.basename(status or name))
	if not paths:
		paths = {k: path for k, folder in status_dirs() if key in (None, k) for path in [os.path.join(folder, name)] if os.path.isfile(path)}
	if len(paths) > 1:
		raise KitError("status file %s is in several projects: %s: name its full path" % (name, ", ".join(paths.values())))
	return next(iter(paths.values()), None) or os.path.join(status_dir(key if key in _added() else "home"), name)


def find_brief(job, key=None):
	"""Brief of JOB: in the briefs folder of its project KEY, else at the home (written before the project was added), else None. For a job of
	unknown project (no KEY) the one project that has it."""
	found = {k: path for k, folder in briefs_dirs() for path in [os.path.join(folder, job + ".md")] if once.isfile(path)}
	if key is None and len(found) > 1:
		_warn_once("brief %s.md is in several projects: none is used" % job)
	return found.get(key) or found.get("home") if key else next(iter(found.values())) if len(found) == 1 else None


def default_status(job, key="home", copy=False):
	"""Status path of a new JOB as it is registered: relative at the home and in a COPY of its project, absolute in an added project."""
	return PC.posix_path(os.path.join(_status_rel() if key not in _added() else status_rel(key) if copy else status_dir(key), job + ".md"))


def status_base(status, prior=None):
	"""The field `status_base` of a new entry with the path STATUS: the folder that a relative path starts from, so that it stays certain when a
	project gets a file of that name or the home moves. None without added projects and for an absolute path; an unchanged path of the entry
	PRIOR keeps what that one noted."""
	if not status or os.path.isabs(status) or not _added():
		return None
	return prior.get("status_base") if prior and prior.get("status") == status else home.PROJECTS.folder("home")


def _status_lines(p, nbytes=16384, strict=False):
	"""Last lines of a status file (reads only its tail). STRICT: a file that is there and cannot be read raises."""
	p = status_abspath(p)
	if not p:
		return []
	try:
		with open(p, "rb") as f:
			f.seek(0, 2)
			size = f.tell()
			f.seek(max(0, size - nbytes))
			return [l.rstrip() for l in f.read(nbytes).decode("utf-8", "replace").splitlines()]
	except FileNotFoundError:
		return []
	except Exception:
		if strict:
			raise
		return []


def status_final(p, decorated=False):
	"""Return the latest STATUS line if it declares the agent finished."""
	line = PC.latest_agent_status(status_abspath(p), decorated=decorated)
	return line if line and STATUS_FINAL.match(line) else None


def status_handoff(p, decorated=False):
	"""True when the latest STATUS declares a handoff."""
	return bool(re.match(r"STATUS: HANDOFF\b", PC.latest_agent_status(status_abspath(p), decorated=decorated) or ""))


def _status_mtime(e):
	"""Time of the last change of the status file of the registry entry E (now when it cannot be read)."""
	try:
		return os.path.getmtime(status_abspath(e))
	except (OSError, TypeError):
		return time.time()


def handoff_hint(e):
	"""The next step for the registry entry E of an agent in the state HANDOFF: none when its successor is registered."""
	found = open_successors(e, running.read_procs())
	if found:
		return f" -> continued by {found[-1].get('agent')}"
	return f" -> start its successor: master.py brief {e['agent']} --continue"


def status_last(p):
	"""Last `STATUS:` line, else last non-empty (log) line of the status file."""
	line = PC.latest_agent_status(status_abspath(p))
	return (line or next((l.strip() for l in reversed(_status_lines(p)) if l.strip()), ""))[:140]


def done_report_text(e, n=6):
	"""The agent's final report from its status file: its 6 report lines (DONE .. COST, the last complete block) when present, else the
	last N non-empty lines; each line cut to 300 characters."""
	lines = [l.strip() for l in _status_lines(e, 65536) if l.strip()]
	while lines and lines[-1].startswith("TOKENS:"):
		lines.pop()
	labels = ("DONE", "CHECKS", "JUDGEMENT CALLS", "RULES", "QUESTIONS", "COST")
	rep = [l for l in lines if re.match(r"^\W*(%s)\W*:" % "|".join(labels), l, re.I)]
	tail = rep[-len(labels):] if len(rep) >= len(labels) else lines[-n:]
	return "\n".join(l[:300] for l in tail)


def job_tools(job, key="home"):
	"""The folder of the scripts of JOB in the project KEY: tools/jobs/<job>/, or tools/<job>/ of an earlier version while only that exists."""
	return folders.existing(key, "jobs", job, os.path.join("tools", job), home.PROJECT_RECORD)


def recent_files(e, n=3):
	"""Newest N files of an agent's work: job_tools(job) (job = agent name and status-file stem) and repo files named in its status
	file. mtime only; no repo-wide walk; never walks TOOLING["skip_dirs"] (single files named in the status file are only stat-ed)."""
	jobs = {e.get("agent") or ""}
	if e.get("status"):
		jobs.add(os.path.splitext(os.path.basename(e["status"]))[0])
	files = set()
	key = entry_key(e)	# an agent of an added project works in that repo
	root_dir = home.PROJECTS.folder(key) if key in _added() else home.REPO
	skip = handover.skip_dirs(key if key in _added() else "home")
	for j in jobs:
		d = job_tools(j, key if key in _added() else "home") if j else ""
		if os.path.isdir(d):
			k = 0
			for root, dirs, fs in os.walk(d):
				dirs[:] = [x for x in dirs if x not in ("__pycache__", ".git")]
				for f in fs:
					files.add(os.path.join(root, f))
					k += 1
				if k > 2000:
					break
	text = "\n".join(_status_lines(e, 65536))
	for m in list(re.finditer(r"(?<![\w/.~-])((?:[\w.-]+/)+[\w.-]+\.\w{1,10})\b", text))[:300]:
		rel = m.group(1)
		if rel.split("/", 1)[0] in (folders.TEMP, *skip):
			continue
		p = os.path.join(root_dir, rel)
		if os.path.isfile(p):
			files.add(p)
	st = status_abspath(e)
	files.discard(st)
	since = timefmt.parse_local(e.get("added"), "%Y-%m-%d %H:%M:%S") or 0	# only files changed since registration
	out = []
	for p in files:
		try:
			t = os.path.getmtime(p)
		except OSError:
			continue
		if t >= since:
			out.append((t, p))
	return [(t, home.rel_repo_path(p)) for t, p in sorted(out, reverse=True)[:n]]


def _looks_finished(p):
	"""Recognize a terminal status or a complete legacy report."""
	line = PC.latest_agent_status(status_abspath(p), decorated=True)
	if line and re.match(r"^STATUS: BLOCKED\b", line):
		return True	# A reported blocker needs attention, not a missing-status close suggestion.
	if line and (STATUS_FINAL.match(line) or not line.startswith("STATUS:") or line.startswith("STATUS: HANDOFF")):
		return bool(STATUS_FINAL.match(line))
	lines = [l.strip() for l in _status_lines(p) if l.strip()]
	while lines and lines[-1].startswith("TOKENS:"):
		lines.pop()
	return _ends_with_report(lines)


_REPORT_LABELS = ("DONE", "CHECKS", "JUDGEMENT CALLS", "RULES", "QUESTIONS", "COST")


def _ends_with_report(lines):
	"""T80: the tail is a complete 6-line report (DONE .. COST, in order, last non-empty line = COST) = the agent finished (old briefs)."""
	if not lines or not re.match(r"^\W*COST\W*:", lines[-1], re.I):
		return False
	i = len(_REPORT_LABELS) - 1
	for l in reversed(lines[-30:]):
		if re.match(r"^\W*%s\W*:" % _REPORT_LABELS[i], l, re.I):
			if i == 0:
				return True
			i -= 1
	return False


def _status_entries(procs):
	"""Group agent registry entries by normalized status path."""
	entries = {}
	for e in procs:
		if e.get("kind") == "agent" and e.get("status"):
			entries.setdefault(_norm_status(e), []).append(e)
	return entries


def _status_parent(p, entries):
	"""Return the closest registered primary status file of a suffixed helper; for a copy or a helper in an added project also the file that a
	registered job of that project has at the home."""
	p = _norm_status(p)
	if p in entries:
		return None
	folder, (stem, ext) = os.path.dirname(p), os.path.splitext(os.path.basename(p))
	key = file_project(p) if _added() else None

	def registered(name):
		"""The registered file NAME that P can belong to."""
		if os.path.join(folder, name) in entries:
			return os.path.join(folder, name)
		path = os.path.join(os.path.normpath(status_dir()), name)
		if key not in (None, "home") and any(entry_key(e) == key for e in entries.get(path, ())):
			return path

	names = [stem + ext] + [stem[:i] + ext for i in range(len(stem) - 2, 0, -1) if stem[i] in "-_."]
	return next(filter(None, map(registered, names)), None)


def unregistered_status_files(hours=24, *, procs=None, include_old_registered=False, helpers=None):
	"""9.3.0 (kit gap 1+2): agent status files (*.md in the status folder of every project) changed in the last HOURS without a final
	`STATUS: DONE|FAILED ...` line and with no live registry entry: "UNREGISTERED" (no entry at all: an agent started without agent-add
	was invisible to claim/status-all) or "NO STATUS LINE" (the registry marks it done, the agent never wrote STATUS: died silently?).
	Returns [(path, mtime, quiet, kind)], newest first, then by name; quiet = unregistered and not updated for over 1 h, without a handoff."""
	entries = _status_entries(running.read_procs() if procs is None else procs)
	now = time.time()
	out = []
	for p in status_globs():
		p = _norm_status(p)
		es = entries.get(p, [])
		try:
			t = os.path.getmtime(p)
		except OSError:
			continue
		if now - t > hours * 3600 and not (include_old_registered and es):
			continue
		parent = _status_parent(p, entries)
		if parent:
			if helpers is not None:
				helpers.setdefault(parent, []).append(os.path.basename(p))
			continue
		if _looks_finished(p):
			continue
		if any(not e.get("done") and not e.get("archived") for e in es):
			continue	# registered and not done: status-all shows it as RUNNING/QUIET/ORPHANED
		if es and all(e.get("archived") for e in es):
			continue
		quiet = not es and now - t > 3600 and not status_handoff(p, decorated=True)
		out.append((p, t, quiet, "NO STATUS LINE" if es else "UNREGISTERED"))
	return sorted(out, key=lambda x: (-x[1], x[0]))


def clean_status_path(path):
	"""Remove surrounding brief markup without splitting quoted paths at spaces."""
	if not isinstance(path, str):
		return path
	clean = path.lstrip(" \t\r\n([{<`'\"*").rstrip(" \t\r\n)]}>`'\"*.,;:")
	return clean if clean.endswith(".md") else path


def copy_status_path(job, root, status, key="home"):
	"""Map only this job's relative report or its exact absolute path inside the copy."""
	if not root or not status or os.path.realpath(root) == os.path.realpath(home.REPO):
		return None
	name = os.path.basename(status)
	if not re.fullmatch(re.escape(job) + r"(?:-\d{8})?\.md", name):
		return None
	for folder in copy_folders(key):
		relative = os.path.join(folder, name)
		path = os.path.abspath(os.path.join(root, relative))
		if os.path.normpath(status) in (relative, path):
			return PC.checked_write_path(path)


def copy_folders(key="home"):
	"""Folders inside a copy of project KEY that can hold the report of its job: the status folder of the project and the one that the home names."""
	return [folder for folder in dict.fromkeys((status_rel(key), status_rel())) if not os.path.isabs(folder) and ".." not in folder.split(os.sep)]


def _in_copy(root, status):
	"""The registered report STATUS when it lies in the copy ROOT, in whatever folder: an earlier kit or setting can have placed it."""
	path = os.path.abspath(os.path.join(root, status))
	if os.path.realpath(root) != os.path.realpath(home.REPO) and home.under(path, os.path.abspath(root)):
		return PC.checked_write_path(path)


def registered_copy_status(path):
	"""Recognize the exact absolute report of a registered copy after the launch environment is gone."""
	if os.path.isabs(path):
		for row in running.read_procs():
			if (row.get("kind") == "agent" and row.get("status_root") and row.get("agent")
			    and _norm_status(row) == _norm_status(path)):
				return _in_copy(row["status_root"], path)


def collect_status(job, root, status, *, key="home", force=False, dry=False):
	"""Return whether a final report needs copying into the status folder of project KEY. Publish only that file, preserving its bytes.
	STATUS is the registered path of the job. OSError when a report of the job lies in the copy ROOT that STATUS does not name.
	A forced replacement first keeps the earlier report as `<job>.prev-<sha256 prefix>.md` (a suffixed helper of the job's status file;
	the same report is kept once)."""
	src = _in_copy(root, status)
	key = key if key in _added() else "home"
	named = None if os.path.isabs(status) else os.path.join(home.REPO, status) if key == "home" else status_abspath(dict(project_id=key, status=status))
	named = named if named and os.path.isfile(named) else None	# where the entry of the job has it already
	if not src or not os.path.isfile(src):
		left = [p for k, _ in status_dirs() for p in [os.path.join(root, status_rel(k), job + ".md")] if os.path.isfile(p) and status_final(p, decorated=True)]
		if left and not (os.path.isabs(status) and os.path.isfile(status)) and not named and os.path.realpath(root) != os.path.realpath(home.REPO):
			raise FileNotFoundError("%s is not the registered status file %s" % (left[0], status))
		return False
	if not status_final(src, decorated=True):
		return False
	if key != "home" and not os.path.isdir(home.PROJECTS.folder(key)):
		raise FileNotFoundError("project %s: no folder %s" % (key, home.PROJECTS.folder(key)))
	dst = named or os.path.join(status_dir(key), os.path.basename(src))
	dst = PC.checked_write_path(dst)
	with open(src, "rb") as report:
		data = report.read()
	old = None
	if os.path.exists(dst):
		with open(dst, "rb") as existing:
			old = existing.read()
		if old == data:
			return False
		if not force:
			raise FileExistsError(f"keeping different project status {dst} (use --force to replace it)")
		if not dry:	# the report of the earlier run stays next to the new one, named by its content
			kept = PC.checked_write_path("%s.prev-%s.md" % (os.path.splitext(dst)[0], hashlib.sha256(old).hexdigest()[:12]))
			if not os.path.exists(kept):
				PC.state_files().write_file(kept, old)
			with open(kept, "rb") as copy:
				if copy.read() != old:
					raise FileExistsError(f"{kept} does not hold the earlier report: {dst} is not replaced")

	def exclusive(tmp, path):
		"""A concurrent creator wins even after the existence check."""
		if not PC.move_exclusive(tmp, path, atomic=True):
			raise FileExistsError(path)

	def unchanged(tmp, path):
		"""The report that was saved aside is still the one replaced."""
		with open(path, "rb") as existing:
			if existing.read() != old:
				raise FileExistsError(f"{path} changed while it was collected: not replaced, run the command again")
		PC.replace_atomic(tmp, path)

	if not dry:
		PC.state_files().write_file(dst, data, replace=unchanged if old is not None else exclusive)
		once.forget_files()	# a status file is new in its folder
	return True


def validate_status(status, name, key="home"):
	"""Reject paths outside the project and auxiliary files before touching the registry."""
	status = validate_status_path(status, key)
	if status is None or (os.path.basename(status).lower().endswith((".brief.md", "-brief.md", ".report.md", "-report.md"))
	        and os.path.basename(status) != name + ".md"):
		raise KitError("agent-add: expected a Markdown status file")
	return status


def validate_status_path(path, key="home"):
	"""Clean the declared report path of a job of project KEY; allow a missing file and an explicitly configured external status directory.
	In an added project the result is the absolute path in that project; a path in another project is refused."""
	if path is None:
		return None
	path = clean_status_path(path)
	if not isinstance(path, str) or not path.endswith(".md") or any(c in path for c in "\0\r\n"):
		raise KitError("agent status must be a Markdown file path")
	added = key in _added()
	root = home.PROJECTS.folder(key) if added else os.path.abspath(home.REPO)
	folder = os.path.abspath(status_dir(key if added else "home"))
	if added and not os.path.isabs(path) and _in_status_folder(path):
		path = os.path.join(folder, os.path.basename(path))
	full = os.path.normpath(os.path.join(root, path))
	if added:
		full = path = respelled(respelled(full, folder), root)
	roots = [root] if home.under(folder, root) else [root, folder]
	if os.path.isdir(full) or not any(home.under(full, base) and home.under(os.path.realpath(full), os.path.realpath(base)) for base in roots):
		raise KitError("agent status must be a file inside the project or configured status directory" + (": expected in " + folder if added else ""))
	return os.path.normpath(path).replace(os.sep, "/")


def status_res():
	"""(after 'Status file:', anywhere) regexes for <status_dir>/<job>.md in a brief (the status folders of all projects)."""
	sd = PC.posix_path(_status_rel()).rstrip("/")
	absolute = "|".join(re.escape(PC.posix_path(folder)) for folder in [os.path.join(home.REPO, sd)] + [folder for _, folder in status_dirs()[1:]])
	prefix = r"""(?:[^\s`"'(\[{<*]+/)?""" + re.escape(sd.strip("/"))
	path = r"""((?:%s|%s)/[\w.\-]+\.md)(?=[)`"'\]}>*.,;:]*(?:\s|$))"""
	# An explicitly named absolute copy path may contain spaces before the status directory.
	named = r"""(?i)status file(?:\*\*)?:?\s*[`"'(\[{<* \t]*"""
	copy = r"""(?:[A-Za-z]:)?/[^\r\n`"'<>]*?/""" + re.escape(sd.strip("/"))
	return re.compile(named + path % (absolute, copy + "|" + prefix)), re.compile(path % (absolute, prefix))


def briefs_dir():
	"""tooling.briefs_dir (relative to the project), default <kit folder>/briefs (10.0.0; was tools/session-master/briefs)."""
	return home.TOOLING.get("briefs_dir") or home.KIT_REL + "/briefs"
