"""Registry of further project folders: route work to registered folders while retaining one local coordination home."""
import configparser
import html
import os
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit
from smk.base.errors import KitError


def canonical(path):
	"""Resolve aliases, including links through existing parent folders."""
	return os.path.normcase(os.path.realpath(os.path.expanduser(path)))


def inside(path, root):
	"""Compare complete path components, including on different Windows volumes."""
	try:
		return os.path.commonpath((path, root)) == root
	except ValueError:
		return False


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


def _remote_name(project):
	"""Read local Git metadata for origin or the first remote that yields a label."""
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
	except (OSError, ValueError, configparser.Error):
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
		self.rows = {"home": {"folder": canonical(home), "name": configured_project_name(config) or os.path.basename(home)}}
		for key, entry in config["projects"].items():
			if not re.fullmatch("[a-z][a-z0-9_-]{0,47}", key) or key in ("home", "all"):
				raise ValueError("invalid or reserved project key: " + key)
			if not isinstance(entry, dict) or not isinstance(entry.get("folder"), str) or not entry["folder"]:
				raise ValueError("project needs a folder: " + key)
			root = canonical(os.path.join(home, os.path.expanduser(entry["folder"])))
			if any(inside(root, r["folder"]) or inside(r["folder"], root) for r in self.rows.values()):
				raise ValueError("overlapping project folders: " + key)
			if any(inside(p, root) for p in (canonical(state), self.rag)):
				raise ValueError("shared state and indexes must stay outside project " + key)
			for field in ("name", "handover", "hard_rules", "brief_template", "docs", "tools"):
				if field in entry and (not isinstance(entry[field], str) or not entry[field].strip()):
					raise ValueError("expected nonempty text for " + field)
			if entry.get("git", "read-only") not in ("read-only", "deny"):
				raise ValueError("expected read-only or deny for git: " + key)
			for field in ("rules", "protected_files", "master_only_commands", "allowed_commands", "pitfalls"):
				values = entry.get(field, [])
				if not isinstance(values, list) or not all(isinstance(v, str) and v for v in values):
					raise ValueError("expected a list of strings for " + field)
				if field.endswith("commands"):
					for pattern in values:
						re.compile(pattern)
			self.rows[key] = dict(entry, folder=root, name=entry.get("name") or key)
		self.selected = os.environ.get("SESSION_MASTER_PROJECT_ID")
		self.require(self.selected or "home")

	def require(self, key):
		"""Reject unknown selectors before deriving any paths."""
		if not isinstance(key, str) or key not in self.rows:
			raise ValueError("unknown project: " + str(key))
		return key

	def of(self, path):
		"""Return the owner of a touched path, independent of the selected task."""
		path = canonical(path)
		return next((k for k, row in self.rows.items() if inside(path, row["folder"])), None)

	def current(self):
		"""Explicit job context wins over the working directory for new records."""
		return self.selected or self.of(os.getcwd()) or "home"

	def folder(self, key):
		"""Resolve a key without interpreting it as a path."""
		return self.rows[self.require(key)]["folder"]

	def index(self, key):
		"""Keep the original home databases and give each other key a separate directory."""
		if self.require(key) == "home":
			return self.rag
		path = os.path.join(self.rag, "projects", key)
		if canonical(path) != os.path.normcase(path):
			raise ValueError("project index directory cannot be a link")
		return path

	def search_config(self, key):
		"""Use local defaults with per-project overrides, never the code folder's config."""
		cfg = dict(self.config)
		for field in ("code_search", "doc_search"):
			cfg[field] = dict(cfg.get(field) or {}, **self.rows[key].get(field, {}))
		return cfg

	def own_file(self, key, field):
		"""Absolute path of the file FIELD (`hard_rules`, `brief_template`) of an added project, or None when the home file applies."""
		row = self.rows[self.require(key)]
		if key == "home" or not row.get(field):
			return None
		return os.path.join(row["folder"], os.path.expanduser(row[field]))

	def place(self, key, field):
		"""Absolute `docs` or `tools` folder of KEY: the configured folder, else the folder of that name in its root."""
		row = self.rows[self.require(key)]
		return os.path.join(row["folder"], os.path.expanduser(row.get(field) or field))

	def instructions(self, key):
		"""Name the target, its written rules, docs and tools, and the shared kit in an agent prompt."""
		row = self.rows[key]
		root = row["folder"]
		files = [os.path.join(root, p) for p in row.get("rules", ["AGENTS.md"])]
		return ("Project %s. Work in %s. Use the shared kit at %s only.\n" %
		        (key, root, os.path.join(self.folder("home"), "session-master-kit"))
		        + "".join("Read %s before starting.\n" % p for p in files)
		        + "Docs: %s. Tools: %s. Use these, never the docs, tools or files of another project.\n" % (
			        self.place(key, "docs"), self.place(key, "tools"))
		        + "Git policy: %s.\n" % row.get("git", "read-only"))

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
			if key not in self.rows:
				raise KitError("unknown project: " + key)
			self.selected = key
		print("[%s]" % self.current(), flush=True)

	def handovers(self, home_file):
		"""Read bounded summaries only, without creating anything in a code folder."""
		out = []
		for key, row in self.rows.items():
			path = os.path.join(row["folder"], row.get("handover", home_file if key == "home" else "docs/handover.md"))
			try:
				with open(path, encoding="utf-8", errors="replace") as stream:
					out.append("[%s] %s\n%s" % (key, path, stream.read(5000)))
			except OSError:
				out.append("[%s] Handover unavailable at %s" % (key, path))
		return "\n".join(out)
