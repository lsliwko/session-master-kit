"""Project and state folders: where the project is, where its state lives, who owns a state folder. Standard library only.

The names that hosts give to environment variables and project folders belong to the providers; they register them once (register_hosts)
and the functions here read the registered tuples, so this package imports no provider."""
import errno
import glob
import hashlib
import json
import os
import re
import sys
import tempfile

from smk.base import platform_compat as PC
from smk.base.errors import UnknownProject

HOSTS = {"project_dirs": (), "project_dir_envs": (), "master_dir_envs": (), "rag_dir_envs": (), "default_project_dir": ""}


def register_hosts(project_dirs=(), project_dir_envs=(), master_dir_envs=(), rag_dir_envs=(), default_project_dir=""):
	"""Record what the registered hosts call things: project marker folders, the environment variables for the project, state and index
	folder, and the project folder of the default host. Called by the provider registry when it is loaded."""
	HOSTS.update(project_dirs=tuple(project_dirs), project_dir_envs=tuple(project_dir_envs), master_dir_envs=tuple(master_dir_envs),
	             rag_dir_envs=tuple(rag_dir_envs), default_project_dir=default_project_dir or "")


def env_project_dir():
	"""Return the absolute project folder named by SESSION_MASTER_PROJECT_DIR (or the provider-specific variable), or None."""
	for k in ("SESSION_MASTER_PROJECT_DIR",) + HOSTS["project_dir_envs"]:
		v = os.environ.get(k)
		if v:
			return os.path.abspath(v)
	return None


def is_home_or_parent(path):
	"""Return whether PATH resolves to the current user's home or one of its ancestors."""
	home = os.path.expanduser("~")
	if not os.path.isabs(home):
		return False
	home = os.path.realpath(home)
	path = os.path.realpath(path)
	if os.path.normcase(os.path.join(home, "")).startswith(os.path.normcase(os.path.join(path, ""))):
		return True
	while True:  # realpath can preserve alternate spellings on case-insensitive file systems
		try:
			if os.path.samefile(path, home):
				return True
		except OSError:
			pass
		parent = os.path.dirname(home)
		if parent == home:
			return False
		home = parent


def find_project():
	"""Use the configured project, nearest project marker, or the current directory."""
	configured = env_project_dir()
	if configured:
		return configured
	start = folder = os.getcwd()
	markers = HOSTS["project_dirs"]
	while True:
		if os.path.exists(os.path.join(folder, ".git")):  # worktrees have a .git file
			return folder
		if any(os.path.isdir(os.path.join(folder, marker)) for marker in markers) and not is_home_or_parent(folder):
			return folder
		parent = os.path.dirname(folder)
		if parent == folder:
			return start
		folder = parent


def env_state_dir():
	"""Return the absolute state folder named by SESSION_MASTER_DIR (or the provider-specific variable), or None."""
	for k in ("SESSION_MASTER_DIR",) + HOSTS["master_dir_envs"]:
		v = os.environ.get(k)
		if v:
			return os.path.abspath(os.path.expanduser(v))
	return None


def env_rag_dir():
	"""Return the search index folder named by SESSION_MASTER_RAG_DIR (or the provider-specific variable, e.g. an older alias), or None."""
	for k in ("SESSION_MASTER_RAG_DIR",) + HOSTS["rag_dir_envs"]:
		v = os.environ.get(k)
		if v:
			return v
	return None


def project_dir(kit_dir):
	"""Return the project containing an installed kit, or discover it from the environment and cwd."""
	if os.path.basename(kit_dir) == "session-master-kit":
		return os.path.dirname(kit_dir)
	return find_project()


OWNER_FILE = "project.json"	# in a state folder: {"path": project folder that owns it, "mount": true when that is the root of a disk}


MACHINE_FOLDER = "machine"	# in state_root(): the files that the masters of all projects share (machine_runs.py)


def project_id(project):
	"""Return the identifier of PROJECT: <folder name, safe characters only>-<8 hex digits of the SHA-256 of its normalised real path>."""
	key = PC.path_key(os.path.realpath(project))
	name = re.sub(r"[^A-Za-z0-9._-]+", "-", key.rstrip("/").rsplit("/", 1)[-1]).strip(".-")[:24] or "project"
	return "%s-%s" % (name, hashlib.sha256(key.encode("utf-8", "surrogatepass")).hexdigest()[:8])


def temp_folder(project, purpose, dir=None):
	"""Create a temp folder of PROJECT in DIR, default project_temp(), or in the system temp folder when that one cannot be used."""
	prefix = "smk-%s-%s-" % (project_id(project), purpose)
	if dir is None:
		try:
			return tempfile.mkdtemp(prefix=prefix, dir=project_temp(project))
		except OSError:
			pass
	return tempfile.mkdtemp(prefix=prefix, dir=dir)


MAKE = True	# False during a dry run: the folders below are used as they are, none is made
TEMP = ".smk"	# in a project's top folder, the only place inside its repo for files that are no part of it: hidden from git
TEMP_FILES, DATABASES = "tmp", "db"	# in TEMP: short files that a kit command deletes at its end, and databases
AGENTS, MASTER = "agents", "master"	# in TEMP: the work folders of agent jobs, one each, and the master's own files (home project only)
WAITING = "waiting"	# in TEMP: folders of closed jobs that the clean-up deletes later (smk.upkeep.job_done)


def temp_hidden(top):
	"""True when the folder TOP (TEMP of a project) has a .gitignore with a content. An empty one is what a write that was cut off leaves."""
	path = os.path.join(top, ".gitignore")
	return os.path.lexists(path) and (os.path.islink(path) or not os.path.isfile(path) or os.path.getsize(path) > 0)


def project_temp(project):
	"""Return the folder for temporary files of the project folder PROJECT, TEMP/TEMP_FILES. Missing folders are made, TEMP with a .gitignore
	of its own that hides all of it from git. OSError when they cannot be made or used; a link or a file of that name is refused, a missing
	PROJECT is not created."""
	return _project_folder(project, TEMP_FILES)


def project_db(project):
	"""Return the folder of the databases of the project folder PROJECT, TEMP/DATABASES; made and refused like project_temp()."""
	return _project_folder(project, DATABASES)


def project_agents(project):
	"""Return the folder of the agent work folders of the project folder PROJECT, TEMP/AGENTS; made and refused like project_temp()."""
	return _project_folder(project, AGENTS)


def project_waiting(project):
	"""Return the waiting place of the project folder PROJECT, TEMP/WAITING; made and refused like project_temp()."""
	return _project_folder(project, WAITING)


def database_folder(project, fallback):
	"""Return project_db(PROJECT), or FALLBACK when that folder cannot be made, or cannot be written and holds no database. A folder that
	holds one is used by every process, also one that may only read it: they all see the same entries and file claims."""
	try:
		place = project_db(project)
	except OSError:
		return fallback
	return place if os.access(place, os.W_OK) or glob.glob(os.path.join(glob.escape(place), "*.sqlite")) else fallback


def shared_database_folder(project, fallback):
	"""Return database_folder() of PROJECT, of its main checkout for a git worktree: all worktrees share the indexes and caches."""
	return database_folder(main_checkout(project) or project, fallback)


def index_folder(project, state):
	"""Return the search index folder of PROJECT without a project registry: the folder that the environment names, else the database
	folder of the project (of its main checkout for a git worktree), else "rag" in the STATE folder."""
	return env_rag_dir() or shared_database_folder(project, os.path.join(state, "rag"))


SOCKET_ROOM = 32	# what Python's multiprocessing adds to TMPDIR for a Unix socket: /pymp-XXXXXXXX/listener-XXXXXXXX


def short_job_name(job):
	"""The stable name of at most 8 characters that stands for JOB in a path that would be too long with its name."""
	return hashlib.sha256(job.encode("utf-8", "surrogateescape")).hexdigest()[:8]


def job_temp_name(place, job):
	"""Return the name of the temporary folder of JOB in the folder PLACE: the job name when a Unix socket below it keeps to the system's
	limit (104 bytes with the closing zero, 108 on Linux), else the shorter short_job_name(), also when even that does not fit."""
	limit = PC.socket_path_limit()
	if not limit or len(os.fsencode(os.path.join(place, job))) < limit - SOCKET_ROOM:
		return job
	return min(job, short_job_name(job), key=len)


def _project_folder(project, name):
	"""Make and return the folder TEMP/NAME of PROJECT."""
	top = os.path.join(project, TEMP)
	place = os.path.join(top, name)
	for folder in (top, place):
		if MAKE:
			try:
				os.mkdir(folder)
				continue
			except FileExistsError:
				pass
		if not os.path.isdir(folder) or os.path.islink(folder) or os.path.isjunction(folder):
			raise NotADirectoryError(errno.ENOTDIR, "not a folder of its own", folder)
	if MAKE and not temp_hidden(top):
		with open(os.path.join(top, ".gitignore"), "a", encoding="utf-8") as f:
			f.write("*\n")
	return place


def temp_place(roots, state=None):
	"""Return a function path -> temporary folder of the project folder in ROOTS that holds PATH, to write a file there and move it over
	PATH. It returns None for a path outside ROOTS or in the STATE folder, and when the folder cannot be used or is on another disk."""
	def place(path):
		"""The temporary folder for a write to PATH, or None."""
		folder = os.path.realpath(os.path.dirname(os.path.abspath(path)))
		root = next((r for r in map(os.path.realpath, roots) if path_inside(folder, r)), None)
		if not root or state and path_inside(folder, os.path.realpath(state)):
			return None
		try:
			found = project_temp(root)
			return found if os.stat(found).st_dev == os.stat(folder).st_dev and os.access(found, os.W_OK) else None
		except OSError:
			return None
	return place


def state_root():
	"""Return the folder of the default state folders: $SESSION_MASTER_STATE_ROOT, else ~/.cache/claude-master."""
	return os.path.abspath(os.path.expanduser(os.environ.get("SESSION_MASTER_STATE_ROOT") or "~/.cache/claude-master"))


def state_owner(folder):
	"""Return the project path in the owner file of the state folder FOLDER, or None without a readable one."""
	try:
		with open(os.path.join(folder, OWNER_FILE), encoding="utf-8") as f:
			path = json.load(f)["path"]
		return path if isinstance(path, str) and path else None
	except (OSError, ValueError, KeyError, TypeError, RecursionError):
		return None


def _same_project(a, b):
	"""True when the folders A and B are one project folder."""
	return PC.path_key(os.path.realpath(a)) == PC.path_key(os.path.realpath(b))


def _project_gone(path):
	"""True when nothing exists at PATH; False when it exists, cannot be checked, or its drive is not connected."""
	try:
		os.lstat(path)
	except (FileNotFoundError, NotADirectoryError):
		drive = os.path.splitdrive(path)[0]
		return not drive or os.path.exists(drive + os.sep)
	except (OSError, ValueError):
		pass
	return False


def _lock_pid(folder):
	"""Return the process id of the master session in the state folder FOLDER when that process runs, else None."""
	try:
		with open(os.path.join(folder, "master.json"), encoding="utf-8") as f:
			pid = json.load(f).get("pid")
		return pid if type(pid) is int and PC.pid_running(pid) else None
	except (OSError, ValueError, AttributeError, OverflowError):
		return None


def state_dir(project, config=None, *, use_environment=True):
	"""Return the state folder of PROJECT: the environment override, else config "state_dir" (relative to the project), else a folder below
	state_root(): <project folder name>, or <project_id> when that one belongs to another project of the same name (or is MACHINE_FOLDER). Writes nothing."""
	env = env_state_dir() if use_environment else None
	if env:
		return env
	cfg_dir = (config or {}).get("state_dir")
	if cfg_dir:
		return os.path.normpath(os.path.join(project, os.path.expanduser(str(cfg_dir))))
	base = os.path.join(state_root(), os.path.basename(PC.strip_trailing_sep(os.path.abspath(project))))
	if os.path.basename(base).lower() == MACHINE_FOLDER:
		return os.path.join(state_root(), project_id(project))
	owner = state_owner(base)
	if owner and _same_project(owner, project):
		return base
	own = os.path.join(state_root(), project_id(project))
	if os.path.exists(os.path.join(own, OWNER_FILE)):	# claimed before: the answer stays the same when BASE becomes free
		return own
	if owner and (not _project_gone(owner) or _lock_pid(base)):
		return own
	return base	# not owned yet, or the project of this state folder was moved


def _running_owner(folder, project):
	"""Return the other project folder of the same name in which the master session of the state folder FOLDER (without an owner file) works,
	or None when there is none or the system does not tell (Windows)."""
	pid = _lock_pid(folder)
	path = os.path.realpath((PC.proc_cwd(pid) if pid else None) or project)
	while path != os.path.dirname(path) and not _same_project(path, project):
		if os.path.basename(path) == os.path.basename(folder) and os.path.isdir(os.path.join(path, "session-master-kit")):
			return path
		path = os.path.dirname(path)
	return None


def _claim_folder(project, folder):
	"""Make PROJECT the owner of the state folder FOLDER when it has no owner or its project is gone. Return the path of the existing project
	that owns it, else None."""
	owner = state_owner(folder)
	if owner and _same_project(owner, project):
		return None
	sf = PC.state_files()
	with sf.locked(os.path.join(folder, "master.json"), sf.COMMAND_WAIT, ".flock"):	# the guard of the master lock: one claim at a time
		owner = state_owner(folder)
		if owner and (_same_project(owner, project) or not _project_gone(owner)):
			return None if _same_project(owner, project) else owner
		other = None if owner else _running_owner(folder, project)
		path = os.path.realpath(other or project)
		sf.write_file(os.path.join(folder, OWNER_FILE), json.dumps({"path": path, "mount": True} if os.path.ismount(path) else {"path": path}), True, PC.replace_atomic)
		return other


def claim_state_dir(project, config=None, folder=None):
	"""Record PROJECT as the owner of its state folder (FOLDER = the one this process uses, default state_dir()). Return (state folder, other): OTHER is the existing project that owns a state folder
	set by the environment or the configuration, else None. A default folder that belongs to another project is never returned."""
	folder = folder or state_dir(project, config)
	other = _claim_folder(project, folder)
	if other and not env_state_dir() and not (config or {}).get("state_dir"):	# another project was first: the next answer is <project_id>
		folder = state_dir(project, config)
		other = _claim_folder(project, folder)
	return folder, other


def main_checkout(project):
	"""Main checkout of the git worktree PROJECT (`.git` file "gitdir: MAIN/.git/worktrees/NAME"), or None when PROJECT is no worktree."""
	try:
		with open(os.path.join(project, ".git"), encoding="utf-8") as f:
			line = f.read().strip()
	except (OSError, ValueError):
		return None
	parts = PC.posix_path(os.path.normpath(os.path.join(project, line[7:].strip()))).split("/.git/worktrees/")
	return os.path.normpath(parts[0]) if line.startswith("gitdir:") and len(parts) == 2 else None


def shared_state_warning(project, folder, other):
	"""Return the warning line for the state folder FOLDER that PROJECT uses although it belongs to the project OTHER."""
	return ("WARNING: the state folder %s belongs to the project %s; %s uses it too, so both share one master lock, inbox and process list. "
	        "Give each project its own \"state_dir\" (configuration) or SESSION_MASTER_DIR." % (folder, other, os.path.realpath(project)))


def path_inside(path, folder):
	"""True when PATH is FOLDER itself or lies below it (compared on path boundaries, so `/work/proj-b` is not inside `/work/proj`)."""
	return PC.normalized_under(path, folder, absolute=True)


# kind of file -> its default folder below the docs folder of a project. The setting "folders" ({kind: path relative to the project},
# at the top level for the home, in projects.KEY for an added project) replaces single entries.
KINDS = {"decisions": "decisions", "task-outcomes": "task-outcomes", "tasks": "tasks", "designs": "designs", "guides": "guides",
         "reference": "reference", "performance": "performance", "agent-status": "agent-status", "briefs": "agent-status/briefs",
         "handovers": "handovers", "memory": "memory"}
TOOL_KINDS = {"jobs": "jobs"}	# the same below the tools folder: scripts made for one task, jobs/<job>/


def _tooling_place(record, kind):
	"""The folder that the older `tooling` settings of the home (or their defaults) give KIND, None for a kind without one."""
	tooling = record.config.get("tooling") or {}
	if kind == "agent-status":
		return tooling.get("status_dir") or "docs/agent-status"
	if kind == "briefs":
		return tooling.get("briefs_dir") or record.kit_rel + "/briefs"
	if kind == "tasks":
		return os.path.dirname(os.path.expanduser(tooling.get("tasks_file") or "docs/open-tasks.md"))
	return None


HISTORY = "history"	# below the tasks folder: the project's own copy of its ledger history
HISTORY_FILE = r"history-\d{4,}\.jsonl|\.gitattributes"	# the files the kit writes there
LISTS = {"q": "open-questions.md", "t": "open-tasks.md"}


def history_on(record):
	"""True when every project keeps its own ledger copy and its own lists (`tooling.project_history`)."""
	return bool((record.config.get("tooling") or {}).get("project_history"))


def list_places(key, record):
	"""({"q": questions list, "t": tasks list}, history folder) of the project KEY as the settings name them. The home's lists stay where
	its `tooling` settings name them unless its "folders" setting moves "tasks". Nothing is checked: the guard and the searches must
	know every place, also when one of them is a link out of the project."""
	home = key == "home"
	row = record.config if home else record.registry.rows[key]
	root = record.path if home else row["folder"]
	own = row.get("folders")
	own = own.get("tasks") if isinstance(own, dict) else None
	if not isinstance(own, str):
		own = _tooling_place(record, "tasks") if home else os.path.join(record.registry.place(key, "docs"), KINDS["tasks"])
	tasks = os.path.normpath(os.path.join(root, own))
	history = os.path.join(tasks, HISTORY)
	tooling = record.config.get("tooling") or {}
	named = {kind: tooling.get(field) or "docs/" + LISTS[kind] for kind, field in (("q", "questions_file"), ("t", "tasks_file"))}
	if home and "tasks" not in (record.config.get("folders") or {}):
		return {kind: os.path.join(record.path, os.path.expanduser(path)) for kind, path in named.items()}, history
	names = {kind: os.path.basename(path) for kind, path in named.items()} if home else LISTS
	if names["q"].lower() == names["t"].lower():	# one name in two folders
		names = LISTS
	return {kind: os.path.join(tasks, name) for kind, name in names.items()}, history


def list_file(key, kind, record):
	"""The list KIND (q, t) of the project KEY in its folder of the kind "tasks", for writing: ValueError when it leaves the project."""
	folder(key, "tasks", record)
	root = record.path if key == "home" else record.registry.folder(key)
	return place_below(root, list_places(key, record)[0][kind], "the lists of " + key)


def list_excludes(key, record, lists=True):
	"""Regular expression of the paths, relative to the project KEY, that the searches leave out: the parts of its history copy and, with
	LISTS, its two lists, each also by its path with links resolved. None when the setting is off."""
	if not history_on(record):
		return None
	files, history = list_places(key, record)
	root = record.path if key == "home" else record.registry.folder(key)
	top = os.path.realpath(root)

	def names(path):
		"""PATH as the settings name it and, when it lies in the project, as the disk has it."""
		real = os.path.realpath(path)
		found = [os.path.relpath(path, root)] + ([os.path.relpath(real, top)] if path_inside(real, top) else [])
		return [re.escape(name.replace(os.sep, "/")) for name in dict.fromkeys(found)]
	paths = [name + r"/history-\d{4,}\.jsonl" for name in names(history)]
	return "^(?:%s)$" % "|".join(paths + ([name for path in files.values() for name in names(path)] if lists else []))


def place_below(root, path, what):
	"""Return the absolute path of PATH in the project folder ROOT. ValueError, naming WHAT, unless it lies below ROOT, links resolved."""
	full = os.path.normpath(os.path.join(root, path))
	real, top = os.path.realpath(full), os.path.realpath(root)
	if not path_inside(real, top) or _same_project(real, top):
		raise ValueError("%s must lie inside its project: %s" % (what, path))
	return full


def check_places(root, places, where):
	"""Validate the setting "folders" of one project (ROOT = its folder, WHERE = the setting's name in messages); {} when it is not set."""
	if places is None:
		return {}
	if not isinstance(places, dict):
		raise ValueError("expected a mapping of kinds to folders for " + where)
	for kind, path in places.items():
		if kind not in KINDS and kind not in TOOL_KINDS:
			raise ValueError("unknown kind in %s: %s; known: %s" % (where, kind, ", ".join([*KINDS, *TOOL_KINDS])))
		if not isinstance(path, str) or not path.strip() or path.startswith(("~", "/", "\\")) or os.path.splitdrive(path)[0]:
			raise ValueError("expected a path relative to the project for %s.%s" % (where, kind))
		place_below(root, path, "%s.%s" % (where, kind))
	return places


def usable(project, config):
	"""CONFIG of the home PROJECT without wrong values in `folders`, `write_folders` and the paths of `tooling` that the guards read, each
	named in one warning: a slip there must not
	stop the commands and the guards of the home."""
	wrong, places, writable = [], config.get("folders"), config.get("write_folders")
	kept = {}
	for kind, path in places.items() if isinstance(places, dict) else ():
		try:
			kept.update(check_places(project, {kind: path}, "folders"))
		except ValueError as ex:
			wrong.append(str(ex))
	if places is not None and not isinstance(places, dict):
		wrong.append("expected a mapping of kinds to folders for folders")
	if writable is not None and not (isinstance(writable, list) and all(isinstance(v, str) and v for v in writable)):
		wrong.append("expected a list of strings for write_folders")
		config = dict(config, write_folders=None)
	if places is not None and kept != places:
		config = dict(config, folders=kept)
	tooling = config.get("tooling")
	if isinstance(tooling, dict):
		paths = ("status_dir", "briefs_dir", "questions_file", "tasks_file")
		bad = [n for n in paths if n in tooling and not isinstance(tooling[n], str)]
		wrong += ["expected a text for tooling." + n for n in bad if tooling[n] is not None]	# null = not set
		if bad:
			config = dict(config, tooling={k: v for k, v in tooling.items() if k not in bad})
	if wrong:
		print("WARNING: configuration: %s. The kit works without this setting." % "; ".join(wrong), file=sys.stderr)
	return config


def folder(key, kind, record=None):
	"""Return the absolute path of the folder for files of KIND (a key of KINDS or TOOL_KINDS) in the project KEY (`home` or a registered
	key). It is the project's "folders" setting, else for the home the place its `tooling` settings give, else KINDS below the docs folder
	or TOOL_KINDS below the tools folder.
	RECORD is the Project record, default the one of this process. A folder outside the project is refused (ValueError), except one
	that a `tooling` setting names. Nothing is created."""
	if kind not in KINDS and kind not in TOOL_KINDS:
		raise ValueError("unknown kind of folder: %s; known: %s" % (kind, ", ".join([*KINDS, *TOOL_KINDS])))
	if record is None:
		from smk import project
		record = project.current
	registry = record.registry
	if registry:
		registry.require(key)
	elif key != "home":
		raise UnknownProject("unknown project: " + str(key))
	if key == "home":
		root, own, where = record.path, record.config.get("folders"), "folders"
	else:
		row = registry.rows[key]
		root, own, where = row["folder"], row.get("folders"), "projects.%s.folders" % key
	own = check_places(root, own, where)
	if kind in own:
		return place_below(root, own[kind], "%s.%s" % (where, kind))
	today = _tooling_place(record, kind) if key == "home" else None
	if today is not None:
		return os.path.normpath(os.path.join(root, today))
	parent = "tools" if kind in TOOL_KINDS else "docs"
	return place_below(root, os.path.join(parent if key == "home" else registry.place(key, parent), {**KINDS, **TOOL_KINDS}[kind]),
	                   "the %s folder of %s" % (kind, key))


def existing(key, kind, name, older, record=None):
	"""The path of the file or folder NAME in folder(KEY, KIND). OLDER is its place in earlier versions, relative to the project; that one
	is returned while it exists and the new one does not, so nothing moves by itself and no file is split over two places."""
	if record is None:
		from smk import project
		record = project.current
	path = os.path.join(folder(key, kind, record), name)
	old = os.path.join(record.path if key == "home" else record.registry.folder(key), older)
	return old if os.path.lexists(old) and not os.path.lexists(path) else path


def improvement_ledger(record=None):
	"""The ledger of the improvement notes; it belongs to the home."""
	return existing("home", "tasks", "master-improvement-ledger.jsonl", "docs/master-improvement-ledger.jsonl", record)
