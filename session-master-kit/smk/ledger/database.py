"""SQLite index of the project ledger. The text ledger is the truth; the index can be rebuilt from it at any time.

The table `claims` is the exception: it holds the file claims of parallel agents (smk.session.file_locks), which exist only
here. A rebuild carries them over; deleting the database by hand drops them, so agents must claim their files again.

The table `events` holds every revision line; `vals` and `ids` hold the state they produce and change in the same transaction,
and so does `requests`: SMK server request id -> its first event (the check that a repeated request is not saved twice).
A writer, under the ledger lock, appends the revision line to the active file and flushes it to disk, then commits the event and
its state, and only then returns the revision ("saved"). So the database never holds an event the file lacks. `sync` compares
both before every write and every read:

- unchanged since the last write (names and stat of the sealed segments and of the active file) -> nothing is read;
- the file has events after the last one of the database (a writer stopped between the two steps, a database restored from a
  backup) -> the writer imports them, readers replay them in memory;
- a last line that is no whole revision is a write in progress or one cut off by a crash: readers leave it out (one notice),
  the writer moves it to `<database>.cut-TIME` and truncates the file (it was never saved); when it is the start of the last
  saved event of the database, readers use the database line and the writer completes the file from it;
- the file lacks an event of the database or holds it differently (an older copy from git, a hand edit) -> KitError naming the
  event; nothing is written and nothing is shown until the file is restored or the database is deleted;
- the database is missing, proven damaged, of another schema or of another ledger -> the writer rebuilds it from the file (a copy of
  a damaged one is kept as `NAME.bad-TIME`); readers restore from the file meanwhile. One that cannot be read now stops the writer.

`vals.pos` repeats the key order of a restore from the text ledger (snapshot keys, keys added later, then the old question
turns of the `.past` side file in the band from PAST), so the projections iterate in the same order.
Python 3.12+: connections use `autocommit=True` and explicit `BEGIN IMMEDIATE` ... `COMMIT`. Rollback journal (not WAL):
readers open the database read-only and so never create or change a file (a read-only WAL reader leaves `-wal` and `-shm`
behind); read commands and dry runs write nothing. `synchronous=FULL` (the SQLite default for a rollback journal;
NORMAL measured no faster): a commit lost to a power cut only leaves the database older than the file, and the next writer
imports the missing events."""
from contextlib import closing, contextmanager, suppress
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import time

from smk.base.errors import KitError
from smk.base import platform_compat as PC
from smk.ledger import busy, revisions as R
from smk.ledger.wire import _line, _value, prior as _prior
from smk.ledger.busy import transaction as _transaction

SCHEMA = "3"
PAST = 1 << 40
CLAIMS = "CREATE TABLE IF NOT EXISTS claims(path TEXT PRIMARY KEY, claim TEXT NOT NULL) WITHOUT ROWID"
BUSY_MS = 10000
PRAGMAS = ("journal_mode=DELETE", "synchronous=FULL")	# every writer connection, the only tuning place (measurements: design.md "Tuning")
_SHARED = {}	# database path -> (key, state): the last shared state of this process; readers must not change it


def _connect(db, readonly=False):
	"""One connection in autocommit mode; transactions are explicit."""
	if readonly:
		con = sqlite3.connect(Path(db).absolute().as_uri() + "?mode=ro", uri=True, autocommit=True, timeout=BUSY_MS / 1000)
	else:
		con = sqlite3.connect(db, autocommit=True, timeout=BUSY_MS / 1000)
	try:
		for pragma in () if readonly else PRAGMAS:
			con.execute("PRAGMA " + pragma)
		con.execute("PRAGMA busy_timeout=%d" % BUSY_MS)
	except BaseException:
		con.close()	# Windows cannot move a damaged file aside while it is open
		raise
	return con


def _create(con):
	"""Tables of the schema."""
	con.execute("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT NOT NULL)")
	con.execute("CREATE TABLE events(n INTEGER PRIMARY KEY, raw BLOB NOT NULL)")
	con.execute("CREATE TABLE vals(key TEXT PRIMARY KEY, pos INTEGER NOT NULL, version INTEGER NOT NULL, kjson TEXT NOT NULL, value TEXT NOT NULL)")
	con.execute("CREATE TABLE ids(kind TEXT PRIMARY KEY, next INTEGER NOT NULL)")
	con.execute("CREATE TABLE requests(rid TEXT PRIMARY KEY, n INTEGER NOT NULL) WITHOUT ROWID")
	con.execute(CLAIMS)


def _rows(con, table):
	"""All rows of TABLE on the connection CON; [] in a database without it."""
	found = con.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone()
	return con.execute("SELECT * FROM " + table).fetchall() if found else []


def _meta(con):
	"""The meta table as a dict; {} for a database without it."""
	return {k: json.loads(v) for k, v in _rows(con, "meta")}


def _set_meta(con, **values):
	"""Upsert meta values (JSON)."""
	con.executemany("INSERT INTO meta VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
	                [(k, json.dumps(v)) for k, v in values.items()])


def _history(path):
	"""Sorted [(name, stat)] of the sealed segments."""
	try:
		return sorted((e.name, _stat(e.path)) for e in os.scandir(str(path) + ".history") if e.name.endswith(".jsonl"))
	except FileNotFoundError:
		return []


def _stat(path):
	"""(size, mtime_ns, inode) of a file, None when it is missing."""
	try:
		st = os.stat(path)
	except FileNotFoundError:
		return None
	return [st.st_size, st.st_mtime_ns, st.st_ino]


def _record(con, path, end, settled=True):
	"""The database now holds the file up to event END. SETTLED: the active file holds only whole lines ending with a line end,
	so the next writer may append without reading it; otherwise the stat is left out and the next use compares the file."""
	history = _history(path)
	_set_meta(con, mark=dict(archives=[name for name, _ in history], sealed=[st for _, st in history],
	                         stat=_stat(path) if settled else None, end=end))


def _same_file(path, mark):
	"""Fast path: nothing changed since the mark (names and stat of the sealed segments, stat of the active file)."""
	if not (mark and mark.get("stat") and mark["stat"] == _stat(path)):
		return False
	history = _history(path)
	return mark["archives"] == [name for name, _ in history] and mark.get("sealed") == [st for _, st in history]


def _unchanged(mark, archives):
	"""Names of the leading sealed segments that are as the mark saw them (same names, same stat): not read again."""
	names, stats = (mark or {}).get("archives") or [], (mark or {}).get("sealed") or []
	old = []
	for i, part in enumerate(archives):
		if i >= len(names) or i >= len(stats) or names[i] != part.name or stats[i] != _stat(part):
			break
		old.append(part.name)
	return old


def _ids(con):
	"""Next T/Q/M numbers in the order of revisions.State."""
	got = dict(con.execute("SELECT kind, next FROM ids"))
	return {k: got.get(k, 1) for k in ("T", "Q", "M")}


def _top(con):
	"""Number of the last event, 0 for none."""
	return con.execute("SELECT COALESCE(MAX(n), 0) FROM events").fetchone()[0]


def _state(con):
	"""The full revisions.State held by the database."""
	rows = con.execute("SELECT kjson, value, key, version FROM vals ORDER BY pos").fetchall()
	state = R.State()
	state.values = R._decode("{" + ",".join(k + ":" + v for k, v, _, _ in rows) + "}")
	state.versions = {key: version for _, _, key, version in rows}
	state.next_ids = _ids(con)
	state.n = _top(con)
	state.hydrate(state.values)
	return state


def _advance(con, hit, key):
	"""The state for KEY made from the last one HIT = (its key, its state) and the events saved since; None when it does not lead
	there: another build of the database, a seal, another last event, or events that were only in the file."""
	old, state = hit or (None, None)
	if not old or old[2] or old[4] != key[4] or old[0] >= key[0] or json.loads(old[1])["archives"] != json.loads(key[1])["archives"]:
		return None
	rows = con.execute("SELECT raw FROM events WHERE n >= ? ORDER BY n", (old[0],)).fetchall()
	if rows[0][0] != old[5]:
		return None
	return R.advanced(state, [raw for raw, in rows[1:]], [k for k, in con.execute("SELECT key FROM vals WHERE pos >= ? ORDER BY pos", (PAST,))])


def _apply(con, rows):
	"""Add revisions [(row, raw)] to the open transaction: event, values, versions, IDs. Validated as revisions.State does."""
	light = R.State()
	light.n, light.next_ids = _top(con), _ids(con)
	pos = con.execute("SELECT COALESCE(MAX(pos), 0) + 1 FROM vals WHERE pos < ?", (PAST,)).fetchone()[0]
	for row, raw in rows:
		light.values = {}
		_prior(con, light, row)
		light.apply(row)
		con.execute("INSERT INTO events VALUES(?, ?)", (row["n"], raw))
		con.executemany("INSERT INTO vals VALUES(?, ?, ?, ?, ?) ON CONFLICT(key) DO UPDATE SET version=excluded.version, value=excluded.value, "
		                "pos=CASE WHEN vals.pos >= %d THEN excluded.pos ELSE vals.pos END" % PAST,
		                [(key, pos + i, row["n"], json.dumps(key, ensure_ascii=False), _value(value)) for i, (key, value) in enumerate(row["put"].items())])
		pos += len(row["put"])
	_add_requests(con, [(row["n"], row) for row, _ in rows])
	con.executemany("INSERT INTO ids VALUES(?, ?) ON CONFLICT(kind) DO UPDATE SET next=excluded.next", list(light.next_ids.items()))


def _add_requests(con, rows):
	"""Index the SMK server request ids of ROWS [(n, revision)]; a request with several events keeps its first one."""
	con.executemany("INSERT OR IGNORE INTO requests VALUES(?, ?)", [(row["req"], n) for n, row in rows if isinstance(row.get("req"), str)])


def has_request(db, rid):
	"""True when an event of the SMK server request RID is in the database DB; a database of an older schema is scanned."""
	try:
		with closing(_connect(db, readonly=True)) as con:
			if _meta(con).get("schema") == SCHEMA:
				return con.execute("SELECT 1 FROM requests WHERE rid=?", (rid,)).fetchone() is not None
			return con.execute("SELECT 1 FROM events WHERE instr(CAST(raw AS TEXT), ?) > 0 LIMIT 1", (rid,)).fetchone() is not None
	except sqlite3.Error:
		return False


def covered(db):
	"""The last revision the database DB holds with its request ids, 0 when it cannot be read."""
	with suppress(sqlite3.Error), closing(_connect(db, readonly=True)) as con:
		return con.execute("SELECT COALESCE(MAX(n), 0) FROM events WHERE EXISTS(SELECT 1 FROM sqlite_master WHERE name='requests')").fetchone()[0]
	return 0


def read_claims(con):
	"""The file claims {path: record} on the connection CON; {} in a database without the table."""
	return {path: json.loads(claim) for path, claim in _rows(con, "claims")}


def write_claims(con, claims):
	"""Make CLAIMS {path: record} the file claims, inside the transaction of `claims_transaction`."""
	con.execute("DELETE FROM claims")
	con.executemany("INSERT INTO claims VALUES(?, ?)", [(path, _value(claim)) for path, claim in claims.items()])


def kept(db, damaged=False):
	"""The file claims of the database DB; {} for a missing one. sqlite3.Error when they cannot be read, except in a DAMAGED one whose claims
	are damaged too. A writer killed during its commit leaves a journal that only a writable connection can roll back."""
	for readonly in (True, False) if _stat(db) else ():
		try:
			with closing(_connect(db, readonly)) as con:
				return read_claims(con)
		except sqlite3.Error as ex:
			if busy.is_busy(ex) or not readonly and not (damaged and busy.is_damage(ex)):
				raise
	return {}


@contextmanager
def claims_transaction(db, wait):
	"""One write transaction for the file claims; sqlite3.OperationalError when the database stays busy for WAIT seconds."""
	with closing(_connect(db)) as con:
		con.execute("PRAGMA busy_timeout=%d" % (wait * 1000))
		with _transaction(con):
			con.execute(CLAIMS)
			yield con


def ensure(path, db):
	"""Create or rebuild the database when it is not usable; the caller holds the ledger lock."""
	with busy.refusal(db, BUSY_MS / 1000):
		_open_writer(path, db).close()


def _restore_order(path):
	"""Key order of a restore of the text ledger: resident keys, then the unresolved old turns."""
	archives, data = R._parts(path)
	values = R._restore(archives, data).values
	return (list(values.values_by_key), list(values.missing)) if isinstance(values, R._Values) else (list(values), [])


def _reorder(con, path):
	"""After a seal: number `pos` as a restore from the new snapshot orders the keys (keys only in the database follow)."""
	normal, past = _restore_order(path)
	known = set(normal) | set(past)
	rest = [k for (k,) in con.execute("SELECT key FROM vals ORDER BY pos") if k not in known]
	con.executemany("UPDATE vals SET pos=? WHERE key=?", [(i + 1, k) for i, k in enumerate(normal + rest)] +
	                [(PAST + i, k) for i, k in enumerate(past)])


def _lost(con, path, db, n, how):
	"""The text ledger lacks saved event N or holds it differently: report it, write nothing."""
	raw = con.execute("SELECT raw FROM events WHERE n=?", (n,)).fetchone()
	try:
		row = json.loads(raw[0])
		what = " (%s by %s at %s: %s)" % (row["op"], row["by"], row["ts"], ", ".join(list(row["put"])[:4]))
	except (TypeError, ValueError, KeyError):
		what = ""
	return KitError("Ledger database: %s %s saved event %d%s. Nothing was written. Restore the file (for example from git), or, "
	                "to accept the file as it is, delete %s and the next command rebuilds the database from it (the file claims in it are lost)." % (path, how, n, what, db))


def _read_active(path):
	"""Bytes of the active file as they are on disk, b"" when it is missing."""
	try:
		return R.state_files._read_bytes(str(path))
	except FileNotFoundError:
		return b""


def _compare(con, path, db, mark):
	"""The text ledger against the database: (events of the file the database lacks [(row, raw)], archives, active data).
	Sealed segments the mark names are not read again; KitError when the file lacks or changed an event of the database."""
	archives, data = R._parts(path)
	old = _unchanged(mark, archives)
	start = int(old[-1].split("-")[1]) if old else 0
	lines = []
	for part in archives[len(old):]:
		first, last = (int(x) for x in part.name.split("-")[:2])
		got = R._verified(part).splitlines()
		if first != start + len(lines) + 1 or last - first + 1 != len(got):
			raise KitError("Broken ledger history at %s" % part)
		lines += got
	lines += data.splitlines()
	top = _top(con)
	stored = dict(con.execute("SELECT n, raw FROM events WHERE n > ?", (start,)))
	new = []
	for i, line in enumerate(lines):
		n = start + i + 1
		if n <= top:
			if _line(stored[n]) != _line(line):
				raise _lost(con, path, db, n, "holds a changed copy of")
			continue
		row = R._decode(line)
		if not isinstance(row, dict) or row.get("n") != n:
			raise KitError("Invalid ledger revision. Expected v2 sequence %d." % n)
		new.append((row, _line(line) + b"\n"))
	if start + len(lines) < top:
		cut = R._CUT.get(path)
		if start + len(lines) + 1 == top and cut and _line(stored[top]).startswith(cut):
			R._CUT.pop(path)	# the last saved event, cut short on disk (for example by a power loss): the database holds it
			data += _line(stored[top]) + b"\n"
		else:
			raise _lost(con, path, db, start + len(lines) + 1, "lacks")
	return new, archives, data


def _aside(db, kind):
	"""A free name DB.KIND-TIME for bytes kept aside; a second one within the same second gets -2, -3, ..."""
	first = name = "%s.%s-%s" % (db, kind, time.strftime("%Y%m%d-%H%M%S"))
	n = 1
	while os.path.lexists(name):
		n += 1
		name = "%s-%d" % (first, n)
	return name


def _settle(path, db, data, disk):
	"""Make the active file hold DATA (its whole lines) and end with a line end. A last write cut off by a crash was never saved:
	its bytes go to DB.cut-TIME; a cut-short line of a saved event is completed (DATA continues DISK). A seal stopped before it
	emptied the active file (DATA empty, DISK the sealed lines) is finished."""
	if R._complete(disk) != disk:
		R._NOTICED.add(path)
		R._CUT.pop(path, None)
		if data.startswith(disk):
			print("Ledger database: the last line of %s was cut short; completed it from the database." % path, file=sys.stderr)
		else:
			cut = _aside(db, "cut")
			R.state_files.write_file(cut, disk[len(R._complete(disk)):])
			print("Ledger database: the last line of %s was cut off by a crash and never saved; kept as %s." % (path, cut), file=sys.stderr)
	if data and not data.endswith(b"\n"):
		data += b"\n"
	R.state_files.write_file(str(path), data)
	return data


def sync(con, path, db):
	"""Writer side, under the ledger lock: bring the database up to the text ledger (see module text). Returns the active bytes
	when they were read, None when the file is as the last write left it (whole lines, a line end at the end)."""
	mark = _meta(con).get("mark")
	if _same_file(path, mark):
		return None
	new, archives, data = _compare(con, path, db, mark)
	disk = _read_active(path)
	if disk != data or not data.endswith(b"\n") and data:
		data = _settle(path, db, data, disk)
	with _transaction(con):
		if new:
			_apply(con, new)
		if [p.name for p in archives] != (mark or {}).get("archives"):
			_reorder(con, path)
		_record(con, path, _top(con))
	return data


_flush = PC.flush_to_disk	# to the disk itself: F_FULLFSYNC on macOS, else fsync


def _append(path, data, raw):
	"""Append one revision line to the active file (DATA = its bytes when read, None when it ends with a line end) and flush it
	to disk. A failed write is cut back, so no part of it stays behind; a crash in between leaves a cut line the next writer removes."""
	os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
	fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o666)
	try:
		size = os.fstat(fd).st_size
		buf = memoryview((b"\n" if data and not data.endswith(b"\n") else b"") + raw)
		try:
			while buf:
				buf = buf[os.write(fd, buf):]
			_flush(fd)
		except BaseException:
			try:
				os.ftruncate(fd, size)
			except OSError:
				pass
			raise
	finally:
		os.close(fd)


def _file_events(path):
	"""All revision lines of the text ledger with their numbers: [(n, raw)], every sealed segment verified."""
	archives, data = R._parts(path)
	out, n = [], 0
	for part in archives:
		first, last = (int(x) for x in part.name.split("-")[:2])
		lines = R._verified(part).splitlines()
		if first != n + 1 or last - first + 1 != len(lines):
			raise KitError("Broken ledger history at %s" % part)
		out += [(first + i, _line(line) + b"\n") for i, line in enumerate(lines)]
		n = last
	for line in data.splitlines():
		row = R._decode(line)
		if not isinstance(row, dict) or row.get("n") != n + 1:
			raise KitError("Invalid active ledger sequence")
		n += 1
		out.append((n, _line(line) + b"\n"))
	return out, archives, data


def _fill(con, path):
	"""Inside an open transaction on empty tables: all events of the text ledger, the state of its restore (same key order), meta."""
	events, archives, data = _file_events(path)
	state = R._restore(archives, data)
	values = state.values
	normal, past = (list(values.values_by_key), list(values.missing)) if isinstance(values, R._Values) else (list(values), [])
	if state.n != len(events):
		raise KitError("Ledger database: the restore ends at %d but the file holds %d events" % (state.n, len(events)))
	con.executemany("INSERT INTO events VALUES(?, ?)", events)
	_add_requests(con, ((n, R._decode(raw)) for n, raw in events if b'"req"' in raw))
	con.executemany("INSERT INTO vals VALUES(?, ?, ?, ?, ?)",
	                [(k, i + 1, state.versions[k], json.dumps(k, ensure_ascii=False), _value(state.raw(k))) for i, k in enumerate(normal)] +
	                [(k, PAST + i, state.versions[k], json.dumps(k, ensure_ascii=False), _value(state.raw(k))) for i, k in enumerate(past)])
	con.executemany("INSERT INTO ids VALUES(?, ?)", list(state.next_ids.items()))
	disk = _read_active(path)
	_record(con, path, state.n, settled=disk == data and (not data or data.endswith(b"\n")))
	_set_meta(con, schema=SCHEMA, ledger=os.path.abspath(path), build=os.urandom(8).hex())


def rebuild(path, db, bad=""):
	"""Build the database from the text ledger beside the old one and move it into place as the last step. The file claims come from the old
	database; one that cannot be read stops the rebuild. BAD: the old one is damaged, keep a copy under this name."""
	path = str(path)
	os.makedirs(os.path.dirname(db), exist_ok=True)
	tmp = db + ".new"	# one name (the ledger lock is held): what a killed rebuild left goes below
	for name in filter(os.path.exists, (tmp, tmp + "-journal")):
		os.remove(name)
	try:
		with closing(sqlite3.connect(tmp, autocommit=True)) as con:
			with _transaction(con):
				_create(con)
				_fill(con, path)
				write_claims(con, kept(db, damaged=bool(bad)))
		if bad:
			shutil.copyfile(db, bad)
		for name in filter(os.path.exists, (db + "-wal", db + "-shm", db + "-journal")):	# never to be applied to the new file
			os.remove(name)
		PC.replace_atomic(tmp, db)
	finally:
		for name in filter(os.path.exists, (bad, tmp) if os.path.exists(tmp) else ()):	# not moved into place
			os.remove(name)


def _usable(db, path):
	"""True / False for a database of this schema and ledger or not; None for one that is proven damaged. One that cannot be read now
	raises: sqlite3.OperationalError when it is locked, else KitError."""
	for readonly in (True, False):	# the second try rolls back what a killed writer left
		try:
			with closing(_connect(db, readonly)) as con:
				meta, _ = _meta(con), read_claims(con)
			return meta.get("schema") == SCHEMA and meta.get("ledger") == os.path.abspath(path)
		except sqlite3.Error as ex:
			if busy.is_busy(ex):
				raise
			if not readonly:
				if busy.is_damaged(db):
					return None
				raise KitError("Ledger database: %s cannot be read now (%s); nothing was changed, run the command again. If it stays so, delete "
				               "that file: the next command rebuilds it from the text ledger (the file claims are lost)." % (db, ex)) from ex


def _open_writer(path, db):
	"""Writer connection; a missing, damaged or foreign database is rebuilt from the file (a copy of a damaged one is kept as NAME.bad-TIME)."""
	usable = _usable(db, path) if _stat(db) else False
	if not usable:
		rebuild(path, db, bad := _aside(db, "bad") if usable is None else "")
		if bad:
			print("Ledger database: %s was damaged; kept as %s, rebuilt from the text ledger (file claims it could not give are lost)." % (db, bad), file=sys.stderr)
	con = _connect(db)
	try:
		con.execute("CREATE INDEX IF NOT EXISTS vals_pos ON vals(pos)")	# MAX(pos) of every append and ORDER BY pos
	except BaseException:
		con.close()
		raise
	return con


def publish(path, db, row=None, **fields):
	"""revisions.publish with the database: sync, seal when due, append the line and flush it, then one transaction for the event
	and its state. A database that stays busy: KitError and nothing is saved (smk.ledger.busy)."""
	path = str(path)
	with busy.refusal(db, BUSY_MS / 1000), closing(_open_writer(path, db)) as con:
		data = sync(con, path, db)
		if data == b"":
			_finish_seal(con, path)
		top = _top(con)
		light = R.State()
		light.n, light.next_ids = top, _ids(con)
		if row is None:
			for key in fields["put"]:
				for saved, in con.execute("SELECT value FROM vals WHERE key=?", (key,)):
					light.values[key] = R._decode(saved)
			row = R.entry(_state(con) if any(k.startswith("T") and k[1:].isdigit() for k in fields["put"]) else light, **fields)
		if con.execute("SELECT 1 FROM vals WHERE key='gap'").fetchone():
			raise KitError("Incomplete ledger history, restore missing revisions before writing")
		if row.get("v") == 2 and top and R._decode(con.execute("SELECT raw FROM events WHERE n=?", (top,)).fetchone()[0])["v"] == 3:
			raise KitError("Cannot append v2 after v3")
		_prior(con, light, row)
		light.apply(row)	# an invalid revision must never reach the file
		if (len(data) if data is not None else _meta(con)["mark"]["stat"][0]) >= R.SEGMENT_BYTES:
			archives, data = R._parts(path)
			R._seal(path, archives, data, _state(con))
			data = b""
			with _transaction(con):
				_reorder(con, path)
				_record(con, path, top)
		raw = R.encode(row)
		size = os.path.getsize(path) if os.path.exists(path) else 0
		# no reader inside once the line shows; any failure before the end of the commit cuts it out again under the same lock
		with _transaction(con, "EXCLUSIVE", lambda ex: busy.cut_back(path, size, db, ex)):
			_append(path, data, raw)
			_apply(con, [(row, raw)])
			_record(con, path, row["n"])
	return row


def _finish_seal(con, path):
	"""A seal stopped before its snapshot was written (sync then emptied the active file): write the snapshot now, so reads do not
	fall back to a full replay. True when it did."""
	archives, data = R._parts(path, sealing=True)
	if data or not archives or R._snapshot_bytes(archives) is not None:
		return False
	R._seal(path, archives[:-1], R._verified(archives[-1]), _state(con))
	with _transaction(con):
		_reorder(con, path)
		_record(con, path, _top(con))
	return True


def create_snapshot(path, db):
	"""revisions.create_snapshot with the database brought along (under the caller's lock)."""
	path = str(path)
	with busy.refusal(db, BUSY_MS / 1000, "run the command again"), closing(_open_writer(path, db)) as con:
		sync(con, path, db)
		if _finish_seal(con, path):
			return True
		archives, data = R._parts(path, sealing=True)
		if not data:
			return False
		R._seal(path, archives, data, _state(con))
		with _transaction(con):
			_reorder(con, path)
			_record(con, path, _top(con))
	return True


def load(path, db, cache=_SHARED):
	"""Reader side, no lock: the database state plus any newer file events replayed in memory. CACHE (a dict, None = private
	state) keeps the last state while nothing changed. None = no usable database: the caller restores from the text ledger.
	KitError when the file lacks or changed an event of the database (see module text)."""
	path = str(path)
	if not os.path.exists(db):
		return None
	try:
		with closing(_connect(db, readonly=True)) as con:
			con.execute("BEGIN")	# one read snapshot for meta and state
			meta = _meta(con)
			if meta.get("schema") != SCHEMA or meta.get("ledger") != os.path.abspath(path):
				return None
			mark = meta["mark"]
			new, archives, _ = ([], None, None) if _same_file(path, mark) else _compare(con, path, db, mark)
			if archives is not None and [p.name for p in archives] != mark["archives"]:
				return None	# a seal the database has not seen: the file restore has the key order of its snapshot
			top = _top(con)
			last = con.execute("SELECT raw FROM events WHERE n=?", (top,)).fetchone()
			key = (top, json.dumps(mark), len(new), tuple(raw for _, raw in new), meta.get("build"), last and last[0])
			hit = cache.get(db) if cache is not None else None
			if hit and hit[0] == key:
				return hit[1]
			state = _advance(con, hit, key) or _state(con)
			con.execute("COMMIT")
	except sqlite3.Error:
		return None
	for row, _ in new:
		state.apply(row)
	if cache is not None:
		cache[db] = (key, state)
	return state
