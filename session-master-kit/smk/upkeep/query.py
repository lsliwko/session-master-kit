"""`master.py query`: read-only SQL on a copy of the records.

The live ledger database is never queried. A query reads a small database of plain tables (the views of smk.ledger.query_views), built
on demand (for this computer at most once a minute, for another person at every call) from a snapshot (`VACUUM INTO`) of the ledger database. Its files are in `query/` of the state
folder, readable by the user only. `run` is what a program that gives others read access calls: with PROJECT the file holds the rows of
that project only.
"""
from contextlib import closing
import csv
import getpass
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

from smk.ledger import access
from smk.base import flat
from smk.base import platform_compat as PC
from smk.base.errors import KitError
from smk.ledger import query_views
from smk.session import home

USAGE = 'usage: master.py query "SELECT ..." [--json | --csv] | query --views [--json]'
SECONDS = 5.0
MAX_ROWS = 10000
MAX_BYTES = 5 * 1000 * 1000
BOUNDED_MEMORY, BOUNDED_LENGTH, BOUNDED_COLUMNS = 100 * 1000 * 1000, 1000 * 1000, 64	# `execute(bounded=True)`
MAX_SQL = 20000
FRESH = 60	# seconds a built database is used before it is made again
KEEP = 3600	# other files of the query folder are deleted after this
_ALLOWED = (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE)
_DENIED_FUNCTIONS = ("load_extension", "fts3_tokenizer", "readfile", "writefile", "edit")


def _ledger():
	"""(places, revisions, store, database) of the ledger package, with its host registered."""
	access.current(flat.submod)
	from smk.ledger import database, places, revisions, store
	return places, revisions, store, database


def _digest(text):
	"""Short name of TEXT for a file name."""
	return hashlib.sha256(os.fsencode(text)).hexdigest()[:16]


def top():
	"""The folder that holds the query databases, one folder per ledger."""
	return os.path.join(home.STATE, "query")


def _folder(ledger):
	"""The folder of the query databases of the ledger file LEDGER, made for the user only."""
	above = top()
	folder = os.path.join(above, _digest(os.path.abspath(ledger)))
	os.makedirs(folder, mode=0o700, exist_ok=True)
	for name in (above, folder):
		os.chmod(name, 0o700)
	return folder


def _empty(path):
	"""A new empty file PATH that only the user can read."""
	if os.path.lexists(path):
		os.remove(path)
	os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))


def _projects():
	"""{project key: folder} of the registry."""
	rows = home.PROJECTS.rows if home.PROJECTS else {"home": {"folder": home.PROJECT}}
	return {key: row.get("folder") for key, row in rows.items()}


def _waits(state):
	"""{task: references still unmet} as the task list shows them."""
	access.current(flat.submod)
	from smk.ledger import records, replay
	found = {}
	replay.ledger_replay("t", records.facts(state), active_waits=found)
	return {number: [*wait["remaining"], *wait["questions"]] for number, wait in found.items()}


def _state(folder):
	"""The state of the ledger, from a snapshot of its database; from the text ledger when there is no usable one."""
	places, revisions, store, database = _ledger()
	path = places.ledger_path()
	db = revisions.database_for(path)
	snapshot = os.path.join(folder, "snapshot-%d.tmp" % os.getpid())
	if db and os.path.isfile(db):
		try:
			_empty(snapshot)
			with closing(database._connect(db, readonly=True)) as live:
				live.execute("VACUUM INTO ?", (snapshot,))
			with closing(database._connect(snapshot, readonly=True)) as copy:
				meta = database._meta(copy)
				if meta.get("schema") == database.SCHEMA and meta.get("ledger") == os.path.abspath(path):
					return database._state(copy)
		except sqlite3.Error as ex:
			print("query: no snapshot of the ledger database (%s); reading the text ledger." % ex, file=sys.stderr)
		finally:
			if os.path.lexists(snapshot):
				os.remove(snapshot)
	return revisions.load(path, fresh=True)


def _build(target, folder, project, since=None):
	"""Make the query database TARGET and move it into place."""
	state = _state(folder)
	found = query_views.rows(state.values, state.n, project, roots=[home.STATE, *_projects().values()], waits=_waits(state), since=since)
	part = "%s.%d.tmp" % (target, os.getpid())
	_empty(part)
	try:
		with closing(sqlite3.connect(part, autocommit=True)) as con:
			con.execute("PRAGMA journal_mode=OFF")
			con.execute("BEGIN")
			for name, columns in query_views.VIEWS.items():
				con.execute("CREATE TABLE %s(%s)" % (name, columns))
				con.executemany("INSERT INTO %s VALUES(%s)" % (name, ",".join("?" * len(columns.split(",")))), found[name])
			con.execute("COMMIT")
		PC.replace_atomic(part, target)
	finally:
		if os.path.lexists(part):
			os.remove(part)


def _open(path):
	"""A read-only connection on the query database PATH."""
	return sqlite3.connect(Path(path).absolute().as_uri() + "?mode=ro", uri=True, autocommit=True)


def _sound(path):
	"""True for a whole query database of this version."""
	try:
		with closing(_open(path)) as con:
			return (con.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok"
			        and con.execute("SELECT version FROM v_about").fetchone() == (query_views.VERSION,))
	except sqlite3.Error:
		return False


def _sweep(folder, keep):
	"""Delete what a stopped build left and the databases nobody asked for lately. The caller holds the build lock."""
	for entry in os.scandir(folder):
		try:
			if entry.name.endswith((".tmp", ".tmp-journal")) or (
					entry.name.endswith(".sqlite") and entry.path != keep and time.time() - entry.stat().st_mtime > KEEP):
				os.remove(entry.path)
		except OSError:
			pass	# gone already, or open (Windows): the next build takes it


def database(project=None, since=None):
	"""The path of the query database, of all projects or of PROJECT only. The one of all projects is built when it is older than a
	minute or not sound, one for another person (PROJECT, SINCE) at every call.
	SINCE: question texts as query_views.rows gives them, in a database of its own."""
	places = _ledger()[0]
	if project is not None and project not in _projects():
		raise KitError("query: unknown project")
	folder = _folder(places.ledger_path())
	target = os.path.join(folder, "all.sqlite" if project is None else "project-%s.sqlite" % _digest(project if since is None else "%s\n%s" % (project, since)))
	files = PC.state_files()
	with files.locked(os.path.join(folder, "build"), 60, record=False):
		try:
			age = time.time() - os.stat(target).st_mtime
		except FileNotFoundError:
			age = None
		# for others (PROJECT, SINCE) it is made at every call: an entry moved to another project must be gone at once
		if project is not None or since is not None or age is None or not 0 <= age < FRESH or not _sound(target):
			_build(target, folder, project, since)
		_sweep(folder, target)
	return target


def _authorize(action, first, second, *_, only=None):
	"""Allow reading only; ONLY: the sole tables which may be read."""
	if only is not None and action == sqlite3.SQLITE_READ and first not in only:
		return sqlite3.SQLITE_DENY
	if action not in _ALLOWED or action == sqlite3.SQLITE_FUNCTION and str(second).lower() in _DENIED_FUNCTIONS:
		return sqlite3.SQLITE_DENY
	return sqlite3.SQLITE_OK


def _first_word(sql):
	"""The first word of SQL after blanks and comments, in lower case."""
	i, end = 0, len(sql)
	while i < end:
		if sql[i].isspace() or sql[i] == ";":
			i += 1
		elif sql.startswith("--", i):
			i = sql.find("\n", i) + 1 or end
		elif sql.startswith("/*", i):
			i = sql.find("*/", i + 2) + 2 if "*/" in sql[i + 2:] else end
		else:
			break
	j = i
	while j < end and sql[j].isalpha():
		j += 1
	return sql[i:j].lower()


def _size(value):
	"""Bytes of one value of a result."""
	return len(value.encode("utf-8", "replace")) if isinstance(value, str) else len(value) if isinstance(value, bytes) else 8


def execute(path, sql, only=None, bounded=False):
	"""(columns, rows) of the one reading statement SQL on the database PATH within the limits; KitError says why not. BOUNDED, for
	another person's call in its own process: SQLite's memory is capped, temporary data stays in it, values and columns are smaller."""
	if len(sql) > MAX_SQL:
		raise KitError("query: the statement is longer than %d characters" % MAX_SQL)
	if _first_word(sql) not in ("select", "with", "values"):
		raise KitError("query: only one reading statement (SELECT, WITH or VALUES) is allowed")
	with closing(_open(path)) as con:
		for limit, value in ((sqlite3.SQLITE_LIMIT_ATTACHED, 0), (sqlite3.SQLITE_LIMIT_LENGTH, MAX_BYTES),
		                     (sqlite3.SQLITE_LIMIT_LIKE_PATTERN_LENGTH, 200), (sqlite3.SQLITE_LIMIT_COLUMN, 200)):
			con.setlimit(limit, value)
		if bounded:
			con.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, BOUNDED_LENGTH)	# a row in Python is at most this times the columns
			con.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, BOUNDED_COLUMNS)
			con.execute("PRAGMA temp_store=MEMORY")
			con.execute("PRAGMA hard_heap_limit=%d" % BOUNDED_MEMORY)
		deadline = time.monotonic() + SECONDS
		con.set_progress_handler(lambda: time.monotonic() > deadline, 1000)
		con.set_authorizer(lambda *found: _authorize(*found, only=only))
		rows, total = [], 0
		try:
			cursor = con.execute(sql)
			columns = [d[0] for d in cursor.description or ()]
			for row in cursor:
				total += sum(map(_size, row))
				if len(rows) >= MAX_ROWS:
					raise KitError("query: more than %d rows; narrow it or add LIMIT" % MAX_ROWS)
				if total > MAX_BYTES:
					raise KitError("query: the result is larger than %d MB; select less" % (MAX_BYTES // 1000000))
				rows.append(row)
		except sqlite3.ProgrammingError as ex:
			raise KitError("query: give one statement (%s)" % ex) from ex
		except (sqlite3.Error, sqlite3.Warning, UnicodeError, MemoryError) as ex:
			if isinstance(ex, MemoryError) or "out of memory" in str(ex):
				raise KitError("query: it needs too much memory; select less") from ex
			if time.monotonic() > deadline:
				raise KitError("query: stopped after %g seconds (a recursive query needs an end)" % SECONDS) from ex
			if "not authorized" in str(ex) or "prohibited" in str(ex):
				raise KitError("query: refused, the records can only be read (no writing, ATTACH, PRAGMA or extensions)") from ex
			raise KitError("query: %s" % ex) from ex
	return columns, rows


def run(sql, person, project=None, since=None, only=None, bounded=False):
	"""(columns, rows) of SQL for PERSON, one query of a person at a time; PROJECT gives the rows of that project only, SINCE and ONLY
	narrow them further, BOUNDED caps the memory (database, execute)."""
	path = database(project, since)
	files = PC.state_files()
	lock = files.locked(os.path.join(os.path.dirname(path), "person-" + _digest(person)), 0, record=False)
	try:
		lock.__enter__()
	except files.LockTimeout:
		raise KitError("query: another query of %s is still running" % person) from None
	try:
		return execute(path, sql, only, bounded)
	finally:
		lock.__exit__(None, None, None)


def _plain(value):
	"""A value as JSON and CSV can hold it."""
	return value.hex() if isinstance(value, bytes) else value


def _print(columns, rows, form):
	"""Print a result as a table, JSON or CSV."""
	rows = [[_plain(v) for v in row] for row in rows]
	if form == "--json":
		print(json.dumps({"columns": columns, "rows": rows}, ensure_ascii=False))
	elif form == "--csv":
		writer = csv.writer(sys.stdout, lineterminator="\n")
		writer.writerow(columns)
		writer.writerows(rows)
	else:
		for row in [columns, *rows]:
			print(" | ".join("" if v is None else " ".join(str(v).split()) for v in row))


plain = _plain	# for the gate


def cli(name, args):
	"""query "SELECT ..." [--json | --csv] | query --views [--json]."""
	flags = [a for a in args if a in ("--json", "--csv", "--views")]
	rest = [a for a in args if a not in flags]
	form = [f for f in flags if f != "--views"]
	views = "--views" in flags
	if len(form) > 1 or len(rest) != (0 if views else 1):
		raise KitError(USAGE)
	form = form[0] if form else None
	if not views:
		_print(*run(rest[0], getpass.getuser()), form)
		return
	found = {view: [c.split()[0] for c in columns.split(",")] for view, columns in query_views.VIEWS.items()}
	if form == "--json":
		print(json.dumps({"version": query_views.VERSION, "views": found}))
	elif form == "--csv":
		_print(["view", "column"], [(view, column) for view, columns in found.items() for column in columns], form)
	else:
		for view, columns in found.items():
			print("%s: %s" % (view, ", ".join(columns)))
