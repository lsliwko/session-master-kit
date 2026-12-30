"""The searches of the gate: read-only on the indexes of one project, never refreshing them and never taking text from a source file.

A hit is given only when its file lies, without any link, inside the project folder, has one hard link, still has the content the
index read, is not hidden, is no record of the kit (tasks, questions, decisions, agent files, briefs, handovers, memory, chats,
logs) and is not named by `gate_leave_out`. Paths of this computer, keys and e-mail addresses are masked in every line.
"""
from fnmatch import fnmatchcase
import os
from pathlib import Path
import sqlite3

from smk.ledger import access
from smk.base import flat
from smk.ledger import query_views
from smk.project import folders
from smk.search import code_search, doc_search, vector_share
from smk.session import home

_RECORD_KINDS = ("tasks", "task-outcomes", "decisions", "agent-status", "briefs", "handovers", "memory")
_RECORD_DIRS = {"agent-status", "briefs", "chats", "chat", "transcripts", "logs", "inbox", "cmd-log", "handovers", "memory"}
_RECORD_STARTS = ("ledger.", "open-tasks", "open-questions", "handover", "todo", "inbox")
_RECORD_ENDS = (".log", ".jsonl")
_DOCUMENTS = (".md", ".txt", ".json", ".yaml", ".yml", ".html")	# only these are records by name; code of such a name is shown
SCAN = 500	# hits looked at to find enough that may be shown


def settings(key):
	"""(folder, {kind: index file}) of the project KEY, as `vectors export` takes them."""
	projects = home.PROJECTS
	root = projects.folder("home") if projects else home.PROJECT
	config = projects.search_config("home") if projects else home.CONFIG
	return vector_share.project_indexes(key, root, config, rag(), projects)


def rag():
	"""The folder of the home's indexes."""
	return home.PROJECTS.rag if home.PROJECTS else folders.index_folder(home.PROJECT, home.STATE)


def _record_places(key, root):
	"""Real paths of the folders and files of the project KEY which hold records of the kit."""
	record = home.PROJECT_RECORD
	found = []
	for kind in _RECORD_KINDS:
		try:
			found.append(folders.folder(key, kind, record))
		except ValueError:
			pass	# a folder outside the project: nothing inside it is indexed
	lists, history = folders.list_places(key, record)
	found += [*lists.values(), history]
	tooling = home.CONFIG.get("tooling") or {}
	for field in ("status_dir", "briefs_dir", "questions_file", "tasks_file", "ledger_file"):
		if isinstance(tooling.get(field), str):
			found.append(os.path.join(root, os.path.expanduser(tooling[field])))
	row = home.PROJECTS.rows[key] if home.PROJECTS and key != "home" else {}
	if isinstance(row.get("handover"), str):
		found.append(os.path.join(root, row["handover"]))
	# in small letters: a setting may name a folder in other letter case than the disk has it
	return {os.path.realpath(path).lower() for path in found} - {root.lower()}


def _left_out(key):
	"""The patterns of `gate_leave_out` of the project KEY; a mistyped value leaves out everything."""
	row = home.PROJECTS.rows[key] if home.PROJECTS and key != "home" else home.CONFIG
	value = row.get("gate_leave_out", [])
	if not isinstance(value, list) or not all(isinstance(v, str) and v.strip("/") for v in value):
		return ["*"]
	return [v.strip("/").lower() for v in value]


def filter_of(key, folder):
	"""A function which says whether the indexed path of the project KEY in FOLDER may be shown."""
	root = os.path.realpath(folder)
	records = _record_places(key, root)
	left_out = _left_out(key)

	def visible(rel):
		parts = rel.split("/")
		if os.path.isabs(rel) or "\\" in rel or any(p in ("", "..") or p.startswith(".") for p in parts):
			return False
		low = [p.lower() for p in parts]
		if low[-1].endswith(_RECORD_ENDS) or low[-1].endswith(_DOCUMENTS) and (
				_RECORD_DIRS.intersection(low[:-1]) or low[-1].startswith(_RECORD_STARTS)):
			return False
		name = "/".join(low)
		if any(name == p or name.startswith(p + "/") or fnmatchcase(name, p) for p in left_out):
			return False
		path = os.path.join(root, *parts)
		try:
			if os.path.realpath(path) != path or not os.path.isfile(path) or os.stat(path).st_nlink != 1:	# a link on the way, or gone
				return False
		except (OSError, ValueError):
			return False
		path = path.lower()
		return not any(path == place or path.startswith(place + os.sep) for place in records)
	return visible


class Index:
	"""The index KIND (doc, code) of one project, opened for reading."""

	def __init__(self, key, kind):
		folder, indexes = settings(key)
		self.visible = filter_of(key, folder)
		path = Path(indexes[kind])
		if not path.is_file():
			raise LookupError("no index")
		self.db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
		self.db.row_factory = sqlite3.Row
		self.db.execute("begin")	# hits and the file stamps they are checked against: one state of the index
		self.root = os.path.realpath(folder)
		owner = self.db.execute("select v from meta where k='root'").fetchone()
		if not owner or os.path.normcase(os.path.realpath(owner[0])) != os.path.normcase(os.path.realpath(folder)):
			self.db.close()
			raise LookupError("the index belongs to another folder")
		access.current(flat.submod)
		roots = [r["folder"] for r in home.PROJECTS.rows.values()] if home.PROJECTS else []
		self.scrub = query_views.scrubber([home.STATE, home.PROJECT, *roots])
		self._seen = {}

	def close(self):
		self.db.close()

	def current(self, rel):
		"""True when the file REL still has the content the index read; without its stamp that cannot be checked."""
		found = self.db.execute("select stamp from files where path=?", (rel,)).fetchone()
		return bool(found) and vector_share.is_current(self.root, rel, found[0])

	def shown(self, rows, limit):
		"""The first LIMIT rows whose file may be shown, each as a dict with its texts masked."""
		out = []
		for row in rows:
			rel = row["path"]
			if rel not in self._seen:
				self._seen[rel] = self.visible(rel) and self.current(rel)
			if self._seen[rel]:
				out.append({k: self.scrub(row[k]) for k in row.keys()})
				if len(out) >= limit:
					break
		return out


def docs_q(index, question, k):
	"""(lines, hits) of the best document sections."""
	found = index.shown(doc_search.search(index.db, question, SCAN), k)
	lines = []
	for row in found:
		lines += ["## %s  [%s:%d-%d]" % (row["heading"], row["path"], row["l1"], row["l2"]), doc_search.cap(row["text"], 1500, question), ""]
	return lines, len(found)


def docs_section(index, name, heading):
	"""(lines, parts) of one section of a document."""
	paths = [r["path"] for r in index.db.execute("select path from files where path=? or substr(path, -length(?)-1)='/'||? limit 17", (name,) * 3)]
	few = len(paths) <= 16	# only the parts of these files are looked at; for a name that many files have, all parts in their order
	rows = index.db.execute("select path, l1, l2, heading, text from chunks where %sinstr(lower(heading), lower(?)) order by path, l1, id"
	                        % ("path in (%s) and " % ",".join("?" * len(paths)) if few else ""), (*(paths if few else ()), heading))
	found = index.shown((r for r in rows if r["path"] == name or r["path"].endswith("/" + name)), SCAN)
	found = [r for r in found if r["heading"].lower() == heading.lower()] or found
	if not found:
		return [], 0
	first = [r for r in found if (r["path"], r["heading"]) == (found[0]["path"], found[0]["heading"])]
	text = doc_search.cap("\n".join(r["text"] for r in first), 6000)
	return ["## %s  [%s:%d-%d]" % (first[0]["heading"], first[0]["path"], first[0]["l1"], first[-1]["l2"]), text], len(first)


def code_q(index, words, k):
	"""(lines, hits) of the symbols matching the words."""
	match = code_search.fts_query(words)
	if not match:
		return [], 0
	rows = index.db.execute("select s.*, bm25(fts, 8.0, 3.0, 1.0, 2.0) sc from fts join sym s on s.id=fts.rowid where fts match ? "
	                        "order by sc + case s.kind when 'class' then -2 when 'field' then 1 else 0 end limit ?", (match, SCAN))
	found = index.shown(rows, k)
	return [code_search.fmt(r) for r in found], len(found)


def code_def(index, name):
	"""(lines, hits) of the definitions of NAME or Owner.name."""
	owner, dot, member = name.rpartition(".")
	rows = index.db.execute("select * from sym where kind != 'ref' and (name=? or (name=? and owner=?)) order by (kind='class') desc, path, line",
	                        (name, member if dot else name, owner))
	found = index.shown(rows, 50)
	return [code_search.fmt(r) for r in found], len(found)


def code_outline(index, what):
	"""(lines, rows) of the symbols of a file, or of the members of a class."""
	by_path = index.db.execute("select * from sym where kind != 'ref' and path in (select path from files where path=? or substr(path, -length(?) - 1)='/' || ?) "
	                           "order by path, line", (what, what, what))
	found = index.shown(by_path, 400)
	if not found:
		for one in index.shown(index.db.execute("select * from sym where kind='class' and name=? order by path, line", (what,)), 3):
			members = index.db.execute("select * from sym where kind != 'ref' and path=(select path from sym where id=?) and owner=? order by line", (one["id"], what))
			found += [one, *index.shown(members, 400)]
	return ["%s:%d: %s" % (r["path"], r["line"], r["sig"][:130]) for r in found[:400]], len(found[:400])


def code_callers(index, name):
	"""(lines, call sites) of NAME, by name."""
	rows = index.db.execute("select r.line cl, r.path path, r.kind rk, s.owner owner, s.name name from ref r left join sym s on s.id=r.caller "
	                        "where r.name=? and (r.kind in ('call','new','mref') or (r.kind='callx' and exists (select 1 from sym d where d.name=r.name "
	                        "and d.kind in ('function','method','ctor','class')))) order by r.path, r.line", (name,))
	found = index.shown(rows, 100)
	return ["%s:%d  in %s" % (r["path"], r["cl"], "%s.%s" % (r["owner"], r["name"]) if r["owner"] else r["name"] or "-") for r in found], len(found)
