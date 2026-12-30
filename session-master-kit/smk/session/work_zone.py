"""The work zone: where an agent and the master may write work files, and where files that share disk blocks may lie.

An agent with a work folder (the variables of its start) writes below that folder, to its status file and to the files its task names. The
master session writes below .smk/master of the home project, to the documents and tool folders of the projects, to the state folder, to
the memory folder of its host and to the places that `work_zone.master_write` or `master.py write-allow` name. A copy that shares disk
blocks with its source (`cp -c`, `cp --reflink`, `ditto --clone`) goes into a .smk folder only, so that one place holds all shared files.
Commands of the kit that write work files call require(). Setting `work_zone.enabled` (default true). The variable
SESSION_MASTER_WORK_ZONE=off is for the test fixtures of the kit: it counts only when the project of the kit lies below a temporary folder
(a system one, or any folder `tmp`), in the commands only for a target that lies below one too."""
import fnmatch
import os
import re
import tempfile

from smk.base import platform_compat as PC
from smk.base.errors import KitError
from smk.project import folders
from smk.session import home, shell_commands, write_places

WORK_ENV = "SESSION_MASTER_WORK"	# the work folder of the agent that runs
FILES_ENV = "SESSION_MASTER_MAY_WRITE"	# its status file and the files its task names, separated by os.pathsep
_DOCUMENT_DIRS = ("docs", "tools")
_TEMP_ROOTS = ("/tmp", "/var/tmp", "/var/folders", os.path.join("~", "AppData", "Local", "Temp"))
_SHARING_FS = ("btrfs", "xfs", "bcachefs")	# Linux file systems on which a plain `cp` shares blocks (--reflink=auto)
MOUNTS = "/proc/mounts"
_SHARING_CODE = re.compile(r"\bclonefile(?:at)?\b|\bFICLONE\b|--reflink(?!=never)|\bcp\W+-[a-zA-Z]*c\b|\bditto\W+--clone\b")
_GIT_VALUE = ("-b", "-o", "--branch", "--depth", "--origin", "--reference", "--template", "--config", "-c", "--jobs", "-j")


def _settings():
	value = home.CONFIG.get("work_zone")
	return value if isinstance(value, dict) else {}


def _throwaway(path):
	"""True when PATH lies below a temporary folder. TMPDIR and its like are not asked: any caller can set them."""
	real = _real(path)
	roots = [_real(os.path.expanduser(r)) for r in _TEMP_ROOTS]
	return any(real.startswith(r + os.sep) for r in roots) or "tmp" in real.split(os.sep)[:-1]


def _fixture():
	"""True in a test fixture that switched the checks off."""
	return os.environ.get("SESSION_MASTER_WORK_ZONE") == "off" and _throwaway(os.path.join(home.REPO, "x"))


def enabled():
	"""True unless the configuration switches the work zone off, or a test fixture does."""
	return not _fixture() and _settings().get("enabled", True) is not False


def _real(path):
	return os.path.normcase(os.path.realpath(path))


def _below(path, root):
	path, root = _real(path), _real(root)
	return PC.path_under(path, root, separator=os.sep)


def _projects():
	"""{key: folder} of all projects."""
	if home.PROJECTS:
		return {key: str(home.PROJECTS.folder(key)) for key in home.PROJECTS.rows}
	return {"home": str(home.PROJECT)}


def in_smk(path):
	"""True when PATH, links resolved, lies in the .smk folder of a project; a link in the place of .smk or below it does not count."""
	path = _real(path)
	tops = [os.path.join(_real(folder), folders.TEMP) for folder in _projects().values()]
	return any(path == top or path.startswith(top + os.sep) for top in tops)


def _configured_roots():
	"""Folders that the configuration names for work files: tooling.agent_cache_dir and copies.dir."""
	copies = home.CONFIG.get("copies")
	named = [home.TOOLING.get("agent_cache_dir"), copies.get("dir") if isinstance(copies, dict) else None]
	out = []
	for d in named:
		if d:
			d = os.path.expanduser(os.path.expandvars(str(d).split("{job}")[0]))
			out.append(d if os.path.isabs(d) else os.path.join(home.REPO, d))
	return out


def old_roots():
	"""The folders of tooling.old_agent_dirs: jobs started before are found there; the kit deletes nothing in them."""
	old = home.TOOLING.get("old_agent_dirs")
	named = [os.path.expanduser(os.path.expandvars(str(d))) for d in old] if isinstance(old, list) else []
	return [os.path.abspath(d if os.path.isabs(d) else os.path.join(home.REPO, d)) for d in named]


def require(path, what, inside_projects=False, old_jobs=False):
	"""Stop a command of the kit whose work files would go outside .smk; the configured work folders and the state folder count too.
	INSIDE_PROJECTS: a command that installs or writes a document (patch install, brief file): the project folders, the folders of older
	jobs and the places of the master count as well. OLD_JOBS: an existing work folder in tooling.old_agent_dirs counts."""
	if _settings().get("enabled", True) is False or _fixture() and _throwaway(path):
		return
	if in_smk(path) or any(_below(path, r) for r in [home.STATE, *_configured_roots()]):
		return
	old = old_roots()
	if old_jobs and os.path.isdir(path) and any(_below(path, r) and _real(path) != _real(r) for r in old):
		return
	if inside_projects:
		if any(_below(path, r) for r in [*_projects().values(), *old]) or _master_reason(path) is None:
			return
	raise KitError("%s: %s is outside .smk%s; work files belong below %s (one folder per job)"
	               % (what, path, " and the projects" if inside_projects else "", os.path.join(home.REPO, folders.TEMP, folders.AGENTS)))


def _place():
	return os.path.join(home.REPO, folders.TEMP, folders.MASTER)


def _device(path):
	return path.startswith("/dev/") or PC.PLATFORM == "win32" and os.path.basename(path).lower() == "nul"


def _agent_reason(path):
	"""Why an agent with a work folder may not write PATH, or None."""
	work = os.environ.get(WORK_ENV)
	if not work or _device(path) or _below(path, work):
		return None
	temp = os.environ.get("TMPDIR")
	if temp and in_smk(temp) and _below(path, temp):
		return None
	if any(_real(path) == _real(named) for named in os.environ.get(FILES_ENV, "").split(os.pathsep) if named):
		return None
	return ("%s is outside the work folder of this job. Write work files below %s (temporary ones in %s); beyond it only the status file "
	        "and the files that the task names." % (path, work, os.path.join(work, "tmp")))


def _master_reason(path):
	"""Why the master may not write PATH, or None."""
	if _device(path) or _below(path, _place()) or _below(path, os.path.join(home.REPO, folders.TEMP, folders.TEMP_FILES)) or _below(path, home.STATE):
		return None
	roots = home.CONFIG.get("git_write_repos")
	if any(_below(path, os.path.expanduser(str(r))) for r in (roots if isinstance(roots, list) else ())):
		return None
	parts = _real(path).split(os.sep)
	if any(parts[i].startswith(".") and "memory" in parts[i + 1:] or parts[i] == ".codex" and "memories" in parts[i + 1:] for i in range(len(parts))):
		return None
	named = _settings().get("master_write")
	named = [str(n) for n in named] if isinstance(named, list) else []
	for folder in _projects().values():
		if _below(path, folder) and not _below(path, os.path.join(folder, folders.TEMP)):
			rel = os.path.relpath(_real(path), _real(folder)).replace(os.sep, "/")
			top = rel.split("/")[0]
			if top in _DOCUMENT_DIRS or "/" not in rel and rel.lower().endswith(".md"):
				return None
			if any(fnmatch.fnmatch(rel, n) or rel.startswith(n.rstrip("/") + "/") for n in named if not os.path.isabs(os.path.expanduser(n))):
				return None
	for n in named:
		n = os.path.expanduser(n)
		if os.path.isabs(n) and (fnmatch.fnmatch(path, n) or _below(path, n)):
			return None
	if write_places.permits_path(path):
		return None
	return ("%s is outside the places of the master. Work files go below %s (make temporary ones with `mktemp -p %s`); documents go into "
	        "docs/ or tools/ of a project; another place needs `master.py write-allow` or the setting work_zone.master_write."
	        % (path, _place(), os.path.join(_place(), "tmp")))


def _alternatives(word):
	"""The words that WORD stands for where the reader put the values of a loop variable in braces, `{a,b}/x`. An alternative whose start
	only the running shell knows is left out, as such a word alone is."""
	found = re.match(r"(.*?)\{([^{}]*)\}(.*)\Z", word, re.S)
	if not found or shell_commands.UNKNOWN not in found[2] and os.sep not in found[2]:
		return [word]
	return [os.path.join(found[1], one) + found[3] for one in found[2].split(",") if not one.startswith(shell_commands.UNKNOWN)]


def _full(word, cwd):
	path = shell_commands.joined(cwd, word) if word and not word.startswith(shell_commands.UNKNOWN) else None	# None: a relative word in an unknown folder
	return shell_commands.plain(path) if path else None


def _operands(words, valued):
	"""The words that are no option and no value of one; VALUED: the options that take the next word."""
	out, skip = [], False
	for w in words:
		if skip:
			skip = False
		elif w == "--":
			continue
		elif w.startswith("-"):
			skip = w in valued
		else:
			out.append(w)
	return out


def other_writes(commands):
	"""The paths that COMMANDS write which write_places.shell_writes() does not list: the folder of `git clone` and what mktemp makes."""
	out = []
	for command in commands:
		if command.remote or not command.words:
			continue
		words = [shell_commands.plain(w) for w in command.words[1:]]
		if command.name == "git" and "clone" in words:
			rest = _operands(words[words.index("clone") + 1:], _GIT_VALUE)
			if rest:
				name = rest[1] if len(rest) > 1 else re.sub(r"\.git$", "", re.split(r"[/:]", rest[0].rstrip("/"))[-1])
				out.append(_full(name, command.cwd))
		elif command.name == "mktemp":
			template = _operands(words, ("-p", "-t", "--tmpdir", "--suffix"))
			folder = next((words[i + 1] for i, w in enumerate(words[:-1]) if w == "-p"), None)
			folder = folder or next((w.split("=", 1)[1] for w in words if w.startswith("--tmpdir=")), None)
			if folder:
				out.append(_full(folder, command.cwd))
			elif template and "/" in template[0]:
				out.append(_full(template[0], command.cwd))
			else:
				out.append(tempfile.gettempdir())
	return [p for p in out if p]


def _shares_blocks(path):
	"""True when a plain `cp` to PATH shares blocks: Linux, a file system with block sharing."""
	if not PC.PLATFORM.startswith("linux"):
		return False
	try:
		with open(MOUNTS, encoding="utf-8", errors="replace") as f:
			mounts = [line.split()[1:3] for line in f if len(line.split()) > 2]
	except OSError:
		return False
	real = _real(path)
	found = [(len(m), kind) for m, kind in mounts if real == m or real.startswith(m.rstrip("/") + "/")]
	return bool(found) and max(found, key=lambda x: x[0])[1] in _SHARING_FS


def shared_copies(commands):
	"""The targets of the commands in COMMANDS that make files which share disk blocks with their source."""
	out = []
	for command in commands:
		if command.remote or not command.words:
			continue
		words = [shell_commands.plain(w) for w in command.words[1:]]
		options = [w for w in words if w.startswith("-") and w != "-"]
		code = command.code or (command.text if command.name.startswith("python") else "")
		if command.name.startswith("python") and "-c" in words[:-1]:
			code += words[words.index("-c") + 1]
		if _SHARING_CODE.search(code) and folders.TEMP not in code:
			out.append(_full(".", command.cwd) or "a path the code names")	# the target is not known: the code has to name .smk
		cp = command.name == "cp" and any(w.startswith("--reflink") and w != "--reflink=never" or re.match(r"-[a-zA-Z]*c", w) for w in options)
		ditto = command.name == "ditto" and "--clone" in options
		plain_cp = command.name == "cp" and not cp and "--reflink=never" not in options
		if cp or ditto or plain_cp:
			rest = _operands(words, ("-t", "-S"))
			target = next((words[i + 1] for i, w in enumerate(words[:-1]) if w == "-t"), None)
			target = target or next((w.split("=", 1)[1] for w in options if w.startswith("--target-directory=")), None)
			target = target or (rest[-1] if len(rest) > 1 else None)
			for one in _alternatives(target) if target else ():
				path = _full(one, command.cwd)
				if path and (not plain_cp or _shares_blocks(path)):
					out.append(path)
	return out


def refusal(writes, commands, paths, agent, master):
	"""Why a tool call is refused, or None. WRITES: the Writes of its command line; COMMANDS: the read commands; PATHS: the files of an edit
	tool; AGENT and MASTER: who calls."""
	if not enabled() or not (agent or master):
		return None
	for path in shared_copies(commands):
		if not in_smk(path):
			return ("a copy that shares disk blocks with its source belongs into .smk (%s), not to %s. Copy there, or copy without `-c` / "
			        "`--reflink` (GNU cp on a file system that shares blocks: --reflink=never)." % (os.path.join(os.environ.get(WORK_ENV) or _place(), "..."), path))
	targets = [shell_commands.plain(w.path) for w in writes] + other_writes(commands) + [p for p in paths if p]
	check = _agent_reason if agent else _master_reason
	for path in (one for target in targets for one in _alternatives(target)):
		if shell_commands.UNKNOWN in path:
			path = path.split(shell_commands.UNKNOWN)[0]
		reason = check(path) if os.path.isabs(path) else None
		if reason:
			return reason
	return None
