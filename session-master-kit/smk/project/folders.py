"""Project and state folders: where the project is, where its state lives, who owns a state folder. Standard library only.

The names that hosts give to environment variables and project folders belong to the providers; they register them once (register_hosts)
and the functions here read the registered tuples, so this package imports no provider."""
import hashlib
import json
import os
import re
import tempfile

from smk.base import platform_compat as PC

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
	"""Create a project temp folder in DIR or the system temp folder."""
	return tempfile.mkdtemp(prefix="smk-%s-%s-" % (project_id(project), purpose), dir=dir)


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
	p = os.path.normcase(os.path.abspath(path))
	f = os.path.normcase(os.path.abspath(folder))
	return PC.path_under(p, f)
