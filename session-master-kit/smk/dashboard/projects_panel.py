"""Dashboard panel "Projects": every configured project with its folder, the date of its last git commit and its `git` setting, and the
write that switches that one value of the settings file between "commit" and "read-only"."""
import copy
import hashlib
import os
import stat
import subprocess
import sys
import threading
import time

from smk.base import platform_compat as PC
from smk.base.errors import KitError
from smk.dashboard import api_core
from smk.dashboard import shared
from smk.project import config as config_mod
from smk.project import names, registry, settings

GIT_SECONDS = 10	# one read of the last commit
FIRST_WAIT = 0.3	# a panel read waits this long for folders that were never read, then shows "reading"
LOCK_WAIT = 5	# seconds a write waits for another one
TTL = 60	# a date is read again after this many seconds; the old one is shown meanwhile
_CACHE = {}	# folder -> (status, date, monotonic time of the read, commit, GitHub name)
_READING = {}	# folder -> thread that reads it now
_LOCK = threading.Lock()
_SIZES = {}	# folder -> (commit, earliest next scan, bytes)
_SCANNING = {}
_SCAN = threading.Lock()


def _measure(folder, commit):
	"""One walk at a time, in a low-priority process so the server keeps its own priority."""
	size = None
	try:
		script = os.path.join(os.path.dirname(__file__), "repository_size.py")
		with _SCAN:
			size = int(subprocess.check_output([sys.executable, "-I", "-B", script, os.path.realpath(folder)],
			                                   stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=900, **PC.low_priority_kwargs()))
	except (OSError, subprocess.SubprocessError, ValueError):
		pass
	finally:
		with _LOCK:
			_SIZES[folder] = commit, time.monotonic() + 3600, size
			del _SCANNING[folder]


def _size(folder, commit):
	"""Start a scan on first view or a changed commit, at most once per hour."""
	with _LOCK:
		last, until, size = _SIZES.get(folder, (None, 0, None))
		if folder not in _SCANNING and time.monotonic() >= until and (size is None or last != commit):
			worker = _SCANNING[folder] = threading.Thread(target=_measure, args=(folder, commit), daemon=True)
			worker.start()
		return size


def read_repository(folder):
	"""(status, date) of the repository whose top is FOLDER: "ok" with the date of the last commit, "no repository", "no commits" or
	"not readable". Reads only."""
	try:
		os.stat(os.path.join(folder, ".git"))
	except (FileNotFoundError, NotADirectoryError):
		return "no repository", ""
	except OSError:
		return "not readable", ""
	from smk.session import git_commit	# here: it needs the loaded kit, the panel loads without it
	git = git_commit.git_program()
	if not git:
		return "not readable", ""
	env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
	env.update(LC_ALL="C", GIT_OPTIONAL_LOCKS="0")
	try:
		done = git_commit.git(("-c", "log.showSignature=false", "log", "-1", "--format=%cI %H"), folder, GIT_SECONDS, git, env=env, stdin=subprocess.DEVNULL,
		                      **PC.detach_kwargs())
	except (OSError, subprocess.TimeoutExpired):
		return "not readable", ""
	date = done.stdout.decode("utf-8", "replace").strip()
	if done.returncode == 0 and date:
		return "ok", date
	if b"does not have any commits yet" in done.stderr:
		return "no commits", ""
	if b"not a git repository" in done.stderr:
		return "no repository", ""
	return "not readable", ""


def _refresh(folder):
	"""Read FOLDER into the cache."""
	status, date, commit, name = "not readable", "", "", None
	try:
		status, line = read_repository(folder)
		date, _, commit = line.partition(" ")
		if status != "no repository":
			name = registry.github_repository(folder)
	finally:
		with _LOCK:
			_CACHE[folder] = status, date, time.monotonic(), commit, name
			del _READING[folder]


def last_commit(folder, deadline):
	"""(status, date) from the cache; an old or missing entry is read in the background. Only a folder without an entry is waited for,
	until DEADLINE."""
	with _LOCK:
		known, worker = _CACHE.get(folder), _READING.get(folder)
		if worker is None and (known is None or time.monotonic() - known[2] >= TTL):
			worker = _READING[folder] = threading.Thread(target=_refresh, args=(folder,), daemon=True)
			worker.start()
	if known is None and worker:
		worker.join(max(0, deadline - time.monotonic()))
		known = _CACHE.get(folder)
	return known[:2] if known else ("reading", "")


def _files():
	"""{path: (bytes, parsed object)} of the settings files that exist, in load order. As config.load_config, a broken file of the older
	location counts as absent; a broken file of the kit folder is refused by name."""
	found = {}
	for path in config_mod.config_paths(shared.M.PROJECT, shared.KIT_DIR):
		try:
			with open(path, "rb") as stream:
				raw = stream.read()
			data = config_mod.json5_loads(raw.decode("utf-8-sig"))
			if not isinstance(data, dict):
				raise ValueError("not an object")
		except Exception as ex:	# whatever load_config skips
			if os.path.basename(os.path.dirname(path)) == config_mod.default_project_dir():
				continue
			raise api_core.ApiError(422, "unprocessable", "The settings file %s is not readable (%s). Nothing was changed." % (path, str(ex)[:120]))
		found[path] = raw, data
	return found


def _merged(files):
	"""The configuration that FILES give together."""
	merged = {}
	for _raw, data in files.values():
		merged.update(data)
	return merged


def _target(files, key):
	"""The settings file that decides the `git` value of project KEY: the last one with the field, else the last one; None without files."""
	field = "git" if key == "home" else "repos" if key.startswith("home/") else "projects"
	return next((p for p in reversed(files) if field in files[p][1]), next(reversed(files), None))


def _entries(config):
	"""[(key, name, folder or "", entry)] of the home and every configured project."""
	home = shared.M.PROJECT
	rows = [("home", shared.P.configured_project_name(config) or os.path.basename(home), home, config)]
	projects = config.get("projects")
	for key, entry in (projects.items() if isinstance(projects, dict) else ()):
		if not isinstance(entry, dict):
			continue
		folder = entry.get("folder")
		folder = os.path.normpath(os.path.join(home, os.path.expanduser(folder))) if isinstance(folder, str) and folder else ""
		rows.append((key, entry.get("name") or key, folder, entry))
	# A slash cannot occur in a project key. Keep each row unique even for repeated folder names.
	for key, name, folder, entry in rows:
		yield key, name, folder, entry
		repos = entry.get("repos")
		if folder and isinstance(repos, list):
			for i, repo in enumerate(repos):
				try:
					path = registry.repository_path(home, repo)
					yield "%s/%d" % (key, i), "%s · %s" % (name, os.path.basename(path)), path, repo
				except KitError as error:
					yield "%s/%d" % (key, i), "%s · %s" % (name, error), "", {}


def _policy(key, entry):
	"""The `git` setting as it is in force: "read-only" (also for none and a wrong value), "deny" or "commit"."""
	return settings.checked("git", entry.get("git"), "" if key == "home" else "projects.%s." % key)


def panel(_snap, _args):
	"""One row per repository, the project's own first."""
	from smk.session import git_commit
	files = _files()
	rows, deadline = [], time.monotonic() + FIRST_WAIT
	for key, name, folder, entry in _entries(_merged(files)):
		status, date = last_commit(folder, deadline) if folder else ("no repository", "")
		known = _CACHE.get(folder)
		archived = bool(known and git_commit.archived(known[4]))
		size = _size(folder, known[3]) if known and status != "no repository" else None
		path = _target(files, key)
		rows.append({"key": key, "name": name, "path": folder, "status": status, "date": date, "git": _policy(key, entry),
		             "archived": archived, "size": size,
		             "stamp": hashlib.sha256(files[path][0]).hexdigest() if path else ""})
	return {"rows": rows}


def _span(text, key):
	"""(start, end) of the last field KEY of a JSON5 object or item KEY of an array."""
	offset = int(text.startswith("\ufeff"))
	parser = config_mod._Json5Parser(text)
	parser.ws()
	array = parser.s[parser.i] == "["
	parser.i += 1
	index = 0
	span = None
	while True:
		parser.ws()
		if parser.s[parser.i] in "}]":
			return span
		if array:
			found, index = index, index + 1
		else:
			found = parser.key()
			parser.ws()
			parser.i += 1	# the colon
			parser.ws()
		start = parser.i
		parser.value()
		if found == key:
			span = start + offset, parser.i + offset
		parser.ws()
		if parser.s[parser.i] == ",":
			parser.i += 1


def _fields(key):
	"""Path to a panel row in the settings file."""
	project, _, index = key.partition("/")
	fields = [] if project == "home" else ["projects", project]
	return fields + (["repos", int(index)] if index else [])


def with_git(text, key, value):
	"""TEXT (a settings file) with the `git` setting of project KEY set to VALUE; every other character stays."""
	start, end = 0, len(text)
	for field in _fields(key):
		first, last = _span(text[start:end], field)
		start, end = start + first, start + last
	return text[:start] + names._set_field(text[start:end], "git", value) + text[end:]


def _settings_lock():
	"""Serialize dashboard edits to project configuration files."""
	return shared.PC.state_files().locked(os.path.join(shared.M.STATE, "git-setting"), LOCK_WAIT)


def _save_config(path, raw, changed, expected):
	"""Replace a project settings file atomically after checking the edit and the old file."""
	if config_mod.json5_loads(changed.lstrip("\ufeff")) != expected:
		raise api_core.ApiError(422, "unprocessable", "Not saved: this value cannot be changed alone. Edit %s by hand." % path)
	if not os.stat(path).st_mode & stat.S_IWUSR:	# the rename would replace it all the same
		raise api_core.ApiError(422, "unprocessable", "Not saved: %s is read-only." % path)
	mode = PC.mode_bits(os.stat(path))

	def replace(tmp, dest):
		"""Replace the file only while it is what was read; keep its permission bits."""
		if os.path.islink(dest):
			raise api_core.ApiError(409, "conflict", "The settings file became a link. Reload and try again.")
		with open(dest, "rb") as stream:
			if stream.read() != raw:
				raise api_core.ApiError(409, "conflict", "The settings file changed. Reload and try again.")
		PC.apply_mode(tmp, mode)
		PC.replace_atomic(tmp, dest)

	shared.PC.state_files().write_file(path, changed, replace=replace)


def _save(path, raw, data, key, value):
	"""Write VALUE into the git setting of project KEY."""
	expected = copy.deepcopy(data)
	entry = expected
	for field in _fields(key):
		entry = entry[field]
	entry["git"] = value
	_save_config(path, raw, with_git(raw.decode("utf-8"), key, value), expected)


def post_git_setting(ctx, body, handler=None):
	"""Switch the `git` setting of one project between "commit" and "read-only"."""
	api_core._require_server(ctx, handler, body)
	from smk.session import git_gate	# here: the import builds the session modules, which the panel reads do not need
	if any(os.environ.get(k) for k in git_gate.AGENT_ENV):
		raise api_core.ApiError(403, "forbidden", "a dashboard that an agent started cannot change the git setting")
	if set(body) != {"server_id", "project", "commit", "stamp"} or type(body["commit"]) is not bool or not isinstance(body["project"], str):
		raise api_core.ApiError(400, "bad_request", "expected server_id, project, commit (true or false) and stamp")
	key = body["project"]
	state_files = shared.PC.state_files()
	try:
		with _settings_lock():
			files = _files()
			folder, entry = next(((f, e) for k, _name, f, e in _entries(_merged(files)) if k == key and f), (None, None))
			if entry is None:
				raise api_core.ApiError(404, "not_found", "no project with a folder: " + key)
			path = _target(files, key)
			if path is None or os.path.islink(path):
				raise api_core.ApiError(422, "unprocessable", "Not saved: there is no settings file of its own to change.")
			raw, data = files[path]
			if body["stamp"] != hashlib.sha256(raw).hexdigest():
				raise api_core.ApiError(409, "conflict", "The settings file changed. Reload and try again.")
			if _policy(key, entry) == "deny":
				raise api_core.ApiError(422, "unprocessable", 'The setting is "deny"; change it in the settings file.')
			from smk.session import git_commit
			if git_commit.archived(registry.github_repository(folder), wait=True):
				raise api_core.ApiError(422, "unprocessable", "This repository is archived on GitHub.")
			value = "commit" if body["commit"] else "read-only"
			_save(path, raw, data, key, value)
	except state_files.LockTimeout:
		raise api_core.ApiError(503, "busy", "Not saved. The settings are busy. Try again shortly.")
	except OSError as ex:
		raise api_core.ApiError(500, "not_saved", "Not saved: " + (ex.strerror or type(ex).__name__))
	return 200, {"message": "Saved: %s %s" % (key, value), "rows": panel(None, None)["rows"]}	# the page shows them at once, with their new stamps
