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
        return self.D.publish(self.path, self.db, by="master", project="home", ts="2026-01-01T00:00:00", op="test", put={name: 1})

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
        timer = threading.Timer(0.2, holder.close)
        timer.start()
        self.addCleanup(timer.join)
        self.assertEqual(self.publish("second")["n"], 2)
        self.assertEqual(self.saved(), [1, 2])

    def test_other_database_errors_stay(self):
        broken = sqlite3.OperationalError("disk I/O error")
        with patch.object(self.D, "_apply", side_effect=broken), self.assertRaises(sqlite3.OperationalError):
            self.publish("second")
        self.assertEqual(len(Path(self.path).read_bytes().splitlines()), 2)	# the file keeps it, the next write imports it

    def test_file_that_cannot_be_cut_back(self):
        holder = self.connect("BEGIN", "SELECT * FROM events")
        with patch.object(self.D, "BUSY_MS", 50), patch.object(os, "truncate", side_effect=OSError("read only")), \
                self.assertRaises(self.KitError) as raised:
            self.publish("second")
        holder.close()
        self.assertIn("do not repeat", str(raised.exception))
        self.assertNotIn("nothing was saved", str(raised.exception))

    def test_failed_commit_ends_the_transaction(self):
        self.connect("BEGIN", "SELECT * FROM events")
        with patch.object(self.D, "BUSY_MS", 50), closing(self.D._connect(self.db)) as con:
            with self.assertRaises(sqlite3.OperationalError), self.D._transaction(con):
                con.execute("DELETE FROM ids")
            self.assertFalse(con.in_transaction)

    def locked_at_append(self):
        """A write while a reader takes its lock just before the line is appended."""
        append = self.D._append

        def held(*args):
            self.holder = self.connect("BEGIN", "SELECT * FROM events")
            append(*args)
        with patch.object(self.D, "BUSY_MS", 50), patch.object(self.D, "_append", held), self.assertRaises(self.KitError):
            self.publish("second")
        self.holder.close()

    def empty_after_refusal(self, events):
        self.locked_at_append()
        self.assertEqual(Path(self.path).read_bytes(), b"")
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
