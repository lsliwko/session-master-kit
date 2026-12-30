#!/usr/bin/env python3
"""SQLite index of the project ledger: same state as the text ledger, the file first, crash recovery, lost events, rebuild."""
from contextlib import closing
import importlib.util
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = Path(sys.argv.pop(1)) if len(sys.argv) > 1 and Path(sys.argv[1]).is_dir() else Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "session-master-kit"))
from smk.ledger import database, revisions as R
from smk.base.errors import KitError

_spec = importlib.util.spec_from_file_location("revision_tests", Path(__file__).with_name("test-kit-ledger-revisions.py"))
revision_tests = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(revision_tests)


def _doc(state):
	"""Everything a reader sees of a state, key order included."""
	return state.n, list(state.values.items()), dict(state.versions), dict(state.next_ids)


def _damage(path, data):
	"""Write DATA over PATH and move its modification time on: the file clock steps in milliseconds, and an edit of the same size within
	the step of the kit's own write would keep the whole stat."""
	before = os.stat(path)
	path.write_bytes(data)
	os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 10**9))


class RevisionsOnDatabase(revision_tests.Revisions):
	"""The revision store tests again, with every load and write going through the database."""

	def setUp(self):
		"""This test's ledger is the project ledger; the database lives in its own state folder."""
		super().setUp()
		state = tempfile.TemporaryDirectory()
		self.addCleanup(state.cleanup)
		db = os.path.join(state.name, "ledger.sqlite")
		patcher = patch.object(R, "database_for", lambda path: db)
		patcher.start()
		self.addCleanup(patcher.stop)

	def test_stale_or_corrupt_write(self):
		"""As in the file store, except that a last line without a line end that is no revision is a cut-off write: it is moved aside."""
		row = self.write("add", {"M12": {"text": "check"}})
		before = self.path.read_bytes()
		with self.assertRaises(KitError):
			R.publish(self.path, row)
		self.assertEqual(self.path.read_bytes(), before)
		for bad in [b"{}\n", R.encode(dict(row, n=3)), R.encode(dict(row, n=2, v=3))]:
			self.path.write_bytes(before + bad)
			with self.assertRaises(KitError):
				self.write("receipt", {"M12/receipt": True})
			self.assertEqual(self.path.read_bytes(), before + bad)
		self.path.write_bytes(before + b"{")
		self.write("receipt", {"M12/receipt": True})
		self.assertEqual([r["n"] for r in R.history(self.path)], [1, 2])

	def test_repeated_read_rechecks_bytes_and_lazy_history(self):
		"""A saved event changed in the file stops readers until the file is restored."""
		read = R._Read()
		self.write("turn", {"Q1": {"last": 3}, "Q1/1": {"text": "old"}})
		with patch.object(R, "SEGMENT_BYTES", 1):
			self.write("read", {"Q1/read": {"text": "one"}})
		self.assertEqual(read.load(self.path).values["Q1/1"]["text"], "old")
		good = self.path.read_bytes()
		_damage(self.path, good.replace(b"one", b"two"))
		with self.assertRaisesRegex(KitError, "changed copy of saved event 2"):
			read.load(self.path)
		self.path.write_bytes(good)
		self.assertEqual(read.load(self.path).values["Q1/read"]["text"], "one")

	def test_atomic_failure(self):
		"""A failed append is cut back: the ledger keeps its bytes and the database its state."""
		self.write("start", {"T8": {"stage": "open"}})
		before = self.path.read_bytes()
		with patch.object(database, "_flush", side_effect=OSError("interrupted")):
			with self.assertRaises(OSError):
				self.write("close", {"T8": {"stage": "closed"}, "T8/progress": {"pct": 100}})
		self.assertEqual(self.path.read_bytes(), before)
		self.assertEqual(list(self.path.parent.iterdir()), [self.path])
		self.assertEqual(R.load(self.path).values["T8"]["stage"], "open")

	def test_readers_share_one_restore(self):
		"""As in the file store, except that a broken snapshot is no input of the database state (it stays shared and equal)."""
		self.write("add", {"T1": {"title": "one"}})
		first = R.load(self.path)
		self.assertIs(R.load(self.path), first)
		self.assertIsNot(R.load(self.path, fresh=True), first)
		with patch.object(R, "SEGMENT_BYTES", 1):
			self.write("add", {"T2": {"title": "two"}})
		sealed = R.load(self.path)
		self.assertIsNot(sealed, first)
		snap, = self.path.parent.glob("*.history/*.snapshot")
		snap.write_bytes(b"broken")
		self.assertIs(R.load(self.path), sealed)
		self.assertEqual(sealed.values["T2"]["title"], "two")

	def test_old_turns_come_from_the_sidecar(self):
		"""Old turns come from the database: no sealed history is read, also with a broken sidecar."""
		for i in range(1, 5):
			self.write("turn", {"Q1": {"last": i}, f"Q1/{i}": {"text": f"turn {i}"}})
		with patch.object(R, "SEGMENT_BYTES", 1):
			self.write("read", {"Q1/read": True})
		side, = self.path.parent.glob("*.history/*.past")
		side.write_bytes(b"broken")
		with patch.object(R, "_verified", side_effect=AssertionError("read sealed history")):
			state = R.load(self.path, fresh=True)
		self.assertEqual([state.values[f"Q1/{i}"]["text"] for i in (1, 2)], ["turn 1", "turn 2"])


class Database(unittest.TestCase):
	"""The database against the text ledger."""

	def setUp(self):
		"""A temporary project ledger, its database and fixed revision metadata."""
		scratch = tempfile.TemporaryDirectory()
		self.addCleanup(scratch.cleanup)
		self.dir = Path(scratch.name)
		self.path = self.dir / "ledger.jsonl"
		self.db = str(self.dir / "state" / "ledger.sqlite")
		import ledger_fixture
		legacy = patch.object(R, "entry", ledger_fixture.legacy)
		legacy.start()
		self.addCleanup(legacy.stop)
		self.meta = dict(by="master", project="home", ts="2026-01-02T01:00:00Z")
		patcher = patch.object(R, "database_for", lambda path: self.db)
		patcher.start()
		self.addCleanup(patcher.stop)

	def write(self, n, req=None, **extra):
		"""One revision with a task, a question turn and a counter."""
		put = {"T%d" % n: {"title": "task %d" % n}, "Q1": {"last": n}, "Q1/%d" % n: {"text": "turn %d" % n}, "count": n}
		put.update(extra)
		return R.append(self.path, op="test", put=put, **self.meta, **({"req": req} if req else {}))

	def file_state(self):
		"""The state of a restore of the text ledger alone."""
		with patch.object(R, "database_for", None):
			return R.load(self.path, fresh=True)

	def db_state(self):
		"""The state held by the database tables."""
		with closing(database._connect(self.db, readonly=True)) as con:
			return database._state(con)

	def drop_db(self):
		"""Delete the database with its WAL files."""
		for name in (self.db, self.db + "-wal", self.db + "-shm"):
			if os.path.exists(name):
				os.remove(name)

	def test_same_state_with_seals_and_old_turns(self):
		"""Seals with old question turns (.past) keep database and file restore equal, key order included; a rebuild gives the same."""
		with patch.object(R, "SEGMENT_BYTES", 600):
			for n in range(1, 30):
				self.write(n)
		self.assertTrue(list(self.dir.glob("ledger.jsonl.history/*.past")))
		self.assertEqual(_doc(self.db_state()), _doc(self.file_state()))
		self.assertEqual(_doc(R.load(self.path)), _doc(self.file_state()))
		other = str(self.dir / "rebuilt.sqlite")
		database.rebuild(self.path, other)
		with closing(database._connect(other, readonly=True)) as con:
			self.assertEqual(_doc(database._state(con)), _doc(self.db_state()))

	def test_writes_append_in_place(self):
		"""The active file is appended to, never replaced, between seals."""
		self.write(1)
		inode = os.stat(self.path).st_ino
		for n in range(2, 6):
			self.write(n)
		self.assertEqual(os.stat(self.path).st_ino, inode)
		self.assertEqual([r["n"] for r in R.history(self.path)], [1, 2, 3, 4, 5])

	def test_crash_after_the_file_write_is_imported(self):
		"""A writer that stopped after its line reached the file: the event is saved, readers show it, the next writer imports it."""
		self.write(1)
		append = database._append
		def crash(*args):
			"""The line reaches the file, then the process dies before the database commit."""
			append(*args)
			raise SystemExit("killed")
		with patch.object(database, "_append", side_effect=crash), patch.object(database.busy, "cut_back"):	# a dead process takes nothing back
			with self.assertRaises(SystemExit):
				self.write(2)
		self.assertEqual(self.db_state().n, 1)
		self.assertEqual(R.load(self.path).values["count"], 2)
		self.write(3)
		self.assertEqual(_doc(self.db_state()), _doc(self.file_state()))
		self.assertEqual(self.file_state().n, 3)

	def test_cut_last_line_is_moved_aside(self):
		"""A last line cut off by a crash was never saved: readers leave it out, the next writer moves it to DB.cut-TIME."""
		self.write(1)
		self.write(2)
		cut = R.encode(R.entry(self.file_state(), op="test", put={"lost": True}, **self.meta))[:40]
		with open(self.path, "ab") as out:
			out.write(cut)
		self.assertEqual(R.load(self.path).n, 2)
		with patch.object(database, "load", return_value=None):	# the reader without a database
			self.assertEqual(R.load(self.path, fresh=True).n, 2)
		self.write(3)
		kept, = Path(self.db).parent.glob("ledger.sqlite.cut-*")
		self.assertEqual(kept.read_bytes(), cut)
		self.assertEqual([r["n"] for r in R.history(self.path)], [1, 2, 3])
		self.assertEqual(_doc(self.db_state()), _doc(self.file_state()))

	def test_names_kept_aside_are_unique_within_a_second(self):
		"""Two cut lines and two unreadable databases in the same second keep four files; none replaces another."""
		self.write(1)
		with patch.object(database.time, "strftime", return_value="20260101-000000"):
			for n, cut in ((2, b'{"n": 2, "a'), (3, b'{"n": 3, "b')):
				with open(self.path, "ab") as out:
					out.write(cut)
				self.write(n)
			for n, junk in ((4, b"junk 1"), (5, b"junk 2")):
				self.drop_db()
				Path(self.db).write_bytes(junk)
				self.write(n)
		kept = {p.name.partition("ledger.sqlite.")[2]: p.read_bytes() for p in Path(self.db).parent.glob("ledger.sqlite.*-2026*")}
		self.assertEqual(kept, {"cut-20260101-000000": b'{"n": 2, "a', "cut-20260101-000000-2": b'{"n": 3, "b',
		                        "bad-20260101-000000": b"junk 1", "bad-20260101-000000-2": b"junk 2"})
		self.assertEqual(_doc(self.db_state()), _doc(self.file_state()))

	def test_whole_last_line_without_line_end_is_kept(self):
		"""A whole revision without the line end (an older writer, a hand edit) is kept; the next write adds the line end first."""
		self.write(1)
		self.write(2)
		self.path.write_bytes(self.path.read_bytes().rstrip(b"\n"))
		self.assertEqual(R.load(self.path).n, 2)
		self.write(3)
		self.assertEqual([r["n"] for r in R.history(self.path)], [1, 2, 3])

	def test_damaged_line_with_line_end_stops(self):
		"""A damaged line that ends with a line end is no cut-off write: readers and writers stop."""
		self.write(1)
		before = self.path.read_bytes()
		self.path.write_bytes(before + b"{\n")
		with self.assertRaises(KitError):
			R.load(self.path)
		with self.assertRaises(KitError):
			self.write(2)
		self.assertEqual(self.path.read_bytes(), before + b"{\n")

	def test_lost_or_changed_event_stops_everyone(self):
		"""A saved event missing from the file or changed in it stops readers and writers with its number; nothing is written;
		deleting the database accepts the file."""
		for n in range(1, 4):
			self.write(n)
		good = self.path.read_bytes()
		lines = good.splitlines(keepends=True)
		for bad, why in ((good.replace(b"task 2", b"task X"), "changed copy of saved event 2"), (b"".join(lines[:2]), "lacks saved event 3"),
		                 (b"", "lacks saved event 1")):
			_damage(self.path, bad)
			with self.assertRaisesRegex(KitError, why):
				R.load(self.path)
			with self.assertRaisesRegex(KitError, why):
				self.write(9)
			self.assertEqual(self.path.read_bytes(), bad)
		self.path.write_bytes(b"".join(lines[:2]))
		self.drop_db()
		self.write(3)
		self.assertEqual(_doc(self.db_state()), _doc(self.file_state()))

	def test_older_database_catches_up(self):
		"""A database older than the file (restored from a backup) gets the newer events, across a seal."""
		self.write(1)
		old = str(self.dir / "old.sqlite")
		database.rebuild(self.path, old)
		with patch.object(R, "SEGMENT_BYTES", 300):
			for n in range(2, 6):
				self.write(n)
		self.assertTrue(list(self.dir.glob("ledger.jsonl.history/*.jsonl")))
		self.drop_db()
		shutil.copy(old, self.db)
		self.assertEqual(_doc(R.load(self.path)), _doc(self.file_state()))
		self.write(6)
		self.assertEqual(_doc(self.db_state()), _doc(self.file_state()))

	def test_missing_or_other_schema_is_rebuilt(self):
		"""Readers restore from the file meanwhile; the next writer rebuilds."""
		self.write(1)
		self.drop_db()
		self.assertEqual(R.load(self.path).n, 1)
		self.assertFalse(os.path.exists(self.db))
		self.write(2)
		with closing(database._connect(self.db)) as con:
			database._set_meta(con, schema="1")
		self.assertEqual(R.load(self.path).n, 2)
		self.write(3)
		with closing(database._connect(self.db, readonly=True)) as con:
			self.assertEqual(database._meta(con)["schema"], database.SCHEMA)
		self.assertEqual(_doc(self.db_state()), _doc(self.file_state()))

	def test_request_ids_are_indexed(self):
		"""A request id is found by key after a write, an import from the file, a seal and a rebuild; an older schema is scanned."""
		rids = ["%032x" % n for n in range(1, 6)]
		self.write(1, req=rids[0])
		self.write(2, req=rids[0])	# a second event of the same command
		with patch.object(database, "_append", side_effect=OSError("stopped")), self.assertRaises(OSError):
			self.write(3, req=rids[4])
		self.assertFalse(database.has_request(self.db, rids[4]), "a failed write is not a saved request")
		with patch.object(R, "database_for", None):
			self.write(3, req=rids[1])	# in the file only
		self.assertFalse(database.has_request(self.db, rids[1]))
		with patch.object(R, "SEGMENT_BYTES", 1):
			self.write(4, req=rids[2])	# imports event 3, seals, then adds its own
		self.assertNotIn(rids[0].encode(), self.path.read_bytes())
		for _ in range(2):
			self.assertEqual([database.has_request(self.db, rid) for rid in rids], [True, True, True, False, False])
			with closing(database._connect(self.db, readonly=True)) as con:
				self.assertEqual(con.execute("SELECT n FROM requests ORDER BY n").fetchall(), [(1,), (3,), (4,)])
			database.rebuild(self.path, self.db)
		with closing(database._connect(self.db)) as con:
			database._set_meta(con, schema="2")
			con.execute("DROP TABLE requests")
		self.assertEqual([database.has_request(self.db, rid) for rid in rids], [True, True, True, False, False])
		self.write(5)	# rebuilt from the file
		with closing(database._connect(self.db, readonly=True)) as con:
			self.assertEqual(con.execute("SELECT COUNT(*) FROM requests").fetchone(), (3,))

	def test_damaged_database_is_set_aside(self):
		"""An unreadable database is kept as NAME.bad-TIME and rebuilt from the file."""
		self.write(1)
		self.drop_db()
		Path(self.db).write_bytes(b"not a database")
		self.assertEqual(R.load(self.path).n, 1)
		self.write(2)
		self.assertTrue(list(Path(self.db).parent.glob("ledger.sqlite.bad-*")))
		self.assertEqual(_doc(self.db_state()), _doc(self.file_state()))

	def opening(self, connect, sql="", error=None):
		"""Every connection CONNECT() opens and the error it ends with; a statement that contains SQL raises ERROR."""
		opened, real = [], database.sqlite3.connect
		class Recorded(database.sqlite3.Connection):
			"""A connection that keeps its statements."""
			def execute(self, statement, *args):
				"""Record the statement, then fail or run it."""
				self.statements.append(statement)
				if error is not None and sql in statement:
					raise error
				return super().execute(statement, *args)
		def record(*args, **options):
			"""sqlite3.connect with the recording class."""
			opened.append(real(*args, factory=Recorded, **options))
			opened[-1].statements = []
			return opened[-1]
		with patch.object(database.sqlite3, "connect", record):
			try:
				connect().close()
			except BaseException as raised:	# KeyboardInterrupt too
				return opened, raised
		return opened, None

	def assert_closed(self, opened):
		"""At least one connection was opened and all are closed."""
		self.assertTrue(opened)
		for con in opened:
			with self.assertRaisesRegex(database.sqlite3.ProgrammingError, "closed"):
				con.cursor()

	def test_failed_open_closes_its_connection(self):
		"""An open that fails, also by Ctrl-C, leaves no open handle (Windows could not move the file aside) and raises its own error."""
		self.write(1)
		for error in (database.sqlite3.OperationalError("database is locked"), KeyboardInterrupt()):
			for name, connect, sql in (
					("reader", lambda: database._connect(self.db, readonly=True), "busy_timeout"),
					("writer", lambda: database._connect(self.db), "journal_mode"),
					("index", lambda: database._open_writer(self.path, self.db), "CREATE INDEX")):
				with self.subTest(name, error=type(error).__name__):
					opened, raised = self.opening(connect, sql, error)
					self.assertIs(raised, error)
					self.assertIn(sql, opened[-1].statements[-1])
					self.assert_closed(opened)

	def test_unreadable_database_is_closed(self):
		"""The same with a file that is no database."""
		self.write(1)
		self.drop_db()
		Path(self.db).write_bytes(b"not a database")
		opened, raised = self.opening(lambda: database._connect(self.db))
		self.assertIs(type(raised), database.sqlite3.DatabaseError)
		self.assert_closed(opened)

	def test_connection_settings(self):
		"""A writer turns a WAL database back to a rollback journal; a reader runs no such pragma; both wait BUSY_MS for a lock."""
		self.write(1)
		with closing(database.sqlite3.connect(self.db)) as con:
			self.assertEqual(con.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
		opened, raised = self.opening(lambda: database._connect(self.db, readonly=True))
		self.assertIsNone(raised)
		self.assertEqual(opened[0].statements, ["PRAGMA busy_timeout=%d" % database.BUSY_MS])
		for readonly, mode in ((True, "wal"), (False, "delete")):
			with self.subTest(readonly=readonly), closing(database._connect(self.db, readonly)) as con:
				self.assertEqual(con.execute("PRAGMA journal_mode").fetchone(), (mode,))
				self.assertEqual(con.execute("PRAGMA busy_timeout").fetchone(), (database.BUSY_MS,))

	def test_writer_adds_a_missing_index(self):
		"""A database without the index on vals.pos gets it at the next writer open."""
		self.write(1)
		with closing(database._connect(self.db)) as con:
			con.execute("DROP INDEX vals_pos")
		with closing(database._open_writer(self.path, self.db)) as con:
			self.assertEqual(con.execute("SELECT tbl_name FROM sqlite_master WHERE name='vals_pos'").fetchone(), ("vals",))

	def test_interrupted_seal_is_finished(self):
		"""A seal that stopped before it emptied the active file: readers see each event once, the next writer finishes it."""
		for n in range(1, 4):
			self.write(n)
		active = self.path.read_bytes()
		self.assertTrue(R.create_snapshot(self.path))
		self.path.write_bytes(active)
		self.assertEqual(_doc(R.load(self.path)), _doc(self.file_state()))
		self.write(4)
		self.assertEqual([r["n"] for r in R.history(self.path)], [1, 2, 3, 4])
		self.assertEqual(_doc(self.db_state()), _doc(self.file_state()))

	def tree(self):
		"""Every file under the test folder with its bytes."""
		return {str(p): p.read_bytes() for p in self.dir.rglob("*") if p.is_file()}

	def test_damaged_sealed_segment_stops(self):
		"""A sealed segment changed on disk stops readers and writers, also while the active file is unchanged."""
		with patch.object(R, "SEGMENT_BYTES", 300):
			for n in range(1, 6):
				self.write(n)
		part = sorted(self.dir.glob("ledger.jsonl.history/*.jsonl"))[0]
		_damage(part, part.read_bytes().replace(b"task 1", b"task X"))
		with self.assertRaisesRegex(KitError, "Damaged ledger history"):
			R.load(self.path, fresh=True)
		with self.assertRaisesRegex(KitError, "Damaged ledger history"):
			self.write(9)

	def test_cut_line_of_a_saved_event_is_completed(self):
		"""The last saved event cut short on disk (a power loss): readers use the database and write nothing; the next writer
		completes the line from the database."""
		for n in range(1, 4):
			self.write(n)
		whole = self.path.read_bytes()
		self.path.write_bytes(whole[:-30])
		before = self.tree()
		self.assertEqual(_doc(R.load(self.path, fresh=True)), _doc(self.db_state()))
		self.assertEqual(self.tree(), before)
		self.write(4)
		self.assertTrue(self.path.read_bytes().startswith(whole))
		self.assertEqual([r["n"] for r in R.history(self.path)], [1, 2, 3, 4])
		self.assertFalse(list(Path(self.db).parent.glob("ledger.sqlite.cut-*")))

	def test_cut_line_notice_once(self):
		"""Readers print the notice about a cut-off last line once per process."""
		self.write(1)
		with open(self.path, "ab") as out:
			out.write(b'{"n": 2, "op"')
		R._NOTICED.discard(str(self.path))
		with patch("sys.stderr") as err:
			R.load(self.path, fresh=True)
			R.load(self.path, fresh=True)
		said = "".join(c.args[0] for c in err.write.call_args_list)
		self.assertEqual(said.count("is left out"), 1)

	def test_reads_write_nothing(self):
		"""Reads write nothing: database missing, older than the file, of another schema, or the file with a cut-off last line."""
		for n in range(1, 4):
			self.write(n)
		old = str(self.dir / "old.sqlite")
		database.rebuild(self.path, old)
		with patch.object(R, "SEGMENT_BYTES", 300):
			for n in range(4, 7):
				self.write(n)
		want = _doc(self.file_state())
		def older():
			"""Put back a database that is behind the ledger."""
			self.drop_db()
			shutil.copy(old, self.db)
		def other_schema():
			"""Give the database another schema number."""
			with closing(database._connect(self.db)) as con:
				database._set_meta(con, schema="1")
		def cut():
			"""Append a cut-off line to the ledger."""
			with open(self.path, "ab") as out:
				out.write(b'{"n": 7, "op"')
		good = self.path.read_bytes()
		for case in (self.drop_db, older, other_schema, cut):
			with self.subTest(case.__name__):
				self.drop_db()
				self.path.write_bytes(good)
				database.rebuild(self.path, self.db)
				case()
				before = self.tree()
				self.assertEqual(_doc(R.load(self.path, fresh=True)), want)
				self.assertEqual([r["n"] for r in R.history(self.path)][-1], 6)
				self.assertEqual(self.tree(), before)

	def test_hand_appended_events_are_imported(self):
		"""A hand edit that keeps every saved event and appends new ones: readers show them, the next writer imports them."""
		for n in range(1, 3):
			self.write(n)
		extra = R.encode(R.entry(self.file_state(), op="test", put={"hand": True}, **self.meta))
		with open(self.path, "ab") as out:
			out.write(extra)
		self.assertEqual(R.load(self.path, fresh=True).values["hand"], True)
		self.write(4)
		self.assertEqual([r["n"] for r in R.history(self.path)], [1, 2, 3, 4])
		self.assertEqual(_doc(self.db_state()), _doc(self.file_state()))

	def test_readers_share_one_state_while_nothing_changes(self):
		"""Shared loads return the same object until a write; fresh loads are private."""
		self.write(1)
		first = R.load(self.path)
		self.assertIs(R.load(self.path), first)
		self.assertIsNot(R.load(self.path, fresh=True), first)
		self.write(2)
		self.assertEqual(R.load(self.path).n, 2)


if __name__ == "__main__":
	unittest.main(verbosity=2)
