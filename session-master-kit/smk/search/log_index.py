"""The database of the log search: which session files there are, and reading what is new in them."""
import glob
import hashlib
import json
import os
import re
import sqlite3
import time

from smk.base import platform_compat as PC, suspension
from smk.base.errors import KitError
from smk.search import log_config
from smk.search.log_config import UNKNOWN, subjects
from smk.search.log_readers import File, Glance, job_name, moment, new_state
from smk.search.log_words import Moved, Stop, Write, count, forget, load_now, meta, put_meta, refresh_lists, sync_keywords, tables

CHUNK = int(os.environ.get("LOG_SEARCH_CHUNK") or 8 * 1024 * 1024)  # smaller in tests
WAIT = 30  # --background: pause while the load is above the limit
SCHEMA = "3"
# copy: other places of an entry; when its own file loses it, one of them takes over. `src` tells what the log held at the place of an
# entry, `part` (only for one of which a part is stored) which rules of the exclusions its whole text passed
MORE = ("create table if not exists copy(key blob, file int, who text, line int, off int, cwd text, src blob, part int, "
        "primary key(key, file)) without rowid",
        "create table if not exists ruleset(id integer primary key, marks text unique)")
ROWS = "select e.id, e.who, e.ts, e.project, e.job, e.text, e.cwd, e.part, f.kind, e.file from entry e left join files f on f.id=e.file"


class Env:
	"""What the readers ask while one run goes: the settings, the sessions of the providers and what the ledger knows of each job."""

	def __init__(self, c=None):
		self.settings = log_config.current()
		self._sessions = {}
		self.recall(c)

	def recall(self, c):
		"""Take the facts of the ledger which the database C has."""
		self.facts = meta(c, "facts") if c else ""
		self.known = json.loads(meta(c, "tasks", "{}")) if c else {}
		self.stored = dict(self.known)

	def __getattr__(self, name):
		return getattr(self.settings, name)

	def session_info(self, path):
		for provider in log_config.registry().providers():
			info = provider.log_session_info(path, self._sessions)
			if info is not None:
				return info
		return {}

	def learn(self, raw):
		"""Take the projects of tasks, questions and agent runs, and what the title of a question allows, from one line of the ledger. A
		damaged line may say anything about what it names."""
		known = self.known
		try:
			put = [(k, v) for k, v in (json.loads(raw.decode("utf-8", "replace")).get("put") or {}).items() if "/" not in k and isinstance(v, dict)]
		except (ValueError, AttributeError, RecursionError):
			known.update((ref.decode(), [UNKNOWN]) for ref in re.findall(rb'"([TQ][0-9]{1,9})"', raw))
			return
		self.learn_records(put)

	def learn_records(self, put):
		"""Apply the project and exclusion facts of these ledger records to this view."""
		known = self.known
		for k, v in put:
			ref, agent, tasks, named = k.split(":")[-1], v.get("agent"), v.get("tasks"), v.get("project_id")
			if re.fullmatch("Q[0-9]{1,9}", ref):  # a record without a project is one of the home
				owner = known.get(ref, ["home"])[0] if named in (None, "") else self.owner(named)
				known[ref] = self.titled(owner, v.get("title"), v.get("topic"))
			elif named in (None, ""):
				continue
			elif re.fullmatch("T[0-9]{1,9}", ref):
				known[ref] = [self.owner(named)]
			elif k.startswith("R:") and isinstance(agent, str) and agent:
				known[subjects(agent)[-1]] = [self.owner(named), *("T%d" % n for n in (tasks if isinstance(tasks, list) else ()) if type(n) is int and 0 <= n < 10 ** 9)]

	def ledgers(self):
		"""The files of the ledger, oldest first. The last one is named also when it is not there."""
		return [*sorted(glob.glob(glob.escape(self.settings.ledger + ".history") + "/*.jsonl")), self.settings.ledger]

	def read_facts(self, c, run=False):
		"""Learn what the ledger says now and the database does not have yet, from the place up to which its files are indexed. A RUN
		looks whether they changed before that place too; then, and after a change of the exclusions, all of it is read."""
		stored = {path: row for path, *row in c.execute("select path, size, mtime, offset, tail from files where kind='ledger'")}
		paths, todo, whole = self.ledgers(), [], False
		rows = {path: stored.get(path) or stored[hidden_name(path)] for path in paths if path in stored or hidden_name(path) in stored}
		sealed = rows.get(paths[-1])
		for path in paths:
			try:
				st = os.stat(path)
			except FileNotFoundError:
				continue  # no ledger yet: what it would tell counts as not known
			size, mtime, offset, tail = rows.get(path) or (None, None, 0, "")
			if size is None and path != paths[-1] and sealed and st.st_size >= sealed[2]:  # the ledger of the last time under its new name
				with open(path, "rb") as h:
					offset = sealed[2] if read_until(h, sealed[2]).hexdigest() == sealed[3] else 0
			elif path == paths[-1] and (st.st_size < offset or any(p not in rows for p in paths[:-1])):
				offset = 0
			elif run and size is not None and (size != st.st_size or mtime != st.st_mtime_ns):
				with open(path, "rb") as h:
					whole = whole or tail == "!" or read_until(h, offset).hexdigest() != tail
			elif st.st_size < offset:
				whole = True
			if st.st_size != offset:
				todo.append((path, offset))
		if whole:
			self.known, todo = {}, [(path, 0) for path in paths if os.path.exists(path)]
		for path, offset in todo:
			with open(path, "rb") as h:
				h.seek(offset)
				for raw in h:
					if raw.endswith(b"\n"):  # else it is still being written
						self.learn(raw)

	def path_of(self, path):
		"""The path of a file by the name it is kept under, None when nobody knows it."""
		if not path.startswith("#"):
			return path
		if not hasattr(self, "_hidden"):
			self._hidden = {hidden_name(p): p for p, _ in self.sources()}
		return self._hidden.get(path)

	def left_out(self, c, tails):
		"""The numbers of the files whose stored entries must go while something is excluded: conversations whose workspace is excluded or
		not known any more, with TAILS also logs whose new lines enter an excluded folder or job."""
		out = []
		if not self.excludes():
			return out
		for fid, name, kind, offset, saved in c.execute("select id, path, kind, offset, state from files where kind not in ('ledger', 'report') and "
		                                                "(exists(select 1 from entry where file=files.id) or exists(select 1 from copy where file=files.id))").fetchall():
			path, state = name, json.loads(saved or "{}")
			if kind == "antigravity":
				path = self.path_of(name)
				fresh = new_state(self, path, kind) if path else None
				if fresh is None or fresh.get("skip"):
					out.append(fid)
					continue
				state = fresh if "cwd" not in state else state
			if tails:
				path = self.path_of(path)
				try:
					size = os.stat(path).st_size if path else offset
					if size != offset and self._turns(Glance(self, path, kind, state if size > offset else new_state(self, path, kind)), offset if size > offset else 0):
						out.append(fid)
				except (OSError, ValueError):
					continue  # its log is gone: the entries stay
		return out

	def _turns(self, f, offset):
		"""A line of the file F behind OFFSET leaves out the whole file."""
		read = self.reader(f)
		with open(f.path, "rb") as h:
			h.seek(offset)
			for raw in h:
				if not raw.endswith(b"\n") or f.void:
					break
				try:
					read(raw, 1)
				except Exception:  # as in index_file()
					continue
		return f.void

	def reader(self, f):
		"""read(raw, line) for the lines of file F."""
		if f.kind == "ledger":
			return f.ledger
		provider = next(p for p in log_config.registry().providers() if p.log_kind == f.kind)
		return lambda raw, line: provider.log_line(f, raw, line)

	def sources(self, days=0):
		"""[(path, kind)]: the ledger, then the other files newest first; `days`: only files changed in the last N days."""
		out = []
		for provider in log_config.registry().providers():
			out += provider.log_sources()
		for folder in self.settings.agent_folders():
			out += [(p, "report") for p in glob.glob(os.path.join(glob.escape(folder), "*", "report.md"))]
		got = []
		for path, kind in set(out):
			try:
				got.append((os.stat(path).st_mtime_ns, path, kind))
			except (OSError, ValueError):
				pass
		got.sort(reverse=True)
		if days:
			got = [g for g in got if g[0] > (time.time() - days * 86400) * 1e9]
		return [(p, "ledger") for p in self.ledgers()] + [(p, k) for _, p, k in got]


def opened():
	db = log_config.current().db
	c = sqlite3.connect(db, timeout=60, isolation_level=None)
	os.chmod(db, 0o600)
	for pragma in ("busy_timeout=60000", "temp_store=memory", "secure_delete=on", "synchronous=normal", "cache_size=-65536",
	               "mmap_size=268435456"):
		c.execute("pragma " + pragma)
	return c


def schema(c):
	try:
		return (c.execute("select v from meta where k='schema'").fetchone() or [""])[0]
	except sqlite3.OperationalError:
		return ""


def _columns(c, table):
	return {r[1] for r in c.execute(f"pragma table_info({table})")}


def complete(c):
	return {"tail", "kind"} <= _columns(c, "files") and {"cwd", "src", "part"} <= _columns(c, "entry") and "part" in _columns(c, "copy")


def key_of(who, ts, project, job, text):
	"""Equal records have one key: forked sessions repeat them, a final message is also the report of its job."""
	ident = job if who == "agent" else f"{ts[:16]}|{job}"
	return hashlib.sha1(f"{who}|{ident}|{project}|{' '.join(text.split())}".encode("utf-8", "replace")).digest()[:10]


def _add_parts(c):
	"""Give a database of an earlier version the later columns. Its files are read again, what is stored is tested again; of a stored
	text nobody knows whether it is the whole one."""
	c.execute("begin immediate")
	for table, column, kind in (("files", "tail", "text"), ("files", "kind", "text"), ("entry", "cwd", "text"), ("entry", "src", "blob"),
	                            ("entry", "part", "int")):
		if column not in _columns(c, table):
			c.execute(f"alter table {table} add column {column} {kind}")
	c.execute("drop table if exists copy")
	for sql in MORE:
		c.execute(sql)
	c.execute("update entry set part=?", (ruleset(c, ()),))
	rows = c.execute("select id, who, ts, project, job, text from entry").fetchall()
	c.executemany("update or ignore entry set key=? where id=?", [(key_of(*(x or "" for x in r[1:])), r[0]) for r in rows])
	c.execute("update files set tail='!', size=-1, state='{}'")
	ledgers = [(n,) for n, path in c.execute("select id, path from files") if log_config.current().is_ledger(path)]
	c.executemany("update files set kind='ledger' where id=?", ledgers)
	c.execute("delete from meta where k in ('excluded', 'words_id', 'last_index', 'tasks', 'filter')")
	if c.execute("select 1 from sqlite_master where name='word'").fetchone():
		c.execute("delete from word")
	c.execute("commit")


def connect():
	os.umask(0o077)
	db = log_config.current().db
	os.makedirs(os.path.dirname(db), mode=0o700, exist_ok=True)
	c = opened()
	if schema(c) == SCHEMA and complete(c):
		return c
	with PC.state_files().locked(db, 60, ".init", record=False):  # one first run creates the tables; the others wait for it
		if schema(c) == SCHEMA:
			if not complete(c):
				_add_parts(c)
			return c
		if c.execute("select 1 from sqlite_master where name='entry'").fetchone():  # an older layout is set aside, not lost
			c.execute("pragma wal_checkpoint(truncate)")
			c.close()
			kept, n = db + ".old", 1
			while os.path.exists(kept):
				n += 1
				kept = f"{db}.old{n}"
			PC.replace_atomic(db, kept)
			for suffix in ("-wal", "-shm"):
				if os.path.exists(db + suffix):
					os.remove(db + suffix)
			c = opened()
		c.execute("pragma page_size=16384")
		c.execute("pragma journal_mode=wal")
		c.executescript("""
		create table if not exists meta(k text primary key, v text);
		create table if not exists files(id integer primary key, path text unique, size int, mtime int, offset int, line int, head text,
		                                 state text, tail text, kind text);
		create table if not exists entry(id integer primary key, key blob unique, ts text, project text, task text, job text, who text,
		                                 file int, line int, off int, text text, cwd text, src blob, part int);
		create index if not exists entry_file on entry(file, line);
		create index if not exists entry_job on entry(job);
		create virtual table if not exists fts using fts5(text, job, content='entry', content_rowid='id', tokenize='porter unicode61');
		create trigger if not exists entry_ai after insert on entry begin
		  insert into fts(rowid,text,job) values(new.id,new.text,new.job); end;
		create trigger if not exists entry_ad after delete on entry begin
		  insert into fts(fts,rowid,text,job) values('delete',old.id,old.text,old.job); end;
		""")
		for sql in MORE:
			c.execute(sql)
		c.execute("insert or replace into meta values('schema', ?)", (SCHEMA,))
	return c


def hidden_name(path):
	"""The name under which a file is kept whose own name must stay out."""
	return "#" + hashlib.sha1(path.encode("utf-8", "replace")).hexdigest()


def ruleset(c, marks):
	"""The number under which the rules MARKS are kept."""
	marks = json.dumps(marks)
	c.execute("insert or ignore into ruleset(marks) values(?)", (marks,))
	return c.execute("select id from ruleset where marks=?", (marks,)).fetchone()[0]


def rejudge(c, s, known, rows):
	"""Test the stored entries ROWS (answers of the query ROWS) under the settings S and what the ledger now KNOWs, in the transaction
	of the caller: each gets the project it has now, one which may not stay goes. One of which only a part is stored stays only while its
	whole text passed every rule of today; else its log is read again."""
	passed = {n: set(json.loads(marks)) for n, marks in c.execute("select id, marks from ruleset")}
	gone, asked = [], {}
	for ident, who, ts, project, job, text, cwd, part, kind, fid in rows:
		kept = s.again(known, kind, project, job, cwd, text)
		if kept is None or part is not None and not passed.get(part, set()).issuperset(kept.marks) or moment(ts) != ts or job_name(job) != job:
			gone.append((ident,))
			if kind == "ledger":
				asked.setdefault(fid, set()).add(text.split(" ", 1)[0])
		elif kept.project != project and not c.execute("update or ignore entry set project=?, key=? where id=?", (
				kept.project, key_of(who, ts, kept.project, job, text), ident)).rowcount:
			gone.append((ident,))  # the same entry is there already
	if gone:
		c.execute("create temp table if not exists gone(id integer primary key)")
		c.execute("delete from gone")
		c.executemany("insert into gone values(?)", gone)
		forget(c, "id in (select id from temp.gone)")
		clear(c)
	for fid, names in asked.items():  # when the ledger says something else about these questions, their answers are read again
		state = json.loads(c.execute("select state from files where id=?", (fid,)).fetchone()[0] or "{}")
		c.execute("update files set state=? where id=?", (json.dumps(dict(state, tasks=sorted(names.union(state.get("tasks", ()))))), fid))
	c.execute("delete from copy where key not in (select key from entry)")


def clear(c):
	"""Something excluded was removed in this transaction: the word lists lose what nobody says any more, and sweep() has work."""
	c.execute("delete from vec where w not in (select w from word)")
	c.execute("delete from related where w not in (select w from word) or r not in (select w from word)")
	put_meta(c, "sweep", time.time_ns())


def sweep(c):
	"""Take removed text out of the database file too. What a reader in the way prevents, the next run or query does."""
	todo = meta(c, "sweep")
	if not todo:
		return
	try:
		c.execute("pragma busy_timeout=2000")
		c.execute("insert into fts(fts) values('optimize')")
		c.execute("vacuum")
		if not c.execute("pragma wal_checkpoint(truncate)").fetchone()[0]:
			c.execute("delete from meta where k='sweep' and v=?", (todo,))
	except sqlite3.OperationalError:
		pass
	finally:
		c.execute("pragma busy_timeout=60000")


def apply_exclusions(c):
	"""When the exclusions changed: remove what they now leave out, and read every file again under them. All in one transaction. The
	settings are read again inside it: who holds the lock has the newest ones, so an older process cannot bring its own back."""
	if meta(c, "excluded") != log_config.current().stamp:
		tables(c)
		c.execute("begin immediate")
		try:
			s = log_config.reload()
			if meta(c, "excluded") != s.stamp:
				_apply(c, s)
			c.execute("commit")
		except BaseException:
			c.execute("rollback")
			raise
	sweep(c)


def _apply(c, s):
	count(c)
	known = {name: [s.owner(owners[0]), *owners[1:]] for name, owners in json.loads(meta(c, "tasks", "{}")).items() if owners}
	put_facts(c, known)
	rejudge(c, s, known, c.execute(ROWS).fetchall())
	# what is left of the files: no commands which wait for a result, no names of what is out
	c.execute("delete from copy")
	c.execute("delete from files where id not in (select file from entry)")
	for fid, path, state in c.execute("select id, path, state from files").fetchall():
		name = path if path.startswith("#") or s.nameable(path) else hidden_name(path)
		c.execute("update files set tail='!', size=-1, state=?, path=? where id=?", (_tasks_only(state), name, fid))
	c.execute("delete from kw")
	c.execute("delete from meta where k in ('kw_stamp', 'co_at')")
	c.execute("delete from related where src='co'")
	clear(c)
	put_meta(c, "excluded", s.stamp)


def _tasks_only(state):
	"""Of the state of a file only the marks of its jobs."""
	tasks = json.loads(state or "{}").get("tasks")
	return json.dumps({"tasks": tasks} if tasks else {})


def put_facts(c, known):
	"""Keep what the ledger says, under a new number (see Write). Returns the number."""
	put_meta(c, "tasks", json.dumps(known))
	put_meta(c, "facts", time.time_ns())
	return meta(c, "facts")


def drop_entries(c, env, fid, who=""):
	"""Take the entries of the file FID out (of the kind WHO); one which stands in another file too goes over to that file, when it may
	stay there."""
	moved = []
	kind, args = (" and who=?", (fid, who)) if who else ("", (fid,))
	c.execute("delete from copy where file=?" + kind, args)
	for ident, key in c.execute("select id, key from entry where file=?" + kind + " and key in (select key from copy)", args).fetchall():
		other = c.execute("select file, line, off, cwd, src, part from copy where key=? order by file limit 1", (key,)).fetchone()
		c.execute("update entry set file=?, line=?, off=?, cwd=?, src=?, part=? where id=?", (*other, ident))
		c.execute("delete from copy where key=? and file=?", (key, other[0]))
		moved.append(ident)
	forget(c, "file=?" + kind, args)
	if moved and env.excludes():
		rejudge(c, env.settings, env.known, [row for ident in moved for row in c.execute(ROWS + " where e.id=?", (ident,))])


def store(c, f, fid):
	rows = f.rows
	if f.final:
		drop_entries(c, f.env, fid, "agent")
		rows = rows + [f.final]
	for row in rows:
		who, ts, project, task, job, line, off, text, cwd, src, marks = (
			x.encode("utf-8", "replace").decode() if isinstance(x, str) else x for x in row)
		key, part = key_of(who, ts, project, job, text), None if marks is None else ruleset(c, marks)
		if not c.execute("insert or ignore into entry(key,ts,project,task,job,who,file,line,off,text,cwd,src,part) "
		                 "values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
		                 (key, ts, project, task, job, who, fid, line, off, text, cwd, src, part)).rowcount:
			if c.execute("select file from entry where key=?", (key,)).fetchone()[0] != fid:
				c.execute("insert or replace into copy values(?,?,?,?,?,?,?,?)", (key, fid, who, line, off, cwd, src, part))
	f.rows, f.final = [], None


def save_tasks(c, env):
	"""Keep what the ledger says now, in the transaction of the caller. The entries of a task, question or job which changed are tested
	again, and the files which name it are read again."""
	old = env.stored
	changed = {name for name in old.keys() | env.known.keys() if old.get(name) != env.known.get(name)}
	if not changed:
		return
	changed.update([name for name, owners in env.known.items() if changed.intersection(owners)])
	env.facts, env.stored = put_facts(c, env.known), dict(env.known)
	files = {}
	for fid, state in c.execute("select id, state from files where state like '%\"tasks\"%'").fetchall():
		if changed.intersection(json.loads(state).get("tasks") or ()):
			files[fid] = state
	jobs = {job for job, in c.execute("select distinct job from entry where job<>''") if changed.intersection(subjects(job))}
	rows = [row for job in jobs for row in c.execute(ROWS + " where e.job=?", (job,))]
	rows += [row for fid in files for row in c.execute(ROWS + " where e.file=?", (fid,)) if row[4] not in jobs]
	if any(name[0] == "Q" for name in changed):
		rows += [row for row in c.execute(ROWS + " where f.kind='ledger'") if row[5].split(" ", 1)[0] in changed]
	rejudge(c, env.settings, env.known, {row[0]: row for row in rows}.values())
	for fid, state in files.items():
		c.execute("update files set tail='!', size=-1, state=? where id=?", (_tasks_only(state), fid))
		c.execute("delete from files where id=? and id not in (select file from entry)", (fid,))


def withdraw(c, env, files):
	"""Take the entries of FILES out, in the transaction of the caller; the next run reads these files again."""
	for fid in files:
		drop_entries(c, env, fid)
		state = c.execute("select state from files where id=?", (fid,)).fetchone()[0]
		c.execute("update files set tail='!', size=-1, state=? where id=?", (_tasks_only(state), fid))
	if files:
		clear(c)


def news(c, env):
	"""(the ledger says something new, the files to withdraw): what must be done before a query may answer, while something is
	excluded. It is read from the ledger, the lists of the conversations and the new lines of the logs."""
	try:
		env.read_facts(c)
	except OSError:  # it says to which projects the tasks belong
		raise KitError("the ledger cannot be read")
	return env.known != env.stored, env.left_out(c, tails=True)


def behind(c):
	"""The database C has entries which may not be shown any more."""
	env = Env(c)
	return env.excludes() and any(news(c, env))


def catch_up(c):
	"""Take these out, in one transaction, before the next run reads the logs."""
	if not log_config.current().excludes():
		return
	c.execute("begin immediate")
	try:
		env = Env(c)
		_, files = news(c, env)
		save_tasks(c, env)
		withdraw(c, env, files)
		c.execute("commit")
	except BaseException:
		c.execute("rollback")
		raise
	sweep(c)


def busy():
	return load_now() > log_config.current().max_load


def read_until(h, offset):
	"""The hash of the first OFFSET bytes of H, which stands behind them then."""
	digest = hashlib.blake2b(digest_size=16)
	while offset > 0:
		data = h.read(min(offset, 1 << 20))
		if not data:
			break
		digest.update(data)
		offset -= len(data)
	return digest


def index_file(c, env, path, kind, deadline, counter, wait_load=False):
	"""Index what is new in one file; each chunk and its offset are one transaction. False = nothing new."""
	st = os.stat(path)
	hidden = hidden_name(path)
	row = c.execute("select size, mtime, offset, line, tail, state, id from files where path in (?,?)",
	                (path.encode("utf-8", "replace").decode(), hidden)).fetchone()
	unchanged = bool(row) and row[0] == st.st_size and row[1] == st.st_mtime_ns
	if unchanged and kind != "antigravity":  # most files of a round: nothing more is read or parsed for them
		return False
	fresh = new_state(env, path, kind)
	if fresh is None:
		return False  # not to be judged yet: asked again in the next run
	saved = json.loads(row[5] or "{}") if row else {}
	same = saved.get("start") == fresh.get("start")  # what is known about a conversation can change while its file does not
	if unchanged and same:
		return False
	fid = row[6] if row else None
	with open(path, "rb") as h:
		offset, line, state, digest = 0, 0, None, None
		if row and same and row[4] != "!" and kind != "report" and st.st_size >= row[2]:  # appended to, when all bytes read before are the same
			digest = read_until(h, row[2])
			if digest.hexdigest() == row[4]:
				offset, line, state = row[2], row[3], saved
		replaced = bool(row) and state is None
		if state is None:
			h.seek(0)
			state, digest = fresh, read_until(h, 0)
		f = File(env, path, kind, state)
		read = None if kind == "report" else env.reader(f)
		while True:
			pause(wait_load)
			if suspension.active():
				raise Stop(suspension.ERROR)
			if deadline and time.time() > deadline:
				raise Stop("time budget used up")
			done, size = True, 0
			if kind == "report":
				f.report(h.read())
				offset = st.st_size
			else:
				for raw in h:
					if not raw.endswith(b"\n"):
						break  # still being written
					line += 1
					f.off, f.raw = offset, raw
					offset += len(raw)
					size += len(raw)
					digest.update(raw)
					said = len(f.said)
					try:
						read(raw, line)
					except Exception:  # one broken record never stops the index, and nothing of it is stored
						del f.said[said:]
					if size >= CHUNK:
						done = False
						break
			f.settle()
			tail, saved = digest.hexdigest(), f.saved()
			if "cwd" in f.state and "cwd" not in saved:  # not to be stored: the next change reads the file from its start
				tail = "!"
			if suspension.active():
				raise Stop(suspension.ERROR)
			with Write(c, env.facts):
				if fid is None:
					fid = c.execute("insert into files(path, kind) values(?,?) returning id", (hidden, kind)).fetchone()[0]
				if replaced or f.void:
					drop_entries(c, env, fid)
					if env.excludes():  # what was stored may be what is out now
						clear(c)
				store(c, f, fid)
				show = env.nameable(path) and (not f.state.get("excluded")
				                               or c.execute("select 1 from entry where file=? limit 1", (fid,)).fetchone())
				c.execute("update files set path=?, size=?, mtime=?, offset=?, line=?, head='', state=?, tail=?, kind=? where id=?",
				          (path if show else hidden, st.st_size if done else -1, st.st_mtime_ns, offset, line, json.dumps(saved), tail, kind, fid))
			replaced = f.void = False
			counter[0] += 1
			if counter[0] == int(os.environ.get("LOG_SEARCH_DIE_AFTER") or 0):
				os._exit(9)  # tests only: an interrupted run
			if done:
				return True


def pause(wait_load):
	while busy():
		if not wait_load:
			raise Stop("load above %g" % log_config.current().max_load)
		time.sleep(WAIT)


def run_index(c, max_seconds=0, wait=True, days=0, wait_load=False):
	"""(files changed, why stopped or '')."""
	try:
		with PC.state_files().locked(log_config.current().db, 3600 if wait else 0, ".lock", record=False):
			return _run(c, max_seconds, wait, days, wait_load)
	except PC.state_files().LockTimeout:
		return 0, "another run is indexing"


def _learn(c, env, listed):
	"""The first step of a run: what the ledger says to its end, before anything is decided by it, and what must go for that. LISTED: the
	ledger files of this run."""
	while True:
		try:
			env.read_facts(c, run=True)
			if listed != env.ledgers():
				raise OSError("the ledger moved")
		except OSError:  # it says to which projects the tasks belong
			if env.excludes():
				raise Stop("the ledger cannot be read")
			env.recall(c)
		try:
			if suspension.active():
				raise Stop(suspension.ERROR)
			with Write(c, env.facts):
				save_tasks(c, env)
				withdraw(c, env, env.left_out(c, tails=False))
			return
		except Moved:
			env.recall(c)


def _run(c, max_seconds, wait, days, wait_load):
	if busy() and not wait_load:
		return 0, "load above %g" % log_config.current().max_load
	tables(c)
	env = Env(c)
	deadline = time.time() + max_seconds if max_seconds else 0
	changed, why, counter = 0, "", [0]
	try:
		listed = env.sources(days)
		_learn(c, env, [path for path, kind in listed if kind == "ledger"])
		for path, kind in listed:
			if suspension.active():
				raise Stop(suspension.ERROR)
			try:
				while True:
					try:
						changed += index_file(c, env, path, kind, deadline, counter, wait_load)
						break
					except Moved:  # a query brought newer facts: decide again
						env.recall(c)
			except FileNotFoundError:
				continue  # gone since it was listed, or no ledger yet
			except (OSError, ValueError):
				if kind == "ledger" and env.excludes():
					raise Stop("the ledger cannot be read")
		if not days and not suspension.active():
			put_meta(c, "last_index", time.time())
			sync_keywords(c)
			refresh_lists(c, step=not wait, deadline=deadline)
	except Stop as e:
		why = str(e)
	if not suspension.active():
		sweep(c)
	return changed, why
