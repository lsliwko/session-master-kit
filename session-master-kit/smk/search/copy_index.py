"""Search index of a working copy outside the project: SESSION_MASTER_SEARCH_COPY=DIR.

With the variable set, code-search.py and doc-search.py index and search DIR instead of the project. The index files are
DIR/.state/search/{code,docs}.sqlite (copies and merges skip `.state`). The first query takes the project's index over (a copy
of the whole tree: the database file; a prefix copy: the rows of the files that exist in the copy); the normal incremental index
then re-reads only files whose content differs (size and sha256, not the timestamp), adds new files and drops deleted ones. The
project's index is opened read-only and never written.

SESSION_MASTER_SEARCH_PREFIX=P: the copy holds the project folder P (paths in the copy index are relative to the copy, filters and
settings still apply to P/<path>). The values are kept in DIR/.state/search/copy.json; a different prefix later starts the copy
index again. The project is that of `--project`, else of the registered copy, else the one whose files the copy holds; a copy
that matches none is refused.
"""
import fnmatch
import json
import os
import sqlite3
from contextlib import closing
from urllib.request import pathname2url

from smk.base import platform_compat
from smk.base.errors import KitError
from smk.readers.base import module_receiver
from smk.search import catalog

COPY_ENV = "SESSION_MASTER_SEARCH_COPY"
PREFIX_ENV = "SESSION_MASTER_SEARCH_PREFIX"
STATE = os.path.join(".state", "search")
MIN_SHARE = 0.25	# of the copy's files, to be taken as made from a project
SKIP_DIRS = frozenset((".git", ".state", ".smk", ".gradle", ".idea", "node_modules", "__pycache__", "build", "target", "out", "dist"))
KEEP = {"code": ("config", "config_file", "parser_sig"), "docs": ("config", "parser_sig", "globs")}
SEED = {
	"code": (
		"insert into files(path,mtime,kind,stamp) select s.new,f.mtime,f.kind,f.stamp from m.files f join seedmap s on s.old=f.path",
		"insert into sym select f.id,s.new,f.module,f.line,f.kind,f.name,f.owner,f.sig,f.doc from m.sym f join seedmap s on s.old=f.path",
		"insert into fts(rowid,name,owner,sig,doc) select f.rowid,f.name,f.owner,f.sig,f.doc from main.sym y join m.fts f on f.rowid=y.id",
		"insert into cls select f.sym,f.name,s.new,f.super,f.ifaces from m.cls f join seedmap s on s.old=f.path",
		# a receiver given from the top folder begins with "@/" (see readers.base.module_receiver): the top of the copy is the folder P
		"insert into ref(kind,name,caller,path,line,sites) select f.kind,f.name,f.caller,s.new,f.line,replace(f.sites,:lead,'@/') "
		"from m.ref f join seedmap s on s.old=f.path",
		"insert into dent select f.id,s.new,f.module,f.line,f.dkind,f.ctype,f.name,f.owner,f.sig from m.dent f join seedmap s on s.old=f.path",
		"insert into dfts(rowid,name,owner,sig,text) select f.rowid,f.name,f.owner,f.sig,f.text from main.dent d join m.dfts f on f.rowid=d.id",
		"insert into source_span select s.new,p.first,p.last from m.source_span p join seedmap s on s.old=p.path",
		"insert into source_fts(rowid,text,path,line) select f.rowid,f.text,p.path,f.line from main.source_span p "
		"cross join m.source_fts f on f.rowid between p.first and p.last",	# in this order: only the lines of the taken files are read
		"insert into file_words select s.new,f.stamp,f.bits from m.file_words f join seedmap s on s.old=f.path",
	),
	"docs": (
		"insert into files(path,mtime,size,stamp) select s.new,f.mtime,f.size,f.stamp from m.files f join seedmap s on s.old=f.path",
		"insert into chunks select f.id,s.new,f.l1,f.l2,f.heading,f.text from m.chunks f join seedmap s on s.old=f.path",
		"insert into fts(fts) values('rebuild')",
	),
}


def _inside(path, folder):
	"""True when PATH is FOLDER or lies below it."""
	return platform_compat.common_root(path, folder, resolve_path=True)


def _read(path):
	"""Return the JSON object in PATH, or an empty dict."""
	try:
		with open(path, encoding="utf-8") as f:
			data = json.load(f)
		return data if isinstance(data, dict) else {}
	except (OSError, ValueError):
		return {}


class Copy:
	"""The working copy named by the environment: folder, project folder P inside the project (or ""), and the project."""

	def __init__(self, folder, prefix, main):
		"""FOLDER is the working copy, PREFIX its path inside the project, MAIN the project's index folder."""
		self.folder, self.prefix, self.main = folder, prefix, main
		self.lead = prefix + "/" if prefix else ""

	def db(self, kind):
		"""Index file of KIND ("code" or "docs") inside the copy; creates its folder."""
		os.makedirs(os.path.join(self.folder, STATE), exist_ok=True)
		return os.path.join(self.folder, STATE, kind + ".sqlite")

	def rebase(self, patterns):
		"""Map project-relative globs to globs relative to the copy (patterns outside P are dropped)."""
		if not self.prefix:
			return list(patterns)
		head = self.prefix.split("/")
		out = []
		for pattern in patterns:
			parts = [p for p in pattern.split("/") if p not in ("", ".")]
			i = 0
			while i < len(parts) and i < len(head) and parts[i] != "**" and fnmatch.fnmatchcase(head[i], parts[i]):
				i += 1
			if i < len(parts) and parts[i] == "**":
				out.append("/".join(parts[i:]))
			elif i == len(parts) or i == len(head):
				out.append("/".join(parts[i:]) or ".")
		return out

	def pairs(self, db):
		"""(project path, copy path) of the files in the project's index (schema m) that exist in the copy."""
		out = []
		for (path,) in db.execute("select path from m.files"):
			if path.startswith(self.lead) and os.path.isfile(os.path.join(self.folder, path[len(self.lead):])):
				out.append((path, path[len(self.lead):]))
		return out


def _sample(folder, limit=4000, want=200):
	"""Relative paths of up to WANT files spread over the working copy (at most LIMIT files are looked at)."""
	found = []
	for top, dirs, files in os.walk(folder):
		dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
		rel = os.path.relpath(top, folder)
		found.extend(os.path.join("" if rel == "." else rel, name) for name in sorted(files) if not name.startswith("."))
		if len(found) >= limit:
			break
	return found[::max(1, len(found) // want)]


def _share(sample, base):
	"""Share of the SAMPLE of copy files that are at the same place below BASE."""
	return sum(os.path.isfile(os.path.join(base, rel)) for rel in sample) / len(sample) if sample else 0.0


def _project_option(argv):
	"""Take `--project KEY` out of ARGV (in place) and return KEY, or None."""
	flags = argv[:argv.index("--")] if "--" in argv else argv
	if "--project" not in flags:
		return None
	pos = flags.index("--project")
	if pos + 1 >= len(flags):
		raise KitError("expected --project KEY", code=2)
	key = argv[pos + 1]
	del argv[pos:pos + 2]
	return key


def _source(folder, value, prefix, find_project, kit_dir, projects, asked):
	"""Return (project key, project folder) the copy FOLDER was made from. The project is the one ASKED for, else the one of the
	registered copy, else the one whose files the copy holds. Raises when the copy's files are not in it: never an empty answer."""
	owner = None
	if projects:
		owner = None if asked else projects.owner(folder)
		order = [asked] if asked else list(dict.fromkeys(k for k in (owner, projects.current(), *projects.rows) if k))
		bases = {key: projects.folder(key) for key in order}
	else:
		base = next((p for p in (find_project(), os.path.dirname(kit_dir)) if p and not _inside(p, folder)), None)
		bases = {None: base} if base else {}
		order = list(bases)
	order = [k for k in order if not _inside(bases[k], folder)]
	if not order:
		raise KitError(f"{COPY_ENV}: run the search from the project folder, not from inside the copy", code=2)
	sample = _sample(folder)
	shares = {k: _share(sample, os.path.join(bases[k], prefix)) for k in order}
	best = owner if owner and shares.get(owner, 0) >= MIN_SHARE else max(order, key=shares.get)
	if shares[best] < MIN_SHARE:
		where = os.path.join(bases[best], prefix) if len(order) == 1 else "any project"
		option = "give --project KEY" if projects else "run the search from the folder of its project"
		raise KitError(f"{COPY_ENV}={value}: cannot tell which project this copy was made from ({shares[best]:.0%} of its files are at "
		               f"the same place in {where}). Set {PREFIX_ENV}=P when the copy holds the project folder P, or {option}", code=2)
	return best, os.path.realpath(bases[best])


def select_project(projects):
	"""Select the project that the registered working copy named by SESSION_MASTER_SEARCH_COPY was made from; a selection by the caller
	stays. PROJECTS is the registry or None."""
	value = os.environ.get(COPY_ENV, "").strip()
	if projects and value and not projects.selected:
		projects.selected = projects.owner(os.path.expanduser(value))


def target(find_project, kit_dir, projects=None, argv=None):
	"""Return the Copy named by SESSION_MASTER_SEARCH_COPY, or None when the variable is unset.

	With several projects (PROJECTS) the copy's project is selected there; `--project KEY` is taken out of ARGV."""
	value = os.environ.get(COPY_ENV, "").strip()
	if not value:
		return None
	folder = os.path.realpath(os.path.expanduser(value))
	if not os.path.isdir(folder):
		raise KitError(f"{COPY_ENV}={value}: no such folder", code=2)
	asked = _project_option(argv) if projects and argv else None
	if asked:
		projects.require(asked)
	state = os.path.join(folder, STATE)
	saved = _read(os.path.join(state, "copy.json"))
	prefix = "/".join(p for p in os.environ.get(PREFIX_ENV, saved.get("prefix", "")).replace("\\", "/").split("/") if p not in ("", "."))
	main, key = saved.get("main"), saved.get("project")
	if not (main and os.path.isdir(main) and saved.get("prefix", "") == prefix
	        and (not projects or (key in projects.rows and asked in (None, key)))):
		key, main = _source(folder, value, prefix, find_project, kit_dir, projects, asked)
	new = {"main": os.path.realpath(main), "prefix": prefix}
	if projects:
		new["project"] = projects.selected = key
	if saved and (saved.get("prefix", "") != prefix or saved.get("main") != new["main"]):	# other layout or project: old rows do not fit
		for index in ("code.sqlite", "docs.sqlite"):	# the two index files only: other databases may live here too
			path = os.path.join(state, index)
			with platform_compat.state_files().locked(path + ".seed", 300):
				for suffix in ("", "-wal", "-shm", ".new"):
					if os.path.exists(path + suffix):
						os.remove(path + suffix)
	if saved != new:
		os.makedirs(state, exist_ok=True)
		with open(os.path.join(state, "copy.json"), "w", encoding="utf-8") as f:
			json.dump(new, f)
	return Copy(folder, prefix, new["main"])


def _uri(path, mode=""):
	"""SQLite URI of PATH."""
	return "file:" + pathname2url(os.path.abspath(path)) + mode


def built(copy_db):
	"""True when the copy index finished a full scan."""
	return "last_index" in main_meta(copy_db)


def main_meta(db):
	"""The meta table of the index DB (opened read-only), or an empty dict."""
	if not os.path.isfile(db):
		return {}
	c = sqlite3.connect(_uri(db, "?mode=ro"), uri=True)
	try:
		return dict(c.execute("select k, v from meta"))
	except sqlite3.Error:
		return {}
	finally:
		c.close()


def _clone(copy, main_db, copy_db):
	"""Make COPY_DB a consistent copy of the whole project index (SQLite backup: also while a writer works) that still needs a
	full scan; the scan reads the copy's files and drops the rows of missing ones. Returns the number of files present."""
	fresh = copy_db + ".new"
	with closing(sqlite3.connect(_uri(main_db, "?mode=ro"), uri=True, timeout=30)) as source:
		with closing(sqlite3.connect(fresh)) as c:
			source.backup(c)
			c.execute("delete from meta where k='last_index'")
			c.execute("insert or replace into meta values('root', ?)", (copy.folder,))
			c.commit()
			count = sum(os.path.isfile(os.path.join(copy.folder, path)) for path, in c.execute("select path from files"))
	for suffix in ("-wal", "-shm"):
		if os.path.exists(copy_db + suffix):
			os.remove(copy_db + suffix)
	platform_compat.replace_atomic(fresh, copy_db)
	return count


def seed(copy, kind, main_db, copy_db, fits):
	"""Copy the rows of the files present in the copy from the project's index into the (empty, created) copy index.

	FITS(meta) says whether the project's rows were made with the same parser and settings; otherwise nothing is copied.
	Returns the number of files taken over."""
	meta = main_meta(main_db)
	if not meta or not fits(meta):
		return 0
	if not copy.prefix:
		return _clone(copy, main_db, copy_db)
	c = sqlite3.connect(_uri(copy_db), uri=True, timeout=30)
	try:
		if c.execute("select 1 from files limit 1").fetchone():	# taken over before an interrupted first scan: scan on
			return 0
		c.execute("attach database ? as m", (_uri(main_db, "?mode=ro"),))
		pairs = copy.pairs(c)
		c.execute("begin immediate")
		c.execute("create table if not exists meta(k text primary key, v text)")
		catalog.ensure_file_stamps(c)
		c.execute("create temp table seedmap(old text primary key, new text)")
		c.executemany("insert into seedmap values(?,?)", pairs)
		for sql in SEED[kind]:
			c.execute(sql, {"lead": module_receiver(copy.lead, top=True)})
		for key in KEEP[kind]:
			if key in meta:
				c.execute("insert or replace into meta values(?,?)", (key, meta[key]))
		c.execute("insert or replace into meta values('root', ?)", (copy.folder,))
		c.commit()
		return len(pairs)
	finally:
		c.close()
