#!/usr/bin/env python3
"""Check where a first install puts the question and task lists and the ledger, and that other projects keep theirs."""
import contextlib
import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit as tkit  # noqa: E402
sys.path.pop(0)

master = tkit.load("master", register=True)
installer = master._submod("installer")
from smk.project import config as project_config  # noqa: E402

QUESTIONS, TASKS = "docs/tasks/open-questions.md", "docs/tasks/open-tasks.md"
PLACES = {"schema": 1, "docs_first": True, "git_guard": True, "plugins": {"project_checks": dict.fromkeys(("links", "loose_files", "large_files", "line_ends", "rule_checks", "demo_install"), True)},
          "tooling": {"questions_file": QUESTIONS, "tasks_file": TASKS},
          "protected_files": ["docs/handover.md", QUESTIONS, TASKS, "docs/tasks/ledger.jsonl"],
          "doc_search": {"exclude": ["docs/agent-status/", QUESTIONS, TASKS]}}


class Seed(unittest.TestCase):
	"""What is saved in the configuration file."""

	def setUp(self):
		"""An empty project folder with a kit folder."""
		self.root = Path(tkit.temp_project().proj).resolve()
		self.dest = self.root / "session-master-kit"
		self.dest.mkdir(exist_ok=True)
		self.path = self.dest / "session-master-config.json"
		if self.path.exists():
			self.path.unlink()

	def seed(self, dry=False):
		"""Run the step and return what it said."""
		out = io.StringIO()
		with contextlib.redirect_stdout(out):
			installer._seed_list_places(installer._project_upgrade(str(self.root), str(self.dest)), dry=dry)
		return out.getvalue()

	def test_state_folder_of_the_target(self):
		"""The install looks for the programs of the project in its own state folder, also when the caller has another one."""
		from smk.project import folders
		root, dest = str(self.root), str(self.dest)
		with mock.patch.dict(os.environ, SESSION_MASTER_DIR=str(self.root / "of-the-caller")):
			states = installer._target_states(root, dest)
			self.assertEqual(states[0], folders.state_dir(root, {}, use_environment=False))
			self.path.write_text('{"state_dir": "own"}')
			self.assertEqual(installer._target_states(root, dest)[0], str(self.root / "own"))
		self.assertNotIn(str(self.root / "of-the-caller"), states)

	def test_new_project(self):
		"""A project without anything gets the three settings."""
		self.assertIn("below docs/tasks/ (saved in", self.seed())
		self.assertEqual(project_config.json5_loads(self.path.read_text()), PLACES)

	def test_project_with_a_configuration(self):
		"""Any configuration file in a place that is read, empty or broken too, is the project's own and nothing is added."""
		host = self.root / installer.M.P.default_project_dir()
		host.mkdir(exist_ok=True)
		for folder in (self.dest, host):
			for name in project_config.CONFIG_NAMES:
				for text in ("{}", '{"tooling": {'):
					with self.subTest(folder=folder.name, name=name, text=text):
						(folder / name).write_text(text)
						self.assertEqual(self.seed(), "")
						self.assertEqual({p.name: p.read_text() for p in folder.iterdir() if p.name in project_config.CONFIG_NAMES}, {name: text})
						(folder / name).unlink()

	@unittest.skipIf(os.name == "nt", "a symbolic link needs a permission on Windows")
	def test_project_with_a_linked_configuration_that_is_gone(self):
		"""A configuration file that cannot be read, such as a link to a missing file, counts too."""
		(self.dest / project_config.CONFIG_NAMES[0]).symlink_to("missing")
		self.assertEqual(self.seed(), "")

	def test_project_with_records(self):
		"""Lists, ledger, history, archive, an older install, records to convert or a ledger database: the built-in places stay."""
		import hashlib
		project = installer._project_upgrade(str(self.root), str(self.dest))
		places = [self.root / "docs" / name for name in ("open-questions.md", "open-tasks.md", "ledger.jsonl", "ledger.jsonl.history",
		                                                 "model-quality.jsonl", "archive/ledger-0001.jsonl")]
		places += [self.root / "tools/session-master", project.state / "token-ledger.jsonl", project.db_path]
		places.append(self.root / ".smk/db" / (hashlib.sha256(os.fsencode(str(self.root / "docs/ledger.jsonl"))).hexdigest()[:16] + ".sqlite"))
		for path in places:
			with self.subTest(path=path.name):
				path.parent.mkdir(parents=True, exist_ok=True)
				path.write_text("")
				self.assertEqual(self.seed(), "")
				self.assertFalse(self.path.exists())
				path.unlink()

	def test_ledger_database(self):
		"""The database of this project's ledger counts, in the state folder and in the one of the environment; another one does not."""
		import hashlib
		name = hashlib.sha256(os.fsencode(str(self.root / "docs/ledger.jsonl"))).hexdigest()[:16] + ".sqlite"
		moved = self.root.parent / "moved"
		for state in (installer._project_upgrade(str(self.root), str(self.dest)).state, moved):
			with self.subTest(state=state.name), mock.patch.dict(os.environ, {"SESSION_MASTER_DIR": str(moved)}):
				(state / "ledger-store").mkdir(parents=True, exist_ok=True)
				(state / "ledger-store" / name).write_text("")
				self.assertEqual(self.seed(), "")
				(state / "ledger-store" / name).rename(state / "ledger-store" / "0123456789abcdef.sqlite")
				self.assertIn("Lists: would put", self.seed(dry=True))

	def database(self, state, ledger):
		"""A ledger database in the state folder STATE that names the ledger LEDGER, under a name no spelling gives."""
		import sqlite3
		from contextlib import closing
		(state / "ledger-store").mkdir(parents=True, exist_ok=True)
		path = state / "ledger-store" / "0123456789abcdef.sqlite"
		with closing(sqlite3.connect(path)) as con, con:
			con.execute("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT NOT NULL)")
			con.execute("INSERT INTO meta VALUES('ledger', ?)", (json.dumps(str(ledger)),))
		return path

	def test_database_that_names_this_ledger(self):
		"""Whatever its name, also in the state folder of the environment; one of another project or an unreadable one does not count."""
		moved = self.root.parent / "moved"
		with mock.patch.dict(os.environ, {"SESSION_MASTER_DIR": str(moved)}):
			path = self.database(moved, self.root / "docs/ledger.jsonl")
			self.assertEqual(self.seed(), "")
			path.unlink()
			path = self.database(moved, self.root.parent / "other/docs/ledger.jsonl")
			self.assertIn("Lists: would put", self.seed(dry=True))
			path.write_text("no database")
			self.assertIn("Lists: would put", self.seed(dry=True))

	def found_below(self, state_root, folder):
		"""A database of this ledger in the state folder FOLDER below the state root STATE_ROOT stops the seeding."""
		top = self.root.parent / state_root
		with mock.patch.dict(os.environ, {"SESSION_MASTER_STATE_ROOT": str(top)}):
			self.database(top / folder, self.root / "docs/ledger.jsonl")
			self.assertEqual(self.seed(), "")

	def test_database_in_a_state_folder_with_a_dot_name(self):
		"""A project such as `.app` has a state folder of that name."""
		self.found_below("states", ".app")

	def test_database_below_a_state_root_with_brackets(self):
		"""The path of the state root is not a pattern."""
		self.found_below("states[1]", "app")

	def test_no_state_root_yet(self):
		"""On a machine without state folders a new project is seeded."""
		with mock.patch.dict(os.environ, {"SESSION_MASTER_STATE_ROOT": str(self.root.parent / "none")}):
			self.assertIn("Lists: would put", self.seed(dry=True))

	def test_database_with_a_value_that_is_no_json(self):
		"""It cannot be read, so it does not count."""
		import sqlite3
		from contextlib import closing
		moved = self.root.parent / "moved"
		with mock.patch.dict(os.environ, {"SESSION_MASTER_DIR": str(moved)}):
			path = self.database(moved, "x")
			with closing(sqlite3.connect(path)) as con, con:
				con.execute("UPDATE meta SET v='{'")
			self.assertIn("Lists: would put", self.seed(dry=True))

	def test_dry_run(self):
		"""A preview says it and writes nothing."""
		self.assertIn("Lists: would put", self.seed(dry=True))
		self.assertFalse(self.path.exists())

	def test_file_cannot_be_written(self):
		"""The failure is named; the install goes on."""
		with mock.patch.object(installer, "_atomic_write", side_effect=RuntimeError("read only")):
			self.assertIn("Lists: kept in docs/ (RuntimeError: read only)", self.seed())


class Install(unittest.TestCase):
	"""The step inside a real install."""

	def setUp(self):
		"""A home of its own, so that no state of this machine is used."""
		base = tkit.temp_project()
		self.root = Path(base.proj).resolve() / "new"
		self.root.mkdir()
		env = {k: v for k, v in base.env.items() if k not in ("SESSION_MASTER_DIR", "SESSION_MASTER_PROJECT_DIR", "CLAUDE_MASTER_DIR")}
		env["SESSION_MASTER_STATE_ROOT"] = str(self.root.parent / "states")
		self.env = env

	def install(self, *args):
		"""Run `install` of this checkout's kit into the project."""
		rc, out, err = tkit.run_script(tkit.kit_path("master.py"), "install", str(self.root), *args, env=self.env, cwd=str(self.root))
		self.assertEqual(rc, 0, err)
		return out

	def run_installed(self, *args):
		"""Run master.py of the installed kit."""
		rc, _, err = tkit.run_script(str(self.root / "session-master-kit" / "master.py"), *args, env=self.env, cwd=str(self.root))
		self.assertEqual(rc, 0, err)

	def test_first_install_and_again(self):
		"""The preview writes nothing; the first install names docs/tasks/, a task goes there; a later install does not save it again."""
		self.assertIn("Lists: would put", self.install("--dry-run", "--no-self-test"))
		self.assertFalse((self.root / "session-master-kit").exists())
		self.assertIn("Lists: the question and task lists are below docs/tasks/", self.install("--no-self-test"))
		self.run_installed("t-add", "--title", "x", "do x")
		self.assertTrue((self.root / TASKS).is_file())
		self.assertTrue((self.root / "docs/tasks/ledger.jsonl").is_file())
		self.assertFalse((self.root / "docs/open-tasks.md").exists())
		self.assertFalse((self.root / "docs/ledger.jsonl").exists())
		config = self.root / "session-master-kit" / "session-master-config.json"
		config.unlink()	# as a project installed before this setting: installed, no settings
		with open(self.root / "session-master-kit" / "kit_cli.py", "a", encoding="utf-8") as f:
			f.write("# older\n")	# so that the next install is an upgrade
		self.assertNotIn("Lists:", self.install("--no-self-test"))
		self.assertNotIn("Lists:", self.install("--dry-run", "--no-self-test"))
		self.assertFalse(config.exists())

	def test_icon_and_lists(self):
		"""The project's icon is saved in the same file."""
		(self.root / "favicon.ico").write_bytes(b"\x00\x00\x01\x00\x01\x00\x20\x20" + b"\x00" * 14)
		self.install("--no-self-test")
		saved = project_config.json5_loads((self.root / "session-master-kit" / "session-master-config.json").read_text())
		self.assertEqual(saved, dict(PLACES, dashboard={"favicon": "favicon.ico"}))

	def test_records_without_ledger_file(self):
		"""A project whose kit folder, ledger and lists are gone still has its database in .smk/db: nothing is moved."""
		import hashlib
		import shutil
		self.install("--no-self-test")
		(self.root / "session-master-kit" / "session-master-config.json").unlink()
		self.run_installed("t-add", "--title", "old", "old task")
		name = hashlib.sha256(os.fsencode(str(self.root / "docs/ledger.jsonl"))).hexdigest()[:16] + ".sqlite"
		self.assertTrue((self.root / ".smk/db" / name).is_file())
		shutil.rmtree(self.root / "session-master-kit")
		shutil.rmtree(self.root / "docs")
		self.assertNotIn("Lists:", self.install("--no-self-test"))

	def test_database_of_another_project_is_left_as_it_is(self):
		"""An install and its preview only read it: same bytes, same journal mode (WAL here: a writer of the kit would change it), no file beside
		it, also none that a plain read-only connection makes."""
		import sqlite3
		from contextlib import closing
		store = self.root.parent / "states" / "other" / "ledger-store"
		store.mkdir(parents=True)
		path = store / "0123456789abcdef.sqlite"
		with closing(sqlite3.connect(path)) as con:
			con.execute("PRAGMA journal_mode=WAL")
			with con:
				con.execute("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT NOT NULL)")
				con.execute("INSERT INTO meta VALUES('ledger', ?)", (json.dumps(str(self.root.parent / "other/docs/ledger.jsonl")),))
		before = path.read_bytes()
		for args in (("--dry-run",), ()):
			self.assertIn("Lists:", self.install("--no-self-test", *args))
			self.assertEqual(path.read_bytes(), before)
			self.assertEqual(os.listdir(store), [path.name])
		with closing(sqlite3.connect(path)) as con:
			self.assertEqual(con.execute("PRAGMA journal_mode").fetchone(), ("wal",))

	def test_database_of_another_project_with_a_hot_journal(self):
		"""Its writer was killed inside a transaction: an install and its preview do not roll the journal back."""
		import subprocess
		import sys
		store = self.root.parent / "states" / "other" / "ledger-store"
		store.mkdir(parents=True)
		path = store / "0123456789abcdef.sqlite"
		journal = Path(str(path) + "-journal")
		writer = """
import json, os, sqlite3, sys
c = sqlite3.connect(sys.argv[1], isolation_level=None)
c.execute("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT NOT NULL)")
c.execute("INSERT INTO meta VALUES('ledger', ?)", (json.dumps(sys.argv[2]),))
c.execute("CREATE TABLE t(x)")
c.executemany("INSERT INTO t VALUES(?)", [("a" * 900,)] * 200)
c.execute("PRAGMA cache_size=1")
c.execute("BEGIN IMMEDIATE")
c.execute("UPDATE t SET x = x || 'b'")
os._exit(0)
"""
		subprocess.run([sys.executable, "-I", "-c", writer, str(path), str(self.root.parent / "other/docs/ledger.jsonl")], check=True)
		before = path.read_bytes(), journal.read_bytes()
		for args in (("--dry-run",), ()):
			self.assertIn("Lists:", self.install("--no-self-test", *args))
			self.assertTrue(journal.exists())
			self.assertEqual((path.read_bytes(), journal.read_bytes()), before)

	def removed_then_installed_as(self, usual, other):
		"""The output of an install spelled OTHER, after records made as USUAL and the removal of the kit folder and the lists."""
		import shutil
		self.root = usual
		self.install("--no-self-test")
		(usual / "session-master-kit" / "session-master-config.json").unlink()
		self.run_installed("t-add", "--title", "old", "old task")
		shutil.rmtree(usual / "session-master-kit")
		shutil.rmtree(usual / "docs")
		self.root = other
		return self.install("--no-self-test")

	def linked(self, name):
		"""Records made under the usual path are found by an install through a link called NAME."""
		link = self.root.parent / "links" / name
		link.parent.mkdir()
		link.symlink_to(self.root)
		self.assertNotIn("Lists:", self.removed_then_installed_as(self.root, link))

	@unittest.skipIf(os.name == "nt", "a symbolic link needs a permission on Windows")
	def test_records_found_through_a_link(self):
		"""A link to the project is the same project."""
		self.linked(self.root.name)

	@unittest.skipIf(os.name == "nt", "a symbolic link needs a permission on Windows")
	def test_records_found_through_a_link_of_another_name(self):
		"""Such a link has a state folder of another name."""
		self.linked("elsewhere")

	def test_records_found_in_other_letter_case(self):
		"""Where the file system ignores letter case, that spelling is the same project too."""
		other = self.root.parent / self.root.name.upper()
		if not other.exists():
			self.skipTest("letter case matters on this file system")
		self.assertNotIn("Lists:", self.removed_then_installed_as(self.root, other))

	def test_first_install_with_a_ledger_to_convert(self):
		"""Records that the install converts into a ledger are an existing project's."""
		(self.root / "docs").mkdir()
		(self.root / "docs" / "model-quality.jsonl").write_text(json.dumps({"task_id": 1, "ts": "2026-01-01T00:00:00+00:00", "model": "m"}) + "\n")
		self.assertNotIn("Lists:", self.install("--dry-run", "--no-self-test"))
		self.assertNotIn("Lists:", self.install("--no-self-test"))
		self.assertTrue((self.root / "docs" / "ledger.jsonl").is_file())


if __name__ == "__main__":
	unittest.main(verbosity=2)
