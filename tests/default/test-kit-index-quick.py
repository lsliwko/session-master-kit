#!/usr/bin/env python3
"""`index --quick`: an unchanged file is recognised without opening it, and nothing changed stays stale.

The search modules of an installed kit run in this process over a tiny project; no watcher process.
Usage: test-kit-index-quick.py [KIT_ROOT] (default: the repository root above this file).
"""
import builtins
import json
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import contextlib
from contextlib import redirect_stderr, redirect_stdout
import io
from types import SimpleNamespace
from unittest.mock import Mock, patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SOURCE = Path(os.path.abspath(sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-")
                              else os.path.join(os.path.dirname(__file__), "..", "..")))
DROP = ("SESSION_MASTER_PROJECT_ID", "SESSION_MASTER_SEARCH_COPY", "CODE_SEARCH_DB", "SESSION_MASTER_RAG_DIR", "CLAUDE_RAG_DIR")
TRUST_ALL = -10 ** 18  # RACY_NS that trusts files written a moment ago


class Fixture(unittest.TestCase):
	"""An installed kit in a fresh project with one source file, one document and one tool."""

	def setUp(self):
		"""Write the project, then load both search modules for it."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.tmp = Path(os.path.realpath(tmp.name))
		self.home, self.state = self.tmp / "home", self.tmp / "state"
		(self.home / "session-master-kit").mkdir(parents=True)
		self.configure()
		self.write("app.py", "def alpha_one():\n\tpass\n")
		self.write("docs/note.md", "# Alpha note\n\ntext\n")
		self.write("tools/run.py", '"""Alpha tool."""\n')
		env = patch.dict(os.environ, SESSION_MASTER_PROJECT_DIR=str(self.home), SESSION_MASTER_DIR=str(self.state))
		env.start()
		self.addCleanup(env.stop)
		for name in DROP:
			os.environ.pop(name, None)
		self.cs, self.ds = self.load("code-search"), self.load("doc-search")
		self.cs.catalog.RACY_NS = TRUST_ALL
		self.addCleanup(setattr, self.cs.catalog, "RACY_NS", 3_000_000_000)

	def load(self, name):
		"""A fresh module object of the installed search command."""
		return tkit.load_path("quick_" + name.replace("-", "_"), tkit.kit_path(name, root=SOURCE))

	def configure(self, code=None, doc=None, **extra):
		"""Write the project configuration."""
		cfg = dict(extra, code_search=code or {"roots": ["."], "include_patterns": ["^[^/]*[.]py$"]}, doc_search=dict({"globs": ["docs/**/*.md"], "catalog": True}, **(doc or {})))
		(self.home / "session-master-kit" / "session-master.json").write_text(json.dumps(cfg))

	def write(self, rel, text):
		"""Write a project file."""
		path = self.home / rel
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text(text)
		return path

	def index(self, module, quick=True):
		"""Run `index` or `index --quick`; returns the project files it opened."""
		opened, real = [], builtins.open

		def spy(file, *args, **kwargs):
			"""Note every project file outside the kit and its state."""
			if isinstance(file, (str, os.PathLike)):
				rel = os.path.relpath(os.path.abspath(file), self.home).replace(os.sep, "/")
				if not rel.startswith(("..", "session-master-kit/", ".git")):
					opened.append(rel)
			return real(file, *args, **kwargs)
		with patch.object(builtins, "open", spy), patch("io.open", spy), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
			module.cmd_index(module.parse_args(["index", *(["--quick"] if quick else [])]), quiet=True)
		return sorted(set(opened))

	def sql(self, db, query, *args):
		"""Run a statement on the index DB (`code` or `docs`) and commit it."""
		c = sqlite3.connect(self.home / ".smk" / "db" / (db + ".sqlite"))
		try:
			with c:
				return c.execute(query, args).fetchall()
		finally:
			c.close()

	def names(self):
		"""Symbols of the project's own files."""
		return {r[0] for r in self.sql("code", "select name from sym where path not like 'session-master-kit/%' and kind='function'")}

	def headings(self):
		"""Indexed headings."""
		return {r[0] for r in self.sql("docs", "select heading from chunks")}

	def tool(self):
		"""Catalog text of the tools."""
		return " ".join(r[0] for r in self.sql("docs", "select body from catalog where role='tools'"))

	def both(self):
		"""One quick round of both indexes."""
		return self.index(self.cs), self.index(self.ds)

	def test_unchanged_files_are_not_opened(self):
		"""The second quick round opens nothing and keeps every row; a plain `index` reads everything again."""
		first = self.both()
		self.assertIn("app.py", first[0])
		self.assertIn("docs/note.md", first[1])
		self.assertIn("tools/run.py", first[1])
		before = (self.names(), self.headings(), self.tool())
		self.assertEqual(self.both(), ([], []))
		self.assertEqual((self.names(), self.headings(), self.tool()), before)
		self.assertIn("app.py", self.index(self.cs, quick=False))
		self.assertEqual(self.index(self.ds, quick=False), ["docs/note.md", "tools/run.py"])

	def check_edit(self, change):
		"""CHANGE(path, new text) rewrites each file with a text of the same size; the next quick round has the new text."""
		self.both()
		for rel, old, new in (("app.py", "alpha", "omega"), ("docs/note.md", "Alpha", "Omega"), ("tools/run.py", "Alpha", "Omega")):
			path = self.home / rel
			change(path, path.read_text().replace(old, new))
		opened = self.both()
		self.assertEqual(opened, (["app.py"], ["docs/note.md", "tools/run.py"]))
		self.assertEqual((self.names(), self.headings()), ({"omega_one"}, {"Omega note"}))
		self.assertIn("Omega tool", self.tool())

	@unittest.skipIf(os.name == "nt", "Windows has no change time: an in-place edit with a restored time waits for the full read")
	def test_edit_with_restored_time(self):
		"""Same size and modification time, written in place (rsync --inplace, a restore tool): the change time differs."""
		def change(path, text):
			"""Rewrite the file and keep its old times."""
			old = path.stat()
			path.write_text(text)
			os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
		self.check_edit(change)

	def test_replaced_by_rename(self):
		"""A new file renamed over the old one with the old time (git checkout, an editor's safe save, rsync)."""
		def change(path, text):
			"""Replace the file with a new one that has the old times."""
			old, new = path.stat(), path.with_name(path.name + ".new")
			new.write_text(text)
			os.utime(new, ns=(old.st_atime_ns, old.st_mtime_ns))
			os.replace(new, path)
		self.check_edit(change)

	def test_copied_with_an_old_time(self):
		"""`cp -p` of an older file over the indexed one."""
		def change(path, text):
			"""Replace the file with one that has a fixed modification time."""
			new = self.tmp / "older"
			new.write_text(text)
			os.utime(new, ns=(10 ** 18, 10 ** 18))
			shutil.copy2(new, path)
		self.check_edit(change)

	def test_change_during_the_round(self):
		"""A file rewritten after the round read it is read again by the next one."""
		self.both()
		app, note = self.write("app.py", "def beta_two():\n\tpass\n"), self.write("docs/note.md", "# Beta note two\n\ntext\n")
		for module, path, late in ((self.cs, app, "def gamma_three():\n\tpass\n"), (self.ds, note, "# Gamma note three\n\ntext\n")):
			real = module.drop

			def drop(c, rel, real=real, path=path, late=late):
				"""Runs between the read and the end of the round."""
				if rel == path.relative_to(self.home).as_posix():
					path.write_text(late)
				real(c, rel)
			with patch.object(module, "drop", drop):
				self.index(module)
		self.assertEqual((self.names(), self.headings()), ({"beta_two"}, {"Beta note two"}))
		self.both()
		self.assertEqual((self.names(), self.headings()), ({"gamma_three"}, {"Gamma note three"}))

	def test_recent_and_future_files_are_read_again(self):
		"""Within the clock grain of the last change (and with a time ahead of the clock) the same times prove nothing."""
		self.cs.catalog.RACY_NS = 3600 * 10 ** 9  # a wide grain, so a slow run does not age the files out of it
		self.both()
		self.assertEqual(self.both(), (["app.py"], ["docs/note.md", "tools/run.py"]))
		self.cs.catalog.RACY_NS = 0
		os.utime(self.home / "app.py", ns=(4 * 10 ** 18, 4 * 10 ** 18))
		self.both()
		self.assertEqual(self.both(), (["app.py"], []))

	def test_full_read_from_time_to_time(self):
		"""A change the file times do not show is found once the last full read is too old (or lies ahead of the clock)."""
		snapshot = self.cs.catalog.Snapshot
		with patch.object(snapshot, "state", staticmethod(lambda stat, kind: "same")):
			for stale in (-self.cs.catalog.FULL_SECONDS - 1, 3600):
				self.index(self.cs, quick=False)
				self.index(self.ds, quick=False)
				word = "omega" if stale < 0 else "sigma"
				self.write("app.py", "def %s_one():\n\tpass\n" % word)
				self.write("docs/note.md", "# %s note\n\ntext\n" % word)
				self.assertEqual(self.both(), ([], []))
				for db in ("code", "docs"):
					self.sql(db, "update meta set v=cast(v as real)+? where k='full_index'", stale)
				self.both()
				self.assertEqual((self.names(), self.headings()), ({word + "_one"}, {word + " note"}))
				self.assertEqual(self.both(), ([], []))  # the full read set the time again

	def test_full_read_time_stays_until_the_next_full_read(self):
		"""Quick rounds must not push the full read ahead for ever."""
		self.both()
		for db in ("code", "docs"):
			self.sql(db, "update meta set v=cast(v as real)-100 where k='full_index'")
		before = [self.sql(db, "select v from meta where k='full_index'") for db in ("code", "docs")]
		self.both()
		self.assertEqual([self.sql(db, "select v from meta where k='full_index'") for db in ("code", "docs")], before)

	def test_settings_and_parser_changes(self):
		"""A changed setting or parser rebuilds: every file is read, also the ones without rows."""
		self.write("blob.py", "def blob():\n\tpass\n" + "# pad\n" * 40)
		self.configure(code={"roots": ["."], "include_patterns": ["^[^/]*[.]py$"], "max_bytes": 100})
		self.both()
		self.assertNotIn("blob", self.names())
		self.assertEqual(self.both(), ([], []))
		self.configure(code={"roots": ["."], "include_patterns": ["^[^/]*[.]py$"], "max_bytes": 1000})
		self.assertEqual(self.index(self.cs), ["app.py", "blob.py"])
		self.assertIn("blob", self.names())
		for db in ("code", "docs"):
			self.sql(db, "update meta set v=? where k='parser_sig'", "0" * 64)
		self.assertEqual(self.index(self.cs), ["app.py", "blob.py"])
		self.assertEqual(self.index(self.ds), ["docs/note.md", "tools/run.py"])

	def test_index_written_by_another_program(self):
		"""Rows with another content stamp (an older kit beside this one) are read again; a plain table layout stays."""
		self.both()
		for db in ("code", "docs"):
			self.sql(db, "update files set stamp='1:1:x'")
		self.assertEqual(self.both(), (["app.py"], ["docs/note.md"]))
		self.assertEqual([len(self.sql(db, "pragma table_info(files)")) for db in ("code", "docs")], [4, 4])
		self.sql("code", "insert or replace into files values(?,?,?,?)", "app.py", 0.0, "code", "1:1:x")
		self.assertEqual(self.index(self.cs), ["app.py"])

	def test_skipped_and_removed_files(self):
		"""A binary file is not opened again until it changes; removed files leave no row and no record."""
		self.write("bin.py", "def hidden():\0\n")
		self.both()
		self.assertEqual(self.both(), ([], []))
		self.write("bin.py", "def shown():\n\tpass\n")
		self.assertEqual(self.index(self.cs), ["bin.py"])
		self.assertIn("shown", self.names())
		for rel in ("app.py", "bin.py", "docs/note.md", "tools/run.py"):
			(self.home / rel).unlink()
		self.both()
		self.assertEqual((self.names(), self.headings(), self.tool()), (set(), set(), ""))
		for db in ("code", "docs"):
			self.assertEqual([k for k, in self.sql(db, "select key from file_state") if "session-master-kit" not in k], [])

	def test_too_big_files_are_recorded(self):
		"""A file over the size limit, seen by the loop or by the reading pool, is not opened by the next quick round."""
		self.write("big.py", "# %s\n" % ("x" * 200))
		data = self.cs.data_module()
		with patch.object(data, "source_limit", lambda cfg: 100), patch.object(self.cs, "data_module", lambda: data):
			self.index(self.cs)
			self.assertIn(("big.py",), self.sql("code", "select key from file_state"))
			self.sql("code", "delete from file_state")
			pool = self.cs.scan_pool
			with patch.object(pool, "scan", lambda paths, limit: {p: (pool.BIG, None) for p in map(str, paths)}):
				self.index(self.cs)
			self.assertEqual(self.index(self.cs), [])

	def test_partial_and_forced_runs(self):
		"""A run over given files keeps the records of the others; only a plain full run looks for a moved project."""
		self.write("other.py", "def other_one():\n\tpass\n")
		self.index(self.cs)
		calls = []
		with patch.object(self.cs, "_rebuild_moved", lambda *args: calls.append(args)):
			with redirect_stdout(io.StringIO()):
				self.cs.cmd_index(self.cs.parse_args(["index"]), quiet=True, paths=["app.py"])
				self.assertEqual((self.index(self.cs), len(calls)), ([], 1))
				del calls[:]
				self.cs.cmd_index(self.cs.parse_args(["index"]), quiet=True, paths=["app.py"])
				self.cs.cmd_index(self.cs.parse_args(["index", "--force-root"]), quiet=True)
		self.assertEqual(calls, [])

	def test_when_a_moved_index_is_rebuilt(self):
		"""Never for a copy; refused for an index that is not the kit's or is named by a variable, and with --no-index; not for `stats`."""
		cs, seen = self.cs, []
		projects = SimpleNamespace(current=lambda: "home", folder=lambda key: str(self.home), rag=str(self.state / "rag"), index=lambda key: str(self.state / "rag"))
		usage = SimpleNamespace(query_connection=lambda *args: None)
		with patch.object(cs, "PROJECTS", projects), patch.object(cs.moved, "rebuild", lambda *args: seen.append(args[-1]) or True), \
		     patch.object(cs.moved, "stored", lambda db: {}), patch.object(cs, "foreign_index", lambda meta: False):
			with patch.object(cs, "COPY", object()):
				self.assertFalse(cs._rebuild_moved(None))
			cs._rebuild_moved(None)
			with patch.dict(os.environ, CODE_SEARCH_DB=str(self.tmp / "own.sqlite")):
				cs._rebuild_moved(None)
			with patch.object(cs, "foreign_index", lambda meta: True):
				cs._rebuild_moved(None)
			with patch.object(cs._KL, "load", lambda *args, **kw: usage), patch.object(cs, "load_config", lambda *args: None):
				cs.ready(SimpleNamespace(cmd="stats"))
				cs.ready(SimpleNamespace(cmd="q", no_index=True))
		self.assertEqual(seen, [None, "CODE_SEARCH_DB is set", "not this kit's index", "--no-index"])
		with patch.object(cs, "_BUILD", "new.sqlite"):
			self.assertEqual(cs.db_path(), "new.sqlite")
			self.assertNotEqual(cs.db_path(str(self.home)), "new.sqlite")
		with patch.object(cs.moved, "require_readable", side_effect=OSError("moved")), self.assertRaises(OSError):
			cs.cmd_index(cs.parse_args(["index"]), quiet=True)

	def test_unchanged_documents_are_counted(self):
		"""A quick round counts a document that it did not open as reused."""
		self.index(self.ds)
		args = self.ds.parse_args(["index", "--quick"])
		with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
			self.ds.cmd_index(args, quiet=True)
		self.assertEqual((args.index_metrics["reused"], args.index_metrics["changed"]), (2, 0))

	def test_when_a_moved_document_index_is_rebuilt(self):
		"""The same for the documents, and not with --force-root."""
		ds, seen = self.ds, []
		projects = SimpleNamespace(current=lambda: "home", folder=lambda key: str(self.home), rag=str(self.state / "rag"),
		                           index=lambda key: str(self.state / "rag"))
		usage = SimpleNamespace(query_connection=lambda *args: None)
		with patch.object(ds, "PROJECTS", projects), patch.object(ds.moved, "rebuild", lambda *args: seen.append(args[-1]) or True):
			with patch.object(ds, "COPY", object()):
				self.assertFalse(ds._rebuild_moved(None))
			with patch.object(ds._KL, "load", lambda *args, **kw: usage):
				ds.ready(SimpleNamespace(cmd="stats"))
				ds.ready(SimpleNamespace(cmd="q", no_index=True))
		self.assertEqual(seen, ["--no-index"])
		with patch.object(ds, "_BUILD", "new.sqlite"):
			self.assertEqual(ds.db_path(), "new.sqlite")
			self.assertNotEqual(ds.db_path(True), "new.sqlite")
		calls = []
		with patch.object(ds, "_rebuild_moved", lambda *args: calls.append(args)), redirect_stdout(io.StringIO()):
			ds.cmd_index(ds.parse_args(["index", "--force-root"]), quiet=True)
		self.assertEqual(calls, [])
		with patch.object(ds.moved, "require_readable", side_effect=OSError("moved")), self.assertRaises(OSError):
			ds.cmd_index(ds.parse_args(["index"]), quiet=True)

	@unittest.skipIf(os.name == "nt", "links need a privilege on Windows")
	def test_file_replaced_by_a_link(self):
		"""Links are not indexed, also with the walk's stat in use."""
		self.both()
		(self.tmp / "outside.py").write_text("def outside():\n\tpass\n")
		(self.home / "app.py").unlink()
		os.symlink(self.tmp / "outside.py", self.home / "app.py")
		self.index(self.cs)
		self.assertEqual(self.names(), set())

	def test_vanished_file_is_no_link(self):
		"""A file that is gone when the walk looks at it is not taken for a link."""
		self.assertFalse(self.cs.data_module()._is_link(str(self.home / "gone.py"), "gone.py", {}))

	def database(self, path, root):
		"""An index built from ROOT."""
		c = sqlite3.connect(path)
		c.execute("create table if not exists meta(k text primary key, v text)")
		c.execute("insert or replace into meta values('root', ?)", (str(root),))
		c.commit()
		c.close()
		return str(path)

	def test_moved_index_rules(self):
		"""Which folder counts as another one, when the rebuild is refused, and what a rebuild leaves behind."""
		moved, old = self.cs.moved, self.tmp / "old"
		old.mkdir()
		db = self.database(self.tmp / "i.sqlite", old)
		rows = {"home": {"folder": str(self.home)}, "one": {"folder": str(old)}}

		def projects(key, rows):
			"""Return a stand-in for the project registry."""
			return SimpleNamespace(current=lambda: key, folder=lambda k: str(self.home), rows=rows)

		def build(new):
			"""Build the new database."""
			self.database(new, self.home)

		def rebuild(key="home", listed=rows, now=None, how=build):
			"""Run the rebuild of the database with the stand-in projects."""
			return moved.rebuild(projects(key, listed), lambda: now or projects(key, listed), db, how)
		real = sqlite3.connect

		def locked(path, *args, **kw):
			"""Refuse read-only opens as locked."""
			if "mode=ro" in str(path):
				raise sqlite3.OperationalError("locked")
			return real(path, *args, **kw)
		with patch.object(moved.sqlite3, "connect", locked):
			self.assertEqual(moved.stored(db)["root"], str(old), "read all the same")
		(old / "session-master-kit").mkdir()
		(old / "session-master-kit/master.py").write_text("")
		alone = {"home": {"folder": str(self.home)}}
		with self.assertRaisesRegex(Exception, "home of its own"):
			rebuild(listed=alone)
		with self.assertRaisesRegex(Exception, "configuration changed"):
			rebuild(now=projects("home", {"home": {"folder": str(old)}}))
		with self.assertRaisesRegex(Exception, "rebuild failed"):
			rebuild(listed=rows, how=lambda new: (_ for _ in ()).throw(OSError("full")))
		for suffix in ("", "-wal"):
			(self.tmp / ("i.sqlite.smk-build-killed" + suffix)).write_text("left by a killed rebuild")
		seen = []
		self.assertTrue(rebuild(how=lambda new: (seen.append(os.path.exists(new) or os.path.exists(new + "-wal")), build(new))))
		self.assertEqual((seen, moved.stored(db)["root"], moved.stored(db)["moved_from"]), ([False], str(self.home), str(old)))
		self.assertEqual(list(self.tmp.glob("i.sqlite.smk-build-*")), [])
		self.database(db, old)
		self.assertTrue(rebuild("one", {"one": {"folder": str(self.home)}}), "only the index of the home can belong to a copy")
		self.database(db, old)
		answers = iter([{"root": str(old)}, {"root": str(self.home)}])
		with patch.object(moved, "stored", lambda path: next(answers)):
			self.assertTrue(rebuild(how=lambda new: self.fail("another process has done it")))
		files = moved.PC.state_files()

		class Busy:
			"""State files whose lock is always busy."""
			LockTimeout = files.LockTimeout

			def locked(self, *args, **kw):
				"""Fail as if the lock timed out."""
				raise files.LockTimeout("busy")
		with patch.object(moved.PC, "state_files", lambda: Busy()), self.assertRaisesRegex(Exception, "being rebuilt"):
			rebuild()
		if os.name != "nt":
			os.symlink(self.home, self.tmp / "link")
			self.assertIsNone(moved.other_folder({"root": str(self.tmp / "link")}, str(self.home)))
		stat = os.stat

		def closed(path, *args, **kw):
			"""Deny access to paths that end in a dot."""
			if str(path).endswith(os.sep + "."):
				raise PermissionError(13, "no access")
			return stat(path, *args, **kw)
		with patch.object(moved.os, "stat", closed), self.assertRaisesRegex(Exception, "unreadable"):
			moved.require_readable(str(self.home))

	def test_record_covers_every_field(self):
		"""Any field of the stat or the parsers of the file make it unchanged no longer; a recent change time is not trusted."""
		catalog = self.cs.catalog
		fields = dict(st_mtime_ns=1, st_ctime_ns=2, st_size=3, st_dev=4, st_ino=5)
		seen = catalog.Snapshot.state(SimpleNamespace(**fields), "code")
		for name in fields:
			self.assertNotEqual(catalog.Snapshot.state(SimpleNamespace(**dict(fields, **{name: 9})), "code"), seen, name)
		self.assertNotEqual(catalog.Snapshot.state(SimpleNamespace(**fields), "code+data"), seen)
		catalog.RACY_NS = 0
		c = sqlite3.connect(":memory:")
		self.addCleanup(c.close)
		c.execute("create table meta(k text primary key, v text)")
		snapshot = catalog.Snapshot(c, True)
		snapshot.record("a", SimpleNamespace(**dict(fields, st_ctime_ns=4 * 10 ** 18)), "code", "s")
		self.assertEqual(snapshot.seen, {})

	def test_pooled_read_is_recorded(self):
		"""A file the reading pool found unchanged is not opened by the next quick round."""
		self.both()
		stamps = {str(self.home / path): stamp for path, stamp in self.sql("code", "select path, stamp from files")}
		self.sql("code", "delete from file_state")
		pool = self.cs.scan_pool
		with patch.object(pool, "scan", lambda paths, limit: {p: (pool.OK, stamps[p]) for p in map(str, paths) if p in stamps}):
			self.index(self.cs)
		self.assertEqual(self.index(self.cs), [])

	def test_query_refresh_is_quick(self):
		"""The refresh before a search opens no unchanged file."""
		self.both()
		for db in ("code", "docs"):
			self.sql(db, "update meta set v='0' where k='last_index'")
		seen = []
		for module, call in ((self.cs, "refresh"), (self.ds, "refresh_index")):
			with patch.object(module, "cmd_index", side_effect=lambda a, **kw: (seen.append(a.quick), setattr(a, "index_metrics", None))):
				c = sqlite3.connect(self.home / ".smk" / "db" / ("code.sqlite" if module is self.cs else "docs.sqlite"))
				try:
					getattr(module, call)(type("A", (), {})(), c)
				finally:
					c.close()
		self.assertEqual(seen, [True, True])


class Round(unittest.TestCase):
	"""The watcher's round over registered projects: one child for all, own commands for what it could not do."""

	def setUp(self):
		"""A home and two projects."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.tmp = Path(os.path.realpath(tmp.name))
		self.home, self.state = self.tmp / "home", self.tmp / "state"
		shutil.copytree(SOURCE / "session-master-kit", self.home / "session-master-kit", ignore=shutil.ignore_patterns("__pycache__", ".state"))
		for name in ("home", "one", "two"):
			(self.tmp / name).mkdir(exist_ok=True)
			(self.tmp / name / (name + ".py")).write_text("def only_%s():\n\tpass\n" % name)
		(self.home / "session-master-kit" / "session-master.json").write_text(
			json.dumps({"projects": {k: {"folder": "../" + k} for k in ("one", "two")}}))
		env = patch.dict(os.environ, SESSION_MASTER_PROJECT_DIR=str(self.home), SESSION_MASTER_DIR=str(self.state))
		env.start()
		self.addCleanup(env.stop)
		for name in DROP:
			os.environ.pop(name, None)
		self.w = tkit.load_path("watch_quick", tkit.kit_path("index-watch", root=SOURCE))
		self.w.HERE, self.w.ROOT = str(self.home / "session-master-kit"), str(self.home)

	def rag(self, key):
		"""Index folder of KEY."""
		return (self.home if key == "home" else self.tmp / key) / ".smk" / "db"

	def paths(self, key):
		"""Indexed source files of KEY outside the kit."""
		c = sqlite3.connect(self.rag(key) / "code.sqlite")
		try:
			return {r[0] for r in c.execute("select path from files") if not r[0].startswith("session-master-kit/")}
		finally:
			c.close()

	def full(self, key, db):
		"""Time of the last full read."""
		c = sqlite3.connect(self.rag(key) / db)
		try:
			return c.execute("select v from meta where k='full_index'").fetchone()[0]
		finally:
			c.close()

	def test_one_child_for_all_projects(self):
		"""No command per project is needed, and the child shares the index of the commands without rebuilding it."""
		for script in self.w.SCRIPTS:
			for key in ("home", "one", "two"):
				self.w.subprocess.run([sys.executable, "-I", os.path.join(self.w.HERE, script), "index", "--project", key],
				                      cwd=self.home, check=True, capture_output=True)
		full = {(k, d): self.full(k, d) for k in ("home", "one", "two") for d in ("code.sqlite", "docs.sqlite")}
		(self.tmp / "two" / "late.py").write_text("x = 1\n")
		spawned, real = [], self.w.subprocess.Popen

		def popen(cmd, **kwargs):
			"""Count the children."""
			spawned.append(cmd[3:])
			return real(cmd, **kwargs)
		with patch.object(self.w.subprocess, "Popen", popen), patch.object(self.w.subprocess, "run", side_effect=AssertionError("own command")):
			seen = []
			self.assertEqual(self.w.one_round([], lambda key, error, ms: seen.append((key, error))), "")
		self.assertEqual(spawned, [["batch", "home", "one", "two"]])
		self.assertEqual(seen, [("home", ""), ("one", ""), ("two", "")])
		self.assertEqual(self.paths("two"), {"two.py", "late.py"})
		self.assertEqual({k: self.full(*k) for k in full}, full)

	def test_child_goes_on_after_an_error(self):
		"""An index the child cannot open costs one own command; the projects after it stay with the child."""
		self.rag("home").mkdir(parents=True)
		(self.rag("home") / "code.sqlite").write_bytes(b"not a database " * 100)
		ran = []

		def run(cmd, popen=subprocess.Popen, **kwargs):
			"""Note the fallback commands."""
			if cmd[3] == "batch":
				return popen(cmd, **kwargs)
			ran.append((os.path.basename(cmd[2]), *cmd[3:]))
			return Mock(returncode=0, communicate=Mock(return_value=(None, "")))
		with patch.object(self.w.subprocess, "Popen", run):
			self.assertEqual(self.w.one_round([]), "")
		self.assertEqual(ran, [("code-search.py", "index", "--quick", "--project", "home")])
		self.assertEqual(self.paths("two"), {"two.py"})

	def test_batch_takes_only_its_own_answers(self):
		"""A line about another project is not the answer; a child that cannot start is no error."""
		import queue
		batch = self.w._Batch([], {})
		batch.child, batch.lines = SimpleNamespace(poll=lambda: None, kill=lambda: None), queue.Queue()
		for line in ("done one x", "done two y"):
			batch.lines.put(line)
		self.assertEqual(batch.next("two"), ["y"])
		with patch.object(self.w.subprocess, "Popen", side_effect=OSError("no")):
			self.assertIsNone(self.w._Batch(["one"], {}).child)

	def test_round_leaves_out_missing_folders(self):
		"""The child gets the projects whose folder is there, and the round closes it."""
		calls = []

		class Batch:
			"""Note what the round does with its child."""
			def __init__(self, keys, env):
				"""Record the watched keys."""
				calls.append(keys)

			def next(self, key):
				"""Return the list of scripts."""
				return list(self_.w.SCRIPTS)

			def close(self):
				"""Record that it was closed."""
				calls.append("closed")
		self_ = self
		shutil.rmtree(self.tmp / "two")
		with patch.object(self.w, "_Batch", Batch):
			self.w.one_round([])
		self.assertEqual(calls, [["home", "one"], "closed"])

	def test_child_goes_on_after_an_exit(self):
		"""A search command that ends the process costs that index only."""
		out = io.StringIO()
		with patch.object(self.w._KL, "spec", side_effect=SystemExit(2)), patch.dict(os.environ), redirect_stdout(out):
			self.w.cmd_batch(SimpleNamespace(keys=["one", "two"]))
		self.assertEqual(out.getvalue(), "done one\ndone two\n")

	def test_child_that_fails(self):
		"""A child that dies after one project: the others are indexed by their own quick commands."""
		stub = self.tmp / "stub"
		stub.mkdir()
		(stub / "index-watch.py").write_text("print('noise'); print('done home code-search.py doc-search.py', flush=True); raise SystemExit(3)\n")
		ran = []

		def run(cmd, popen=subprocess.Popen, **kwargs):
			"""Note the fallback commands."""
			if cmd[3] == "batch":
				return popen(cmd, **kwargs)
			self.assertEqual(kwargs["cwd"], self.w.ROOT)
			ran.append((os.path.basename(cmd[2]), *cmd[3:]))
			return Mock(returncode=0, communicate=Mock(return_value=(None, "")))
		self.w.HERE = str(stub)
		with patch.object(self.w, "_providers") as providers, patch.object(self.w.subprocess, "Popen", run):
			providers.return_value.project_registry.return_value.rows = dict.fromkeys(("home", "one"))
			providers.return_value.project_registry.return_value.folder = lambda key: str(self.tmp / key)
			self.assertEqual(self.w.one_round([]), "")
		self.assertEqual(ran, [(s, "index", "--quick", "--project", "one") for s in self.w.SCRIPTS])

	def test_hung_child_is_ended(self):
		"""A child that never answers is killed after the time limit, and a stopped round leaves no child behind."""
		stub = self.tmp / "stub"
		stub.mkdir()
		(stub / "index-watch.py").write_text("import time; time.sleep(30)\n")
		self.w.HERE = str(stub)
		self.assertEqual(self.w.BATCH_SECONDS, 600)
		with patch.object(self.w, "BATCH_SECONDS", 0):
			batch = self.w._Batch(["one"], dict(os.environ))
			self.assertEqual(batch.next("one"), [])
		batch.close()
		self.assertNotIn(batch.child.returncode, (None, 0))
		batch = self.w._Batch(["one"], dict(os.environ))
		batch.close()
		self.assertNotIn(batch.child.returncode, (None, 0))  # killed, not waited out
		self.assertIsNone(self.w._Batch(["one"], dict(os.environ, SESSION_MASTER_SEARCH_COPY=str(self.tmp))).child)


	def test_dead_child_leaves_nobody_holding_the_round(self):
		"""The round goes on while something else holds the child's pipe, and the reading pool ends with a child that dies."""
		stub = self.tmp / "stub"
		stub.mkdir()
		(stub / "index-watch.py").write_text("import subprocess, sys\nsubprocess.Popen([sys.executable, '-c', 'import time; time.sleep(45)'])\n")
		self.w.HERE = str(stub)
		batch = self.w._Batch(["one"], dict(os.environ))
		start = time.monotonic()
		self.assertEqual(batch.next("one"), [])
		batch.close()
		self.assertLess(time.monotonic() - start, 30)
		if os.name == "nt" or (os.cpu_count() or 1) < 2:
			return  # no FIFO to keep a worker busy, or no pool at all
		os.mkfifo(self.tmp / "pipe")  # its read never returns
		(self.tmp / "pool.py").write_text(
			"import os, sys, threading, time\n"
			"sys.path.insert(0, %r)\n"
			"import kit_loader\n"
			"kit_loader.install()\n"
			"from smk.search import scan_pool\n"
			"scan_pool.MIN_FILES = 1\n"
			"threading.Thread(target=scan_pool.scan, args=([%r], 100), daemon=True).start()\n"
			"time.sleep(1.5)\n"
			"os._exit(3)\n" % (str(self.home / "session-master-kit"), str(self.tmp / "pipe")))
		child = subprocess.Popen([sys.executable, "-I", str(self.tmp / "pool.py")], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
		                         start_new_session=True)
		try:
			child.communicate(timeout=100)  # ends only when no worker holds the pipes any more
			self.assertEqual(child.returncode, 3)
		finally:
			with contextlib.suppress(OSError):
				os.killpg(child.pid, signal.SIGKILL)  # this test's own group
			child.communicate()


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])
