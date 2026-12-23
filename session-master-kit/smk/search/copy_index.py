"""Search index of a working copy outside the project: SESSION_MASTER_SEARCH_COPY=DIR.

With the variable set, code-search.py and doc-search.py index and search DIR instead of the project. The index files are
DIR/.state/search/{code,docs}.sqlite (copies and merges skip `.state`). The first query seeds them from the project's index with
the rows of the files that exist in the copy; the normal incremental index then re-reads only files whose content differs (size and
sha256, not the timestamp), adds new files and drops deleted ones. The project's index is opened read-only and never written.

SESSION_MASTER_SEARCH_PREFIX=P: the copy holds the project folder P (paths in the copy index are relative to the copy, filters and
settings still apply to P/<path>). Without it the copy holds the whole tree. Both values are kept in DIR/.state/search/copy.json;
a different prefix later starts the copy index again. Settings come from the project the index was made for: with several projects the
selected one, else that of the copy's source.
"""
import fnmatch
import json
import os
import sqlite3
from urllib.request import pathname2url

from smk.base.errors import KitError
from smk.search import catalog

COPY_ENV = "SESSION_MASTER_SEARCH_COPY"
PREFIX_ENV = "SESSION_MASTER_SEARCH_PREFIX"
STATE = os.path.join(".state", "search")
KEEP = {"code": ("config", "config_file", "parser_sig"), "docs": ("config", "parser_sig", "globs")}
SEED = {
	"code": (
		"insert into files(path,mtime,kind,stamp) select s.new,f.mtime,f.kind,f.stamp from m.files f join seedmap s on s.old=f.path",
		"insert into sym select f.id,s.new,f.module,f.line,f.kind,f.name,f.owner,f.sig,f.doc from m.sym f join seedmap s on s.old=f.path",
		"insert into fts(rowid,name,owner,sig,doc) select f.rowid,f.name,f.owner,f.sig,f.doc from main.sym y join m.fts f on f.rowid=y.id",
		"insert into cls select f.sym,f.name,s.new,f.super,f.ifaces from m.cls f join seedmap s on s.old=f.path",
		"insert into ref select f.kind,f.name,f.caller,s.new,f.line from m.ref f join seedmap s on s.old=f.path",
		"insert into dent select f.id,s.new,f.module,f.line,f.dkind,f.ctype,f.name,f.owner,f.sig from m.dent f join seedmap s on s.old=f.path",
		"insert into dfts(rowid,name,owner,sig,text) select f.rowid,f.name,f.owner,f.sig,f.text from main.dent d join m.dfts f on f.rowid=d.id",
		"insert into source_span select s.new,p.first,p.last from m.source_span p join seedmap s on s.old=p.path",
		"insert into source_fts(rowid,text,path,line) select f.rowid,f.text,p.path,f.line from main.source_span p "
		"join m.source_fts f on f.rowid between p.first and p.last",
	),
	"docs": (
		"insert into files(path,mtime,size,stamp) select s.new,f.mtime,f.size,f.stamp from m.files f join seedmap s on s.old=f.path",
		"insert into chunks select f.id,s.new,f.l1,f.l2,f.heading,f.text from m.chunks f join seedmap s on s.old=f.path",
		"insert into fts(fts) values('rebuild')",
	),
}


def _inside(path, folder):
	"""True when PATH is FOLDER or lies below it."""
	try:
		return os.path.commonpath((os.path.realpath(path), folder)) == folder
	except ValueError:	# different drives
		return False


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


def select_project(projects):
	"""Select the project that the working copy named by SESSION_MASTER_SEARCH_COPY was made from, so that its settings and its index apply;
	a selection by the caller stays. PROJECTS is the registry or None."""
	value = os.environ.get(COPY_ENV, "").strip()
	if projects and value and not projects.selected:
		projects.selected = projects.owner(os.path.expanduser(value))


def target(find_project, kit_dir):
	"""Return the Copy named by SESSION_MASTER_SEARCH_COPY, or None when the variable is unset."""
	value = os.environ.get(COPY_ENV, "").strip()
	if not value:
		return None
	folder = os.path.realpath(os.path.expanduser(value))
	if not os.path.isdir(folder):
		raise KitError(f"{COPY_ENV}={value}: no such folder", code=2)
	state = os.path.join(folder, STATE)
	saved = _read(os.path.join(state, "copy.json"))
	prefix = "/".join(p for p in os.environ.get(PREFIX_ENV, saved.get("prefix", "")).replace("\\", "/").split("/") if p not in ("", "."))
	main = saved.get("main")
	if not main or not os.path.isdir(main):
		main = next((p for p in (find_project(), os.path.dirname(kit_dir)) if p and not _inside(p, folder)), None)
		if main is None:
			raise KitError(f"{COPY_ENV}: run the search from the project folder, not from inside the copy", code=2)
	main = os.path.realpath(main)
	if saved and saved.get("prefix", "") != prefix:	# another layout: the old rows do not fit
		for name in os.listdir(state):
			if name.endswith((".sqlite", ".sqlite-wal", ".sqlite-shm")):
				os.remove(os.path.join(state, name))
	if saved.get("prefix", None) != prefix or saved.get("main") != main:
		os.makedirs(state, exist_ok=True)
		with open(os.path.join(state, "copy.json"), "w", encoding="utf-8") as f:
			json.dump({"main": main, "prefix": prefix}, f)
	return Copy(folder, prefix, main)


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


def seed(copy, kind, main_db, copy_db, fits):
	"""Copy the rows of the files present in the copy from the project's index into the (empty, created) copy index.

	FITS(meta) says whether the project's rows were made with the same parser and settings; otherwise nothing is copied.
	Returns the number of files taken over."""
	meta = main_meta(main_db)
	if not meta or not fits(meta):
		return 0
	c = sqlite3.connect(_uri(copy_db), uri=True, timeout=30)
	try:
		c.execute("attach database ? as m", (_uri(main_db, "?mode=ro"),))
		pairs = copy.pairs(c)
		c.execute("begin immediate")
		c.execute("create table if not exists meta(k text primary key, v text)")
		catalog.ensure_file_stamps(c)
		c.execute("create temp table seedmap(old text primary key, new text)")
		c.executemany("insert into seedmap values(?,?)", pairs)
		for sql in SEED[kind]:
			c.execute(sql)
		for key in KEEP[kind]:
			if key in meta:
				c.execute("insert or replace into meta values(?,?)", (key, meta[key]))
		c.execute("insert or replace into meta values('root', ?)", (copy.folder,))
		c.commit()
		return len(pairs)
	finally:
		c.close()
