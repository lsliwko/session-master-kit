"""Ledger projection, project write lock, atomic publication and ownership checks."""
from contextlib import closing
import gc
import hashlib
import math
import os
from pathlib import Path
import sqlite3
import sys
import threading
import time
from smk.base.errors import KitError
from smk.base import state_files, timefmt
from smk.base import platform_compat as PC
from smk.base import once
from smk.base import side_files
from smk.ledger import host
from smk.ledger import places, records, revisions
from smk.project import folders


_LEDGER_WARNED = set()
STORE_DIR = "ledger-store"	# folder of the ledger databases in the state folder, when .smk/db of the project cannot be used
project_history = host.lazy("project_history")	# loaded only with the setting `project_history`


def _database_for(path):
	"""The project ledger PATH has a SQLite index `<hash of the ledger path>.sqlite` in .smk/db of the project, or in
	`ledger-store` of the state folder when that cannot be used (smk.ledger.database). Other files, and the package used without ledger.py (no host), use the text file only."""
	try:
		path = os.path.abspath(path)
		if path != os.path.abspath(places.ledger_path()):
			return None
		if sys.version_info < (3, 12):
			raise KitError("the ledger database needs Python 3.12 or newer")
		folder = earlier = os.path.join(host.up("STATE"), STORE_DIR)
		if path == os.path.abspath(places.configured_ledger(host.up("REPO"), host.up("TOOLING"))):
			folder = folders.database_folder(host.up("REPO"), folder)	# a ledger that the environment names keeps to the state folder
		name = hashlib.sha256(os.fsencode(path)).hexdigest()[:16] + ".sqlite"
		return _carried_over(os.path.join(earlier, name), os.path.join(folder, name))
	except RuntimeError:
		return None


revisions.database_for = _database_for


CARRY_WAIT = 30.0	# seconds


def _carried_over(old, new):
	"""Return the database to use. NEW absent and OLD, in the state folder, present: NEW is made once as a copy of OLD (SQLite's backup;
	OLD stays as it is, a marker beside it records the copy), so the file claims are kept. OLD while NEW cannot be made, or in a dry run.
	An OLD that cannot be read gives an empty NEW and one line."""
	if os.path.exists(new):	# the marker may be missing: it could not be written, or the process that made NEW was ended before
		if new != old and folders.MAKE and not os.path.exists(old + ".carried") and os.path.isfile(old):
			_mark_carried(old)
		return new
	try:
		os.stat(old)
	except FileNotFoundError:
		return new
	except OSError:	# there, perhaps: it is no empty start
		return old
	if not os.path.isfile(old) or os.path.exists(old + ".carried"):
		return new
	if not folders.MAKE:
		return old
	part = "%s.new-%d-%d" % (new, os.getpid(), threading.get_ident())
	try:
		open(part, "wb").close()
	except OSError:
		return old
	try:
		with closing(sqlite3.connect(Path(old).absolute().as_uri() + "?mode=ro", uri=True, timeout=1)) as source, closing(sqlite3.connect(part)) as copy:
			until = time.monotonic() + CARRY_WAIT

			def waited(*_state):
				"""Give up on a database that another program keeps locked: it stays in use, the next command tries again."""
				if time.monotonic() > until:
					raise TimeoutError("%s stays locked" % old)

			source.backup(copy, pages=1024, progress=waited)
			if copy.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
				raise sqlite3.DatabaseError("damaged")
		try:
			PC.hard_link(part, new)	# unlike a rename it never replaces the database that another process has made meanwhile
		except FileExistsError:
			pass
		except OSError:	# a file system without hard links: one process at a time looks and renames
			with state_files.locked(new, CARRY_WAIT, ".making"):
				if not os.path.exists(new):
					os.rename(part, new)
		_mark_carried(old)
	except sqlite3.Error as ex:
		if old not in _LEDGER_WARNED:
			_LEDGER_WARNED.add(old)
			print("Ledger database: %s cannot be read (%s); starting without its file claims." % (old, ex), file=sys.stderr)
	except OSError:
		return old
	finally:
		if os.path.exists(part):
			os.unlink(part)
	return new


def _mark_carried(old):
	"""Record beside OLD that its copy exists. No error when that cannot be written: a later use writes it."""
	try:
		open(old + ".carried", "wb").close()
	except OSError:
		pass


def _copies_on(path):
	"""True when the projects keep their own copies (`tooling.project_history`) and PATH is the configured ledger, not a file that an
	environment variable names (tests, sandboxes)."""
	return bool(host.up("TOOLING").get("project_history")) and os.path.abspath(path) == os.path.abspath(
		places.configured_ledger(host.up("REPO"), host.up("TOOLING")))


def _with_copies(path, db, put, save):
	"""SAVE() a revision with the keys PUT, then add it to the projects' own copies when they are on."""
	return project_history.save(path, db, put, save) if _copies_on(path) else save()


revisions.with_copies = _with_copies


def copies_lines(compare=False):
	"""The lines about problems of the projects' own copies, with COMPARE after comparing them with the ledger; [] when they are off."""
	if not _copies_on(places.ledger_path()):
		return []
	return project_history.refresh()[1] if compare else project_history.state()


def file_claims():
	"""The file claims kept in the ledger database (they are not part of the text ledger). sqlite3.Error or KitError when they cannot be
	read; a damaged database is repaired first."""
	from smk.ledger import busy, database
	try:
		return database.kept(_database_for(places.ledger_path()))
	except sqlite3.Error as ex:
		if not busy.is_damage(ex):
			raise
	with claims_transaction(database.BUSY_MS / 1000) as con:
		return database.read_claims(con)


def claims_transaction(wait):
	"""Context manager: one write transaction for the file claims; yields its connection. A missing database is built first."""
	from smk.ledger import database
	path = places.ledger_path()
	db = _database_for(path)
	if not (os.path.exists(db) and database._usable(db, path)):
		_with_ledger_lock(lambda: database.ensure(path, db))
	return database.claims_transaction(db, wait)


def read_jsonl(path, valid=None):
	"""Tolerant JSONL reader: return [(lineno, row, raw)] for the non-empty lines of PATH; each line is decoded and parsed on its own,
	so bad bytes or bad JSON make only that line `row` None (`raw` = the stripped bytes of the line). `valid(row)` false = row None.
	A missing file gives []."""
	return state_files.read_jsonl(path, valid)


def _is_event(ev):
	"""True for a ledger event object (has kind, id and event)."""
	return isinstance(ev, dict) and "kind" in ev and "id" in ev and "event" in ev


class _AnswerEvents(list):
	"""Private facts and question blocks for one answer. Slices and proposed edits are plain lists."""

	questions = None


class _AnswerRead:
	"""Keep derived facts only while the same state is current."""

	def __init__(self):
		"""Create an independent reader for each answer, including nested answers. A process which has read the ledger ahead (`read_ahead`)
		keeps to that restore."""
		self.reader = revisions._Read()
		self.state = None

	def events(self):
		"""Project the verified revision once."""
		if AHEAD:
			state, active, _ = shared_facts()
		else:
			state, active = self.reader.load(places.ledger_path()), None
		if state is not self.state:
			self.rows = _AnswerEvents(records.active(state) if active is None else active)
			self.state = state
		return self.rows

	def take_state(self, path):
		"""Detach the rechecked state before handing it to the writer and progress plugin."""
		reader, self.reader = self.reader, revisions._Read()
		self.state = self.rows = None
		return revisions.load(path, fresh=True) if AHEAD else reader.load(path)


AHEAD = []	# not empty: this process read the ledger before it knew its write


def read_ahead():
	"""Read what every write needs before the write is known; the write itself then reads only what changed since."""
	try:
		ledger_events(False)
	except Exception:	# the write reports the problem
		return
	AHEAD.append(True)
	host.progress_plugin()
	gc.freeze()	# the ledger stays: no collection goes through it again


_MADE = {}	# path -> what records.facts keeps from one restore to the next
_EVENTS = {}	# path -> (shared restore, its active facts, all its facts): reused while revisions.load returns the same restore


def shared_facts():
	"""(state, active facts, all facts with the archived ones) of the ledger, projected once per restore; nobody may change them."""
	path = places.ledger_path()
	state = revisions.load(path)
	hit = _EVENTS.get(path)
	if hit is None or hit[0] is not state:
		facts = records.facts(state, _MADE.setdefault(path, {}))
		active = records.active(state, facts)
		if hit and hit[1] == active and hit[2] == facts:	# a write without a ledger fact (a run record, a measurement): the lists stay
			active, facts = hit[1], hit[2]
		hit = _EVENTS[path] = (state, active, facts)
	return hit


_INFO = {}	# path -> (its files, last event number, file figures): the full restore of the dashboard, reused while the files are unchanged


def _ledger_files(path):
	"""(name, size, mtime_ns, inode) of the ledger file and of everything in its history folder."""
	try:
		found = [entry.path for entry in os.scandir(path + ".history")]
	except FileNotFoundError:
		found = []
	files = []
	for name in [path, *sorted(found)]:
		try:
			st = os.stat(name)
		except FileNotFoundError:
			continue
		files.append((name, st.st_size, st.st_mtime_ns, st.st_ino))
	return files


def ledger_events(warn=True, *, metrics=None):
	"""Read the current facts from the single revision store. Invalid history fails closed.
	The facts of one restore are projected once per process; each caller gets its own list and must not change the rows."""
	if metrics is None:
		return list(shared_facts()[1])
	path = places.ledger_path()
	# Taken before the read: a write in between makes the next call read again.
	files = _ledger_files(path)
	hit = _INFO.get(path)
	if hit is None or hit[0] != files:
		hit = _INFO[path] = (files, *_ledger_info(path, files, hit))
	metrics.update(_ledger_metrics(hit[1], hit[2]))
	return ledger_events(False)


def _ledger_info(path, files, last):
	"""(last event number, file figures) of the ledger. An append leaves the figures of the last full restore right, but for the size:
	only a new history file, another or a shorter ledger file or another first line needs a full restore again."""
	try:
		with open(path, "rb") as f:
			first = f.readline()
	except FileNotFoundError:
		first = b""
	active = next((row for row in files if row[0] == path), None)
	history = [row for row in files if row[0] != path]
	if last and first and active:
		before = next((row for row in last[0] if row[0] == path), None)
		info = last[2]
		if (before and info.get("first_line") == first and before[3] == active[3] and before[1] < active[1]
		        and history == [row for row in last[0] if row[0] != path]):
			state = revisions.load(path)
			if state.n > last[1]:
				return state.n, dict(info, active_bytes=info["active_bytes"] + active[1] - before[1])
	info = {"first_line": first}
	return revisions.load(path, metrics=info).n, info


def project_ids(events):
	"""Latest owner of each global ledger number. Old labels never select a folder. Made once for equal EVENTS within once.reads()."""
	events = list(events)
	return once.once("project_ids", events, lambda: {(e["kind"], str(e["id"])): e.get("project_id", "home") for e in events}, dict)


def ledger_damaged_lines():
	"""Diagnose malformed active lines without skipping revisions during replay."""
	path = places.ledger_path()
	try:
		revisions.load(path)
	except KitError:
		bad = []
		for number, line in enumerate(revisions._active(path).splitlines(), 1):
			try:
				row = revisions._decode(line)
				# Validate each line independently so one bad row cannot implicate the entire tail.
				probe = revisions.State()
				if isinstance(row, dict) and type(row.get("n")) is int and row["n"] > 0:
					probe.n = row["n"] - 1
				probe.apply(row)
			except KitError:
				bad.append(number)
		if not bad:
			raise	# Sequence or sealed history failure. Keep the original diagnostic.
		return bad
	return []


BATCH_SECONDS = 20	# 10.2.0: adds of one session within this many seconds share a batch id


def ts_now():
	"""Local time, ISO 8601 with the UTC offset."""
	return timefmt.format_local(offset=True)


_LEDGER_LOCK_HELD = [0]


_LEDGER_THREAD_LOCK = threading.RLock()	# threads of one process take the ledger lock one at a time


def _atomic_write_bytes(path, data):
	"""Publish through the state writer with the provider retry policy."""
	state_files.write_file(path, data, replace=host.up("P").replace_retry)


def _open_read(path, mode="r", **kw):
	"""10.8.1: open for reading, retried on Windows sharing violations (a concurrent atomic replace of PATH)."""
	return host.up("P").open_retry(path, mode, **kw)


OLD_SIDE_FILES = (".views.json",)	# kits before 15.1.0 kept them beside the ledger; they go away with the old lock file


def _ledger_flock_path():
	"""Lock file of the ledger outside the project, the same for writers of every provider and state folder."""
	return side_files.path(places.ledger_path(), ".flock")


_LOCK_SAMPLES = 128


def _sample_path(lock_path=None):
	"""Keep timings local to this state directory and ledger, including file overrides."""
	key = hashlib.sha256(os.fsencode(os.path.abspath(lock_path or _ledger_flock_path()))).hexdigest()[:16]
	return os.path.join(host.up("STATE"), "ledger-lock-" + key + ".json")


def _samples(rows):
	"""Bound the window and reject incomplete, negative and non-finite pairs."""
	return [row for row in rows[-_LOCK_SAMPLES:] if isinstance(row, list) and len(row) == 2
	        and all(type(v) in (int, float) and 0 <= v < 2**63 for v in row)]


def _record_lock(path, lock):
	"""After release, save one outer acquisition without waiting for another sampler."""
	try:
		pair = [(lock.acquired - lock.began) * 1000, (time.monotonic() - lock.acquired) * 1000]
		state_files.update_json(_sample_path(path), lambda rows: _samples(rows + [pair]),
		                        default=[], wait=0, fsync=False)
	except Exception:
		pass	# Diagnostics must never mask the command's result or exception.


def _ledger_metrics(total, info):
	"""Measure growth since the verified snapshot, or after revision one before the first snapshot."""
	try:
		stamp = info["snapshot"].stat().st_mtime if info["snapshot"] else None
	except OSError:
		stamp = None
	since = total - info["snapshot_n"] if info["snapshot_n"] else None
	start = stamp if since is not None else timefmt.parse_local(info.get("first_ts"))
	now = time.time()
	elapsed = now - start if start is not None and start < now else None
	growth = since if since is not None else total - 1
	rows = _samples(state_files.read_json(_sample_path(), default=[], kind=list))
	result = dict(active_bytes=info["active_bytes"], lines=total, since_snapshot=since,
	              snapshot_mtime=timefmt.format_utc(stamp) if stamp is not None else None,
	              interval_s=elapsed, lines_per_second=growth / elapsed if elapsed else None,
	              samples=len(rows), sample_limit=_LOCK_SAMPLES)
	for index, name in enumerate(("wait", "hold")):
		values = sorted(row[index] for row in rows)
		result[name + "_avg_ms"] = sum(values) / len(values) if values else None
		result[name + "_p95_ms"] = values[math.ceil(.95 * len(values)) - 1] if values else None
	return result


def _with_ledger_lock(fn, *, sample_if=None):
	"""Acquire the ledger lock (re-entrant within the same process) and run fn(); a lock that stays busy raises state_files.LockTimeout."""
	with _LEDGER_THREAD_LOCK:
		if _LEDGER_LOCK_HELD[0] > 0:
			return fn()
		wait = host.get("LOCK_WAIT", None)	# set in a hook
		path = _ledger_flock_path()
		lock = None
		sample = True
		try:
			with side_files.lock(places.ledger_path(), wait, ".flock", OLD_SIDE_FILES) as lock:
				_LEDGER_LOCK_HELD[0] += 1
				try:
					result = fn()
					if sample_if is not None:
						sample = sample_if(result)
					return result
				finally:
					_LEDGER_LOCK_HELD[0] -= 1
		finally:
			if lock is not None and sample:
				_record_lock(path, lock)


def create_snapshot():
	"""Compact the configured ledger while excluding all other ledger writers."""
	path = places.ledger_path()
	kit_checkout_guard(path)
	places.ledger_mode()
	return _with_ledger_lock(lambda: revisions.create_snapshot(path), sample_if=bool)


def kit_checkout_guard(path):
	"""10.8.1: refuse ledger/view writes into the docs/ of a session-master-kit source checkout (it has tests/test-kit.sh next to
	session-master-kit/master.py): tests and tools run from a checkout must point MASTER_LEDGER_FILE (and the view files) at a temp
	dir. $SESSION_MASTER_KIT_LEDGER_OK=1 or an explicit MASTER_LEDGER_FILE / tooling.ledger_file allows it."""
	if os.environ.get("SESSION_MASTER_KIT_LEDGER_OK") == "1" or os.environ.get("MASTER_LEDGER_FILE") or host.up("TOOLING").get("ledger_file"):
		return
	proj = host.up("PROJECT")
	if not (os.path.isfile(os.path.join(proj, "tests", "test-kit.sh")) and os.path.isfile(os.path.join(proj, host.up("KIT_FOLDER"), "master.py"))):
		return
	if host.up("_under")(os.path.abspath(path), proj):
		raise KitError("refusing to write %s: %s is a session-master-kit source checkout (set MASTER_LEDGER_FILE, MASTER_TASKS_FILE and "
		         "MASTER_QUESTIONS_FILE to a temp dir, or SESSION_MASTER_KIT_LEDGER_OK=1)" % (places.rel_repo(path), proj))


def master_only_write(what, locked=False, me=None):
	"""Questions/tasks files are written only by the master session; exit with a BLOCKED message for any other session.
	ME = session_pid() when the caller has it already. Returns it."""
	try:
		me = me or host.up("session_pid")()
		owner = host.up("master_blocks")(me, locked=locked)
	except Exception:
		raise KitError(f"BLOCKED (master lock): cannot verify ownership for {what}")
	if owner:
		raise KitError(f"BLOCKED (master lock): {what} is written only by the master session. Master is {owner}: "
		         f"`master.py post --from YOU \"...\"` + SendMessage it instead.")
	return me
