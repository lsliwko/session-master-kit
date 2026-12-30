"""Conversion and installer recovery fixtures. Every input lives in a private project."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit as tkit  # noqa: E402
sys.path.pop(0)

master = tkit.load("master", register=True)
installer = master._submod("installer")
master._submod("ledger")
from smk.install.ledger_upgrade import Upgrade  # noqa: E402
from smk.ledger import records, revisions  # noqa: E402
from smk.base.errors import KitError  # noqa: E402


def rows(path, *items):
	"""Write fixtures as newline-delimited JSON records."""
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text("".join(json.dumps(v) + "\n" for v in items), encoding="utf-8")


class LedgerUpgrade(unittest.TestCase):
	"""Exercise legacy ledger migration, plugin upgrades and installation recovery."""
	def setUp(self):
		"""Create a temporary project and seed legacy task and question records."""
		self.project = tkit.temp_project()
		self.root = Path(self.project.proj)
		self.dest = self.root / tkit.KIT_FOLDER
		self.state = self.root / "private"
		patch = mock.patch.dict(os.environ, self.project.env, clear=True)
		patch.start()
		self.addCleanup(patch.stop)
		self.config = {"state_dir": "private", "tooling": {"ledger_file": "history/main.jsonl"}}
		rows(self.dest / "session-master-config.json", self.config)
		self.upgrade = Upgrade(self.root, self.dest, self.config, self.state)
		self.path = self.upgrade.path
		self.question = dict(kind="q", id=4, event="add", title="Choose", text="A or B?", pictures=["drawing"])
		self.task = dict(kind="t", id=8, event="add", title="Wait for a choice", on=["Q4"])
		rows(self.path, self.task, self.question)

	def convert(self):
		"""Acquire the upgrade lock, apply migration and return the converted state."""
		with contextlib.ExitStack() as stack:
			self.upgrade.lock(stack)
			self.upgrade.apply()
		return revisions.load(self.path)

	def test_lists_of_every_project(self):
		"""With the project copies on, each entry goes to the list of its project. A file that is not the kit's and a missing project stop
		nothing, and a failed install puts every list back."""
		extra = self.root.parent / "extra"
		tasks, questions = extra / "docs/tasks/open-tasks.md", extra / "docs/tasks/open-questions.md"
		tasks.parent.mkdir(parents=True)
		questions.write_text("own notes")
		self.config.update(projects={"extra": {"folder": "../extra"}, "gone": {"folder": "../gone"}})
		self.config["tooling"]["project_history"] = True
		rows(self.dest / "session-master-config.json", self.config)
		rows(self.path, dict(self.task, on=[], project_id="extra"), dict(self.question, project_id="extra"),
		     dict(kind="t", id=9, event="add", title="At home"), dict(kind="t", id=10, event="add", title="Far away", project_id="gone"))
		before = self.path.read_bytes()
		from smk.ledger import views
		former = views.T_HEAD + "\n## Open\n\n### T90 | of another kit\n\n## Done\n\n"
		err = io.StringIO()	# one warning for the file that stays, over all rounds of this process
		for old in (None, former):
			if old:
				tasks.write_text(old)
			with contextlib.ExitStack() as stack, contextlib.redirect_stderr(err):
				self.upgrade.lock(stack)
				self.upgrade.apply()
				self.assertIn("### T8 ", tasks.read_text())
				self.upgrade.restore()
			self.assertEqual(tasks.read_text() if tasks.exists() else None, old)
			self.assertEqual((self.path.read_bytes(), self.upgrade.tasks.exists()), (before, False))
		with contextlib.redirect_stderr(err):
			self.convert()
		home = self.upgrade.tasks.read_text()
		self.assertIn("### T9 ", home)
		self.assertNotIn("### T8 ", home)
		self.assertNotIn("### T9 ", tasks.read_text())
		self.assertNotIn("### Q4 ", self.upgrade.questions.read_text())
		self.assertEqual(questions.read_text(), "own notes")
		self.assertEqual(err.getvalue().count(os.path.realpath(questions)), 1)
		self.assertFalse((self.root.parent / "gone").exists())
		self.assertEqual((self.state / "hand-edits/extra-open-tasks.md.hand-edit.bak").read_text(), former)
		hashes = json.loads(self.upgrade.hashes.read_text())
		self.assertEqual(hashes[os.path.realpath(tasks)], hashlib.sha256(tasks.read_bytes()).hexdigest())

	def with_lists(self, **config):
		"""Give the home and the project "extra" one entry of each kind and "extra" lists with the kit's head; returns its two lists."""
		from smk.ledger import views
		self.config.update(projects={"extra": {"folder": "../extra"}}, **config)
		self.config["tooling"]["project_history"] = True
		rows(self.dest / "session-master-config.json", self.config)
		rows(self.path, dict(self.task, on=[], project_id="extra"), dict(self.question, project_id="extra"), dict(kind="t", id=9, event="add", title="At home"),
		     dict(kind="q", id=5, event="add", title="At home", text="x"), dict(kind="q", id=6, event="ask", title="why so", text="why so?", project_id="extra"))
		lists = [self.root.parent / "extra/docs/tasks" / name for name in ("open-tasks.md", "open-questions.md")]
		lists[0].parent.mkdir(parents=True)
		for path, head in zip(lists, (views.T_HEAD, views.Q_HEAD)):
			path.write_text(head + "\n## Open\n\n")
		return lists

	def failing(self, name, *paths):
		"""Make the function NAME (read, write) of the files PATHS fail."""
		from smk.install import ledger_upgrade
		from smk.ledger import store
		names = {os.path.realpath(path) for path in paths}

		def refuse(old):
			"""OLD, with an error for these files."""
			def call(path, *args, **kw):
				if os.path.realpath(path) in names:
					raise PermissionError("no access to " + str(path))
				return old(path, *args, **kw)
			return call
		stack = contextlib.ExitStack()
		for owner, attribute in ((store, "_open_read"), (Path, "read_bytes")) if name == "read" else ((ledger_upgrade.state_files, "write_file"),):
			stack.enter_context(mock.patch.object(owner, attribute, refuse(getattr(owner, attribute))))
		return stack

	def test_restore_with_files_that_fail(self):
		"""restore() only warns about a list of another project that it cannot write, and leaves an unchanged one alone. An error for a file
		of the home is raised, and the recovery copies stay."""
		from smk.ledger import views
		tasks, questions = self.with_lists()
		before = self.path.read_bytes()
		out = io.StringIO()
		with contextlib.ExitStack() as stack, contextlib.redirect_stdout(out):
			self.upgrade.lock(stack)
			self.upgrade.apply()
			with self.failing("write", self.path), self.assertRaises(PermissionError):
				self.upgrade.restore()
			self.assertTrue((self.upgrade.recovery / "ready").exists())
			with self.failing("write", tasks):
				self.upgrade.restore()
			self.assertEqual((self.path.read_bytes(), "### T8 " in tasks.read_text(), "### Q4 " in questions.read_text()), (before, True, False))
			self.assertEqual([str(tasks) in line for line in out.getvalue().splitlines() if "was not restored" in line], [True])
			with mock.patch.object(views, "_write_added"):
				self.upgrade.apply()
			with self.failing("write", tasks, questions):
				self.upgrade.restore()
		self.assertEqual(out.getvalue().count("was not restored"), 1)

	def test_a_list_that_is_gone_comes_back(self):
		"""restore() writes a list of another project that was removed after the upgrade; only a project folder that is away gets a warning."""
		tasks, questions = self.with_lists()
		former, out = tasks.read_bytes(), io.StringIO()
		with contextlib.ExitStack() as stack, contextlib.redirect_stdout(out):
			self.upgrade.lock(stack)
			self.upgrade.apply()
			tasks.unlink()
			self.upgrade.restore()
		self.assertEqual(tasks.read_bytes(), former)
		self.assertNotIn("was not restored", out.getvalue())
		with contextlib.ExitStack() as stack, contextlib.redirect_stdout(out):
			self.upgrade.lock(stack)
			self.upgrade.apply()
			tasks.parent.rename(tasks.parent.parent / "away")
			self.upgrade.restore()
		self.assertIn("%s was not restored" % tasks, out.getvalue())
		self.assertFalse(tasks.parent.exists())

	def test_lists_that_cannot_be_used(self):
		"""A list of another project that cannot be read, or that is a link out of it, gets a warning; the conversion succeeds. A link
		without a target survives also a failed install."""
		tasks, questions = self.with_lists()
		before, err = self.path.read_bytes(), io.StringIO()
		with contextlib.redirect_stderr(err), contextlib.ExitStack() as stack:
			self.upgrade.lock(stack)
			with self.failing("read", tasks):
				self.upgrade.apply()
			self.upgrade.restore()
			self.assertEqual(err.getvalue().count("WARNING: Project lists: extra"), 1)
			self.assertNotIn("### T8 ", tasks.read_text())
			if os.name != "nt":
				tasks.unlink()
				tasks.symlink_to("../missing.md")
				self.upgrade.apply()
				self.upgrade.restore()
				self.assertTrue(tasks.is_symlink())
				self.assertEqual(self.path.read_bytes(), before)
				tasks.unlink()
				tasks.symlink_to(self.root.parent / "outside.md")
			self.upgrade.apply()
		self.assertIn("### T9 ", self.upgrade.tasks.read_text())
		self.assertFalse((self.root.parent / "outside.md").exists())

	def test_author_question(self):
		"""A question the author asked in another project stands in the list of that project only."""
		_, questions = self.with_lists()
		self.convert()
		self.assertIn("why so?", questions.read_text())
		self.assertNotIn("why so?", self.upgrade.questions.read_text())

	def test_first_ledger(self):
		"""When only Markdown exists and every project has its own lists, the copy of the old list goes to the state folder."""
		self.with_lists()
		self.path.unlink()
		former = "# T\n\n## Open\n\n### T3 | old\n- Added: 2026-01-01\n- Source: x\n- Task: y\n- Status: open\n\n## Done\n\n"
		self.upgrade.tasks.parent.mkdir(parents=True, exist_ok=True)
		self.upgrade.tasks.write_text(former)
		self.convert()
		self.assertEqual(list(self.root.rglob("*.pre-ledger.bak")) + list(self.upgrade.tasks.parent.glob("*.bak")), [])
		self.assertEqual((self.state / "hand-edits/home-open-tasks.md.hand-edit.bak").read_text(), former)

	def test_lost_ledger(self):
		"""While a project has a history copy, or a list with entries, of a ledger that is missing, the installer stops before it writes
		anything, with and without the hashes of the lists."""
		tasks = self.with_lists()[0]
		self.convert()
		self.path.unlink()
		copy = tasks.parent / "history/history-0001.jsonl"
		tkit.write(str(copy), "{}\n")
		for lost, text in ((None, "ledger-copies --restore"), (self.upgrade.hashes, "ledger-copies --restore"), (copy, "Put the ledger back from a backup")):
			if lost:
				lost.unlink()
			before = {p: p.read_bytes() for folder in (self.root, tasks.parent) for p in folder.rglob("*") if p.is_file() and p.suffix != ".flock"}
			with mock.patch.object(installer, "_copy_kit"), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
				self.assertEqual(installer._install_checked(str(self.root), str(self.dest), False, False, io.StringIO()), 1)
			self.assertIn(text, err.getvalue())
			self.assertEqual({p: p.read_bytes() for folder in (self.root, tasks.parent) for p in folder.rglob("*") if p.is_file() and p.suffix != ".flock"}, before)

	def test_home_place_that_cannot_be_read(self):
		"""A folder, or a file that cannot be read, where "folders" moves a list of the home gets one warning, and the ledger is made. The
		list at the usual place, from which it is made, is named as a former one."""
		from smk.ledger import views
		self.with_lists(folders={"tasks": "docs/plan"})
		self.path.unlink()
		tkit.write(str(self.upgrade.tasks), views.T_HEAD + "\n## Open\n\n### T3 | old\n- Added: 2026-01-01\n- Source: x\n- Task: y\n- Status: open\n\n## Done\n\n")
		tasks, questions = (self.root / "docs/plan" / name for name in ("open-tasks.md", "open-questions.md"))
		tasks.mkdir(parents=True)
		questions.write_text("own")
		with self.failing("read", questions), contextlib.redirect_stderr(io.StringIO()) as err:
			self.assertIn("T3", self.convert().values)
		self.assertEqual([err.getvalue().count(str(path) + text) for path, text in ((tasks, " is not"), (questions, " is not"), (self.upgrade.tasks, " is a former"))], [1, 1, 1], err.getvalue())
		self.assertEqual((tasks.is_dir(), questions.read_text()), (True, "own"))

	def test_old_hashes(self):
		"""With the setting off the hash file holds the two lists only, and a list without a known hash gets no copy."""
		self.upgrade.tasks.parent.mkdir(parents=True, exist_ok=True)
		self.upgrade.tasks.write_text("other\n")
		self.upgrade.hashes.parent.mkdir(parents=True, exist_ok=True)
		self.upgrade.hashes.write_text(json.dumps({"/old/open-tasks.md": "1"}))
		self.convert()
		self.assertEqual(set(json.loads(self.upgrade.hashes.read_text())), {str(self.upgrade.tasks), str(self.upgrade.questions)})
		self.assertEqual(list(self.root.rglob("*.bak")), [])

	def known_as_written(self, *paths):
		"""Record the present content of the lists PATHS as last written by this home."""
		self.upgrade.hashes.parent.mkdir(parents=True, exist_ok=True)
		self.upgrade.hashes.write_text(json.dumps({name: hashlib.sha256(path.read_bytes()).hexdigest()
		                                           for path in paths for name in (str(path), os.path.realpath(path))}))

	def test_lists_of_two_projects(self):
		"""Every added project gets its lists, and the home keeps its closed entries."""
		self.config.update(projects={"extra": {"folder": "../extra"}, "more": {"folder": "../more"}})
		self.config["tooling"]["project_history"] = True
		rows(self.dest / "session-master-config.json", self.config)
		for name in ("extra", "more"):
			(self.root.parent / name).mkdir()
		rows(self.path, dict(self.task, on=[], project_id="extra"), dict(kind="t", id=9, event="add", title="At home"),
		     dict(kind="t", id=9, event="done", note="ok"), dict(kind="t", id=10, event="add", title="In more", project_id="more"))
		self.convert()
		self.assertIn("### T10 ", (self.root.parent / "more/docs/tasks/open-tasks.md").read_text())
		self.assertIn("### T9 ", self.upgrade.tasks.read_text().split("## Done")[1])

	def test_list_known_by_its_hash_comes_back(self):
		"""A list without the head that is the one last written belongs to the kit: a failed install brings it back."""
		tasks = self.with_lists()[0]
		tasks.write_text("# Former head\n")
		self.known_as_written(tasks)
		with contextlib.ExitStack() as stack:
			self.upgrade.lock(stack)
			self.upgrade.apply()
			self.upgrade.restore()
		self.assertEqual(tasks.read_text(), "# Former head\n")

	def test_moved_home_list_known_by_its_hash(self):
		"""A moved list of the home without the head that is the one last written is written again."""
		tasks = self.root / "docs/tasks/open-tasks.md"
		tasks.parent.mkdir(parents=True)
		tasks.write_text("# Former head\n")
		self.config["folders"] = {"tasks": "docs/tasks"}
		self.config["tooling"]["project_history"] = True
		rows(self.dest / "session-master-config.json", self.config)
		self.known_as_written(tasks)
		self.convert()
		self.assertIn("### T8 ", tasks.read_text())
		self.assertEqual(json.loads(self.upgrade.hashes.read_text())[str(tasks)], hashlib.sha256(tasks.read_bytes()).hexdigest())	# the new hash wins

	def test_damaged_recovery_copy_of_a_project_list(self):
		"""A recovery copy of another project's list that does not fit its checksum stops the restore."""
		tasks = self.with_lists()[0]
		former = tasks.read_bytes()
		with contextlib.ExitStack() as stack:
			self.upgrade.lock(stack)
			self.upgrade.apply()
			copies = [p for p in self.upgrade.recovery.iterdir() if p.name != "ready" and p.read_bytes() == former]
			self.assertEqual(len(copies), 1)
			copies[0].write_bytes(b"damaged")
			with self.assertRaises(KitError):
				self.upgrade.restore()

	def test_moved_home_list(self):
		"""The home's "folders" setting names the place of its lists. A list of the kit there that this home did not write is kept in the
		state folder, and a failed install brings it back. A file that is not the kit's stays and is named."""
		from smk.ledger import views
		tasks, questions = (self.root / "docs/tasks" / name for name in ("open-tasks.md", "open-questions.md"))
		tasks.parent.mkdir(parents=True)
		former = views.T_HEAD + "\n## Open\n\n### T90 | mine\n"
		tasks.write_text(former)
		self.config["folders"] = {"tasks": "docs/tasks"}
		self.config["tooling"]["project_history"] = True
		rows(self.dest / "session-master-config.json", self.config)
		with contextlib.ExitStack() as stack:
			self.upgrade.lock(stack)
			self.upgrade.apply()
			self.assertIn("### T8 ", tasks.read_text())
			self.upgrade.restore()
		self.assertEqual((tasks.read_text(), questions.exists()), (former, False))
		before, own = self.path.read_bytes(), "# My plan\n\n## Open\n\n- buy the parts\n"
		self.convert()
		self.assertIn("### T8 ", tasks.read_text())
		self.assertIn("### Q4 ", questions.read_text())
		self.assertEqual((self.state / "hand-edits/home-open-tasks.md.hand-edit.bak").read_text(), former)
		self.assertEqual([p.name for p in tasks.parent.glob("*.bak")], [])
		self.assertFalse(self.upgrade.tasks.exists())
		self.path.write_bytes(before)
		self.upgrade.hashes.unlink()
		self.convert()	# lists that do not change need no copy
		self.assertEqual(len(list((self.state / "hand-edits").iterdir())), 1)
		self.path.write_bytes(before)
		tasks.write_text(own)
		with contextlib.redirect_stderr(io.StringIO()) as err:
			self.convert()
		self.assertEqual((tasks.read_text(), err.getvalue().count(str(tasks))), (own, 1), err.getvalue())
		self.assertNotIn(str(tasks), json.loads(self.upgrade.hashes.read_text()))
		self.assertEqual(len(list((self.state / "hand-edits").iterdir())), 1)

	def test_install_preview(self):
		"""Detect an actual legacy ledger without changing the project or assuming a version range."""
		def preview():
			"""Exercise the same preview used by setup and install."""
			with contextlib.redirect_stdout(io.StringIO()) as out, mock.patch.object(installer, "running_processes"):
				self.assertEqual(installer.install_kit(str(self.root), dry=True), 0)
			return out.getvalue()

		db = self.progress_db()
		before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
		text = preview()
		self.assertIn("would convert legacy data to version 2 in " + str(self.path), text)
		self.assertIn("would check " + str(db), text)
		self.assertNotIn(".gitignore", text)
		self.assertEqual({p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}, before)
		self.convert()
		text = preview()
		self.assertNotIn("would convert", text)
		self.assertIn("would check " + str(db), text)
		self.assertEqual(db.read_bytes(), before[db])
		self.path.write_bytes(b"")
		self.assertNotIn("would convert", preview())
		self.path.unlink()
		self.assertIn("would import available legacy records", preview())
		rows(self.path.parent / "archive" / "ledger-2001-01.jsonl", self.task)
		self.assertIn("would convert", preview())
		rows(Path(str(self.path) + ".history") / "part.jsonl", {"v": 2})
		self.assertNotIn("would convert", preview())

	def test_history(self):
		"""Verify migration preserves archived history, question turns, waits, receipts and ID counters."""
		rows(self.path.parent / "archive" / "ledger-2001-01.jsonl",
		     dict(kind="t", id=1, event="add", title="Older"), dict(kind="t", id=1, event="done", text="Result"))
		rows(self.path, dict(kind="q", id=40, event="watermark", max_id=40), self.task, self.question,
		     dict(kind="q", id=4, event="answer", text="Older answer"),
		     dict(kind="q", id=4, event="reopen", text="Try again"),
		     dict(kind="q", id=4, event="answer", text="A", answer_id="first", decision="yes"),
		     dict(kind="q", id=4, event="handled", answer_id="first", by="owner"),
		     dict(kind="q", id=4, event="reopen", text="Last choice"),
		     dict(kind="q", id=4, event="answer", text="B", answer_id="second"),
		     dict(kind="agent_message", id=2, event="send", job="solve", text="Ready"),
		     dict(kind="agent_message", id=2, event="forwarded"))
		state = self.convert()
		self.assertEqual(state.next_ids, {"T": 9, "Q": 41, "M": 3})
		self.assertFalse(state.values["Q4/2"]["tracked"])
		self.assertIn("Q4/4/handled", state.values)
		self.assertNotIn("Q4/6/handled", state.values)
		self.assertEqual(state.values["T8"]["after"], ["Q4"])
		self.assertEqual(state.values["M2/receipt"]["delivery"], "forwarded")
		self.assertNotIn("outcome", state.values[state.values["T1"]["completion"]])
		self.assertIn("archive/T1", state.values)
		self.assertNotIn("Older", self.upgrade.tasks.read_text(encoding="utf-8"))
		self.assertIn("Last choice", self.upgrade.questions.read_text(encoding="utf-8"))
		self.assertFalse(self.upgrade.needed())
		first = self.path.read_bytes()
		self.upgrade.restore()
		self.convert()
		self.assertEqual(first, self.path.read_bytes())

	def test_split_and_accounting(self):
		"""Verify migration preserves usage shares, corrections and verdicts while omitting private evidence."""
		split = dict(kind="t", event="tokens", run_id="x", agent="job", total=101, split=2)
		legacy = dict(kind="t", id=8, event="tokens", tokens=7, agent="job")
		rows(self.path, self.task, dict(kind="t", id=9, event="add", title="Another"),
		     dict(split, id=8, tokens=49), dict(split, id=9, tokens=52), legacy, legacy,
		     dict(kind="t", id=9, event="tokens", tokens=-1, correction=True, note="adjust"))
		rows(self.state / "token-ledger.jsonl",
		     dict(run_id="x", tasks=[8, 9], agent="job", kind="code", time="then", tokens=101, transcript="private", pid=55),
		     dict(agent="job", time="then", tokens=7, tasks=[8]),
		     dict(agent="job", time="later", event="verdict", feedback={"result": "done"}))
		state = self.convert()
		self.assertEqual(state.values["R:x/usage"]["shares"][0]["tokens"], 49)
		self.assertNotIn("seconds", state.values["R:x/usage"])
		self.assertEqual(state.values["R:unlinked-2"]["result"], "done")
		self.assertEqual(state.values["R:x"]["agent_kind"], "code")
		self.assertNotIn("kind", state.values["R:x"])
		self.assertEqual(dict(records.run_rows(state))["R:x"]["kind"], "code")
		self.assertNotIn("transcript", state.values["R:x"])
		self.assertNotIn("pid", state.values["R:x"])
		self.assertEqual(sum(e["tokens"] for e in records.facts(state) if e["event"] == "tokens"), 114)

	def test_handoff_charge_uses_the_run_name(self):
		"""Verify migration reconciles valid handoff labels with the original run name."""
		charge = dict(kind="t", id=8, event="tokens", run_id="x", seconds=17)
		run = dict(run_id="x", agent="job", tasks=[8], time="then", seconds=17)
		rows(self.state / "token-ledger.jsonl", run)
		for label in ("other", "job handoff ", "other handoff 1120-090000"):
			rows(self.path, self.task, dict(charge, agent=label))
			with self.assertRaisesRegex(KitError, "Conflicting agent"):
				self.convert()
		rows(self.path, self.task, dict(charge, agent="job handoff 1120-090000"))
		state = self.convert()
		self.assertEqual(state.values["R:x"]["agent"], "job")
		self.assertEqual([e["seconds"] for e in records.facts(state) if e["event"] == "tokens"], [17])

	def test_wal_progress_and_settings(self):
		"""Verify migration imports WAL-backed progress, task settings and repair records."""
		rows(self.state / "task-priorities.json", {"8": "low"})
		rows(self.state / "task-overrides.json", {"8": {"provider": "p", "model": "m"}})
		db = self.state / "plugins" / "task_progress" / "task_progress.db"
		db.parent.mkdir(parents=True)
		with contextlib.closing(sqlite3.connect(str(db))) as conn:
			conn.executescript("""
				PRAGMA journal_mode=WAL;
				PRAGMA wal_autocheckpoint=0;
				CREATE TABLE task_progress(task_id, state, importance, updated_at, updated_by, revision, progress_pct, pid);
				CREATE TABLE task_progress_history(id, task_id, state, ts, actor, remaining_seconds);
				CREATE TABLE task_progress_corrections(history_id, task_id, rule);
				INSERT INTO task_progress_history VALUES(11,8,'blocked',1,'worker',12);
				INSERT INTO task_progress_corrections VALUES(11,8,'repair');
				INSERT INTO task_progress VALUES(8,'blocked','high',1,'worker',11,40,123);
			""")
			state = self.convert()
		task = state.values["T8"]
		self.assertEqual((task["pref_provider"], task["pref_model"], task["importance"]), ("p", "m", "high"))
		self.assertEqual(state.values["T8/progress"]["state"], "blocked")
		self.assertTrue(state.values["T8/progress"]["ever_started"])
		self.assertTrue(state.values["T8/progress"]["progress_is_explicit"])
		self.assertNotIn("pid", state.values["T8/progress"])
		self.assertEqual(state.values["T8/correction/11"]["rule"], "repair")

	def test_review_clock_conversion(self):
		"""Verify review clock migration removes waiting time without altering the source database."""
		db = self.state / "plugins" / "task_progress" / "task_progress.db"
		db.parent.mkdir(parents=True)
		with contextlib.closing(sqlite3.connect(str(db))) as conn:
			conn.executescript("""
				CREATE TABLE task_progress_history(id, task_id, state, ts, actor, est_seconds, remaining_seconds);
				CREATE TABLE task_progress(task_id, state, updated_at, updated_by, accumulated_seconds, started_at,
				                           eta_epoch, est_seconds, initial_est_seconds);
				INSERT INTO task_progress_history VALUES(1,8,'in_progress',100,'worker',NULL,NULL),
				    (2,8,'review',150,'worker',NULL,NULL), (3,8,'in_progress',2150,'worker',2650,600),
				    (4,8,'review',2200,'worker',2650,550);
				INSERT INTO task_progress VALUES(8,'review',2200,'worker',2100,2200,2750,2650,2650);
			""")
			current = self.convert().values["T8/progress"]
			self.assertEqual((current["accumulated_seconds"], current["est_seconds"], current["initial_est_seconds"]), (100, 650, 650))
			self.assertIsNone(current["started_at"])
			self.assertIsNone(current["eta_epoch"])
			self.assertEqual(conn.execute("SELECT accumulated_seconds FROM task_progress").fetchone(), (2100,))
			self.assertEqual(conn.execute("PRAGMA user_version").fetchone(), (0,))
			self.assertEqual(len(list(revisions.history(self.path, "T8/progress"))), 5)
		self.upgrade.discard()
		self.assertIn("Removed verified", self.install_progress())
		self.assertFalse(db.exists())

	def test_conflicts_leave_the_input_intact(self):
		"""Verify migration conflicts preserve input records and leave views unwritten."""
		for event in (dict(kind="q", id=4, event="handled", answer_id="missing"),
		              dict(kind="t", id=8, event="tokens", run_id="x", tokens=22)):
			rows(self.path, self.question, self.task, event)
			rows(self.state / "token-ledger.jsonl", dict(agent="job", time="then", run_id="x", tokens=21))
			before = self.path.read_bytes()
			with self.assertRaises(KitError):
				self.convert()
			self.assertEqual(self.path.read_bytes(), before)
			self.assertFalse(self.upgrade.tasks.exists())

	def test_stock_progress_upgrade_and_recovery(self):
		"""Verify stock progress plugin migration and recovery restore the previous files."""
		path = self.upgrade.plugin
		path.parent.mkdir(parents=True, exist_ok=True)
		old = b'connection = api.sqlite("task_progress.db")'
		path.write_bytes(old)
		rows(self.state / "plugin-examples.json", {path.name: hashlib.sha256(old).hexdigest()})
		before = self.path.read_bytes()
		self.assertTrue(self.upgrade.needed())
		self.convert()
		self.assertIn(b"def ledger_changes(", path.read_bytes())
		self.assertNotIn(b"task_progress.db", path.read_bytes())
		Upgrade(self.root, self.dest, self.config, self.state).restore()
		self.assertEqual(path.read_bytes(), old)
		self.assertEqual(self.path.read_bytes(), before)

	def test_stock_refresh_on_current_ledger(self):
		"""Preview and replace an earlier stock plugin once without changing the ledger or leaving a copy."""
		self.convert()
		self.upgrade.discard()
		before = self.path.read_bytes()
		path = self.upgrade.plugin
		path.parent.mkdir(parents=True, exist_ok=True)
		stock = b"def ledger_changes(): pass\n"
		path.write_bytes(stock)
		rows(self.state / "plugin-examples.json", {path.name: "0" * 64,
		                                         "_outdated": {path.name: hashlib.sha256(stock).hexdigest()}})
		with mock.patch.object(installer, "running_processes"), contextlib.redirect_stdout(io.StringIO()) as preview:
			self.assertEqual(installer.install_kit(str(self.root), dry=True), 0)
		self.assertIn("would replace task_progress.py", preview.getvalue())
		self.assertIn("reapply customizations", preview.getvalue())
		self.assertEqual(path.read_bytes(), stock)
		self.assertIn("reapply customizations", self.install_progress())
		self.assertEqual(path.read_bytes(), (Path(tkit.KIT).parent / "examples" / "plugins" / path.name).read_bytes())
		self.assertEqual(self.path.read_bytes(), before)
		self.assertFalse(self.upgrade.recovery.exists())
		self.assertEqual(list(path.parent.glob("task_progress*")), [path])
		self.assertNotIn("reapply customizations", self.install_progress())

	def test_stock_refresh_requires_standard_path(self):
		"""Never create a missing plugin, follow links or refresh configured external plugins."""
		path = self.upgrade.plugin
		self.assertIsNone(self.upgrade._progress_update())
		other = self.root / "external" / path.name
		other.parent.mkdir()
		other.write_bytes(b"def ledger_changes(): pass\n")
		rows(self.state / "plugin-examples.json", {path.name: hashlib.sha256(other.read_bytes()).hexdigest()})
		self.config["plugins"] = {"dirs": ["external"]}
		self.assertIsNone(self.upgrade._progress_update())
		self.config.pop("plugins")
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_bytes(other.read_bytes() + b"# customization")
		self.config["plugins"] = {"disabled": ["task_progress"]}
		self.assertIsNone(self.upgrade._progress_update())
		self.config["plugins"] = {"enabled": ["other"]}
		self.assertIsNone(self.upgrade._progress_update())
		self.config.pop("plugins")
		path.unlink()
		try:
			path.symlink_to(other)
		except OSError:
			self.skipTest("Symlinks unavailable")
		self.assertIsNone(self.upgrade._progress_update())

	def test_stock_refresh_failure(self):
		"""Restore the original plugin if installation fails after replacing it."""
		from smk.install.ledger_upgrade import state_files
		self.convert()
		self.upgrade.discard()
		path = self.upgrade.plugin
		path.parent.mkdir(parents=True, exist_ok=True)
		stock = b"# Local edits\ndef ledger_changes(): pass\n"
		path.write_bytes(stock)
		write = state_files.write_file

		def fail(target, value, *args, **kwargs):
			"""Simulate a failure after the plugin replacement, allowing the restore write."""
			result = write(target, value, *args, **kwargs)
			if target == str(path) and value != stock:
				raise OSError("interrupted replacement")
			return result

		with mock.patch.object(installer, "_copy_kit"), mock.patch.object(state_files, "write_file", fail), \
		     contextlib.redirect_stderr(io.StringIO()) as err:
			self.assertEqual(installer._install_checked(str(self.root), str(self.dest), False, False, io.StringIO()), 1)
		self.assertIn("interrupted replacement", err.getvalue())
		self.assertEqual(path.read_bytes(), stock)
		self.assertFalse(self.upgrade.recovery.exists())

	def test_custom_progress_refresh(self):
		"""Refresh a modified current writer without a manifest and warn before and after the write."""
		self.convert()
		self.upgrade.discard()
		path = self.upgrade.plugin
		path.parent.mkdir(parents=True, exist_ok=True)
		shipped = (Path(tkit.KIT).parent / "examples" / "plugins" / path.name).read_bytes()
		path.write_bytes(shipped + b"\n# Local edits\n")
		out = self.install_progress()
		self.assertLess(out.index("WARNING: Replacing"), out.index("WARNING: Replaced"))
		self.assertIn("overwrite local edits", out)
		self.assertIn("No backup", out)
		self.assertIn("reapply customizations", out)
		self.assertEqual(path.read_bytes(), shipped)
		self.assertFalse(self.upgrade.recovery.exists())
		self.assertEqual(list(path.parent.iterdir()), [path])
		self.assertNotIn("WARNING: Replacing", self.install_progress())

	def test_custom_progress_writer_migration(self):
		"""Migrate a modified SQLite writer with the ledger, keeping recovery until success."""
		path = self.upgrade.plugin
		path.parent.mkdir(parents=True, exist_ok=True)
		custom = b'# Local edits\nconnection = api.sqlite("task_progress.db")'
		path.write_bytes(custom)
		before = self.path.read_bytes()
		self.assertTrue(self.upgrade.needed())
		self.convert()
		self.assertIn(b"def ledger_changes(", path.read_bytes())
		Upgrade(self.root, self.dest, self.config, self.state).restore()
		self.assertEqual(path.read_bytes(), custom)
		self.assertEqual(self.path.read_bytes(), before)

	def progress_db(self):
		"""Create legacy history, a correction and a distinct saved state."""
		path = self.upgrade.db_path
		path.parent.mkdir(parents=True, exist_ok=True)
		with contextlib.closing(sqlite3.connect(path)) as db:
			db.executescript("""
				PRAGMA user_version=1;
				CREATE TABLE task_progress_history(id INTEGER PRIMARY KEY AUTOINCREMENT, task_id, state, ts, actor, note);
				CREATE TABLE task_progress(task_id, state, updated_at, updated_by, revision, importance, progress_pct);
				CREATE TABLE task_progress_corrections(history_id, task_id, rule, before_state, after_state);
				INSERT INTO task_progress_history VALUES(10,8,'idle',1,'owner','first'),(11,8,'blocked',2,'worker','later');
				INSERT INTO task_progress_corrections VALUES(11,8,'repair','idle','blocked');
				INSERT INTO task_progress VALUES(8,'blocked',2,'worker',11,'high',40);
			""")
		return path

	def install_progress(self):
		"""Exercise install completion without copying the kit or running its self-test."""
		with mock.patch.object(installer, "_copy_kit"), mock.patch.object(installer, "kit_payload", return_value=[]), \
		     contextlib.redirect_stdout(io.StringIO()) as out:
			self.assertEqual(installer._install_checked(str(self.root), str(self.dest), False, False, io.StringIO()), 0)
		return out.getvalue()

	def persisted_wal(self, path, pct=40, empty=False):
		"""Capture committed files before SQLite's last close, then restore the inactive set."""
		files = [Path(str(path) + suffix) for suffix in ("", "-wal", "-shm")]
		with contextlib.closing(sqlite3.connect(path)) as db:
			db.execute("PRAGMA journal_mode=WAL")
			db.execute("PRAGMA wal_autocheckpoint=0")
			db.execute("UPDATE task_progress SET progress_pct=?", (pct,))
			db.commit()
			if empty:
				db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
			snapshot = [p.read_bytes() for p in files]
		self.assertEqual(bool(snapshot[1]), not empty)
		self.assertTrue(snapshot[2])
		for p, data in zip(files, snapshot):
			p.write_bytes(data)

	def test_cleanup_persisted_wal(self):
		"""Verify committed WAL changes on upgrade and both WAL shapes on reinstall."""
		path = self.progress_db()
		self.persisted_wal(path, 60)
		saved = {p: p.read_bytes() for p in path.parent.iterdir()}
		self.assertIn("Removed verified", self.install_progress())
		self.assertEqual(revisions.load(self.path).values["T8/progress"]["progress_pct"], 60)
		for empty in (False, True):
			for p, data in saved.items():
				p.write_bytes(data)
			if empty:
				self.persisted_wal(path, 60, empty=True)
			self.assertIn("Removed verified", self.install_progress())
			self.assertFalse(path.exists())
			self.assertEqual(list(path.parent.glob("task_progress.db-*")), [])

	def test_cleanup_preserves_active_or_changed_wal(self):
		"""An open WAL reader and a later committed edit both prevent removal."""
		path = self.progress_db()
		self.convert()
		self.upgrade.discard()
		with contextlib.closing(sqlite3.connect(path)) as reader:
			reader.execute("PRAGMA journal_mode=WAL")
			reader.execute("SELECT * FROM task_progress").fetchall()
			self.assertIn("Kept progress database", self.install_progress())
			self.assertTrue(path.exists())
		self.persisted_wal(path, 75)
		self.assertIn("Kept progress database", self.install_progress())
		with contextlib.closing(sqlite3.connect(path)) as db:
			self.assertEqual(db.execute("SELECT progress_pct FROM task_progress").fetchone(), (75,))

	def test_cleanup_after_migration(self):
		"""Remove only the verified database after switching the stock writer."""
		path = self.progress_db()
		self.persisted_wal(path, empty=True)
		plugin = self.upgrade.plugin
		plugin.parent.mkdir(parents=True, exist_ok=True)
		plugin.write_bytes(b'connection = api.sqlite("task_progress.db")')
		rows(self.state / "plugin-examples.json", {plugin.name: hashlib.sha256(plugin.read_bytes()).hexdigest()})
		self.assertIn("Removed verified", self.install_progress())
		self.assertFalse(path.exists())
		self.assertEqual(list(path.parent.glob("task_progress.db-*")), [])
		self.assertIn(b"def ledger_changes(", plugin.read_bytes())
		state = revisions.load(self.path)
		self.assertEqual(state.values["T8/correction/11"]["rule"], "repair")
		self.assertEqual(state.values["T8/progress"]["progress_pct"], 40)
		self.assertEqual(len(list(revisions.history(self.path, "T8/progress"))), 3)
		self.assertNotIn("progress database", self.install_progress())

	def test_cleanup_sealed_import(self):
		"""An older install may have sealed the import and added newer progress."""
		path = self.progress_db()
		state = self.convert()
		self.upgrade.discard()
		with mock.patch.object(revisions, "SEGMENT_BYTES", 1):
			revisions.append(self.path, by="owner", project="home", ts="2026-12-30T12:00:00Z", op="progress",
			                 put={"T8/progress": dict({"accumulated_seconds": 0, "note": ""}, **state.values["T8/progress"]) | {"progress_pct": 90, "revision": state.n + 1}})
		part, = Path(str(self.path) + ".history").glob("*.jsonl")
		original, tail = part.read_bytes(), self.path.read_bytes()
		part.write_bytes(original.replace(b"first", b"other"))
		self.assertIn("Kept progress database", self.install_progress())
		self.assertTrue(path.exists())
		part.write_bytes(original)
		self.assertIn("Removed verified", self.install_progress())
		self.assertFalse(path.exists())
		self.assertEqual((part.read_bytes(), self.path.read_bytes()), (original, tail))

	def test_cleanup_requires_every_revision(self):
		"""Identical latest progress cannot compensate for a missing or changed import."""
		path = self.progress_db()
		self.convert()
		self.upgrade.discard()
		before = path.read_bytes()
		original = self.path.read_bytes()
		for change in ("history", "state", "correction", "priority", "missing", "truncated", "duplicate", "overwritten"):
			with self.subTest(change=change):
				items = [json.loads(line) for line in original.splitlines()]
				if change == "history":
					items[-3]["put"]["T8/progress"]["note"] = "different"
				elif change == "state":
					items[-1]["put"]["T8/progress"]["progress_pct"] = 50
				elif change == "correction":
					del items[-2]["put"]["T8/correction/11"]
				elif change == "priority":
					items[-1]["put"]["T8"]["importance"] = "low"
				elif change == "missing":
					del items[-3]
					for n, item in enumerate(items, 1):
						item["n"] = n
				elif change == "truncated":
					items.pop()
				elif change == "duplicate":
					items.append(dict(items[-3], n=len(items) + 1))
				else:
					items.append(dict(items[-2], n=len(items) + 1, put={"T8/correction/11": {"rule": "other"}}))
				rows(self.path, *items)
				self.assertIn("Kept progress database", self.install_progress())
				self.assertEqual(path.read_bytes(), before)

	def test_cleanup_rejects_custom_or_conflicting_data(self):
		"""Unknown fields, newer schemas and duplicate corrections must survive."""
		path = self.progress_db()
		self.convert()
		self.upgrade.discard()
		original = path.read_bytes()
		for sql in ("ALTER TABLE task_progress ADD COLUMN private_note TEXT", "CREATE TABLE local_data(value)",
		            "DROP TABLE task_progress_history", "DELETE FROM task_progress", "DELETE FROM task_progress_corrections",
		            "PRAGMA user_version=99", "UPDATE task_progress_history SET note='newer' WHERE id=10",
		            "INSERT INTO task_progress_corrections SELECT * FROM task_progress_corrections"):
			with self.subTest(sql=sql):
				path.write_bytes(original)
				with contextlib.closing(sqlite3.connect(path)) as db:
					db.executescript(sql)
				before = path.read_bytes()
				self.assertIn("Kept progress database", self.install_progress())
				self.assertEqual(path.read_bytes(), before)
		path.write_bytes(original)
		self.upgrade.plugin.parent.mkdir(parents=True, exist_ok=True)
		self.upgrade.plugin.write_text("# local writer", encoding="utf-8")
		self.assertIn("Removed verified", self.install_progress())
		self.assertIn(b"def ledger_changes(", self.upgrade.plugin.read_bytes())
		self.assertFalse(path.exists())

	def test_cleanup_rejects_wrong_owner_or_disabled_plugin(self):
		"""A matching ledger alone cannot authorize removing another owner's database."""
		path = self.progress_db()
		self.convert()
		self.upgrade.discard()
		before = path.read_bytes()
		rows(self.state / "project.json", {"path": str(self.root / "other")})
		self.assertIn("different state owner", self.install_progress())
		rows(self.state / "project.json", {"path": str(self.root)})
		rows(self.dest / "session-master-config.json", dict(self.config, plugins={"disabled": ["task_progress"]}))
		self.assertIn("disabled progress plugin", self.install_progress())
		self.assertEqual(path.read_bytes(), before)

	def test_cleanup_busy_or_inaccessible(self):
		"""An active transaction, sidecar or access error defers cleanup to a later install."""
		path = self.progress_db()
		self.convert()
		self.upgrade.discard()
		before = path.read_bytes()
		with contextlib.closing(sqlite3.connect(path)) as db:
			db.execute("BEGIN IMMEDIATE")
			self.assertIn("Kept progress database", self.install_progress())
			self.assertTrue(path.exists())
		with mock.patch.object(sqlite3, "connect", side_effect=sqlite3.OperationalError("denied")):
			self.assertIn("Kept progress database", self.install_progress())
		with mock.patch.object(Path, "unlink", side_effect=PermissionError("denied")):
			self.assertIn("Kept progress database", self.install_progress())
		for suffix in ("-wal", "-shm", "-journal"):
			sidecar = Path(str(path) + suffix)
			sidecar.write_bytes(b"pending")
			self.assertIn("Kept progress database", self.install_progress())
			self.assertEqual(sidecar.read_bytes(), b"pending")
			sidecar.unlink()
		self.assertEqual(path.read_bytes(), before)
		self.assertIn("Removed verified", self.install_progress())
		self.assertFalse(path.exists())

	def test_install_recovers_interrupted_switch(self):
		"""Verify installation recovers an interrupted migration and clears its recovery marker."""
		self.convert()
		marker = io.StringIO("first")
		with mock.patch.object(installer, "_copy_kit"), contextlib.redirect_stdout(io.StringIO()):
			code = installer._install_checked(str(self.root), str(self.dest), False, False, marker)
		self.assertEqual(code, 0)
		self.assertEqual(marker.getvalue(), "")
		self.assertFalse(self.upgrade.recovery.exists())
		self.assertIn("Q4", revisions.load(self.path).values)

	def test_install_restores_partial_write(self):
		"""Verify failed installation restores the ledger and views after a partial migration write."""
		from smk.install.ledger_upgrade import state_files
		db = self.progress_db()
		original = db.read_bytes()
		write = state_files.write_file
		before = self.path.read_bytes()
		self.upgrade.tasks.parent.mkdir(parents=True)
		self.upgrade.tasks.write_bytes(b"prior view")

		def fail(path, value, *args, **kwargs):
			"""Fail only when migration attempts to replace the original ledger contents."""
			if path == str(self.path) and value != before:
				raise OSError("injected failure")
			return write(path, value, *args, **kwargs)

		marker = io.StringIO()
		with mock.patch.object(installer, "_copy_kit"), mock.patch.object(state_files, "write_file", fail), \
		     contextlib.redirect_stderr(io.StringIO()) as err:
			code = installer._install_checked(str(self.root), str(self.dest), False, False, marker)
		self.assertEqual(code, 1)
		self.assertIn("injected failure", err.getvalue())
		self.assertEqual(db.read_bytes(), original)
		self.assertEqual(marker.getvalue(), "")
		self.assertEqual(self.path.read_bytes(), before)
		self.assertEqual(self.upgrade.tasks.read_bytes(), b"prior view")
		self.assertFalse(self.upgrade.questions.exists())
		self.assertFalse(self.upgrade.recovery.exists())

	def test_install_without_file_changes(self):
		"""Verify installation migrates legacy priorities even without kit file changes."""
		rows(self.state / "task-priorities.json", {"8": "high"})
		with mock.patch.object(installer, "_copy_kit"), contextlib.redirect_stdout(io.StringIO()):
			code = installer._install_checked(str(self.root), str(self.dest), False, False, io.StringIO())
		self.assertEqual(code, 0)
		self.assertEqual(revisions.load(self.path).values["T8"]["importance"], "high")

	def test_empty_markdown_import(self):
		"""Verify importing an empty Markdown view initializes an empty ledger once."""
		self.path.unlink()
		tkit.write(str(self.upgrade.questions), "# Questions\n\n## Open\n\n## Answered\n\n")
		self.assertTrue(self.upgrade.needed())
		self.assertEqual(self.convert().n, 0)
		self.assertEqual(self.path.read_bytes(), b"")
		self.assertFalse(self.upgrade.needed())

	def test_existing_markdown_import(self):
		"""Verify importing existing Markdown tasks creates a ledger and backs up the source."""
		self.path.unlink()
		tkit.write(str(self.upgrade.tasks), "# Tasks\n\n## Open\n\n### T5 | Test\n- Added: 2001-01-01\n- Task: Recover\n- Status: open\n")
		self.assertIn("T5", self.convert().values)
		self.assertTrue(tkit.kept(self.upgrade.tasks, "pre-ledger"))


if __name__ == "__main__":
	unittest.main()
