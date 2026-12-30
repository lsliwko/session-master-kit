"""One call of another person: `master.py gate --person NAME`, started by sshd from the person's key line.

The call is the text of SSH_ORIGINAL_COMMAND. It is split into words here, never given to a shell, and must be one of a fixed list.
Every call is logged; calls per minute, calls at once, run time and output size are limited. Nothing is indexed, started or
installed. Written in the state folder: the log and the refusal counts, the call times, lock files, the copy of the records that
`query` uses and, during an export, its file. Elsewhere SQLite may make `-wal` and `-shm` files and the `.smk/db` folder beside a
project index, and Python one compiled file of `shield` in the kit's cache.
"""
import json
import os
import re
import shlex
import shutil
import sqlite3
import tempfile
import threading
import time
import unicodedata

from smk.ledger import access
from smk.base import flat
from smk.base import platform_compat as PC
from smk.base.errors import KitError
from smk.gate import people, shield
from smk.ledger import query_views
from smk.session import home

MAX_COMMAND = 4000	# characters of one call
PER_MINUTE = 30	# calls of one person
SECONDS = 60	# run time of one call
EXPORT_SECONDS = 300
MAX_OUTPUT = 200 * 1000	# bytes of a search answer
MAX_QUERY_OUTPUT = 5 * 1000 * 1000
MAX_EXPORT = 300 * 1000 * 1000
_WORD = re.compile(r"[A-Za-z_$][A-Za-z0-9_$.]{0,199}")
_FILE = re.compile(r"[\w$][\w$.\- ]*(?:/[\w$][\w$.\- ]*)*")
# command -> number of arguments
_COMMANDS = {"help": 0, "whoami": 0, "query": 1, "vectors export": 0, "doc-search q": 1, "doc-search section": 2,
             "code-search q": 1, "code-search def": 1, "code-search outline": 1, "code-search callers": 1}

HELP = """commands (read only; --project KEY when more than one project is shared with you):
  doc-search q "question" [-k N]        best sections of the documents
  doc-search section FILE "Heading"     one section
  code-search q "words" [-k N]          classes, methods and fields
  code-search def NAME                  where NAME or Owner.name is defined
  code-search outline FILE|CLASS        members
  code-search callers NAME              call sites
  query "SELECT ..."                    tasks, questions, tokens, runs; `query --views` lists the columns
  vectors export > FILE                 the cached vectors, for `doc-search.py vectors import FILE`
  whoami | help
"""


class Refused(Exception):
	"""The call is not served; the message is the one line the person gets, CODE (a fixed word) is what the log keeps."""

	def __init__(self, message, code):
		super().__init__(message)
		self.code = code


def words(command):
	"""The words of COMMAND, split as a shell would quote them; nothing is expanded."""
	if not command.strip():
		raise Refused("no command; there is no shell here, try: help", "no-command")
	if len(command) > MAX_COMMAND:
		raise Refused("the command is longer than %d characters" % MAX_COMMAND, "too-long")
	if any(unicodedata.category(c) in ("Cc", "Cf", "Cs", "Co", "Zl", "Zp") for c in command):
		raise Refused("control characters and line breaks are not allowed", "control-characters")
	try:
		return shlex.split(command)
	except ValueError:
		raise Refused("unbalanced quotes", "bad-quotes") from None


def parse(found):
	"""(command, arguments, project or None, k) of the words; anything outside the fixed list is refused."""
	cut = 1 if found[:1] in (["query"], ["help"], ["whoami"]) else 2
	name, rest = " ".join(found[:cut]), found[cut:]
	if name not in _COMMANDS or len(name.split()) != len(found[:cut]):
		raise Refused("unknown command; try: help", "unknown-command")
	allowed = () if name in ("help", "whoami") else ("--project", "-k") if name in ("doc-search q", "code-search q") else ("--project",)
	args, options, stream = [], {}, iter(rest)
	for word in stream:
		if name == "query" and word == "--views" and word not in options:
			options[word] = True
		elif word.startswith("-"):
			if word not in allowed or word in options:
				raise Refused("this option is not allowed here", "bad-option")
			options[word] = next(stream, "")
		else:
			args.append(word)
	if len(args) != (0 if "--views" in options else _COMMANDS[name]) or not all(args):
		raise Refused("wrong number of arguments; try: help", "bad-arguments")
	k = options.get("-k", "5" if name == "code-search q" else "3")
	if not re.fullmatch(r"[1-9]|1[0-9]|20", k):
		raise Refused("-k takes a number from 1 to 20", "bad-value")
	if name in ("code-search def", "code-search callers") and not _WORD.fullmatch(args[0]):
		raise Refused("not a name", "bad-value")
	if name in ("code-search outline", "doc-search section"):
		if len(args[0]) > 300 or not _FILE.fullmatch(args[0]) or ".." in args[0].split("/"):
			raise Refused("not a file of a project: give a relative path", "bad-value")
	return name, args, options.get("--project"), int(k)


def shared(record):
	"""The projects of RECORD which may be read now."""
	return [key for key in record.get("projects", ()) if people.shareable(key)]


def choose(record, project):
	"""The project of the call. Unknown, private and not shared give one answer."""
	allowed = shared(record)
	if project is None:
		if len(allowed) > 1:
			raise Refused("name one with --project KEY", "need-project")
		project = allowed[0] if allowed else None
	if project not in allowed:
		raise Refused("unknown project", "unknown-project")
	return project


def person(name):
	"""The record of the person NAME, when they may call."""
	from smk.project import config
	if config.unreadable():
		raise Refused("the kit cannot serve this call", "error")	# a setting `private` may be in the file that cannot be read
	record = people.read().get(name)
	if not record or record.get("off") or record.get("role") not in people.ROLES:
		raise Refused("no access", "no-access")
	return record


def count_call(name):
	"""Refuse the call above PER_MINUTE; else remember its time. The caller holds the person's lock."""
	path = os.path.join(people.folder(), "rate-%s.json" % name)
	now = time.time()
	try:
		with open(path, encoding="utf-8") as stream:
			times = [t for t in json.load(stream) if now - 60 < t <= now + 1]
	except (OSError, ValueError, TypeError):
		times = []
	if len(times) >= PER_MINUTE:
		raise Refused("more than %d calls in a minute; wait" % PER_MINUTE, "rate")
	with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as stream:
		json.dump(times + [now], stream)


def _scrub(text):
	access.current(flat.submod)
	return query_views.scrubber([home.STATE, home.PROJECT, home.KIT_DIR])(text)


def answer(name, args, project, k, record, who):
	"""(text or bytes of the answer, rows) of one allowed call."""
	if name == "help":
		return HELP, 0
	if name == "whoami":
		return "%s, %s; projects: %s; question texts: %s\n" % (who, record["role"], ", ".join(shared(record)) or "none",
		       "from " + record["since"] if record.get("since") else "none"), 1
	if name == "query":
		return _query(args, project, record, who)
	from smk.gate import search
	if name == "vectors export":
		return _export(search, project, who)
	index = search.Index(project, "doc" if name.startswith("doc-") else "code")
	try:
		if name == "doc-search q":
			lines, rows = search.docs_q(index, args[0], k)
		elif name == "doc-search section":
			lines, rows = search.docs_section(index, *args)
		elif name == "code-search q":
			lines, rows = search.code_q(index, args[0], k)
		else:
			lines, rows = {"code-search def": search.code_def, "code-search outline": search.code_outline,
			               "code-search callers": search.code_callers}[name](index, args[0])
	finally:
		index.close()
	data = ("\n".join(lines or ["no match"]) + "\n").encode("utf-8", "replace")
	if len(data) > MAX_OUTPUT:
		data = data[:MAX_OUTPUT].decode("utf-8", "ignore").encode() + b"\n[cut]\n"
	return data, rows


def _query(args, project, record, who):
	"""The promised views of one project, as `master.py query --json`."""
	from smk.upkeep import query
	if not args:
		views = {view: [c.split()[0] for c in cols.split(",")] for view, cols in query_views.VIEWS.items()}
		return json.dumps({"version": query_views.VERSION, "views": views}) + "\n", 0
	try:
		columns, rows = query.run(args[0], "gate-" + who, project, since=record.get("since") or "", only=frozenset(query_views.VIEWS),
		                          bounded=True)
	except KitError as ex:
		raise Refused(_scrub(str(ex))[:300], "query") from None
	text = json.dumps({"columns": columns, "rows": [[query.plain(v) for v in row] for row in rows]}, ensure_ascii=False) + "\n"
	if len(text.encode("utf-8", "replace")) > MAX_QUERY_OUTPUT:
		raise Refused("the result is too large; select less", "too-large")
	return text, len(rows)


def _export(search, project, who):
	"""The bytes of `vectors export` of one project, without the files that search does not show."""
	from smk.search import vector_share
	projects = home.PROJECTS
	folder, _ = search.settings(project)
	for entry in os.scandir(people.folder()):	# a call ended by its time limit leaves its folder
		if entry.name.startswith("export-") and entry.is_dir() and time.time() - entry.stat().st_mtime > 3600:
			shutil.rmtree(entry.path, ignore_errors=True)
	with tempfile.TemporaryDirectory(prefix="export-%s." % who, dir=people.folder()) as work:
		target = os.path.join(work, "vectors")
		try:
			done = vector_share.export(target, project, project=projects.folder("home") if projects else home.PROJECT,
			                           config=projects.search_config("home") if projects else home.CONFIG, state=home.STATE,
			                           rag=search.rag(), projects=projects, keep=search.filter_of(project, folder))
		except KitError:
			raise Refused("no vectors to export for this project", "no-vectors") from None
		if done["bytes"] > MAX_EXPORT:
			raise Refused("the export is too large", "too-large")
		with open(target, "rb") as stream:
			return stream.read(), done["vectors"]


def _remove_export(who):
	"""Remove what an export of WHO leaves behind when the process is ended in it."""
	try:
		for entry in os.scandir(people.folder()):
			if entry.name.startswith("export-%s." % who):
				shutil.rmtree(entry.path, ignore_errors=True)
	except OSError:
		pass


def _switched_off(who):
	"""True when WHO may no longer call."""
	try:
		record = people.read().get(who)
	except KitError:
		return True
	return not record or bool(record.get("off"))


def main(argv):
	"""Serve one call; 0 when answered, 1 when refused."""
	if shield.out is None:	# not started as `master.py gate`
		return 1
	start = time.monotonic()
	who = argv[1] if len(argv) == 2 and argv[0] == "--person" and people.NAME.fullmatch(argv[1]) else ""
	command = os.environ.get("SSH_ORIGINAL_COMMAND", "")
	row = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "person": who, "command": "", "project": "", "rows": 0, "bytes": 0, "ms": 0,
	       "refused": ""}
	timers, ended = [], threading.Lock()
	mine, done = [], threading.Event()	# MINE: this process holds the person's lock

	def finish(data=b"", refused="", code=""):
		"""Log and answer, once. The log gets CODE, never the text REFUSED, which may repeat words of the caller."""
		ended.acquire()	# never released: the run-time limit and the end of the call cannot both answer
		return finish_locked(data, refused, code)

	def finish_locked(data=b"", refused="", code=""):
		"""`finish` for the one who holds `ended`."""
		if isinstance(data, str):
			data = data.encode("utf-8", "replace")
		row.update(bytes=len(data), ms=int((time.monotonic() - start) * 1000), refused=code)
		try:
			people.log(row)
		except OSError:
			refused = "the kit cannot serve this call"	# no answer without its log line
		if refused:
			shield.write(shield.err, "refused: %s\n" % refused)
			return 1
		shield.write(shield.out, data)
		return 0

	def leave(refused, code):
		"""End the process now, from another thread. Never waits for a caller who does not read: when the answer is already on its way,
		only the log gets a second row."""
		try:
			if ended.acquire(False):
				finish_locked(refused=refused, code=code)
			else:
				row.update(refused=code, ms=int((time.monotonic() - start) * 1000))
				people.log(row)
			if mine:
				_remove_export(who)
		finally:
			os._exit(1)

	def watch():
		"""`person-off` ends a running call."""
		while not done.wait(0.5):
			if _switched_off(who):
				leave("no access", "no-access")

	def limit(seconds):
		"""End the process after SECONDS."""
		for timer in timers:
			timer.cancel()
		timer = threading.Timer(seconds, leave, ("the call ran longer than %d seconds" % seconds, "time"))
		timer.daemon = True
		timer.start()
		timers[:] = [timer]

	try:
		if not who:
			raise Refused("no access", "no-access")
		limit(SECONDS)
		record = person(who)
		files = PC.state_files()
		lock = files.locked(os.path.join(people.folder(), "call-" + who), 0, record=False)
		try:
			lock.__enter__()
		except files.LockTimeout:
			raise Refused("another call of yours is still running", "busy") from None
		try:
			mine.append(True)
			threading.Thread(target=watch, daemon=True).start()
			count_call(who)
			name, args, project, k = parse(words(command))
			row["command"] = name
			if name not in ("help", "whoami"):
				project = row["project"] = choose(record, project)	# logged only when it is one of the person's
			if name == "vectors export":
				limit(EXPORT_SECONDS)
			data, row["rows"] = answer(name, args, project, k, record, who)
			person(who)	# `person-off` during a long call
			return finish(data)	# inside the lock and the time limit: a caller who does not read holds no second call open
		finally:
			lock.__exit__(None, None, None)
	except Refused as ex:
		return finish(refused=str(ex), code=ex.code)
	except (LookupError, sqlite3.Error):
		return finish(refused="no index to search, or it cannot be read", code="no-index")
	except Exception:	# no trace and no path reaches the other person
		return finish(refused="the kit cannot serve this call", code="error")
	finally:
		done.set()
		for timer in timers:
			timer.cancel()


def cli(name, args):
	"""`gate` reached through the command table: only master.py itself serves it."""
	raise KitError("gate: start it as `master.py gate --person NAME`")
