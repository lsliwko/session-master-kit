"""Project record values (paths, configuration, registry), provider registry, messages and kit version of this process."""
import os
import sys

from smk.base import facts_cache
from smk.base import timefmt
from smk import project as _project
from smk.base import flat as _flat
from smk.base.flat import KL as _KL
from smk.base import platform_compat as PC
from smk.project import settings
from smk.project import folders as _folders


KIT_DIR = _flat.KIT


for _s in (sys.stdin, sys.stdout, sys.stderr):  # hook JSON and output are UTF-8 on every OS (Windows default is cp1252)
	try:
		_s.reconfigure(encoding="utf-8", errors="replace")
	except Exception:
		pass


def _load_providers():
	"""Return the provider registry of this folder (one instance per process)."""
	return _KL.providers(KIT_DIR)


P = _load_providers()

KIT_FOLDER = "session-master-kit"	# 10.0.0: installed folder name, <project>/session-master-kit/
KIT_STATE = _KL.kit_state(KIT_DIR)	# the running files of this kit, outside the project (kit_loader.side_folder)
INSTALL_MARKER = "install.pending"	# in kit_loader.kit_state(<kit folder>); holds text while an install changes the kit files


def install_pending(kit_dir=None):
	"""True while the kit files in KIT_DIR (default: this kit) are being replaced, or an install was killed before it was complete."""
	try:
		return os.path.getsize(os.path.join(_KL.kit_state(kit_dir or KIT_DIR), INSTALL_MARKER)) > 0
	except OSError:
		return False



def find_project():
	"""Return the installed or discovered project from the shared provider registry."""
	return P.project_dir(KIT_DIR)


def config_paths(project=None, kit_dir=None):
	"""10.9.0: config files in load order: <project>/.claude/ (older location), then the kit folder; in each folder the first of
	session-master-config.json, session-master.json, session-master.example.json that exists (a missing file is still listed
	under the primary name). Keys of a later file replace the same keys of an earlier one. A kit that runs from another folder
	uses the file of the kit installed in the project when there is one."""
	project, kit_dir = project or PROJECT, kit_dir or KIT_DIR
	if P.config_file(os.path.join(project, KIT_FOLDER)):
		kit_dir = os.path.join(project, KIT_FOLDER)
	return [P.config_file(d) or os.path.join(d, P.CONFIG_NAMES[0]) for d in (os.path.join(project, P.default_project_dir()), kit_dir)]


def load_config():
	"""Return the merged configuration dict of config_paths() (JSON5 allowed); unreadable files are skipped."""
	return P.load_config(PROJECT, KIT_DIR)
PROJECT_RECORD = _project.build(KIT_DIR)
PROJECT, KIT_REL, CONFIG, STATE, PROJECTS = PROJECT_RECORD.path, PROJECT_RECORD.kit_rel, PROJECT_RECORD.config, PROJECT_RECORD.state, PROJECT_RECORD.registry
STATE_DIR = STATE
facts_cache.use(STATE)
PC.TEMP_PLACE = _folders.temp_place([r["folder"] for r in PROJECTS.rows.values()] if PROJECTS else [PROJECT], STATE)
TOOLING = {
	"busy": [],	# processes that mean "a demo/dev server/long run is open": [{"exe": "java", "regex": "...", "game": true}, {"exe": "bash|sh", "arg": 1, "regex": "run-demos[.]sh$"}]
	"template": KIT_REL + "/templates/brief-template.md",	# 10.0.0: default = the kit folder's templates/
	"handover_template": KIT_REL + "/templates/handover-template.md",	# 10.0.0: named in the HANDOVER TOO BIG line
	"briefs_dir": KIT_REL + "/briefs",	# 9.4.0 brief files; 10.0.0 default = <kit folder>/briefs
	"brief_write": True,	# 10.0.0: False = `brief` prints the skeleton instead of writing briefs_dir/JOB.md
	"status_dir": "docs/agent-status",
	"questions_file": "docs/open-questions.md",
	"tasks_file": "docs/open-tasks.md",
	"project_history": False,	# True = every project folder keeps its own copy of its ledger history (ledger-copies)
	"skip_dirs": [],	# top-level folders never looked into (procs "recent:", the handover check), e.g. ["backup", "assets"]
	"watchdog_minutes": None,	# watchdog (None = task_loop stall_seconds): a RUNNING agent with a status file quiet for this long (or none this long after registration) is announced
	"watchdog_live_minutes": 60,	# watchdog: quiet limit while the agent shows live signs (running processes, recently changed work files)
	"max_load": 12,	# 9.3.0: brief/agent-add WARN when the 1-minute load is higher (no load average on Windows: skipped)
	"max_heavy_agents": 0,	# brief/agent-add WARN at this count only when explicitly set
	"agent_cache_dir": None,	# 9.6.0: folder with one work folder per agent job (keep-list shows which exist), e.g. "~/.cache/myproj/agents"
	"keep_days": 14,	# 9.6.0: keep-list reads status files changed in the last N days
	"close_scan_days": 14,	# 9.6.0: claim/status-all offer close-status for status files changed in the last N days
	"code_exts": None,	# 9.6.0: source extensions that make an agent a code agent (None = common languages)
	"build_check": None,	# 9.6.0: argv whose exit 1 = build stale, e.g. ["python3", "-I", "session-master-kit/build-stale.py", "--src", "src", "--out", "build"]
	"build_cmd": None,	# 9.6.0: how to compile, shown in the "compile now" hint
	"pitfalls": [
		"PITFALL: source edits go through the Edit tool (keeps line endings and exact bytes); scripted rewrites (python/sed) only for byte-safe data files: an inline rewrite can silently damage source code.",
		"PITFALL: never wait for a process with `pgrep -f PATTERN` inside a `bash -c`/zsh command line: the waiting shell matches itself. Wait on a PID, or ask the master for `master.py after-demo`.",
		"Never open a visible window or demo; only the master shows things to the user.",
		"Never build into the shared output folder; only into your own.",
		"Prompts, rules and tools live in the repo, never only in ~/.cache, scratchpad or agent folders; new rules go into the matching docs HOW TO.",
		"Report exactly the 6 lines below (details in the status file); leave no processes running; tell the master which long processes you registered (master.py proc-add).",
	],
}
TOOLING_DEFAULTS = dict(TOOLING)
TOOLING.update(CONFIG.get("tooling", {}))


def own(name, key):
	"""Setting NAME (smk/project/settings.py SETTINGS) of the added project KEY; the neutral default without one or for an unregistered KEY."""
	return settings.own(name, key, PROJECTS.rows.get(key) or {})


def tooling(name, key="home"):
	"""Setting NAME of the `tooling` block of project KEY: the home's from TOOLING (a wrong value: its default), an added project's from its
	own entry."""
	full = "tooling." + name
	if PROJECTS and key != "home":
		value = own(full, key)
		if value is not None or full not in settings.INHERITED:
			return value
	raw = TOOLING.get(name, TOOLING_DEFAULTS.get(name))
	value = settings.checked(full, raw)
	return TOOLING_DEFAULTS.get(name) if value is None and raw is not None else value


def asked_project():
	"""Project that the running command is about: the selected one, else that of the working folder or of the working copy it lies in; None
	in a folder of no project and without added projects."""
	return (PROJECTS.selected or PROJECTS.owner(os.getcwd())) if PROJECTS else None


def config_stamp():
	"""Times and sizes of the configuration files."""
	stamp = []
	for path in config_paths():
		try:
			info = os.stat(path)
			stamp.append((info.st_mtime_ns, info.st_size))
		except OSError:
			stamp.append(None)
	return stamp


def config_changed():
	"""True when the configuration files hold other settings than this process loaded. A file that cannot be read now (it is being written or
	has a syntax error) is no change."""
	now = {}
	for path in config_paths():
		try:
			block = P.json5_load(path)
		except FileNotFoundError:
			continue
		except Exception:
			return False
		if isinstance(block, dict):
			now.update(block)
	return bool(now) and now != CONFIG


# 10.0.0: texts a project may reword (config "messages": {KEY: "text with {fields}"}); a bad template falls back to the default
MESSAGES = {
	"blocked_protected": "protected files are written only by the master session",	# {file}
	"blocked_master_only": "this command is master-only",	# {marker}; " (allowed with ...)" is added when private_marker is set
	"blocked_rules": "see the project's " + "/".join(P.instruction_files()) + " 'Master session' rules.",
	"stop_hook": "q-add before asking (the last message asks the user a question without a Q<n> number: master.py q-add --title T "
	             "\"question\", then name it by number)",
	"inbox_act": "-> act on them (handover 'Running'/'Open user items'), then: master.py ack {n}",
	"older_session_close": "{kit}/session-procs.py {pid}",	# {kit} = this folder relative to the project, {pid}
	"elected": "'no master lock: you are elected (youngest), run {kit}/master.py claim <your name>'",
	"brief_fill": "now fill sections 1 (user's words), 2 goal, 3 acceptance checks, 4 out of scope",
}


def msg(key, project="home", **fields):
	"""MESSAGES[key] (or config "messages"[key], for an added PROJECT that of its own entry) formatted with FIELDS (+ kit = KIT_REL)."""
	fields.setdefault("kit", KIT_REL)
	if PROJECTS and project != "home":
		custom = own("messages." + key, project)
	else:
		custom = (CONFIG.get("messages") or {}).get(key) if isinstance(CONFIG.get("messages"), dict) else None
	for t in ([custom] if isinstance(custom, str) else []) + [MESSAGES[key]]:
		try:
			return t.format(**fields)
		except Exception:
			continue
	return MESSAGES[key]


VERSION_FALLBACK = "unknown"
VERSION_PATHS = tuple(os.path.join(KIT_DIR, part, "VERSION") for part in ("", ".."))


def kit_version():
	"""Contents of the VERSION file next to this script (or one folder up = kit checkout root), else "unknown"."""
	for p in VERSION_PATHS:
		try:
			with open(p, encoding="utf-8") as f:
				v = f.read().strip()
			if v:
				return v
		except Exception:
			pass
	return VERSION_FALLBACK


ago = timefmt.ago


REPO = PROJECT


def rel_repo_path(path):
	"""10.8.1: PATH relative to the repo for messages, with forward slashes; the absolute path when it is on another drive (Windows relpath raises ValueError)."""
	try:
		return PC.posix_path(os.path.relpath(path, REPO))
	except ValueError:
		return os.path.abspath(path)


def under(path, root):
	"""True when PATH is ROOT or inside it (case/separator normalised)."""
	a, b = os.path.normcase(os.path.normpath(path)), os.path.normcase(os.path.normpath(root))
	return PC.path_under(a, b)


def kit_project(path):
	"""Nearest folder at or above PATH that has its own kit (`session-master-kit/master.py`), or None."""
	path, last = os.path.normpath(path), None
	while path != last:
		if os.path.isfile(os.path.join(path, "session-master-kit", "master.py")):
			return path
		path, last = os.path.dirname(path), path
	return None


def _in_nested_project(path):
	"""True when PATH lies in a folder below the repo that has its own kit (a worktree or another project inside this one)."""
	other = kit_project(path)
	return bool(other) and under(other, REPO) and not under(REPO, other)
