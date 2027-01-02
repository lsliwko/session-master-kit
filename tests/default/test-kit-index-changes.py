#!/usr/bin/env python3
"""The trial `index_watch.change_reports`: which projects a round of the index watcher may leave out, and the reports themselves.
Usage: python3 -I test-kit-index-changes.py [KIT_PROJECT_ROOT]"""
import contextlib
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True


class FakeWatch:
	"""A watch with the ANSWERS of changed(); an error in them is raised."""

	def __init__(self, *answers):
		self.answers, self.closed = list(answers), False

	def changed(self, _since=None):
		answer = self.answers.pop(0)
		if isinstance(answer, Exception):
			raise answer
		return answer

	def close(self):
		self.closed = True


class Rounds(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.tmp = os.path.realpath(tmp.name)
		with mock.patch.dict(os.environ, SESSION_MASTER_PROJECT_DIR=self.tmp, SESSION_MASTER_DIR=os.path.join(self.tmp, "state")):
			self.w = tkit.load_path("changes_fixture", tkit.kit_path("index-watch", root=ROOT))
		self.folders = {}
		for key in ("a", "b"):
			self.folders[key] = os.path.join(self.tmp, key)
			os.makedirs(self.folders[key])
			for kind in ("code", "doc"):
				with contextlib.closing(sqlite3.connect(self.db(key, kind))) as c, c:
					c.executescript(self.w.moved.META)
					self.w.moved.mark(c, kind)
					c.executemany("insert into meta values(?,?)", [("root", self.folders[key]), ("last_index", "5.0")])
		self.registry = types.SimpleNamespace(rows={"a": 1, "b": 1}, folder=self.folders.get, search_config=lambda key: {}, rag=self.tmp)
		self.batches, self.good = [], True
		test = self

		class Batch:
			def __init__(self, keys, _env):
				test.batches.append(keys)

			def next(self, _key):
				return test.w.SCRIPTS if test.good else ()

			def close(self):
				pass
		stack = contextlib.ExitStack()
		self.addCleanup(stack.close)
		stack.enter_context(mock.patch.object(self.w, "_Batch", Batch))
		stack.enter_context(mock.patch.object(self.w, "_providers", return_value=types.SimpleNamespace(project_registry=lambda _here: self.registry)))
		stack.enter_context(mock.patch.object(self.w.paths, "indexes", side_effect=lambda _r, _c, _rag, _reg, key: {k: self.db(key, k) for k in ("code", "doc")}))
		stack.enter_context(mock.patch.object(self.w.subprocess, "Popen", return_value=mock.Mock(returncode=1, communicate=mock.Mock(return_value=(None, "broken")))))
		self.clock = stack.enter_context(mock.patch.object(self.w.time, "monotonic", return_value=1000.0))

	def db(self, key, kind):
		return os.path.join(self.tmp, "%s-%s.sqlite" % (key, kind))

	def last(self, key, kind="code"):
		with contextlib.closing(sqlite3.connect(self.db(key, kind))) as c:
			return float(c.execute("select v from meta where k='last_index'").fetchone()[0])

	def rounds(self, reports, count, at=()):
		"""COUNT rounds, AT = their times; the projects each one read."""
		self.batches = []
		for n in range(count):
			if at:
				self.clock.return_value = at[n]
			self.w.one_round([], None, reports)
		return self.batches

	def watched(self, *a, b=(True,) * 9):
		"""Reports whose watches answer A for project a and B for project b."""
		self.watches = {self.folders["a"]: FakeWatch(*a), self.folders["b"]: FakeWatch(*b)}
		patch = mock.patch.object(self.w.PC, "tree_changes", side_effect=lambda folder, skip: self.watches[folder])
		self.made = patch.start()
		self.addCleanup(patch.stop)
		return self.w._Reports(60)

	def test_a_quiet_project_is_left_out(self):
		seen, reports = [], self.watched(False, True, False)
		self.assertEqual(self.rounds(reports, 1), [["a", "b"]])	# the watch was made just now
		self.assertEqual(self.made.call_args[0][1], (self.w.folders.TEMP, ".git", ".hg", ".svn"))
		self.assertEqual(self.last("a"), 5.0)
		self.batches = []
		self.w.one_round([], lambda *row: seen.append(row), reports)
		self.assertEqual((self.batches, seen[0], seen[1][:2]), ([["b"]], ("a", "", None), ("b", "")))
		self.assertTrue(all(time.time() - self.last("a", kind) < 60 for kind in ("code", "doc")))	# a query sees fresh indexes
		self.assertEqual(self.last("b"), 5.0)
		self.assertEqual(self.rounds(reports, 2), [["a", "b"], ["b"]])	# a change, then none

	def test_everything_is_read_at_a_fixed_time(self):
		"""Also without any report, for example when one was lost."""
		reports = self.watched(*[False] * 9)
		self.assertEqual(self.rounds(reports, 5, (1000, 1010, 1059, 1060, 1070)), [["a", "b"], ["b"], ["b"], ["a", "b"], ["b"]])

	def test_a_failed_round_is_repeated(self):
		reports = self.watched(True, False, False)
		self.rounds(reports, 1)
		self.good = False
		self.assertEqual(self.rounds(reports, 1), [["a", "b"]])
		self.good = True
		self.watches[self.folders["a"]].answers = [False, False]
		self.assertEqual(self.rounds(reports, 2), [["a", "b"], ["b"]])

	def test_lost_reports_and_another_folder(self):
		reports = self.watched(OSError(75, "lost"), False)
		first = self.watches[self.folders["a"]]
		self.assertEqual(self.rounds(reports, 3), [["a", "b"]] * 3)	# lost, a new watch, then the good round before it counts
		self.assertTrue(first.closed)
		self.assertEqual(self.rounds(reports, 1), [["b"]])
		os.rename(self.folders["a"], self.folders["a"] + "-old")
		os.mkdir(self.folders["a"])
		self.watches[self.folders["a"]] = FakeWatch(False)
		self.assertEqual(self.rounds(reports, 1), [["a", "b"]])
		os.rmdir(self.folders["a"])
		self.assertEqual(self.rounds(reports, 1), [["b"]])	# missing: nothing is read, its indexes stay
		self.assertNotIn("a", reports.rows)
		self.assertTrue(self.watches[self.folders["a"]].closed)

	def test_an_index_that_is_not_ready(self):
		"""No index, one of another folder and one without a full round are read, whatever was reported."""
		reports = self.watched(*[False] * 9)
		self.rounds(reports, 1)
		for change in ("update meta set v='/elsewhere' where k='root'", "delete from meta where k='last_index'", "drop table meta"):
			with contextlib.closing(sqlite3.connect(self.db("a", "doc"))) as c, c:
				c.execute(change)
			self.assertEqual(self.rounds(reports, 1), [["a", "b"]], change)
		os.unlink(self.db("a", "doc"))
		self.assertEqual(self.rounds(reports, 1), [["a", "b"]])
		self.assertFalse(os.path.exists(self.db("a", "doc")))

	def test_an_index_replaced_since_the_last_round(self):
		"""Another program's file and a root that is no path are not written, nor is the other index of the project; the round goes on."""
		changes = {"another program": "pragma application_id=6417", "no root": "update meta set v=null where k='root'",
		           "a root that is no path": "update meta set v=char(0) where k='root'", "a number": "update meta set v=7 where k='root'",
		           "another layout": "insert into meta values('schema', '1')"}
		for broken in ("code", "doc"):
			for what, change in changes.items():
				with self.subTest(what, index=broken):
					reports = self.watched(*[False] * 9)
					self.rounds(reports, 1)
					path = self.db("a", broken)
					with open(path, "rb") as f:
						before = f.read()
					with contextlib.closing(sqlite3.connect(path)) as c, c:
						c.execute(change)
					self.assertEqual(self.rounds(reports, 1), [["a", "b"]])
					self.assertEqual((self.last("a", "code"), self.last("a", "doc")), (5.0, 5.0))
					with open(path, "wb") as f:
						f.write(before)

	def test_nobody_writes_between_the_check_and_the_time(self):
		"""An index run of another folder, say, that would come between the two waits."""
		reports, tried, real = self.watched(*[False] * 9), [], self.w.moved.other_folder
		self.rounds(reports, 1)

		def check(meta, root):
			for kind in ("code", "doc")[:len(tried) + 1]:
				with contextlib.closing(sqlite3.connect(self.db("a", kind), timeout=0)) as c:
					try:
						c.execute("update meta set v='/elsewhere' where k='root'")
						tried.append("written")
					except sqlite3.OperationalError as error:
						tried.append(str(error))
			return real(meta, root)
		with mock.patch.object(self.w.moved, "other_folder", check):
			self.assertEqual(self.rounds(reports, 1), [["b"]])
		self.assertEqual(tried, ["database is locked"] * 3)

	def test_a_project_that_cannot_be_asked(self):
		"""A fault in its configuration costs that project its place among the quiet ones, and not the round."""
		reports = self.watched(*[False] * 9)
		self.rounds(reports, 1)

		def config(key):
			if key == "a":
				raise ValueError("bad configuration")
			return {}
		self.registry.search_config = config
		seen = []
		self.w.one_round([], lambda key, error, ms: seen.append(key), reports)
		self.assertEqual((self.batches[-1], seen), (["a", "b"], ["a", "b"]))
		self.registry.search_config = lambda key: {}
		self.assertEqual(self.rounds(reports, 2), [["a", "b"], ["b"]])

	def test_no_reports(self):
		"""A system without them: every round reads everything, as with the setting off."""
		with mock.patch.object(self.w.PC, "tree_changes", return_value=None):
			self.assertEqual(self.rounds(self.w._Reports(60), 3), [["a", "b"]] * 3)
		self.assertEqual(self.rounds(None, 2), [["a", "b"]] * 2)

	def test_setting(self):
		"""Off unless it is exactly true; the time of the full rounds has a sound range."""
		for cfg, want in (({}, None), ({"index_watch": True}, None), ({"index_watch": {"change_reports": 1}}, None), ({"index_watch": {"change_reports": True}}, 60),
		                  ({"index_watch": {"change_reports": True, "full_seconds": 30}}, 30), ({"index_watch": {"change_reports": True, "full_seconds": 9999}}, 60)):
			with mock.patch.object(self.w, "_providers", return_value=types.SimpleNamespace(load_config=lambda *_: cfg)):
				found = self.w._reports()
			self.assertEqual(found and found.full_seconds, want, cfg)


@unittest.skipUnless(sys.platform.startswith("linux"), "inotify")
class Inotify(unittest.TestCase):
	"""The reports of Linux; those of macOS are in integration/live_tree_changes.py."""

	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		sys.path.insert(0, str(ROOT / "session-master-kit"))
		self.addCleanup(sys.path.pop, 0)
		import master  # noqa: F401  (sets up the kit's modules)
		from smk.base import platform_compat, tree_changes
		self.PC, self.reports = platform_compat, tree_changes
		self.root, self.out = Path(tmp.name, "p"), Path(tmp.name, "out")
		for folder in (self.root / "a" / "b", self.root / ".smk" / "db", self.out / "d"):
			folder.mkdir(parents=True)
		(self.root / "a" / "b" / "f").write_text("1")
		(self.out / "d" / "f").write_text("1")
		(self.root / "link").symlink_to(self.out)
		self.watch = self.PC.tree_changes(str(self.root), (".smk", ".git"))
		self.addCleanup(self.watch.close)

	def test_changes(self):
		f = self.root / "a" / "b" / "f"
		new = self.root / "new" / "deep"
		steps = (("nothing", lambda: f.read_text(), False), ("same size", lambda: f.write_text("2"), True), ("times", lambda: os.utime(f, (1, 1)), True),
		         ("a folder that does not count", lambda: (self.root / ".smk" / "db" / "x").write_text("x"), False),
		         ("below a link", lambda: (self.out / "d" / "f").write_text("2"), False),
		         ("moved in", lambda: os.rename(self.out, self.root / "in"), True), ("in it", lambda: (self.root / "in" / "d" / "f").write_text("3"), True),
		         ("new folders", lambda: (new.mkdir(parents=True), (new / "f").write_text("1")), True), ("in them", lambda: (new / "f").write_text("2"), True),
		         ("deleted", lambda: (new / "f").unlink(), True), ("folder deleted", lambda: new.rmdir(), True), ("nothing more", lambda: None, False))
		for name, change, want in steps:
			change()
			self.assertEqual((self.watch.changed(), self.watch.changed()), (want, False), name)

	def test_no_use_any_more(self):
		os.rename(self.root, str(self.root) + "x")
		with self.assertRaises(OSError):
			self.watch.changed()

	def test_lost_reports(self):
		with mock.patch.object(self.reports.os, "read", return_value=b"\xff\xff\xff\xff" + (0x4000).to_bytes(4, sys.byteorder) + bytes(8)):
			with self.assertRaises(OSError):
				self.watch.changed()

	def test_no_watch(self):
		"""No watch left, no folder: None, and no descriptor stays open."""
		count = len(os.listdir("/proc/self/fd"))
		self.assertIsNone(self.PC.tree_changes(str(self.root / "none")))
		with mock.patch.object(self.reports.ctypes, "get_errno", return_value=28), mock.patch.object(self.reports.os, "fsencode", return_value=b"/none/none"):
			self.assertIsNone(self.PC.tree_changes(str(self.root)))
		self.assertEqual(len(os.listdir("/proc/self/fd")), count)


if __name__ == "__main__":
	unittest.main()
