"""Are the .smk folders out of the system backup and the system's file index, and do the editors of each project leave them alone?

.smk holds databases and agents' work files that change all the time; backups and indexers copy and read them again and again. The check
only reads. What can be fixed by a command comes from the fixed forms here with the paths of the registered projects; nothing is run here
except the programs that are asked. The editors' settings are never changed: the master gets one item per project and state."""
import json
import os
import re
import shlex
import shutil
import subprocess

from smk.base import platform_compat as PC
from smk.base.errors import KitError
from smk.project import folders as layout

PLATFORM = PC.PLATFORM	# tests replace it
UPDATEDB = "/etc/updatedb.conf"	# tests replace it
TOLD = "smk-exclude.json"	# in the state folder: {"editors": {project key: the editors the master was told about}}
TIMEOUT = 60	# seconds one program may take
WHY = (".smk holds databases and agents' work files that change all the time; backups and file indexers copy and read them again and "
       "again. A folder excluded from the backup is not in the backup: work of agents that is not merged yet (.smk/agents), the master's "
       "files (.smk/master) and the databases then exist only once. The ledger's copies and the documents are outside.")


def folders():
	"""[(project key, .smk folder)] of every registered project that has one."""
	from smk.upkeep import disk_use	# here and below: they load the project's settings, which importing the dashboard must not need

	have = set(disk_use.smk_folders())
	rows = [(key, os.path.join(root, layout.TEMP)) for key, root in disk_use._projects().items()]
	return [(key, path) for key, path in rows if path in have]


def output(argv):
	"""(exit code, standard output) of ARGV; (None, "") when it cannot run."""
	try:
		done = subprocess.run(argv, capture_output=True, stdin=subprocess.DEVNULL, timeout=TIMEOUT, **PC.group_kwargs())
	except (OSError, subprocess.SubprocessError):
		return None, ""
	return done.returncode, done.stdout.decode("utf-8", "replace")


def _not_backed_out(paths, unknown):
	"""The folders Time Machine copies; UNKNOWN gets a line when the answer cannot be used."""
	tool = shutil.which("tmutil")
	if not tool or not paths:
		return []
	code, text = output([tool, "isexcluded", *paths])
	states = [line for line in text.splitlines() if line.startswith("[")]	# one line per path, in the order asked
	if code != 0 or len(states) != len(paths):
		unknown.append("Time Machine: tmutil gave no usable answer.")
		return []
	return [path for path, line in zip(paths, states) if line.startswith("[Included]")]


def _spotlight(paths, unknown):
	"""[(folder, files found)] of the folders Spotlight has files of."""
	tool, found = shutil.which("mdfind"), []
	for path in paths if tool else ():
		code, text = output([tool, "-onlyin", path, "-count", "kMDItemFSName == '*'"])
		if code == 0 and text.strip().isdigit() and int(text) > 0:
			found.append((path, int(text)))
		elif code != 0 or not text.strip().isdigit():
			unknown.append("Spotlight: mdfind gave no usable answer for %s." % path)
	return found


def _windows_indexed(paths, unknown):
	"""The folders without the attribute "not content indexed"; commands() sets it on the folder last, so it stands for the contents too."""
	tool, rows = shutil.which("attrib"), []
	for path in paths if tool else ():
		code, text = output([tool, path])
		line = text.strip()
		at = line.lower().find(path.lower())
		if code != 0 or at < 0:
			unknown.append("attrib gave no usable answer for %s." % path)
		elif "I" not in line[:at]:
			rows.append(path)
	return rows


def _linux(paths, unknown):
	"""(what is open in updatedb, notes about other indexers)."""
	open_, notes = [], []
	if shutil.which("updatedb") and paths:
		try:
			with open(UPDATEDB, encoding="utf-8", errors="replace") as f:
				text = f.read()
		except OSError:
			text = None
			unknown.append("%s cannot be read." % UPDATEDB)
		if text is not None:
			values = {k: v.split() for k, v in re.findall(r'^\s*(PRUNENAMES|PRUNEPATHS)\s*=\s*"([^"]*)"', text, re.M)}
			if layout.TEMP not in values.get("PRUNENAMES", ()):
				pruned = [d.rstrip("/") + "/" for d in values.get("PRUNEPATHS", ())]
				open_ = [p for p in paths if not (p + "/").startswith(tuple(pruned))]
	if shutil.which("tracker3") or shutil.which("tracker"):
		notes.append("Tracker: hidden folders are skipped by default; if hidden files are indexed here, add .smk to the setting "
		             "ignored-directories of org.freedesktop.Tracker3.Miner.Files.")
	baloo = shutil.which("balooctl6") or shutil.which("balooctl")
	if baloo:
		notes.append("Baloo: if hidden folders are indexed here, exclude each folder: %s config add excludeFolders FOLDER"
		             % os.path.basename(baloo))
	return open_, notes


# ---- editors ----
def _json(path):
	"""The JSON with comments and trailing commas of PATH as a dict; {} when it cannot be read."""
	try:
		with open(path, encoding="utf-8-sig", errors="replace") as f:
			text = f.read()
		string = r'("(?:\\.|[^"\\])*")'
		text = re.sub(string + r"|//[^\n]*|/\*.*?\*/", lambda m: m.group(1) or "", text, flags=re.S)
		text = re.sub(string + r"|,(?=\s*[}\]])", lambda m: m.group(1) or "", text)
		data = json.loads(text)
	except (OSError, ValueError):
		return {}
	return data if isinstance(data, dict) else {}


def _listing(path):
	try:
		return sorted(os.listdir(path))
	except OSError:
		return []


def _covers(pattern):
	"""True when the exclusion PATTERN covers all of .smk, not only a part of it or another folder."""
	pattern = re.sub(r"^(?:\./|/|\*\*/)+", "", str(pattern).replace("\\", "/"))
	return re.sub(r"(?:/\*{0,2})+$", "", pattern) in (layout.TEMP, ".*")


def _folder_filter(expression):
	"""True when the regular EXPRESSION on folder names (java.project.resourceFilters) leaves .smk out."""
	try:
		return re.fullmatch(str(expression), layout.TEMP) is not None
	except re.error:
		return False


# the lists of the Java server, both needed: the import, and the walk through the folders at each refresh
JAVA_LISTS = (("java.import.exclusions", _covers), ("java.project.resourceFilters", _folder_filter))


def _java(root, names):
	"""True when ROOT or a folder directly in it holds Java build or project files."""
	want = {"pom.xml", "build.gradle", ".project", ".classpath"}
	return bool(want.intersection(names)) or any(want.intersection(_listing(os.path.join(root, n))) for n in names if not n.startswith("."))


def _workspaces(root, names):
	"""The workspace files of ROOT, and those of other registered projects that name ROOT as a folder."""
	from smk.upkeep import disk_use

	def real(path):
		return os.path.normcase(os.path.realpath(path))

	files = [os.path.join(root, n) for n in names if n.endswith(".code-workspace")]
	for other in disk_use._projects().values():
		if real(other) == real(root):
			continue
		for f in (os.path.join(other, n) for n in _listing(other) if n.endswith(".code-workspace")):
			rows = _json(f).get("folders")
			if any(isinstance(r, dict) and isinstance(r.get("path"), str) and real(os.path.join(other, r["path"])) == real(root)
			       for r in (rows if isinstance(rows, list) else [])):
				files.append(f)
	return files


def _vscode(root, names):
	"""None when not used, else the settings that miss .smk."""
	files = _workspaces(root, names)
	if not files and ".vscode" not in names:
		return None
	own = _json(os.path.join(root, ".vscode", "settings.json"))
	java = _java(root, names)

	def missing(workspace):
		"""What misses .smk with the settings of WORKSPACE and, over them, of the folder."""
		rows = [d for d in (workspace, own) if isinstance(d, dict)]

		def has(key):
			merged = {k: on for d in rows if isinstance(d.get(key), dict) for k, on in d[key].items()}
			return any(on is True and _covers(pattern) for pattern, on in merged.items())
		out = [] if has("files.watcherExclude") else ["files.watcherExclude"]
		if not (has("search.exclude") or has("files.exclude")):
			out.append("search.exclude")
		if java:
			for name, covers in JAVA_LISTS:
				value = next((d[name] for d in reversed(rows) if name in d), None)	# a list: not merged
				if not (isinstance(value, list) and any(covers(p) for p in value)):
					out.append(name)
		return out

	found = [missing(_json(f).get("settings")) for f in files] if files else [missing({})]
	return list(dict.fromkeys(key for rows in found for key in rows))


def _jetbrains(root, names):
	modules = [os.path.join(root, n) for n in names if n.endswith(".iml")]
	if not modules and ".idea" not in names:
		return None
	idea = os.path.join(root, ".idea")
	modules += [os.path.join(idea, n) for n in _listing(idea) if n.endswith(".iml")]
	for folder, _, files in os.walk(os.path.join(idea, "modules")):
		modules.extend(os.path.join(folder, n) for n in files if n.endswith(".iml"))
	want = os.path.normcase(os.path.normpath(os.path.join(root, layout.TEMP)))
	for path in modules:
		try:
			with open(path, encoding="utf-8", errors="replace") as f:
				urls = re.findall(r'<excludeFolder\s+url="([^"]*)"', f.read())
		except OSError:
			continue
		folder = os.path.dirname(path)
		module_dir = root if folder == idea else folder
		for url in urls:
			place = re.sub(r"^/(?=[A-Za-z]:)", "", url.removeprefix("file://")).replace("$MODULE_DIR$", module_dir).replace("$PROJECT_DIR$", root)
			if os.path.normcase(os.path.normpath(place)) == want:
				return True
	return False


def _zed(root, names):
	if ".zed" not in names:
		return None
	rows = _json(os.path.join(root, ".zed", "settings.json")).get("file_scan_exclusions")
	return any(_covers(r) for r in rows) if isinstance(rows, list) else False


def _sublime(root, names):
	files = [os.path.join(root, n) for n in names if n.endswith(".sublime-project")]
	if not files:
		return None
	top = os.path.realpath(root)

	def excluded(f):
		"""True when every folder of the project file F that holds ROOT leaves .smk out."""
		rows = _json(f).get("folders")
		over = []	# the patterns of these folders
		for row in rows if isinstance(rows, list) else []:
			if isinstance(row, dict):
				place = os.path.realpath(os.path.join(root, str(row.get("path") or "")))
				if top == place or top.startswith(os.path.join(place, "")):
					over.append(row.get("folder_exclude_patterns"))
		return bool(over) and all(isinstance(p, list) and layout.TEMP in p for p in over)
	return any(excluded(f) for f in files)


def _pyright(root, names):
	rows = _json(os.path.join(root, "pyrightconfig.json")).get("exclude") if "pyrightconfig.json" in names else None
	if not isinstance(rows, list):
		return None	# without an own list the server skips hidden folders
	return any(_covers(r) for r in rows)


# name -> (look: None not used; True or [] excluded; False or the missing settings not; the usual setting)
EDITORS = {
	"VS Code family": (_vscode, 'in .vscode/settings.json (or "settings" of the workspace file) "**/.smk/**": true in files.watcherExclude, '
	                   '"**/.smk": true in search.exclude and files.exclude; its Java server, for Java projects: "**/.smk/**" in the list java.import.exclusions and "\\\\.smk" in the list java.project.resourceFilters (keep their other entries); '
	                   'its Python server: python.analysis.exclude "**/.smk"'),
	"JetBrains": (_jetbrains, 'an excluded folder in the .iml module: <excludeFolder url="file://$MODULE_DIR$/.smk" /> in <content> '
	              '(or "Mark Directory as > Excluded")'),
	"Zed": (_zed, 'add "**/.smk" to file_scan_exclusions in .zed/settings.json (the list replaces the default one: keep its entries)'),
	"Sublime Text": (_sublime, 'add ".smk" to folder_exclude_patterns of the folder in the .sublime-project file'),
	"pyright": (_pyright, 'add "**/.smk" to "exclude" in pyrightconfig.json'),
}


# the setting of an editor whose look answers only yes or no
SETTING = {"JetBrains": "excluded folder in the .iml module", "Zed": "file_scan_exclusions", "Sublime Text": "folder_exclude_patterns",
           "pyright": "exclude in pyrightconfig.json"}


def _editors(rows):
	"""{project key: {editor it uses that does not exclude .smk: the settings that miss it}}."""
	out = {}
	for key, path in rows:
		root = os.path.dirname(path)
		names = _listing(root)
		open_ = {}
		for name, (look, _help) in EDITORS.items():
			found = look(root, names)
			if found is False:
				found = [SETTING[name]]
			if found and found is not True:
				open_[name] = found
		if open_:
			out[key] = open_
	return out


# ---- the check ----
def check():
	"""{"folders", "backup": folders the backup copies, "indexed": [(folder, files or None)], "unknown": what could not be checked, "notes",
	"editors", "missing": the settings of those editors}."""
	rows, unknown = folders(), []
	paths = [path for _key, path in rows]
	missing = _editors(rows)
	out = dict(folders=paths, backup=[], indexed=[], unknown=unknown, notes=[], editors={k: list(v) for k, v in missing.items()},
	           missing=missing)
	if PLATFORM == "darwin":
		out.update(backup=_not_backed_out(paths, unknown), indexed=_spotlight(paths, unknown))
	elif PLATFORM == "win32":
		out["indexed"] = [(path, None) for path in _windows_indexed(paths, unknown)]
	else:
		open_, out["notes"] = _linux(paths, unknown)
		out["indexed"] = [(path, None) for path in open_]
	return out


def system_open(result):
	"""Something of the system (not of an editor) is open."""
	return bool(result["backup"] or result["indexed"])


def commands(result):
	"""The argument lists that close what a program can close; they take only the registered folders."""
	if PLATFORM == "darwin" and result["backup"]:
		return [["tmutil", "addexclusion", *result["backup"]]]
	if PLATFORM == "win32":
		# "attrib +I FOLDER /S /D" alone marks items of that name, not what is inside: the contents first; the folder is marked last, so a
		# run that stopped before leaves the warning and Apply
		return [argv for path, _n in result["indexed"] for argv in (["attrib", "+I", os.path.join(path, "*"), "/S", "/D"], ["attrib", "+I", path])]
	return []


def current(argv):
	"""True when the folders that the command ARGV names are still .smk folders of registered projects, not links."""
	known = {path for _key, path in folders()}
	named = [w for w in argv[1:] if w not in ("addexclusion", "+I", "/S", "/D")]
	return bool(named) and all(w in known or os.path.dirname(w) in known for w in named)


def command_text(result):
	"""The commands as the user would type them; on Linux the one that opens the file, never run by the kit."""
	rows = commands(result)
	if PLATFORM == "win32":
		return " && ".join(subprocess.list2cmdline(argv) for argv in rows)
	if PLATFORM != "darwin":
		return "sudoedit %s" % shlex.quote(UPDATEDB) if result["indexed"] else ""
	return " && ".join(shlex.join(argv) for argv in rows)


def lines(result):
	"""What is open in the system, one line each."""
	out = []
	if PLATFORM == "darwin":
		out += ["Time Machine copies %s" % path for path in result["backup"]]
		out += ["Spotlight has %d file(s) of %s. No command excludes a folder: add it in System Settings > Spotlight > Search Privacy."
		        % (count, path) for path, count in result["indexed"]]
	elif PLATFORM == "win32":
		out += ["Windows indexes the contents of %s" % path for path, _n in result["indexed"]]
		if out:
			out.append("File History, if on: exclude the folder in Control Panel > File History > Exclude folders.")
	else:
		out += ["updatedb lists %s: add .smk to PRUNENAMES in %s." % (path, UPDATEDB) for path, _n in result["indexed"]]
		if out:
			out += result["notes"]
	return out


def editor_lines(missing):
	"""One line per project and editor of MISSING."""
	return ["%s: %s does not skip .smk; missing: %s" % (key, name, ", ".join(settings))
	        for key, editors in missing.items() for name, settings in editors.items()]


def skip_request():
	"""The request to the master to make the editors skip .smk, "" when all do."""
	rows = editor_lines(_editors(folders()))
	return rows and "\n".join(["Make the editors skip .smk: add the pattern in the project's file or the workspace file and name the reload "
	                           "the user has to do (INSTRUCTIONS.md, \".smk out of backups and indexes\"). Missing:", *("- " + r for r in rows)]) or ""


def editor_text(key, names):
	return "Look at the editor settings of %s: .smk is watched and searched (%s). Suggest the change to the user. %s" % (
		key, ", ".join(names), " ".join("%s: %s." % (name, EDITORS[name][1]) for name in names))


def tell_master(result, post):
	"""Post one item per project and state of its editors with POST (the inbox); a project that is fine again is forgotten."""
	from smk.session import home, locking

	path = os.path.join(home.STATE, TOLD)
	saved = locking.read_json(path, {})
	told = saved.get("editors") if isinstance(saved, dict) else None
	told = told if isinstance(told, dict) else {}
	now = {}
	for key, names in result["editors"].items():
		if told.get(key) != names:
			try:
				post("dashboard", editor_text(key, names), quiet=True, project_id=key)
			except (OSError, KitError):
				continue	# told at the next check
		now[key] = names
	if now != told:
		os.makedirs(home.STATE, exist_ok=True)
		locking.write_json(path, {"editors": now})


def exclude_check():
	"""`exclude-check`: print what is open; return 1 when something is or could not be checked, else 0."""
	result = check()
	for line in lines(result):
		print(line)
	for line in result["unknown"]:
		print("Not checked: " + line)
	command = command_text(result)
	if command:
		print("Run: " + command)
	for key, names in result["editors"].items():
		print(editor_text(key, names))
	if system_open(result) or result["editors"]:
		print(WHY)
		return 1
	if result["unknown"]:
		return 1
	print(".smk: nothing open in %d folder(s)." % len(result["folders"]))
	return 0
