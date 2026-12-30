"""A ledger write while another connection keeps the database locked."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401
import ledger_fixture  # noqa: E402
sys.path.pop(0)


class LedgerBusy(unittest.TestCase):
    def setUp(self):
        ledger_fixture.modules()
        from smk.base.errors import KitError
        from smk.ledger import database
        self.D, self.KitError = database, KitError
        tmp = tempfile.TemporaryDirectory(prefix="kitbusy-")
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "ledger.jsonl")
        self.db = os.path.join(tmp.name, "ledger.sqlite")
        self.publish("first")

    def publish(self, name):
        key = "R:" + name.replace(" ", "-")
        return self.D.publish(self.path, self.db, by="master", project="home", ts="2026-01-01T00:00:00+00:00", op="test",
                              put={key: {"project_id": "home", "agent": name}})

    def connect(self, *statements):
        """A second connection, from any thread, that holds the lock of STATEMENTS."""
        con = sqlite3.connect(self.db, autocommit=True, check_same_thread=False)
        self.addCleanup(con.close)
        for statement in statements:
            con.execute(statement).fetchall()
        return con

    def saved(self):
        with closing(sqlite3.connect(Path(self.db).as_uri() + "?mode=ro", uri=True)) as con:
            return [n for n, in con.execute("SELECT n FROM events ORDER BY n")]

    def files(self):
        return Path(self.path).read_bytes(), Path(self.db).read_bytes(), sorted(os.listdir(os.path.dirname(self.db)))

    def refused(self, *statements):
        """A write while the lock is kept: one clear line, nothing changed; after the release it is saved once."""
        before = self.files()
        holder = self.connect(*statements)
        with patch.object(self.D, "BUSY_MS", 50), self.assertRaises(self.KitError) as raised:
            self.publish("second")
        holder.close()
        message = str(raised.exception)
        self.assertIn("for 0.05 s; nothing was saved", message)
        self.assertNotIn("\n", message)
        self.assertEqual(raised.exception.code, 1)
        self.assertEqual(self.files(), before)
        self.assertEqual(self.publish("second")["n"], 2)
        self.assertEqual(self.saved(), [1, 2])
        self.assertEqual(len(Path(self.path).read_bytes().splitlines()), 2)

    def test_reader_keeps_its_lock(self):
        self.refused("BEGIN", "SELECT * FROM events")

    def test_writer_keeps_its_lock(self):
        self.refused("BEGIN IMMEDIATE")

    def test_database_locked_before_the_write(self):
        self.refused("BEGIN EXCLUSIVE")

    def test_reader_releases_in_time(self):
        holder = self.connect("BEGIN", "SELECT * FROM events")
        probe = self.connect("PRAGMA busy_timeout=0")
        stop, seen = threading.Event(), []

        def release():	# a waiting writer lets no new reader in
            while not stop.wait(0.005):
                try:
                    probe.execute("SELECT * FROM events").fetchall()
                except sqlite3.OperationalError as ex:
                    seen.append(str(ex))
                    break
            holder.close()
        thread = threading.Thread(target=release)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(stop.set)
        with patch.object(self.D, "BUSY_MS", 60000):
            self.assertEqual(self.publish("second")["n"], 2)
        self.assertEqual(seen, ["database is locked"])
        self.assertEqual(self.saved(), [1, 2])

    def test_other_database_errors_are_named(self):
        broken = sqlite3.OperationalError("disk I/O error")
        with patch.object(self.D, "_apply", side_effect=broken), self.assertRaises(self.KitError) as raised:
            self.publish("second")
        self.assertIn("cannot be written (disk I/O error); nothing was saved", str(raised.exception))
        self.assertEqual(len(Path(self.path).read_bytes().splitlines()), 1)	# the appended line is cut back
        self.assertEqual(self.publish("second")["n"], 2)

    def busy_after_append(self):
        """A write whose line is in the file when SQLite answers busy; returns the message."""
        other = os.path.join(os.path.dirname(self.db), "other.sqlite")
        holder, asker = sqlite3.connect(other, autocommit=True), sqlite3.connect(other, autocommit=True, timeout=0)
        self.addCleanup(holder.close)
        self.addCleanup(asker.close)
        holder.execute("BEGIN EXCLUSIVE")
        appended = []

        def busy(*args):
            appended.append(Path(self.path).read_bytes())
            asker.execute("BEGIN EXCLUSIVE")
        with patch.object(self.D, "_apply", busy), self.assertRaises(self.KitError) as raised:
            self.publish("second")
        self.assertIn(b'"second"', appended[0])
        return str(raised.exception)

    def cut_back(self, events):
        before = Path(self.path).read_bytes()
        self.assertIn("nothing was saved", self.busy_after_append())
        self.assertEqual(Path(self.path).read_bytes(), before)
        self.assertEqual(self.saved(), events)
        self.assertEqual(self.publish("second")["n"], len(events) + 1)

    def test_cut_back_of_a_filled_file(self):
        self.assertTrue(Path(self.path).read_bytes())
        self.cut_back([1])

    def test_cut_back_of_an_empty_file(self):
        self.assertTrue(self.D.create_snapshot(self.path, self.db))
        self.assertEqual(Path(self.path).read_bytes(), b"")
        self.cut_back([1])

    def test_cut_back_of_a_new_ledger(self):
        os.remove(self.path)
        os.remove(self.db)
        self.D.ensure(self.path, self.db)
        self.assertIn("nothing was saved", self.busy_after_append())
        text = Path(self.path)
        self.assertEqual(text.read_bytes() if text.exists() else b"", b"")
        self.assertEqual(self.saved(), [])
        self.assertEqual(self.publish("second")["n"], 1)

    def test_file_that_cannot_be_cut_back(self):
        with patch.object(os, "truncate", side_effect=OSError("read only")):
            message = self.busy_after_append()
        self.assertIn("do not repeat", message)
        self.assertNotIn("nothing was saved", message)

    def test_part_of_a_line_that_cannot_be_cut_back(self):
        """A full disk: the refusal says whether the change is in the file, and the next command loses nothing."""
        write, error = os.write, OSError(28, "No space left on device")
        for name, written, said, unsaid in (("second", 8, "nothing was saved, run the command again", "do not repeat"),
                                            ("third", -1, "do not repeat", "nothing was saved")):	# all but the line end

            def short(fd, buf, written=written):
                if not os.path.samestat(os.fstat(fd), os.stat(self.path)):  # another file, as the trace of the used functions
                    return write(fd, buf)
                write(fd, bytes(buf)[:written])
                raise error
            with self.subTest(written=written), patch.object(self.D.R, "database_for", lambda path: self.db):	# the project's own ledger
                with patch.object(self.D.os, "write", short), patch.object(os, "ftruncate", side_effect=OSError(5, "device")), \
                        patch.object(os, "truncate", side_effect=OSError(5, "device")), self.assertRaises(self.KitError) as raised:
                    self.publish(name)
                self.assertIn(said, str(raised.exception))
                self.assertNotIn(unsaid, str(raised.exception))
                if written > 0:
                    self.publish(name)
                self.publish("after " + name)
                self.assertEqual(self.D.load(self.path, self.db, cache=None).values["R:" + name]["agent"], name)
        self.assertEqual(self.saved(), [1, 2, 3, 4, 5])

    def test_any_failure_after_the_append(self):
        """The line goes again and no reader sees it meanwhile, also when the error is none of SQLite."""
        real, readers = os.truncate, []

        def cut(path, size):
            try:
                with closing(sqlite3.connect(self.db, autocommit=True, timeout=0)) as reader:
                    reader.execute("SELECT * FROM events").fetchall()
                    readers.append(self.D.load(self.path, self.db, cache=None).n)
            except sqlite3.OperationalError as ex:
                readers.append(str(ex))
            real(path, size)
        before = Path(self.path).read_bytes()
        for error in (sqlite3.OperationalError("disk I/O error"), PermissionError("no stat"), KeyboardInterrupt()):
            with self.subTest(type(error).__name__):
                with patch.object(self.D, "_apply", side_effect=error), patch.object(os, "truncate", cut), \
                        self.assertRaises((self.KitError, PermissionError, KeyboardInterrupt)):
                    self.publish("second")
                self.assertEqual(readers, ["database is locked"])
                readers.clear()
                self.assertEqual(Path(self.path).read_bytes(), before)
                self.assertEqual(self.D.load(self.path, self.db, cache=None).n, 1)
        self.assertEqual(self.publish("second")["n"], 2)

    def test_failure_after_the_commit_keeps_the_line(self):
        class Interrupted:
            """A connection that is interrupted just after its COMMIT."""

            def __init__(self, con):
                self.con = con

            def execute(self, text, *args):
                done = self.con.execute(text, *args)
                if text == "COMMIT":
                    raise KeyboardInterrupt
                return done

            def __getattr__(self, name):
                return getattr(self.con, name)
        transaction = self.D._transaction

        def interrupted(con, lock="IMMEDIATE", undo=None):
            return transaction(Interrupted(con) if lock == "EXCLUSIVE" else con, lock, undo)
        with patch.object(self.D, "_transaction", interrupted), self.assertRaises(KeyboardInterrupt):
            self.publish("second")
        self.assertEqual(self.saved(), [1, 2])
        self.assertEqual(len(Path(self.path).read_bytes().splitlines()), 2)

    def test_refusal_before_the_append_cuts_nothing(self):
        with patch.object(os, "truncate", side_effect=OSError("read only")) as truncate:
            self.locked_at_append()
        truncate.assert_not_called()

    def test_failed_commit_ends_the_transaction(self):
        self.connect("BEGIN", "SELECT * FROM events")
        with patch.object(self.D, "BUSY_MS", 50), closing(self.D._connect(self.db)) as con:
            with self.assertRaises(sqlite3.OperationalError), self.D._transaction(con):
                con.execute("DELETE FROM ids")
            self.assertFalse(con.in_transaction)

    def locked_at_append(self):
        """A write while a reader takes its lock just before the exclusive transaction of the append begins."""
        transaction = self.D._transaction

        def held(con, lock="IMMEDIATE", undo=None):
            if lock == "EXCLUSIVE":
                self.holder = self.connect("BEGIN", "SELECT * FROM events")
            return transaction(con, lock, undo)
        with patch.object(self.D, "BUSY_MS", 50), patch.object(self.D, "_transaction", held), \
                self.assertRaises(self.KitError) as raised:
            self.publish("second")
        self.holder.close()
        self.assertIn("nothing was saved", str(raised.exception))

    def test_reader_during_the_append(self):
        append, refused = self.D._append, []

        def read_then_append(*args):
            try:
                with closing(sqlite3.connect(self.db, autocommit=True, timeout=0)) as reader:
                    reader.execute("SELECT * FROM events").fetchall()
            except sqlite3.OperationalError as ex:
                refused.append(str(ex))
            append(*args)
        with patch.object(self.D, "_append", read_then_append):
            self.assertEqual(self.publish("second")["n"], 2)
        self.assertEqual(refused, ["database is locked"])
        self.assertEqual(self.saved(), [1, 2])

    def empty_after_refusal(self, events):
        self.locked_at_append()
        text = Path(self.path)
        self.assertEqual(text.read_bytes() if text.exists() else b"", b"")	# a new ledger has no file before its first line
        self.assertEqual(self.saved(), events)

    def test_first_write_of_a_ledger(self):
        os.remove(self.path)
        os.remove(self.db)
        self.D.ensure(self.path, self.db)
        self.empty_after_refusal([])
        self.assertEqual(self.publish("second")["n"], 1)

    def test_first_write_after_a_seal(self):
        self.assertTrue(self.D.create_snapshot(self.path, self.db))
        self.assertEqual(Path(self.path).read_bytes(), b"")
        self.empty_after_refusal([1])
        self.assertEqual(self.publish("second")["n"], 2)

    def test_transaction_that_sqlite_ended(self):
        with closing(self.D._connect(self.db)) as con, self.assertRaises(sqlite3.IntegrityError):
            with self.D._transaction(con):
                con.execute("INSERT OR ROLLBACK INTO ids VALUES('T', 1), ('T', 1)")

    def one_line(self, write, outcome):
        with patch.object(self.D, "BUSY_MS", 50), self.assertRaises(self.KitError) as raised:
            write()
        message = str(raised.exception)
        self.assertTrue(message.endswith("stayed busy for 0.05 s; %s." % outcome), message)
        self.assertNotIn("\n", message)
        self.assertEqual(raised.exception.code, 1)

    def test_snapshot_of_a_locked_database(self):
        before = self.files()
        self.connect("BEGIN EXCLUSIVE")
        self.one_line(lambda: self.D.create_snapshot(self.path, self.db), "run the command again")
        self.assertEqual(Path(self.path).read_bytes(), before[0])

    def test_ensure_of_a_locked_database(self):
        self.connect("BEGIN EXCLUSIVE")
        self.one_line(lambda: self.D.ensure(self.path, self.db), "nothing was saved, run the command again")

    def test_facts_sync_of_a_locked_database(self):
        from smk.ledger import revisions, store  # noqa: F401  (its first import sets revisions.database_for)
        from smk.upkeep import facts

        def locked_after(path, db):	# ensure passed, the lock comes before the sync
            self.connect("BEGIN EXCLUSIVE")
        with patch.object(revisions, "database_for", lambda path: self.db), patch.object(self.D, "ensure", locked_after):
            self.one_line(lambda: facts._round(self.path, os.path.dirname(self.path), {}, 0),
                          "nothing was saved, run the command again")


if __name__ == "__main__":
    unittest.main()
