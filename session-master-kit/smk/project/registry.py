"""Registry of further project folders: route work to registered folders while retaining one local coordination home."""
import configparser
import contextlib
import html
import json
import os
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit
from smk.base import platform_compat as PC
from smk.base.errors import KitError, UnknownProject
from smk.project import folders, names, settings



_LONGEST_PATH = 32767	# characters (Windows; the other systems take less)


def real(path):
	"""os.path.realpath() for a word that may be no path at all. No system call takes a longer path than _LONGEST_PATH, so only the
	beginning of such a word is resolved: with many thousand names the whole word would take seconds."""
	return os.path.realpath(path if len(path) <= _LONGEST_PATH else os.path.normpath(path)[:_LONGEST_PATH])


def canonical(path):
	"""Resolve aliases, including links through existing parent folders."""
	return os.path.normcase(real(os.path.expanduser(path)))


def repository_path(home, entry):
	"""Resolve one extra repository without registering it as a project."""
	path = entry.get("path") if isinstance(entry, dict) else None
	if not isinstance(path, str) or not path.strip() or "\0" in path:
		raise KitError("each entry in repos needs a path")
	if path.startswith("$"):
		match = re.match(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))(?=$|[/\\])", path)
		if not match:
			raise KitError("expected $NAME or $NAME/folder at the start of a repository path")
		name = match[1] or match[2]
		if not os.environ.get(name):
			raise KitError("repository path: environment variable $%s is not set or empty" % name)
		path = os.environ[name] + path[match.end():]
	expanded = os.path.expanduser(path)
	if path.startswith("~") and expanded == path:
		raise KitError("cannot expand ~ in repository path")
	return os.path.realpath(os.path.join(home, expanded))


def inside(path, root):
	"""Compare complete path components, including on different Windows volumes."""
	return PC.common_root(path, root)


def holder(path, folders):
	"""Key of the nearest folder in FOLDERS (key -> canonical path) that PATH is or lies in, else None, however the path is spelled (see Places)."""
	return Places(folders).holder(path)


def respelled(path, root):
	"""The absolute PATH written with ROOT as given when a folder above it is ROOT on the disk (a link, another letter case), else PATH."""
	head, tail = path, []
	while True:
		with contextlib.suppress(OSError):
			if os.path.samefile(head, root):
				return os.path.join(root, *tail[::-1])
		parent = os.path.dirname(head)
		if parent == head:
			return path
		tail.append(os.path.basename(head))
		head = parent


def moved(folders):
	"""True when a path of FOLDERS (path as configured -> its canonical path at that time) leads to another folder now: a link was changed."""
	return any(canonical(path) != folder for path, folder in folders.items())


class Places:
	"""Paths (key -> canonical path) that are recognised by their text and by their place on the disk, so also under another spelling
	(letter case on a case-insensitive disk, a second mount point)."""

	def __init__(self, paths):
		"""Look at the disk once for each of PATHS."""
		self.keys = {place: key for key, path in paths.items() for place in (path, _place(*_disk_place(path)))}
		self.depth = max((path.count(os.sep) for path in paths.values()), default=0)	# no path has more names than this

	def at(self, path):
		"""Key of the path that the canonical PATH is, else None."""
		key = self.keys.get(path)
		return self.keys.get(_place(*_disk_place(path))) if key is None else key

	def holder(self, path):
		"""Key of the nearest path that PATH is or lies in, else None. Reads the disk once for each name of PATH."""
		path = canonical(path)
		while True:
			path, number, names = _disk_place(path)
			for end in range(min(len(names), self.depth), -1, -1):	# the missing folders below PATH, then PATH itself
				for place in (os.path.join(path, *names[:end]), _place(path, number, names[:end])):
					if place in self.keys:
						return self.keys[place]
			parent = os.path.dirname(path)
			if parent == path:
				return None
			path = parent


def _disk_place(path):
	"""Where PATH is on the disk: PATH or its nearest existing parent, the device and file number of that folder, and the names below it.
	A file system without file numbers is passed over like a missing folder."""
	names = []
	while True:
		try:
			info = os.stat(path)
		except OSError:
			info = None
		parent = os.path.dirname(path)
		if info and info.st_ino or parent == path:
			return path, (info.st_dev, info.st_ino) if info and info.st_ino else (PC.path_key(path),), names[::-1]
		names.append(os.path.basename(path))
		path = parent


def _place(_folder, number, names):
	"""The answer of _disk_place() as one value that is the same for every spelling of the path."""
	return (*number, *map(PC.path_key, names))


def configured_project_name(config):
	"""Return the home name when it can also serve as a task or question label."""
	value = config.get("project_name")
	if isinstance(value, str):
		name = value.strip()
		if 0 < len(name) <= 120 and len(name.splitlines()) == 1 and "\0" not in value:
			return name
	return None


def _slug_name(slug):
	"""Turn a repository or folder slug into a readable label."""
	words = re.sub(r"[\W_]+", " ", slug).strip()
	return configured_project_name({"project_name": words.title()})


def _readme_name(project):
	"""Clean the first Markdown heading, skipping fenced code and badge markup."""
	try:
		text = (project / "README.md").read_text(encoding="utf-8-sig")
	except (OSError, ValueError):
		return None
	previous, fence = "", ""
	for line in re.sub(r"<!--.*?-->", "", text, flags=re.S).splitlines():
		marker = re.match(r" {0,3}(`{3,}|~{3,})", line)
		if marker:
			run = marker[1]
			if not fence:
				fence = run
			elif run.startswith(fence) and not line[marker.end():].strip():
				fence = ""
			previous = ""
			continue
		if fence:
			continue
		atx = re.match(r" {0,3}#{1,6}(?:[ \t]+(.*)|$)", line)
		if atx:
			heading = re.sub(r"[ \t]+#+[ \t]*$", "", atx[1] or "")
			break
		if previous and re.fullmatch(r" {0,3}(?:=+|-+)[ \t]*", line):
			heading = previous
			break
		previous = line.strip() if not line.startswith(("    ", "\t")) else ""
	else:
		return None
	target = r"(?:\((?:[^()]|\([^()]*\))*\)|\[[^\]]*\])"
	badge = r"!\[[^\]]*\](?:" + target + r")?"
	heading = re.sub(r"\[\s*" + badge + r"\s*\](?:" + target + r")?|" + badge, " ", heading)
	heading = re.sub(r"\[([^\]]+)\]" + target, r"\1", heading)
	heading = html.unescape(re.sub(r"</?[A-Za-z][^>]*>", "", heading))
	heading = re.sub(r"(\*\*|__|\*|_|~~|`)(\S(?:.*?\S)?)\1", r"\2", heading)
	heading = re.sub(r"^[^\w(]+|[^\w)#+]+$", "", " ".join(heading.split())).strip("_ ")
	if heading.islower() and re.fullmatch(r"\w+(?:[-._]\w+)+", heading):
		return _slug_name(heading)
	if any(ch.isalnum() for ch in heading):
		return configured_project_name({"project_name": heading})
	return None


def _git_config(project):
	"""Read the local Git configuration, including a worktree's common directory."""
	git_dir = project / ".git"
	try:
		if git_dir.is_file():
			line = git_dir.read_text(encoding="utf-8").strip()
			if not line.startswith("gitdir:"):
				return None
			git_dir = project / line[7:].strip()
		common = git_dir / "commondir"
		if common.is_file():
			git_dir = git_dir / common.read_text(encoding="utf-8").strip()
		config = configparser.ConfigParser(interpolation=None, strict=False, delimiters=("=",),
		                                   allow_no_value=True, inline_comment_prefixes=("#", ";"))
		config.read(git_dir / "config", encoding="utf-8")
		return config
	except (OSError, ValueError, configparser.Error):
		return None


def github_repository(folder):
	"""GitHub owner/name from the push address of main's remote, defaulting to origin."""
	config = _git_config(Path(folder))
	if not config:
		return None
	remote = config.get('branch "main"', "remote", fallback=None) or "origin"
	section = 'remote "%s"' % remote.strip('"')
	url = config.get(section, "pushurl", fallback=None) or config.get(section, "url", fallback=None) or ""
	match = re.fullmatch(r"(?:git@github\.com:|(?:https?://(?:[^/@?#\s]+@)?|(?:git|ssh)://(?:git@)?)github\.com(?::\d+)?/)"
	                     r"([a-z0-9][a-z0-9-]*/[a-z0-9_.-]+?)(?:\.git)?/?", url.strip('"'), re.I | re.ASCII)
	return match[1] if match and match[1].split("/")[1] not in (".", "..") else None


def _remote_name(project):
	"""Read local Git metadata for origin or the first remote that yields a label."""
	config = _git_config(project)
	if not config:
		return None
	sections = sorted(config.sections(), key=lambda section: section.lower() != 'remote "origin"')
	for section in sections:
		if not re.fullmatch(r'remote\s+".+"', section, re.I):
			continue
		url = (config.get(section, "url", fallback="") or "").strip().strip('"')
		try:
			path = urlsplit(url).path if "://" in url else url.replace("\\", "/").rsplit(":", 1)[-1]
		except ValueError:
			continue
		slug = unquote(path.rstrip("/").rsplit("/", 1)[-1])
		name = _slug_name(re.sub(r"\.git$", "", slug, flags=re.I))
		if name:
			return name
	return None


def guess_project_name(project):
	"""Prefer the README heading, then a Git remote, then the folder slug."""
	folder = Path(project)
	return _readme_name(folder) or _remote_name(folder) or _slug_name(folder.name)


class Registry:
	"""Validated local configuration. Keys never come from folder names or task text."""

	def __init__(self, home, state, config, rag=None):
		"""Keep home paths stable and reject ambiguous or overlapping registrations."""
		if not isinstance(config["projects"], dict):
			raise ValueError("projects must map keys to folders and settings")
		self.config = config
		self.state = state
		self.rag = canonical(rag or os.path.join(state, "rag"))
		self.explicit_rag = bool(rag)	# named by the environment: it holds every index
		self.rows = {"home": {"folder": canonical(home), "name": configured_project_name(config) or os.path.basename(home)}}
		self.configured = {home: self.rows["home"]["folder"]}	# for moved(): the folders are resolved here only
		folders.check_places(home, config.get("folders"), "folders")
		for key, entry in config["projects"].items():
			if names.name_only(entry):
				continue
			if not re.fullmatch("[a-z][a-z0-9_-]{0,47}", key) or key in ("home", "all"):
				raise ValueError("invalid or reserved project key: " + key)
			if not isinstance(entry, dict) or not isinstance(entry.get("folder"), str) or not entry["folder"]:
				raise ValueError("project needs a folder: " + key)
			path = os.path.join(home, os.path.expanduser(entry["folder"]))
			root = self.configured[path] = canonical(path)
			if holder(root, {k: r["folder"] for k, r in self.rows.items()}) or any(holder(r["folder"], {key: root}) for r in self.rows.values()):
				raise ValueError("overlapping project folders: " + key)
			if any(inside(p, root) for p in (canonical(state), self.rag)):
				raise ValueError("shared state and indexes must stay outside project " + key)
			for field in ("name", "handover", "hard_rules", "hard_rules_areas", "brief_template", "docs", "tools"):
				if field in entry and (not isinstance(entry[field], str) or not entry[field].strip()):
					raise ValueError("expected nonempty text for " + field)
			settings.checked("git", entry.get("git"), "projects.%s." % key)	# names a wrong value
			for field in ("rules", "allowed_commands", "write_folders"):
				values = entry.get(field, [])
				if not isinstance(values, list) or not all(isinstance(v, str) and v for v in values):
					raise ValueError("expected a list of strings for " + field)
				if field.endswith("commands"):
					for pattern in values:
						re.compile(pattern)
			folders.check_places(root, entry.get("folders"), "projects.%s.folders" % key)
			self.rows[key] = dict(settings.usable(key, entry), folder=root, name=entry.get("name") or key)
		self.selected = os.environ.get("SESSION_MASTER_PROJECT_ID")
		listed = names.of(config, self.rows["home"]["folder"]) if self.selected else None
		if listed and listed.find(self.selected):
			self.selected = listed.key(self.selected)
		self.require(self.selected or "home")

	def require(self, key):
		"""Reject unknown selectors before deriving any paths."""
		if not isinstance(key, str) or key not in self.rows:
			raise UnknownProject("unknown project: " + str(key))
		return key

	def of(self, path):
		"""Return the owner of a touched path, independent of the selected task."""
		path = canonical(path)
		return next((k for k, row in self.rows.items() if inside(path, row["folder"])), None)

	def places(self):
		"""The registered folders, to look up many paths in one go."""
		return Places({k: row["folder"] for k, row in self.rows.items()})

	def on_disk(self, path):
		"""of() that also knows a registered folder under another spelling of its path (see Places)."""
		return self.places().holder(path)

	def owner(self, path):
		"""of() that also knows the registered working copies (copies.json of the shared state): one belongs to the project of its source."""
		place = canonical(path)
		try:
			with open(os.path.join(self.state, "copies.json"), encoding="utf-8") as stream:
				copies = [e for e in json.load(stream).values() if isinstance(e, dict) and isinstance(e.get("path"), str) and isinstance(e.get("source"), str)]
		except (OSError, ValueError, AttributeError):
			copies = []
		return next((self.of(e["source"]) for e in copies if inside(place, canonical(e["path"]))), None) or self.of(path)

	def current(self):
		"""Explicit job context wins over the working directory for new records."""
		return self.selected or self.of(os.getcwd()) or "home"

	def folder(self, key):
		"""Resolve a key without interpreting it as a path."""
		return self.rows[self.require(key)]["folder"]

	def index(self, key):
		"""Give each key the database folder of its own project. The shared index folder (home: itself, else projects/KEY) is used when
		the environment names it or the project's folder cannot be used."""
		path = self.rag
		if self.require(key) != "home":
			path = os.path.join(self.rag, "projects", key)
			if canonical(path) != os.path.normcase(path):
				raise ValueError("project index directory cannot be a link")
		decide = folders.shared_database_folder if key == "home" else folders.database_folder	# an added project keeps its own
		return path if self.explicit_rag else decide(self.rows[key]["folder"], path)

	def search_config(self, key):
		"""Configuration for the search tools in project KEY: `code_search` and `doc_search` of an added project come from its own entry
		only (the folder lists of the home name folders of the home), never from the code folder's config."""
		return dict(self.config, **{field: dict((self.config.get(field) if key == "home" else settings.own(field, key, self.rows[key])) or {})
		                            for field in ("code_search", "doc_search")})

	def own_file(self, key, field):
		"""Absolute path of the file FIELD (`hard_rules`, `brief_template`) of an added project, or None when it has no own one."""
		row = self.rows[self.require(key)]
		if key == "home" or not row.get(field):
			return None
		return os.path.join(row["folder"], os.path.expanduser(row[field]))

	def place(self, key, field):
		"""Absolute `docs` or `tools` folder of KEY: the configured folder, else the folder of that name in its root."""
		row = self.rows[self.require(key)]
		return os.path.join(row["folder"], os.path.expanduser(row.get(field) or field))

	def instructions(self, key, copy=None):
		"""Name the target, its written rules, docs and tools, and the shared kit in an agent prompt; with COPY, a working copy of the
		project, the folders and files in it."""
		row = self.rows[key]
		root = copy or row["folder"]
		docs, tools = (os.path.join(root, os.path.relpath(p, row["folder"])) if inside(p, row["folder"]) else p
		               for p in (self.place(key, "docs"), self.place(key, "tools")))
		files = [os.path.join(root, p) for p in row.get("rules", ["AGENTS.md"])]
		return ("Project %s. Work in %s. Use the shared kit at %s only.\n" %
		        (key, root, os.path.join(self.folder("home"), "session-master-kit"))
		        + "".join("Read %s before starting.\n" % p for p in files)
		        + "Docs: %s. Tools: %s. Use these, never the docs, tools or files of another project.\n" % (docs, tools)
		        + "Git policy: %s.\n" % ("deny" if row.get("git") == "deny" else "read-only"))	# "commit" is for the master

	def search_cli(self, script, argv):
		"""Select before loading tool defaults. Fan out in isolated processes for all."""
		import subprocess
		import sys
		flags = argv[:argv.index("--")] if "--" in argv else argv
		if "--project" in flags:
			pos = flags.index("--project")
			if pos + 1 >= len(flags):
				raise KitError("expected --project KEY or --project all")
			key = flags[pos + 1]
			del argv[pos:pos + 2]
			if key == "all":
				codes = [subprocess.call([sys.executable, "-I", script, *argv[1:]],
				                         env=dict(os.environ, SESSION_MASTER_PROJECT_ID=k)) for k in self.rows]
				raise KitError(code=2 if any(c not in (0, 1) for c in codes) else int(0 not in codes))
			listed = names.of(self.config, self.rows["home"]["folder"])
			if listed and listed.find(key):
				key = listed.key(key)
			if key not in self.rows:
				raise KitError("unknown project: " + key + ("; known: " + ", ".join(listed.known()) if listed else ""))
			self.selected = key
		print("[%s]" % self.current(), flush=True)

	def handovers(self, home_file, own="home", loaded=()):
		"""Read the bounded summary of project OWN, without creating anything in a code folder. The home project also gets one line per
		added project; an added project gets nothing about the others. A handover whose real path is in LOADED
		is in the session already: only its path is printed."""
		out = []
		for key, row in self.rows.items():
			if own not in ("home", key):
				continue
			path = os.path.join(row["folder"], row.get("handover", home_file if key == "home" else "docs/handover.md"))
			if key != own:
				out.append("[%s] %s: handover %s (read it when you work on this project)" % (key, row["name"], path))
				continue
			if os.path.realpath(path) in loaded:
				out.append("[%s] %s (loaded through the instruction file)" % (key, path))
				continue
			try:
				with open(path, encoding="utf-8", errors="replace") as stream:
					out.append("[%s] %s\n%s" % (key, path, stream.read(5000)))
			except OSError:
				out.append("[%s] Handover unavailable at %s" % (key, path))
		return "\n".join(out)
