"""Two synthetic code folders share one private coordination home. No live providers."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import time
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)


def load(path):
	"""Load a module from the private kit copy without changing sys.path."""
	return tkit.load_path("fixture_" + path.stem, path)


class Projects(unittest.TestCase):
	"""Exercise real registry, ledger, hook, search and dashboard paths."""

	@classmethod
	def setUpClass(cls):
		"""Give the fixture isolated settings, state, sources and user directories."""
		tmp = tempfile.TemporaryDirectory()
		cls.addClassCleanup(tmp.cleanup)
		root = Path(tmp.name).resolve()
		cls.home, cls.code, cls.state = root / "local", root / "code folder", root / "state"
		cls.kit = cls.home / "session-master-kit"
		for folder in (cls.home, cls.code, cls.state):
			folder.mkdir()
		shutil.copytree(Path(__file__).resolve().parents[2] / cls.kit.name, cls.kit,
		                ignore=shutil.ignore_patterns("plugins", "briefs", "__pycache__", "session-master*.json"))
		cls.entry = {"folder": str(cls.code), "protected_files": ["guard.md"], "rules": ["rules.md"],
		             "master_only_commands": ["special-build"], "handover": "summary.md"}
		(cls.kit / "session-master-config.json").write_text(json.dumps({"projects": {"extra": cls.entry}}))
		(cls.code / "summary.md").write_text("# Shared heading\n\nUniqueText\n")
		(cls.code / "sample.py").write_text("def unique_method():\n    pass\n")
		env = {k: v for k, v in os.environ.items() if not any(
			part in k for part in ("MASTER", "PROJECT_DIR", "RAG_DIR", "CODE_SEARCH", "SESSION_ID", "SMK_"))}
		env.update(HOME=str(root), USERPROFILE=str(root), SESSION_MASTER_DIR=str(cls.state),
		           SESSION_MASTER_PID=str(os.getpid()), SESSION_MASTER_SERVER="off", MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1")
		patch = mock.patch.dict(os.environ, env, clear=True)
		patch.start()
		cls.addClassCleanup(patch.stop)
		cls.d = load(cls.kit / "dashboard.py")
		cls.m = cls.d.M

	def test_registry(self):
		"""Invalid keys, aliases and overlaps cannot redirect the kit."""
		reg = self.m.PROJECTS
		self.assertEqual(reg.of(str(self.code / "x")), "extra")
		self.assertIn(str(self.code), self.m.own_folders())
		self.assertIsNone(reg.of(str(self.code) + "-other"))
		self.assertIn("UniqueText", reg.handovers("missing", "extra"))
		self.assertIn(str(self.code / "rules.md"), reg.instructions("extra"))
		for key, path in (("../outside", self.code), ("all", self.code), ("same", self.home), ("bad", self.state)):
			with self.assertRaises(ValueError):
				type(reg)(str(self.home), str(self.state), {"projects": {key: {"folder": str(path)}}})

	def test_routing(self):
		"""Lock, task, linked question, agent, post, token and process rows share the right ids."""
		m = self.m
		m.write_lock({"pid": os.getpid(), "name": "fixture", "lstart": m.proc_start_time(os.getpid())})
		self.assertEqual(m.read_lock()["project_id"], "home")
		with mock.patch.object(m, "session_pid", return_value=os.getpid()), contextlib.redirect_stdout(io.StringIO()):
			m.t_add("details", "title", project="extra")
			m.t_status(1, "active")
			m.q_add("details", title="question", prov={"task": 1})
			m.agent_add("fixture", "worker", "brief", None, tasks=[1], quiet=True)
			m.post("worker", "ready", quiet=True)
			m.lock_files("worker", [str(self.code / "sample.py")])
			self.assertEqual(next(iter(m.read_file_locks().values()))["project_id"], "extra")
			m.agent_done("worker", tokens=37)
			row = {"cmd": "fixture", "start": "synthetic"}
			with mock.patch.object(m, "proc_row", return_value=row):
				m.proc_add("worker", 123456789, "test process", detached=True)
			self.assertEqual(m.read_procs()[-1]["project_id"], "extra")
		self.assertEqual(m.read_inbox()[0][0]["project_id"], "extra")
		self.assertEqual(m.read_procs()[0]["project_id"], "extra")
		self.assertFalse(m.read_file_locks())
		self.assertEqual(m.agent_runs()[0]["project_id"], "extra")
		self.assertEqual({e["project_id"] for e in m.ledger_events()}, {"extra"})
		self.assertEqual({e["kind"] for e in m.ledger_events()}, {"q", "t"})
		with mock.patch.object(m, "proc_alive", return_value=False):
			live = self.d._collect_live()
		self.assertEqual(live["tasks_detail"][0]["project_id"], "extra")
		self.assertEqual(live["questions_detail"][0]["project_id"], "extra")
		self.assertEqual(len(self.d.project_snapshot(live, "extra")["procs"]), 2)
		self.assertFalse(self.d.project_snapshot(live, "home")["tasks_detail"])
		self.assertEqual({p.name for p in self.code.iterdir()} - {".smk"}, {"sample.py", "summary.md"})	# .smk: temporary files of a decision export

	def test_copy_warnings(self):
		"""The Ledger panel shows one line per problem of the projects' own ledger copies, and none with the setting off."""
		m, d = self.m, self.d
		ledger = m._submod("ledger")
		api = d._load("dashboard_api_v2")
		page = (self.kit / "assets/v2/index.html").read_text(encoding="utf-8").split('data-panel="ledger"', 1)[1].split('data-panel="sqlite"', 1)[0]
		self.assertIn('x-for="line in (stats.warnings || [])"', page)
		def warnings():
			"""The lines of a fresh snapshot, as the API returns them."""
			with mock.patch.object(m, "proc_alive", return_value=False):
				return api.panel_data(d._collect_live(), "ledger")["files"][0].get("warnings")
		self.assertIsNone(warnings())
		with mock.patch.dict(m.TOOLING, project_history=True):
			self.assertEqual(warnings(), ["PROJECT COPIES: not written yet -> master.py ledger-copies"])
			history = ledger._load("project_history")
			mark = history._mark_path(ledger._load("store")._database_for(ledger.ledger_path()))
			self.addCleanup(Path(mark).unlink)
			os.makedirs(os.path.dirname(mark), exist_ok=True)
			Path(mark).write_text(json.dumps({"n": 1, "unregistered": ["gone"], "copies": {
				"home": {"files": {}, "problem": ""}, "extra": {"files": None, "problem": "the project folder is missing"}}}))
			self.assertEqual(warnings(), ["PROJECT COPIES: extra: the project folder is missing",
			                              "PROJECT COPIES: gone: not a registered project; its history is only in the ledger"])
		self.assertIsNone(warnings())

	def test_amend_dependency(self):
		"""An amendment keeps its project and wait, survives a dashboard edit and invalidates a stale edit."""
		m, d = self.m, self.d
		ledger = m._submod("ledger")
		api = d._load("dashboard_api_v2")
		api.bind(vars(d))
		owner = m.session_pid() or os.getpid()
		with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {
			"MASTER_LEDGER_FILE": str(Path(folder) / "ledger.jsonl"), "MASTER_TASKS_FILE": str(Path(folder) / "tasks.md"),
			"MASTER_QUESTIONS_FILE": str(Path(folder) / "questions.md")}), mock.patch.object(m, "session_pid", return_value=owner), \
		     contextlib.redirect_stdout(io.StringIO()) as out:
			m.write_lock({"pid": owner, "name": "fixture", "lstart": m.proc_start_time(owner)})
			m.t_add("Original", "Review report", project="home")
			n = m.t_add("Original", "Review report", project="extra", after="T1")
			self.assertNotIn("similar task", out.getvalue())
			m.t_add("Original", "Review report", project="extra")
			self.assertIn("similar task not started: T2", out.getvalue())
			version = d._lookup_open_task(n)[0]["edit_version"]
			ledger.t_amend(n, "Keep this note")
			self.assertEqual(m.ledger_events()[-1]["project_id"], "extra")
			self.assertFalse(d._edit_task(n, "Review", "Old edit", {"version": version})[0])
			row = d._lookup_open_task(n)[0]
			self.assertEqual((row["task"], row["after"], row["state"]), ("Original", "T1", "blocked"))
			ok, message = d._edit_task(n, "Review", "Updated", {"version": row["edit_version"], "after": "T3"})
			self.assertTrue(ok, message)
			live = d._collect_live()
			with mock.patch.object(api, "_live_snapshot", return_value=live):
				detail = api.get_task({}, {}, str(n))
				items = api.get_tasks({}, {"project": ["extra"]})["open"]
			self.assertEqual((detail["project_id"], detail["task"], detail["after"]), ("extra", "Updated", "T3"))
			self.assertIn("Keep this note", detail["extra_instructions"])
			item = next(r for r in items if r["id"] == n)
			self.assertNotIn("extra_instructions", item)
			self.assertIn("Extra instructions added", item["view"]["parts"])

	def test_hook(self):
		"""Actual destinations win over the label on edits, patches and shell commands."""
		m = self.m
		with mock.patch.object(m, "master_blocks", return_value="other"):
			for tool, inp in (("Edit", {"file_path": str(self.code / "guard.md")}),
			                  ("Edit", {"input": "*** Update File: x\n*** Move to: " + str(self.code / "guard.md")}),
			                  ("Bash", {"command": 'cd "' + str(self.code) + '" && echo x > guard.md'}),
			                  ("Bash", {"command": 'git -C "' + str(self.code) + '" add x'}),
			                  ("Bash", {"command": "special-build", "cwd": str(self.code)})):
				self.assertIn("BLOCKED", m._hook_builtin_reason({"tool_name": tool, "tool_input": inp, "cwd": str(self.home)}))
			self.assertIsNone(m._hook_builtin_reason({"tool_name": "Bash", "cwd": str(self.code), "tool_input": {"command": "cat guard.md > copy"}}))
			self.assertIsNone(m._hook_builtin_reason({"tool_name": "Edit", "tool_input": {"file_path": str(self.home / "guard.md")}}))

	def test_question_dependencies(self):
		"""Project IDs survive a decision, task release and the first bookmark after archiving."""
		m = self.m
		ledger = m._submod("ledger")
		with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {
			"MASTER_LEDGER_FILE": str(Path(folder) / "ledger.jsonl"), "MASTER_TASKS_FILE": str(Path(folder) / "tasks.md"),
			"MASTER_QUESTIONS_FILE": str(Path(folder) / "questions.md")}), mock.patch.object(m, "post") as post, \
		     mock.patch.object(m, "session_pid", return_value=os.getpid()), contextlib.redirect_stdout(io.StringIO()):
			m.write_lock({"pid": os.getpid(), "name": "fixture", "lstart": m.proc_start_time(os.getpid())})
			n = m.q_add("Choose", title="Choice", project="extra", topic="Review")
			t = m.t_add("Wait", "Wait", project="extra", after=f"Q{n}")
			self.assertEqual(ledger.question_task_waits()[n][0]["project_id"], "extra")
			ledger.chat_write("set", n, topic="Decision")
			ledger.q_answer(n, "Approved A")
			self.assertEqual(post.call_args.kwargs["project_id"], "extra")
			self.assertEqual(m.project_for_tasks([t]), "extra")
			ledger.q_handled([n])
			ledger.q_answer(n, "Finished", track=False, closure="master")
			m._submod("archiver")._archive_ledger(None)
			ledger.set_question_bookmark(n, True)
			bookmark, = [e for e in m.ledger_events() if e["event"] == "bookmark" and e["id"] == n]
			self.assertEqual(bookmark["project_id"], "extra")
			thread = ledger.question_snapshot(include_bookmarked_archives=True)[3][n]
			self.assertTrue(thread["archived"] and thread["bookmarked"])
			self.assertEqual((thread["project_id"], thread["topic"]), ("extra", "Decision"))
			result = m._submod("question_topics").export(n)
			self.assertTrue(result["path"].startswith("docs/decisions/"), result)
			export = self.code / result["path"]
			self.addCleanup(shutil.rmtree, self.code / "docs", ignore_errors=True)
			self.assertIn("Project extra", export.read_text(encoding="utf-8"))

	def test_automatic_decisions(self):
		"""Matching labels use their own project folders, and export failures leave answers saved."""
		m = self.m
		ledger, topics = m._submod("ledger"), m._submod("question_topics")
		self.docs = {self.code: "written/notes"}	# the added project sets its own docs folder
		for made in ("docs", "written"):
			self.addCleanup(shutil.rmtree, self.code / made, ignore_errors=True)
		with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {
			"MASTER_LEDGER_FILE": str(Path(folder) / "ledger.jsonl"), "MASTER_TASKS_FILE": str(Path(folder) / "tasks.md"),
			"MASTER_QUESTIONS_FILE": str(Path(folder) / "questions.md")}), \
		     mock.patch.dict(m.PROJECTS.rows["extra"], docs=self.docs[self.code]), \
		     mock.patch.object(m, "session_pid", return_value=os.getpid()), contextlib.redirect_stdout(io.StringIO()):
			m.write_lock({"pid": os.getpid(), "name": "fixture", "lstart": m.proc_start_time(os.getpid())})
			home = ledger.q_add("Home prompt", title="Home", project="home", topic="Review")
			extra = ledger.q_add("Extra prompt", title="Extra", project="extra", topic="Review")
			for n, root in ((home, self.home), (extra, self.code)):
				path = topics.set_auto(n, True)["path"]
				self.assertEqual(path, f"{self.docs.get(root, 'docs')}/decisions/decisions-Q{n}.md")
				self.assertEqual(ledger.question_snapshot(include_exports=True)[3][n]["decision_export"]["path"], path)
				self.addCleanup((root / self.docs.get(root, "docs") / "decisions" / f"decisions-Q{n}.md").unlink, missing_ok=True)
			home_file = self.home / "docs/decisions" / f"decisions-Q{home}.md"
			extra_file = self.code / self.docs[self.code] / "decisions" / f"decisions-Q{extra}.md"
			with mock.patch.object(topics, "_publish", side_effect=PermissionError("read-only folder")):
				ledger.q_answer(extra, "First answer", track=False)
				thread = ledger.question_snapshot(include_exports=True)[3][extra]
				self.assertEqual(thread["messages"][-1]["text"], "First answer")
				self.assertIn("read-only folder", thread["decision_export"]["warning"])
				self.assertTrue(thread["decision_export"]["enabled"])
			missing = Path(folder) / "missing project folder"
			with mock.patch.dict(m.PROJECTS.rows["extra"], folder=str(missing)):
				ledger.item_reopen("q", extra, text="Retry prompt")
				ledger.q_answer(extra, "Second answer", track=False)
				thread = ledger.question_snapshot(include_exports=True)[3][extra]
				self.assertEqual(thread["messages"][-1]["text"], "Second answer")
				self.assertIn(missing.name, thread["decision_export"]["warning"])
				self.assertFalse(missing.exists())
			ledger.q_add("Another extra prompt", title="Retry", project="extra", topic="Review")
			self.assertIn("> Second answer", extra_file.read_text(encoding="utf-8"))
			self.assertIn("No decisions recorded yet.", home_file.read_text(encoding="utf-8"))
			self.assertEqual(ledger.question_snapshot(include_exports=True)[3][extra]["decision_export"]["warning"], "")
			# A root copy that cannot be removed is reported; the new file is written all the same.
			old = self.code / extra_file.name
			self.addCleanup(old.unlink, missing_ok=True)
			ledger.item_reopen("q", extra, text="Locked prompt")
			old.write_bytes(extra_file.read_bytes())
			settings = Path(topics.state_path())
			rows = json.loads(settings.read_text(encoding="utf-8"))
			del rows[json.dumps(["extra", "Review"])]["moved"]
			settings.write_text(json.dumps(rows), encoding="utf-8")
			with mock.patch.object(Path, "samefile", side_effect=PermissionError("locked")):
				ledger.q_answer(extra, "Third answer", track=False)
				thread = ledger.question_snapshot(include_exports=True)[3][extra]
			self.assertIn(f"Could not remove the old export in {self.code}: ", thread["decision_export"]["warning"])
			self.assertIn("> Third answer", extra_file.read_text(encoding="utf-8"))
			outside = Path(folder) / "outside"
			with mock.patch.dict(m.PROJECTS.rows["extra"], docs=str(outside)):
				result = topics.export(extra)
				self.assertEqual(result["path"], (outside / "decisions" / Path(result["path"]).name).as_posix())
				self.assertTrue(Path(result["path"]).is_file())

	def test_stored_export_folders(self):
		"""A relative docs folder outside the root is shown absolute; a folder leading into another project is refused."""
		m = self.m
		ledger, topics = m._submod("ledger"), m._submod("question_topics")
		for made in ("docs",):
			self.addCleanup(shutil.rmtree, self.code / made, ignore_errors=True)
		with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {
			"MASTER_LEDGER_FILE": str(Path(folder) / "ledger.jsonl"), "MASTER_TASKS_FILE": str(Path(folder) / "tasks.md"),
			"MASTER_QUESTIONS_FILE": str(Path(folder) / "questions.md")}), \
		     mock.patch.object(m, "session_pid", return_value=os.getpid()), contextlib.redirect_stdout(io.StringIO()):
			m.write_lock({"pid": os.getpid(), "name": "fixture", "lstart": m.proc_start_time(os.getpid())})
			n = ledger.q_add("Prompt", title="Outside", project="extra", topic="Outside")
			outside = self.code.parent / "shared-docs"
			self.addCleanup(shutil.rmtree, outside, ignore_errors=True)
			with mock.patch.dict(m.PROJECTS.rows["extra"], docs="../shared-docs"):
				shown = (outside / "decisions" / f"decisions-Q{n}.md").as_posix()
				self.assertEqual(topics.export(n)["path"], shown)
				self.assertEqual(topics.set_auto(n, True)["path"], f"{outside.as_posix()}/decisions/decisions-Q{n}-2.md")
			topics.set_auto(n, False)
			target = self.home / "docs" / "linked-decisions"
			target.mkdir(parents=True, exist_ok=True)
			self.addCleanup(shutil.rmtree, target, ignore_errors=True)
			docs = self.code / "docs"
			shutil.rmtree(docs, ignore_errors=True)
			docs.mkdir()
			link = docs / "decisions"
			try:
				link.symlink_to(target, target_is_directory=True)
			except OSError as ex:
				self.skipTest(f"no links: {ex}")
			with self.assertRaisesRegex(topics.KitError, "lies in the project home"):
				topics.export(n)
			self.assertIn("lies in the project home", topics.set_auto(n, True)["message"])
			self.assertEqual(list(target.iterdir()), [])
			# A folder that does not exist yet behind a linked docs folder is not created there either.
			link.unlink()
			docs.rmdir()
			docs.symlink_to(target, target_is_directory=True)
			try:
				with self.assertRaises(topics.KitError):
					topics.export(n)
				self.assertEqual(list(target.iterdir()), [])
			finally:
				docs.unlink()

	def test_stored_export_settings(self):
		"""Settings stored under an old label or key are found again, keep their token and are not doubled."""
		m = self.m
		ledger, topics = m._submod("ledger"), m._submod("question_topics")
		for made in ("docs",):
			self.addCleanup(shutil.rmtree, self.code / made, ignore_errors=True)
		with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {
			"MASTER_LEDGER_FILE": str(Path(folder) / "ledger.jsonl"), "MASTER_TASKS_FILE": str(Path(folder) / "tasks.md"),
			"MASTER_QUESTIONS_FILE": str(Path(folder) / "questions.md")}), \
		     mock.patch.dict(m.CONFIG["projects"]["extra"], name="Extra Game", aliases=["Old Game"]), \
		     mock.patch.object(m, "session_pid", return_value=os.getpid()), contextlib.redirect_stdout(io.StringIO()):
			m.write_lock({"pid": os.getpid(), "name": "fixture", "lstart": m.proc_start_time(os.getpid())})
			n = ledger.q_add("Prompt", title="Follow", project="extra", topic="Follow")
			path = topics.set_auto(n, True)["path"]
			settings = Path(topics.state_path())
			now = json.dumps(["extra", "Follow"])
			record = json.loads(settings.read_text(encoding="utf-8"))[now]

			def stored(label):
				"""Store the record under LABEL, as an earlier setup did."""
				settings.write_text(json.dumps({json.dumps([label, "Follow"]): record}), encoding="utf-8")

			def rows():
				"""The stored settings."""
				return json.loads(settings.read_text(encoding="utf-8"))

			for label in ("Extra Game", "Old Game", "home", "Some forgotten label"):
				with self.subTest(label):
					stored(label)
					info = ledger.question_snapshot(include_exports=True)[3][n]["decision_export"]
					self.assertEqual((info["enabled"], info["path"]), (True, path))
					self.assertIn("on · " + path, topics.show(n))
					ledger.q_answer(n, "Answer under " + label, track=False)
					self.assertEqual(rows(), {now: record})
					self.assertIn("Answer under " + label, (self.code / path).read_text(encoding="utf-8"))
					ledger.item_reopen("q", n, text="Again")
					stored(label)
					topics.set_auto(n, True)
					self.assertEqual(rows(), {now: record})
			# A record the topic already has wins; the one under the old label is neither used nor lost, and the checkbox ends it.
			earlier = {**record, "token": "0" * 32}
			settings.write_text(json.dumps({now: record, json.dumps(["Old Game", "Follow"]): earlier}), encoding="utf-8")
			topics.set_auto(n, True)
			self.assertEqual(rows(), {now: record, json.dumps(["Old Game", "Follow"]): {**earlier, "enabled": False}})
			# A project name says where the record belongs even when its file is gone.
			(self.code / path).unlink()
			stored("Old Game")
			topics.set_auto(n, True)
			self.assertEqual(rows(), {now: record})
			# The question the file is named after left the topic: the label still names the project.
			second = ledger.q_add("Second", title="Second", project="extra", topic="Follow")
			ledger.chat_write("set", n, topic="Elsewhere")
			settings.write_text(json.dumps({json.dumps(["Old Game", "Follow"]): record}), encoding="utf-8")
			self.assertEqual(ledger.question_snapshot(include_exports=True)[3][second]["decision_export"]["path"], path)
			topics.set_auto(second, True)
			self.assertEqual(rows(), {now: record})
			# A record under a current project key stays there, even when no conversation is left in that project.
			ledger.chat_write("set", second, topic="Elsewhere")
			settings.write_text(json.dumps({now: record}), encoding="utf-8")
			third = ledger.q_add("Third", title="Third", project="home", topic="Follow")
			ledger.chat_write("set", n, topic="Follow")
			ledger.chat_write("set", n, project="home")
			ledger.q_answer(third, "Home answer", track=False)
			self.assertEqual(list(rows()), [now])

	@contextlib.contextmanager
	def export_fixture(self):
		"""A fresh ledger with the lock held, and clean docs folders in both projects."""
		m = self.m
		for folder in (self.code / "docs", self.home / "docs/decisions"):	# home/docs holds the fixture's ledger
			shutil.rmtree(folder, ignore_errors=True)
			self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
		with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {
			"MASTER_LEDGER_FILE": str(Path(folder) / "ledger.jsonl"), "MASTER_TASKS_FILE": str(Path(folder) / "tasks.md"),
			"MASTER_QUESTIONS_FILE": str(Path(folder) / "questions.md")}), \
		     mock.patch.object(m, "session_pid", return_value=os.getpid()), contextlib.redirect_stdout(io.StringIO()):
			m.write_lock({"pid": os.getpid(), "name": "fixture", "lstart": m.proc_start_time(os.getpid())})
			topics = m._submod("question_topics")
			yield m._submod("ledger"), topics
			# Two such ledgers can start with the same entry: the kit would take the next one for this one, moved, and use its export settings.
			shutil.rmtree(Path(topics.state_path()).parent, ignore_errors=True)

	def test_stored_exports_stay(self):
		"""An export whose topic left its project stays there: nothing turns on elsewhere, and a warning says so."""
		with self.export_fixture() as (ledger, topics):
			n = ledger.q_add("Prompt", title="Moved", project="home", topic="Stay")
			topics.set_auto(n, True)
			before = topics._load()
			ledger.q_edit(n, project="extra")
			other = ledger.q_add("Other", title="Other", project="extra", topic="Unrelated")
			ledger.q_answer(other, "Unrelated", track=False)
			ledger.q_answer(n, "Game answer", track=False)
			self.assertEqual(topics._load(), before)
			self.assertEqual(list((self.code / "docs").rglob("*.md")), [])
			info = ledger.question_snapshot(include_exports=True)[3][n]["decision_export"]
			self.assertFalse(info["enabled"])
			self.assertIn('stays with "home"', info["warning"])
			self.assertIn('stays with "home"', topics.show(n))
			self.assertEqual(ledger.question_snapshot(include_exports=True)[3][other]["decision_export"]["warning"], "")
			# Turned on here, it is a new export of this project; the old settings stay.
			self.assertEqual(topics.set_auto(n, True)["decision_export"]["warning"], "")
			rows = topics._load()
			self.assertEqual(len(rows), 2)
			self.assertEqual(rows[json.dumps(["home", "Stay"])], before[json.dumps(["home", "Stay"])])
			self.assertNotEqual(rows[json.dumps(["extra", "Stay"])]["token"], rows[json.dumps(["home", "Stay"])]["token"])
			# Settings of its own, also turned off or without a warning field, end the note about the other project.
			topics.set_auto(n, False)
			self.assertEqual(topics.show(n), "")
			rows = topics._load()
			del rows[json.dumps(["extra", "Stay"])]["warning"]
			topics._save(rows)
			self.assertEqual(ledger.question_snapshot(include_exports=True)[3][n]["decision_export"]["warning"], "")
		with self.export_fixture() as (ledger, topics):
			n = ledger.q_add("Prompt", title="Off", project="home", topic="Off")
			topics.set_auto(n, True)
			topics.set_auto(n, False)
			ledger.q_edit(n, project="extra")
			self.assertEqual(ledger.question_snapshot(include_exports=True)[3][n]["decision_export"]["warning"], "")
			self.assertEqual(topics.show(n), "")

	def test_stored_exports_proof(self):
		"""Settings under "home" follow to another project only when the export's own file is there and not at home."""
		with self.export_fixture() as (ledger, topics):
			n = ledger.q_add("Prompt", title="Game", project="extra", topic="Proof")
			topics.set_auto(n, True)
			now, old = json.dumps(["extra", "Proof"]), json.dumps(["home", "Proof"])
			record = topics._load()[now]
			file = self.code / "docs/decisions" / record["path"]
			here = self.home / "docs/decisions" / record["path"]
			at_home = ledger.q_add("Home prompt", title="Home", project="home", topic="Proof")

			def stored():
				"""Store the settings as the set-up before the game had its own key did; return them after a write."""
				topics._save({old: record})
				ledger.q_answer(n, "Answer", track=False)
				rows = topics._load()
				ledger.item_reopen("q", n, text="Again")
				return rows

			self.assertEqual(stored(), {now: record})
			here.parent.mkdir(parents=True)
			here.write_bytes(file.read_bytes())
			self.assertEqual(list(stored()), [old])
			# Two projects hold the file under a label that names neither: no proof, so it stays.
			unlisted = json.dumps(["Forgotten", "Proof"])
			topics._save({unlisted: record})
			ledger.q_answer(n, "Answer", track=False)
			self.assertEqual(list(topics._load()), [unlisted])
			ledger.item_reopen("q", n, text="Again")
			here.unlink()
			# Settings of another project whose topic has its conversation raise no warning.
			topics._save({now: record})
			warnings = [x["decision_export"]["warning"] for x in ledger.question_snapshot(include_exports=True)[3].values()]
			self.assertEqual(warnings, ["", ""])
			root_copy = self.code / record["path"]
			file.replace(root_copy)
			earlier = {k: v for k, v in record.items() if k != "moved"}
			topics._save({old: earlier})
			ledger.q_answer(n, "Answer", track=False)
			self.assertEqual(list(topics._load()), [now])
			self.assertTrue(file.is_file())
			self.assertFalse(root_copy.exists())
			ledger.item_reopen("q", n, text="Again")
			# The root copy counts under its own name when the export has taken another one since.
			suffixed = file.with_name(f"decisions-Q{n}-2.md")
			file.replace(root_copy)
			topics._save({old: {**earlier, "old": root_copy.name, "path": suffixed.name}})
			ledger.q_answer(n, "Suffixed", track=False)
			self.assertEqual(list(topics._load()), [now])
			self.assertIn("Suffixed", suffixed.read_text(encoding="utf-8"))
			self.assertFalse(root_copy.exists())
			ledger.item_reopen("q", n, text="Again")
			suffixed.replace(file)
			# A copy in a project that has only other topics is no second proof.
			here.write_bytes(file.read_bytes())
			ledger.chat_write("set", at_home, topic="Elsewhere")
			topics._save({unlisted: record})
			ledger.q_answer(n, "Answer", track=False)
			self.assertEqual(list(topics._load()), [now])
			ledger.item_reopen("q", n, text="Again")
			here.unlink()
			file.unlink()
			self.assertEqual(list(stored()), [old])
			self.assertFalse(file.exists())

	def test_stored_exports_removed_project(self):
		"""Topics of a project that left the configuration keep their settings and disturb no other project's."""
		m = self.m
		gone = self.code.parent / "gone"
		gone.mkdir()
		self.addCleanup(shutil.rmtree, gone, ignore_errors=True)
		with self.export_fixture() as (ledger, topics):
			with mock.patch.dict(m.CONFIG["projects"], gone={"folder": str(gone)}), \
			     mock.patch.dict(m.PROJECTS.rows, gone={"folder": str(gone), "name": "gone"}):
				left = ledger.q_add("Prompt", title="Left", project="gone", topic="Shared")
				topics.set_auto(left, True)
			mine = ledger.q_add("Prompt", title="Mine", project="home", topic="Shared")
			topics.set_auto(mine, True)
			ledger.q_add("Prompt", title="Other", project="extra", topic="Shared")
			rows = topics._load()
			self.assertEqual(list(rows), [json.dumps(["gone", "Shared"]), json.dumps(["home", "Shared"])])
			# Another project even holds the file of the removed one: its topic has its conversation, so the settings stay.
			copy = self.code / "docs/decisions" / rows[json.dumps(["gone", "Shared"])]["path"]
			copy.parent.mkdir(parents=True)
			copy.write_bytes((gone / "docs/decisions" / copy.name).read_bytes())
			saved = copy.read_bytes()
			self.assertEqual(ledger.question_snapshot(include_exports=True)[3][mine]["decision_export"]["warning"], "")
			ledger.q_answer(mine, "Home answer", track=False)
			self.assertEqual(topics._load(), rows)
			self.assertEqual(copy.read_bytes(), saved)
			home_file = self.home / "docs/decisions" / rows[json.dumps(["home", "Shared"])]["path"]
			self.assertIn("Home answer", home_file.read_text(encoding="utf-8"))
			# Its question joins the home project's topic: that export is written, the other one says why it is not.
			copy.unlink()
			ledger.q_answer(left, "Joining answer", track=False)
			ledger.chat_write("set", left, project="home")
			self.assertIn("Joining answer", home_file.read_text(encoding="utf-8"))
			self.assertEqual(topics._load()[json.dumps(["gone", "Shared"])]["warning"],
			                 f"Could not write decisions-Q{left}.md: unknown project: gone")

	def test_stored_exports_names_without_folders(self):
		"""With names only, settings under an old name, alias or key follow their topic; a current or unlisted label keeps them."""
		m = self.m
		first = {"project_name": "Alpha", "project_aliases": [], "projects": {"tools": {"name": "Build Tools"}}}
		renamed = {"project_name": "Beta", "project_aliases": ["Alpha"], "projects": {"tools": {"name": "Kit Tools", "aliases": ["Build Tools"]}}}
		with self.export_fixture() as (ledger, topics), mock.patch.object(m, "PROJECTS", None), mock.patch.dict(m.CONFIG, first):
			def state(n):
				"""What the panel shows for Q<n>."""
				return ledger.question_snapshot(include_exports=True)[3][n]["decision_export"]

			names = {ledger.q_add("Prompt", title=label, project=label, topic="Names"): label for label in ("Alpha", "Build Tools")}
			paths = {n: topics.set_auto(n, True)["path"] for n in names}
			before = topics._load()
			self.assertEqual([json.loads(index)[0] for index in before], ["Alpha", "Build Tools"])
			m.CONFIG.update(renamed)
			new = dict(zip(names, ("Beta", "Kit Tools")))
			for n, label in new.items():
				with self.subTest(label):
					self.assertEqual(state(n), {"enabled": True, "path": paths[n], "warning": ""})
					self.assertIn("on · " + paths[n], topics.show(n))
					ledger.q_answer(n, "Answer of " + label, track=False)
					self.assertIn("Answer of " + label, (self.home / paths[n]).read_text(encoding="utf-8"))
			beta, tools = names
			moved = dict(zip((json.dumps([label, "Names"]) for label in new.values()), before.values()))
			self.assertEqual(topics._load(), moved)
			record = moved[json.dumps(["Beta", "Names"])]
			for label, found in (("home", False), ("beta", True), ("Forgotten", False)):	# "home": the export of both, so of neither alone
				with self.subTest(label):
					topics._save({json.dumps([label, "Names"]): record})
					self.assertEqual(state(beta)["enabled"], found)
					self.assertFalse(state(tools)["enabled"])
			# The last question of a topic leaves for another project: the settings stay, nothing turns on there.
			topics._save({json.dumps(["Beta", "Names"]): record})
			ledger.chat_write("set", beta, project="Kit Tools")
			saved = (self.home / paths[beta]).read_bytes()
			ledger.item_reopen("q", tools, text="Again")
			ledger.q_answer(tools, "Later answer", track=False)
			self.assertEqual(topics._load(), {json.dumps(["Beta", "Names"]): record})
			self.assertFalse(state(tools)["enabled"])
			self.assertEqual((self.home / paths[beta]).read_bytes(), saved)
			# A label with a conversation of its own stays, and so does one without any conversation.
			rows = {json.dumps(["Alpha", "Names"]): record}
			earlier, current = ({"topic": "Names", "project": label} for label in ("Alpha", "Beta"))
			for threads, found in (({1: earlier, 2: current}, []), ({2: current}, list(rows))):
				self.assertEqual(topics._find(rows, ("Beta", "Names"), topics._groups(threads)), (found, ""))

	def test_stored_exports_name_is_other_key(self):
		"""The name of one project that is also another project's key keeps its settings, with and without folders."""
		m = self.m
		config = {"project_name": "Extra", "projects": {"extra": {"folder": str(self.code), "name": "Added Game"}}}
		with self.export_fixture() as (ledger, topics), mock.patch.dict(m.CONFIG, config):
			for registry, project in ((m.PROJECTS, "extra"), (None, "Added Game")):
				with self.subTest(project), mock.patch.object(m, "PROJECTS", registry):
					n = ledger.q_add("Prompt", title=project, project=project, topic="Shared name")
					topics._save({json.dumps(["Extra", "Shared name"]): {"enabled": True, "stem": "decisions-Q1", "path": "decisions-Q1.md", "token": "1" * 32}})
					before = topics._load()
					self.assertFalse(ledger.question_snapshot(include_exports=True)[3][n]["decision_export"]["enabled"])
					ledger.q_answer(n, "Answer", track=False)
					self.assertEqual(topics._load(), before)
			for root in (self.home, self.code):
				self.assertEqual(list((root / "docs").rglob("decisions-Q*.md")), [])

	@staticmethod
	def saved_export(token="1", n=1, **fields):
		"""Settings of an enabled export named after Q<n>, as the kit stores them."""
		return {"schema": 1, "warning": "", "enabled": True, "stem": f"decisions-Q{n}", "path": f"decisions-Q{n}.md", "token": token * 32, **fields}

	def exported_file(self, topics, folder, record, name=None):
		"""Create the file of RECORD, with its ownership marker, in FOLDER."""
		folder.mkdir(parents=True, exist_ok=True)
		file = folder / (name or record["path"])
		file.write_bytes(topics._marker(record["token"]) + b"Exported\n")
		self.addCleanup(file.unlink, missing_ok=True)
		return file

	def export_state(self, ledger, n):
		"""What the panel shows for Q<n>."""
		return ledger.question_snapshot(include_exports=True)[3][n]["decision_export"]

	def test_stored_exports_name_only(self):
		"""Settings of a project without a folder follow it to the home folder only while the topic is its own there."""
		m = self.m
		config = {"project_name": "Alpha", "project_aliases": ["Old Alpha"], "projects": {
			"extra": {"folder": str(self.code)}, "tools": {"name": "Kit Tools", "aliases": ["Tool Box"]}, "more": {"name": "More Tools"}}}
		cases = (("Tool Box", ["Kit Tools"], True), ("tools", ["Kit Tools"], True), ("Old Alpha", ["Alpha"], True),
		         ("Tool Box", ["Alpha"], False), ("Tool Box", ["More Tools"], False), ("Tool Box", ["Alpha", "Kit Tools"], False),
		         ("Old Alpha", ["Kit Tools"], False), ("Forgotten", ["Alpha"], False))
		for label, projects, found in cases:
			with self.subTest(label=label, projects=projects), self.export_fixture() as (ledger, topics), mock.patch.dict(m.CONFIG, config):
				asked = [ledger.q_add("Prompt", title=p, project=p, topic="Plans") for p in projects]
				ledger.q_add("Prompt", title="Elsewhere", project="More Tools", topic="Elsewhere")	# another topic says nothing about this one
				record = self.saved_export()
				file = self.exported_file(topics, self.home / "docs/decisions", record)
				before = {json.dumps([label, "Plans"]): record}
				topics._save(before)
				for n in asked:
					info = self.export_state(ledger, n)
					self.assertEqual(info["enabled"], found)
					self.assertEqual(info["warning"], "" if found else f'The automatic export of this topic stays with "{label}". '
					                 "Turn it on here to write it for this project.")
					ledger.q_answer(n, "Answer", track=False)
				self.assertEqual(list(topics._load()), [json.dumps(["home", "Plans"])] if found else list(before))
				self.assertEqual("> Answer" in file.read_text(encoding="utf-8"), found)
		# A question without a project label is the home project's.
		with mock.patch.dict(m.CONFIG, config):
			topics, threads = m._submod("question_topics"), {1: {"topic": "Plans", "project": "", "project_id": "home"}}
			for label, found in (("Old Alpha", True), ("Tool Box", False)):
				rows = {json.dumps([label, "Plans"]): record}
				self.assertEqual(topics._find(rows, ("home", "Plans"), topics._groups(threads))[0], list(rows) if found else [])

	def test_stored_exports_several(self):
		"""Of several old settings of one topic, an enabled one and then the last written one is used; the others are kept and reported."""
		m = self.m
		old, older, now = (json.dumps([label, "Follow"]) for label in ("Old Game", "Older Game", "extra"))
		with mock.patch.dict(m.CONFIG["projects"]["extra"], name="Extra Game", aliases=["Old Game", "Older Game"]):
			first, second = self.saved_export("1", warning=""), self.saved_export("2", path="decisions-Q1-2.md", warning="")
			for rows, used, stays in (({older: {**first, "enabled": False}, old: second}, second, older),
			                          ({old: second, older: {**first, "enabled": False}}, second, older),
			                          ({older: first, old: {**second, "enabled": False}}, first, old)):
				with self.subTest(rows), self.export_fixture() as (ledger, topics):
					n = ledger.q_add("Prompt", title="Follow", project="extra", topic="Follow")
					for age, record in enumerate((second, first)):	# the file of the disabled one is newer in two of the cases
						os.utime(self.exported_file(topics, self.code / "docs/decisions", record), (10 ** 9 + age, 10 ** 9 + age))
					topics._save(rows)
					self.assertEqual(self.export_state(ledger, n), {"enabled": True, "path": "docs/decisions/" + used["path"], "warning": ""})
					ledger.q_answer(n, "Answer", track=False)
					after = topics._load()
					self.assertEqual(after[now]["token"], used["token"])
					self.assertEqual({k: v for k, v in after.items() if k != now}, {stays: rows[stays]})
					self.assertIn("> Answer", (self.code / "docs/decisions" / used["path"]).read_text(encoding="utf-8"))
			for rows in ({older: first, old: second}, {old: second, older: first}):
				for newest, left in ((first, second), (second, first)):
					for enabled in (True, False):
						with self.subTest(rows=list(rows), newest=newest["path"], enabled=enabled), self.export_fixture() as (ledger, topics):
							n = ledger.q_add("Prompt", title="Follow", project="extra", topic="Follow")
							for record, stamp in ((newest, 10 ** 9 + 1), (left, 10 ** 9)):
								os.utime(self.exported_file(topics, self.code / "docs/decisions", record), (stamp, stamp))
							topics._save(rows)
							ledger.q_answer(n, "Answer", track=False)
							stays = next(k for k, v in rows.items() if v is left)
							self.assertEqual({k: v["token"] for k, v in topics._load().items()}, {now: newest["token"], stays: left["token"]})
							info = self.export_state(ledger, n)
							self.assertEqual((info["enabled"], info["path"]), (True, "docs/decisions/" + newest["path"]))
							self.assertIn(f'An earlier export of this topic, {left["path"]} (stored under "{json.loads(stays)[0]}")', info["warning"])
							self.assertTrue(topics.show(n).endswith(info["warning"]), topics.show(n))
							# Either choice at the checkbox ends the note; nothing is lost.
							topics.set_auto(n, enabled)
							self.assertEqual(self.export_state(ledger, n), {**info, "enabled": enabled, "warning": ""})
							self.assertEqual({k: (v["token"], v["enabled"]) for k, v in topics._load().items()},
							                 {now: (newest["token"], enabled), stays: (left["token"], False)})
			# Without any file, the order in the settings file does not matter either. A topic with settings of its own keeps them.
			for rows in ({old: second, older: first}, {older: first, old: second}):
				with self.subTest("no file", rows=list(rows)), self.export_fixture() as (ledger, topics):
					n = ledger.q_add("Prompt", title="Follow", project="extra", topic="Follow")
					topics._save(rows)
					ledger.q_answer(n, "Answer", track=False)
					self.assertEqual({k: v["token"] for k, v in topics._load().items()}, {now: first["token"], old: second["token"]})
					topics._save({now: {**second, "warning": "Could not write"}, older: first})
					self.assertEqual(self.export_state(ledger, n)["warning"], "Could not write")
					self.assertTrue(topics.show(n).endswith("Could not write"), topics.show(n))
			# Settings under "home" belong to the home project's topic, archived or not, unless their file is in the other project.
			home = json.dumps(["home", "Follow"])
			for archived in (False, True):
				for place, left in ((self.home, False), (self.code, True)):
					with self.subTest(archived=archived, left=left), self.export_fixture() as (ledger, topics):
						at_home = ledger.q_add("Prompt", title="Home", project="home", topic="Follow")
						if archived:
							self.archive(ledger, at_home)
						n = ledger.q_add("Prompt", title="Follow", project="extra", topic="Follow")
						self.exported_file(topics, place / "docs/decisions", first)
						topics._save({home: first, now: second})
						self.assertEqual('(stored under "home")' in self.export_state(ledger, n)["warning"], left)
						topics.set_auto(n, False)
						self.assertEqual(topics._load()[home]["enabled"], not left)
			# An earlier export is reported at its own project's topic only.
			with self.export_fixture() as (ledger, topics):
				n = ledger.q_add("Prompt", title="Follow", project="extra", topic="Follow")
				at_home = ledger.q_add("Prompt", title="Home", project="home", topic="Follow")
				topics._save({home: self.saved_export("3"), now: second, old: first})
				self.assertEqual([bool(self.export_state(ledger, asked)["warning"]) for asked in (at_home, n)], [False, True])
				topics.set_auto(at_home, True)
				self.assertTrue(topics._load()[old]["enabled"])

	def test_stored_exports_archived_and_written(self):
		"""Archived conversations count in the panel, the active copy wins, and of several files the last written one decides."""
		m = self.m
		with self.export_fixture() as (ledger, topics), mock.patch.dict(m.CONFIG, {"project_name": "Alpha"}):
			at_home = ledger.q_add("Prompt", title="Home", project="home", topic="Plans")
			topics._save({json.dumps(["home", "Plans"]): self.saved_export(n=at_home)})
			self.archive(ledger, at_home)
			n = ledger.q_add("Prompt", title="Game", project="extra", topic="Plans")
			self.assertEqual(self.export_state(ledger, n)["warning"], "")
			# The same question active under another topic than in the archive.
			thread = ledger.question_threads(ledger.archived_question_events())[at_home]
			shutil.rmtree(self.home / "docs/decisions")	# no file left that would prove the project
			topics._save({json.dumps(["home", "Renamed"]): self.saved_export(n=at_home)})
			self.assertTrue(topics.statuses({at_home: {**thread, "topic": "Renamed"}})[at_home]["enabled"])
		# Without a list of projects the archive is still read for the lowest number of a topic without settings.
		with self.export_fixture() as (ledger, topics), mock.patch.object(m, "PROJECTS", None), mock.patch.object(topics.names, "of", return_value=None):
			low = ledger.q_add("Prompt", title="Low", project="home", topic="Numbers")
			self.archive(ledger, low)
			n = ledger.q_add("Prompt", title="High", project="home", topic="Numbers")
			set_up = ledger.q_add("Prompt", title="Set", project="home", topic="Set up")
			topics._save({json.dumps(["home", "Set up"]): self.saved_export(n=set_up)})
			self.assertEqual(self.export_state(ledger, n)["path"], f"docs/decisions/decisions-Q{low}.md")
		# Files of each record as (at the root, change time): the first record is the one that must be used.
		base = 10 ** 18
		cases = {"one has no file": ([(False, base)], []), "root is newer": ([(False, base), (True, base + 4 * 10 ** 9)], [(False, base + 2 * 10 ** 9)]),
		         "folder is newer": ([(False, base + 4 * 10 ** 9), (True, base)], [(False, base + 2 * 10 ** 9)]),
		         "within one second": ([(False, base + 200)], [(False, base + 100)])}	# NTFS keeps 100 ns
		old, older = (json.dumps([label, "Follow"]) for label in ("Old Game", "Older Game"))
		with mock.patch.dict(m.CONFIG["projects"]["extra"], name="Extra Game", aliases=["Old Game", "Older Game"]):
			for case, files in cases.items():
				for used, other in ((old, older), (older, old)):	# the key order must not decide
					with self.subTest(case, used=used), self.export_fixture() as (ledger, topics):
						n = ledger.q_add("Prompt", title="Follow", project="extra", topic="Follow")
						records = {used: self.saved_export("1"), other: self.saved_export("2", path="decisions-Q1-2.md")}
						for record, written in zip(records.values(), files):
							for at_root, stamp in written:
								folder = self.code if at_root else self.code / "docs/decisions"
								os.utime(self.exported_file(topics, folder, record), ns=(stamp, stamp))
						topics._save(records)
						self.assertTrue(self.export_state(ledger, n)["path"].endswith(records[used]["path"]))
		# A project that is no longer listed has no folder to look into: the home folder's file proves nothing for it.
		with self.export_fixture() as (ledger, topics):
			gone = {"gone": {"folder": str(self.code.parent / "gone"), "name": "gone"}}
			with mock.patch.dict(m.CONFIG["projects"], gone), mock.patch.dict(m.PROJECTS.rows, gone):
				ledger.q_add("Prompt", title="Gone", project="gone", topic="Left")
			n = ledger.q_add("Prompt", title="Here", project="extra", topic="Left")
			for root in (self.home, self.code):
				self.exported_file(topics, root / "docs/decisions", self.saved_export())
			topics._save({json.dumps(["Forgotten", "Left"]): self.saved_export()})
			self.assertTrue(self.export_state(ledger, n)["enabled"])

	def test_stored_exports_found_in_one_write(self):
		"""One write brings every export that is found again up to date, with what each topic held before it."""
		m = self.m
		with mock.patch.dict(m.CONFIG["projects"]["extra"], name="Extra Game", aliases=["Old Game"]):
			with self.export_fixture() as (ledger, topics):
				topics_now = ("Alpha", "Beta", "Gamma")
				asked = {t: ledger.q_add("Prompt", title=t, project="extra", topic=t) for t in topics_now}
				for t, n in asked.items():
					ledger.q_answer(n, "Decided in " + t, track=False)
				files = {t: self.exported_file(topics, self.code / "docs/decisions", self.saved_export(str(i), i)) for i, t in enumerate(topics_now, 1)}
				topics._save({json.dumps(["Old Game", t]): self.saved_export(str(i), i) for i, t in enumerate(topics_now, 1)})
				ledger.chat_write("set", asked["Beta"], topic="Elsewhere")	# the last question of the second topic leaves
				self.assertIn("> Decided in Beta", files["Beta"].read_text(encoding="utf-8"))
				self.assertEqual(sorted(json.loads(i)[0] for i in topics._load()), ["extra"] * 3)
		# The home project's question of the topic is in the archive: the name-only project's export is not moved to the shared folder.
		config = {"project_name": "Alpha", "projects": {"extra": {"folder": str(self.code)}, "tools": {"name": "Kit Tools", "aliases": ["Tool Box"]}}}
		with self.export_fixture() as (ledger, topics), mock.patch.dict(m.CONFIG, config):
			self.archive(ledger, ledger.q_add("Prompt", title="Home", project="Alpha", topic="Shared"))
			n = ledger.q_add("Prompt", title="Tools", project="Kit Tools", topic="Shared")
			record = self.saved_export()
			self.exported_file(topics, self.home / "docs/decisions", record)
			topics._save({json.dumps(["Tool Box", "Shared"]): record})
			self.assertFalse(self.export_state(ledger, n)["enabled"])
			ledger.q_answer(n, "Answer", track=False)
			self.assertEqual(topics._load(), {json.dumps(["Tool Box", "Shared"]): record})
		# A root copy with a suffix is found again under its own name; a copy made by hand at the next name stays.
		with self.export_fixture() as (ledger, topics):
			n = ledger.q_add("Prompt", title="Suffix", project="extra", topic="Suffix")
			record = self.saved_export(path="decisions-Q1-2.md")
			root = self.exported_file(topics, self.code, record)
			topics._save({json.dumps(["extra", "Suffix"]): record})
			ledger.q_answer(n, "Answer", track=False)
			self.assertTrue((self.code / "docs/decisions/decisions-Q1-2.md").is_file())
			self.assertFalse(root.exists())
		with self.export_fixture() as (ledger, topics):
			n = ledger.q_add("Prompt", title="Copy", project="extra", topic="Copy")
			record = self.saved_export(moved=True)
			folder = self.code / "docs/decisions"
			copy = self.exported_file(topics, folder, record, "decisions-Q1-2.md")
			self.exported_file(topics, folder, record).write_bytes(b"Independent notes")
			before = copy.read_bytes()
			topics._save({json.dumps(["extra", "Copy"]): record})
			ledger.q_answer(n, "Answer", track=False)
			self.assertEqual(copy.read_bytes(), before)
			self.assertIn("> Answer", (folder / "decisions-Q1-3.md").read_text(encoding="utf-8"))
			(folder / "decisions-Q1-3.md").unlink()

	def test_stored_exports_key_is_other_alias(self):
		"""The key of a project without a folder that is another project's alias is in doubt: the export is not turned on for the home project."""
		config = {"project_name": "Alpha", "projects": {"extra": {"folder": str(self.code), "aliases": ["tools"]}, "tools": {}}}
		with self.export_fixture() as (ledger, topics), mock.patch.dict(self.m.CONFIG, config):
			n = ledger.q_add("Prompt", title="Home", project="home", topic="Shared")
			topics._save({json.dumps(["tools", "Shared"]): self.saved_export()})
			info = self.export_state(ledger, n)
			self.assertFalse(info["enabled"])
			self.assertIn('stays with "tools"', info["warning"])

	def test_stored_exports_two_topics_in_one_write(self):
		"""One write that touches questions of two topics writes the exports of both."""
		with self.export_fixture() as (ledger, topics):
			asked = [ledger.q_add("Prompt", title=t, project="extra", topic=t) for t in ("First", "Second")]
			files = [self.code / topics.set_auto(n, True)["path"] for n in asked]
			for file in files:
				file.unlink()
			topics.refresh(ledger.ledger_events(False), archived=asked)
			self.assertEqual([file.is_file() for file in files], [True, True])

	def test_stored_exports_after_others(self):
		"""Settings that stay, wherever they are stored, stop neither the ones after them nor their note."""
		config = {"project_name": "Extra", "projects": {"extra": {"folder": str(self.code), "name": "Added Game", "aliases": ["Old Game"]}}}
		with self.export_fixture() as (ledger, topics), mock.patch.dict(self.m.CONFIG, config):
			n = ledger.q_add("Prompt", title="Follow", project="extra", topic="Follow")
			ledger.q_add("Prompt", title="Current", project="extra", topic="Current")
			first = ["Review", *(json.dumps(pair) for pair in (("extra", "Current"), ("Extra", "Doubt"), ("Forgotten", "Proof")))]
			topics._save({**{index: self.saved_export(str(i)) for i, index in enumerate(first)}, json.dumps(["Old Game", "Follow"]): self.saved_export("a")})
			ledger.q_answer(n, "Answer", track=False)
			self.assertEqual(list(topics._load()), [*first, json.dumps(["extra", "Follow"])])
			topics._save({json.dumps(["home", "Other"]): self.saved_export("1"), json.dumps(["home", "Follow"]): self.saved_export("2")})
			self.assertIn('stays with "home"', self.export_state(ledger, n)["warning"])
			self.assertIn('stays with "home"', topics.show(n))
		# The name of an added project that is another one's key is in doubt like the home project's name.
		config = {"project_name": "Alpha", "projects": {"extra": {"folder": str(self.code), "name": "Added Game"}, "other": {"name": "Extra"}}}
		with self.export_fixture() as (ledger, topics), mock.patch.dict(self.m.CONFIG, config):
			n = ledger.q_add("Prompt", title="Follow", project="extra", topic="Follow")
			before = {json.dumps(["Extra", "Follow"]): self.saved_export()}
			topics._save(before)
			self.assertFalse(self.export_state(ledger, n)["enabled"])
			ledger.q_answer(n, "Answer", track=False)
			self.assertEqual(topics._load(), before)

	def test_stored_exports_first_write(self):
		"""The first write after a project was renamed finds the settings whatever it does to the topic."""
		m = self.m
		old, now = json.dumps(["Old Game", "Follow"]), json.dumps(["extra", "Follow"])
		with mock.patch.dict(m.CONFIG["projects"]["extra"], name="Extra Game", aliases=["Old Game"]):
			def ask(ledger, topic, answer=None):
				"""A question of the added project, answered with ANSWER."""
				n = ledger.q_add("Prompt", title=topic, project="extra", topic=topic)
				if answer:
					ledger.q_answer(n, answer, track=False)
				return n

			with self.subTest("a question joins an empty topic"), self.export_fixture() as (ledger, topics):
				n = ask(ledger, "Decided", "Joining answer")
				topics._save({old: self.saved_export()})
				ledger.chat_write("set", n, topic="Follow")
				self.assertEqual(list(topics._load()), [now])
				self.assertIn("Joining answer", (self.code / "docs/decisions/decisions-Q1.md").read_text(encoding="utf-8"))
			for target, stored in (("Elsewhere", now), ("New label", json.dumps(["extra", "New label"]))):
				with self.subTest("the last question leaves", target=target), self.export_fixture() as (ledger, topics):
					ask(ledger, "Elsewhere")
					n = ask(ledger, "Follow", "Leaving answer")
					topics.set_auto(n, True)
					file = self.code / "docs/decisions" / f"decisions-Q{n}.md"
					topics._save({old: topics._load()[now]})
					ledger.chat_write("set", n, topic=target)
					self.assertEqual(list(topics._load()), [stored])
					self.assertEqual("Leaving answer" in file.read_text(encoding="utf-8"), target == "New label")
			with self.subTest("archived"), self.export_fixture() as (ledger, topics):
				self.archive(ledger, ask(ledger, "Follow"))
				topics._save({old: self.saved_export()})
				ask(ledger, "Unrelated", "Answer")
				self.assertEqual(list(topics._load()), [now])
				# Found again, the export holds what was decided while its settings were not in use.
				self.assertIn("Archived answer", (self.code / "docs/decisions/decisions-Q1.md").read_text(encoding="utf-8"))
			with self.subTest("switched off"), self.export_fixture() as (ledger, topics):
				n = ask(ledger, "Follow")
				topics._save({old: self.saved_export(enabled=False)})
				ledger.q_answer(n, "Answer", track=False)
				self.assertEqual(topics._load(), {old: self.saved_export(enabled=False)})
				topics._save({old: self.saved_export()})
				self.assertFalse(topics.set_auto(n, False)["decision_export"]["enabled"])
				self.assertEqual([(k, v["enabled"]) for k, v in topics._load().items()], [(old, False)])
				self.assertTrue(topics.set_auto(n, True)["decision_export"]["enabled"])
				self.assertEqual([(k, v["enabled"]) for k, v in topics._load().items()], [(now, True)])

	def test_stored_exports_any_order(self):
		"""Panel, q-show, checkbox and the next write use the same settings, whatever their order in the file."""
		old, home, extra = (json.dumps([label, "Plans"]) for label in ("Old Alpha", "home", "extra"))
		stored = {old: self.saved_export("1"), home: self.saved_export("2", n=2)}
		with mock.patch.dict(self.m.CONFIG, {"project_name": "Alpha", "project_aliases": ["Old Alpha"]}):
			for order in ((old, home), (home, old)):
				for first in ("write", "checkbox"):
					with self.subTest(order=order, first=first), self.export_fixture() as (ledger, topics):
						game, mine = (ledger.q_add("Prompt", title=p, project=p, topic="Plans") for p in ("extra", "home"))
						self.exported_file(topics, self.code / "docs/decisions", stored[home])
						self.exported_file(topics, self.home / "docs/decisions", stored[old])
						topics._save({index: stored[index] for index in order})
						paths = {game: "docs/decisions/decisions-Q2.md", mine: "docs/decisions/decisions-Q1.md"}
						for _ in range(2):
							for n, path in paths.items():
								self.assertEqual(self.export_state(ledger, n), {"enabled": True, "path": path, "warning": ""})
								self.assertEqual(topics.show(n), "Export decisions: on · " + path)
							if first == "checkbox":
								self.assertEqual(topics.set_auto(mine, True)["path"], paths[mine])
							ledger.q_add("Prompt", title="Unrelated", project="home", topic="Unrelated")
							self.assertEqual({k: v["token"] for k, v in topics._load().items()}, {extra: "2" * 32, home: "1" * 32})

	def test_stored_exports_catch_up(self):
		"""An export found again holds the decisions made meanwhile, also after a click on another topic or a stopped write."""
		class Stop(BaseException):
			"""The end of the process."""
		with mock.patch.dict(self.m.CONFIG["projects"]["extra"], name="Extra Game", aliases=["Old Game"]):
			for case in ("on", "off", "stopped before the file", "stopped after the file"):
				with self.subTest(case), self.export_fixture() as (ledger, topics):
					n, other = (ledger.q_add("Prompt", title=t, project="extra", topic=t) for t in ("Found", "Other"))
					ledger.q_answer(n, "Meanwhile", track=False)
					file = self.exported_file(topics, self.code / "docs/decisions", self.saved_export())
					topics._save({json.dumps(["Old Game", t]): self.saved_export(str(i), i) for i, t in enumerate(("Found", "Other"), 1)})
					if case in ("on", "off"):
						topics.set_auto(other, case == "on")
					else:
						name = "_publish" if case == "stopped before the file" else "_put"
						with mock.patch.object(topics, name, side_effect=Stop), self.assertRaises(Stop):
							ledger.q_add("Prompt", title="Unrelated", project="extra", topic="Unrelated")
					ledger.q_add("Prompt", title="Unrelated", project="extra", topic="Unrelated")
					self.assertIn("> Meanwhile", file.read_text(encoding="utf-8"))
					self.assertIn(json.dumps(["extra", "Found"]), topics._load())

	def test_stored_exports_renamed_topic(self):
		"""A new label keeps the topic's export, also when obsolete settings of that label exist under an old project name."""
		draft, final, old = (json.dumps(pair) for pair in (("extra", "Draft"), ("extra", "Final"), ("Old Game", "Final")))
		with mock.patch.dict(self.m.CONFIG["projects"]["extra"], name="Extra Game", aliases=["Old Game"]):
			for enabled in (False, True):
				with self.subTest(enabled=enabled), self.export_fixture() as (ledger, topics):
					n = ledger.q_add("Prompt", title="Draft", project="extra", topic="Draft")
					ledger.q_answer(n, "Decided", track=False)
					path = topics.set_auto(n, True)["path"]
					obsolete = self.saved_export("a", n=9, enabled=enabled)
					self.exported_file(topics, self.code / "docs/decisions", obsolete)
					record = topics._load()[draft]
					topics._save({old: obsolete, draft: record})
					ledger.chat_write("set", n, topic="Final")
					self.assertEqual(topics._load(), {old: obsolete, final: record})
					info = self.export_state(ledger, n)
					self.assertEqual((info["enabled"], info["path"]), (True, path))
					self.assertEqual("decisions-Q9.md" in info["warning"], enabled)
					self.assertIn("> Decided", (self.code / path).read_text(encoding="utf-8"))

	def test_stored_exports_emptied_topic(self):
		"""Settings of a topic that lost its questions raise no note at another project's topic of the same label."""
		with self.export_fixture() as (ledger, topics):
			n = ledger.q_add("Prompt", title="Game", project="extra", topic="Review")
			topics.set_auto(n, True)
			ledger.q_add("Prompt", title="Stays", project="extra", topic="Elsewhere")
			ledger.chat_write("set", n, topic="Elsewhere")
			other = ledger.q_add("Prompt", title="Home", project="home", topic="Review")
			self.assertEqual(self.export_state(ledger, other)["warning"], "")
			self.assertEqual(topics.show(other), "")
			# The question itself comes here: now the note is about this topic.
			ledger.chat_write("set", n, topic="Review")
			ledger.chat_write("set", n, project="home")
			self.assertIn('stays with "extra"', self.export_state(ledger, other)["warning"])
			self.assertIn('stays with "extra"', topics.show(other))

	def test_stored_exports_former_folder(self):
		"""An export of a project that had no folder leaves the home folder once the project writes into its own."""
		m = self.m
		index = json.dumps(["New Game", "Plans"])
		with mock.patch.dict(m.CONFIG["projects"]["extra"], name="New Game"):
			for moved, place in ((False, self.home), (True, self.home / "docs/decisions")):
				with self.subTest(moved=moved), self.export_fixture() as (ledger, topics):
					with mock.patch.dict(m.CONFIG, projects={"extra": {"name": "New Game"}}), mock.patch.dict(m.PROJECTS.rows):
						del m.PROJECTS.rows["extra"]
						first, second = (ledger.q_add("Prompt", title="Game", project="New Game", topic="Plans") for _ in range(2))
						ledger.q_answer(first, "Game decision", track=False)
					record = self.saved_export(**({"moved": True} if moved else {}))
					former = self.exported_file(topics, place, record)
					own = self.exported_file(topics, place, self.saved_export("f"), "decisions-Q1-2.md")	# another export's
					topics._save({index: record})
					ledger.chat_write("set", first, project="New Game")
					file = self.code / "docs/decisions" / record["path"]
					self.assertIn("> Game decision", file.read_text(encoding="utf-8"))
					# One question is still stored in the home folder: the old file stays and is named.
					self.assertTrue(former.is_file())
					self.assertIn(f"The old export {former} stays", self.export_state(ledger, first)["warning"])
					self.assertIn(str(former), topics.show(first))
					ledger.chat_write("set", second, project="New Game")
					self.assertFalse(former.exists())
					self.assertTrue(own.is_file())
					self.assertEqual(self.export_state(ledger, first), {"enabled": True, "path": "docs/decisions/" + file.name, "warning": ""})
					self.assertEqual(topics._load(), {json.dumps(["extra", "Plans"]): {**record, "moved": True, "warning": ""}})

	def test_stored_exports_last_folder_removed(self):
		"""With names only, settings of the shared home folder follow to the home project's own topic; else a note says that they stay."""
		m = self.m
		config = {"project_name": "Alpha", "project_aliases": [], "projects": {"tools": {"name": "Build Tools"}}}
		for projects, found in ((["Alpha"], True), (["Build Tools"], False), (["Alpha", "Build Tools"], False)):
			with self.subTest(projects), self.export_fixture() as (ledger, topics), mock.patch.dict(m.CONFIG, config):
				asked = [ledger.q_add("Prompt", title=p, project=p, topic="Plans") for p in projects]
				file = self.home / topics.set_auto(asked[0], True)["path"]
				before = topics._load()
				self.assertEqual(list(before), [json.dumps(["home", "Plans"])])
				with mock.patch.object(m, "PROJECTS", None):
					for n in asked:
						info = self.export_state(ledger, n)
						self.assertEqual(info["enabled"], found)
						self.assertEqual('stays with "home"' in info["warning"], not found)
						self.assertEqual('stays with "home"' in topics.show(n), not found)
						ledger.q_answer(n, "Later answer", track=False)
					self.assertEqual("> Later answer" in file.read_text(encoding="utf-8"), found)
					self.assertEqual(list(topics._load()), [json.dumps(["Alpha", "Plans"])] if found else list(before))

	def archive(self, ledger, n):
		"""Answer Q<n> and move it to the archive."""
		ledger.q_answer(n, "Archived answer")
		ledger.q_handled([n])
		ledger.q_answer(n, "Finished", track=False, closure="master")
		with mock.patch.object(self.m, "post"):
			self.m._submod("archiver")._archive_ledger(None)
		self.assertNotIn(n, ledger.question_snapshot()[3])

	def test_stored_exports_archived(self):
		"""Archived questions keep their topic's export where it is, and an active copy counts before an archived one."""
		m = self.m
		with self.export_fixture() as (ledger, topics):
			n = ledger.q_add("Prompt", title="Home", project="home", topic="Shared")
			topics.set_auto(n, True)
			self.archive(ledger, n)
			other = ledger.q_add("Prompt", title="Other", project="extra", topic="Shared")
			self.assertEqual(self.export_state(ledger, other)["warning"], "")
			self.assertEqual(topics.show(other), "")
			self.assertIn("Export decisions: on", topics.show(n))
		with self.export_fixture() as (ledger, topics), mock.patch.dict(m.CONFIG["projects"]["extra"], name="Extra Game", aliases=["Old Game"]):
			n = ledger.q_add("Prompt", title="Both", project="extra", topic="Active label")
			threads = topics._threads()
			topics._save({json.dumps(["Old Game", "Active label"]): self.saved_export()})
			with mock.patch.object(ledger, "question_threads", return_value={n: {**threads[n], "topic": "Archived label"}}):
				self.assertTrue(topics.statuses(threads)[n]["enabled"])

	def test_stored_exports_bad_keys(self):
		"""A settings key that is no project and label is kept and ignored: questions, panel and q-show go on."""
		for i, bad in enumerate(("Review", '["extra"]', '["extra", "a", "b"]', '["extra", 1]', "[1, 2]", '[["extra"], "Good"]', '["extra", {}]', "null", "7", '{"a": 1, "b": 2}')):
			with self.subTest(bad), self.export_fixture() as (ledger, topics):
				n = ledger.q_add("Prompt", title="Good", project="extra", topic="Good")
				file = self.code / topics.set_auto(n, True)["path"]
				topics._save({bad: self.saved_export(f"{i:x}"), **topics._load()})
				other = ledger.q_add("Prompt", title="Other", project="extra", topic="Other")
				for asked in (n, other):
					ledger.q_answer(asked, "Answer", track=False)
				self.assertIn("> Answer", file.read_text(encoding="utf-8"))
				self.assertEqual(self.export_state(ledger, other), {"enabled": False, "path": f"docs/decisions/decisions-Q{other}.md", "warning": ""})
				self.assertEqual(topics.show(other), "")
				self.assertEqual(topics._load()[bad], self.saved_export(f"{i:x}"))

	def test_stored_exports_bad_old_name(self):
		"""A stored root name that is no name of this export is refused; no file outside the project is touched."""
		with self.export_fixture() as (ledger, topics):
			n = ledger.q_add("Prompt", title="Old", project="extra", topic="Old")
			topics.set_auto(n, True)
			index = json.dumps(["extra", "Old"])
			record = topics._load()[index]
			del record["moved"]
			outside = self.exported_file(topics, self.home, record, "notes.md")
			inside = self.code / "docs/decisions" / record["path"]
			before = inside.read_bytes()
			for name in (f"../{self.home.name}/notes.md", f"../../other/{record['path']}", "decisions-Q99.md",
			             f"decisions-Q{n}-notes.md", f"decisions-Q{n}.md.bak"):
				with self.subTest(name):
					rows = {index: {**record, "old": name}}
					Path(topics.state_path()).write_text(json.dumps(rows), encoding="utf-8")
					with contextlib.redirect_stderr(io.StringIO()) as err:
						ledger.q_answer(n, "Answer", track=False)
						self.assertIn("Invalid decision export settings", err.getvalue())
						self.assertIn("Invalid decision export settings", self.export_state(ledger, n)["warning"])
						self.assertEqual(json.loads(Path(topics.state_path()).read_text(encoding="utf-8")), rows)
						self.assertTrue(outside.is_file())
						self.assertEqual(inside.read_bytes(), before)
						ledger.item_reopen("q", n, text="Again")

	def test_stored_exports_false_proof(self):
		"""Only the export's own file in one listed project proves where it was turned on."""
		m = self.m
		home, extra, unlisted = (json.dumps([label, "Proof"]) for label in ("home", "extra", "Forgotten"))
		record = self.saved_export()
		for place in (self.code / "docs/decisions", self.code):
			with self.subTest("foreign file", place=place.name), self.export_fixture() as (ledger, topics):
				n = ledger.q_add("Prompt", title="Game", project="extra", topic="Proof")
				self.exported_file(topics, place, record).write_bytes(b"Independent notes")
				topics._save({home: record})
				self.assertFalse(self.export_state(ledger, n)["enabled"])
				ledger.q_answer(n, "Answer", track=False)
				self.assertEqual(topics._load(), {home: record})
				self.assertEqual((place / record["path"]).read_bytes(), b"Independent notes")
		with self.subTest("file at the home project's root"), self.export_fixture() as (ledger, topics):
			ledger.q_add("Prompt", title="Home", project="home", topic="Proof")
			n = ledger.q_add("Prompt", title="Game", project="extra", topic="Proof")
			at_root = self.exported_file(topics, self.home, record)
			copy = self.exported_file(topics, self.code / "docs/decisions", record)
			before = copy.read_bytes()
			topics._save({home: record})
			ledger.q_answer(n, "Answer", track=False)
			self.assertEqual(topics._load(), {home: record})
			self.assertFalse(self.export_state(ledger, n)["enabled"])
			self.assertEqual(copy.read_bytes(), before)
			at_root.unlink()
		with self.subTest("removed project"), self.export_fixture() as (ledger, topics):
			gone = {"gone": {"folder": str(self.code.parent / "gone"), "name": "gone"}}
			with mock.patch.dict(m.CONFIG["projects"], gone), mock.patch.dict(m.PROJECTS.rows, gone):
				ledger.q_add("Prompt", title="Gone", project="gone", topic="Proof")
			n = ledger.q_add("Prompt", title="Other", project="extra", topic="Other")
			topics._save({unlisted: record})
			ledger.q_answer(n, "Answer", track=False)
			self.assertEqual(topics._load(), {unlisted: record})
		with self.subTest("two projects with the file"), self.export_fixture() as (ledger, topics):
			third = self.code.parent / "third"
			self.addCleanup(shutil.rmtree, third, ignore_errors=True)
			row = {"third": {"folder": str(third), "name": "third"}}
			with mock.patch.dict(m.CONFIG["projects"], row), mock.patch.dict(m.PROJECTS.rows, row):
				for project, root in (("extra", self.code), ("third", third)):
					n = ledger.q_add("Prompt", title=project, project=project, topic="Proof")
					self.exported_file(topics, root / "docs/decisions", record)
				topics._save({unlisted: record})
				ledger.q_answer(n, "Answer", track=False)
				self.assertEqual(topics._load(), {unlisted: record})
		with self.subTest("two questions, and one without a topic"), self.export_fixture() as (ledger, topics):
			n = ledger.q_add("Prompt", title="One", project="extra", topic="Proof")
			ledger.q_add("Prompt", title="Two", project="extra", topic="Proof")
			free = ledger.q_add("Prompt", title="Free", project="extra")
			self.exported_file(topics, self.code / "docs/decisions", record)
			topics._save({home: record})
			self.assertTrue(self.export_state(ledger, n)["enabled"])
			self.assertEqual(topics.show(free), "")
			ledger.q_answer(n, "Answer", track=False)
			self.assertEqual(list(topics._load()), [extra])

	def test_stored_exports_shown_path(self):
		"""The shown path is the export's own file, also after a failed write under another name or in a removed project."""
		with self.export_fixture() as (ledger, topics):
			n = ledger.q_add("Prompt", title="Shown", project="extra", topic="Shown")
			index = json.dumps(["extra", "Shown"])
			record = self.saved_export(old="decisions-Q1.md", path="decisions-Q1-2.md")
			root = self.exported_file(topics, self.code, record, "decisions-Q1.md")
			topics._save({index: record})
			foreign = self.exported_file(topics, self.code / "docs/decisions", record)
			foreign.write_bytes(b"Independent notes")	# the root copy is still the only one of the export
			self.assertEqual(self.export_state(ledger, n)["path"], root.name)
			foreign.unlink()
			with mock.patch.object(topics, "_ours", return_value=True):	# a file removed by a writer between the check and the time
				self.assertEqual(topics._written("extra", self.saved_export(n=99)), [])
			self.assertIn("on · " + root.name, topics.show(n))
			moved = self.saved_export(moved=True)	# its file was deleted; the copy at the root is someone's own
			topics._save({index: moved})
			self.assertEqual(self.export_state(ledger, n)["path"], "docs/decisions/decisions-Q1.md")
			self.assertEqual(topics._shown("gone", moved, moved["path"]), moved["path"])

	def test_export_folder_in_other_project(self):
		"""No project's decisions folder may lead into another one, the home project's included."""
		other = self.code.parent / "third"
		self.addCleanup(shutil.rmtree, other, ignore_errors=True)
		row = {"folder": str(other), "name": "third"}
		for project, root, target, owner in (("home", self.home, self.code, "extra"), ("extra", self.code, other, "third")):
			with self.subTest(project), self.export_fixture() as (ledger, topics), mock.patch.dict(self.m.PROJECTS.rows, third=row):
				inside = target / "docs/decisions"
				inside.mkdir(parents=True)
				link = root / "docs/decisions"
				link.parent.mkdir(exist_ok=True)
				try:
					link.symlink_to(inside, target_is_directory=True)
				except OSError as ex:
					self.skipTest(f"no links: {ex}")
				self.addCleanup(link.unlink, missing_ok=True)
				n = ledger.q_add("Prompt", title="Linked", project=project, topic="Linked")
				with self.assertRaisesRegex(topics.KitError, f"lies in the project {owner}"):
					topics.export(n)
				self.assertIn(f"Decision folder {link} lies in the project {owner}", topics.set_auto(n, True)["message"])
				ledger.q_answer(n, "Answer", track=False)
				self.assertEqual(list(inside.iterdir()), [])
				link.unlink()

	def test_stored_exports_other_spelling(self):
		"""A folder that is another project under another letter case is refused too."""
		if not (self.home.parent / self.home.name.upper()).exists():
			self.skipTest("case-sensitive disk")
		spelled = self.home.parent / self.home.name.upper() / "docs"
		for case in ("link", "setting"):
			with self.subTest(case), self.export_fixture() as (ledger, topics):
				(self.home / "docs").mkdir(exist_ok=True)
				n = ledger.q_add("Prompt", title="Case", project="extra", topic="Case")
				if case == "link":
					(self.code / "docs").mkdir()
					try:
						(self.code / "docs/decisions").symlink_to(spelled / "decisions")
					except OSError as ex:
						self.skipTest(f"no links: {ex}")
					patch = contextlib.nullcontext()
				else:
					patch = mock.patch.dict(self.m.PROJECTS.rows["extra"], docs=f"../{self.home.name.upper()}/docs")
				with patch:
					self.assertIn("lies in the project home", topics.set_auto(n, True)["message"])
					with self.assertRaisesRegex(topics.KitError, "lies in the project home"):
						topics.export(n)
				self.assertEqual(list((self.home / "docs").rglob("decisions-*.md")), [])
				if case == "link":
					(self.code / "docs/decisions").unlink()

	def test_project_question_links(self):
		"""A linked question uses its registered folder for attachments and edited message links."""
		m, d = self.m, self.d
		api = d._load("dashboard_api_v2")
		api.bind(vars(d))
		ledger = m._submod("ledger")
		with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {
			"MASTER_LEDGER_FILE": str(Path(folder) / "ledger.jsonl"), "MASTER_TASKS_FILE": str(Path(folder) / "tasks.md"),
			"MASTER_QUESTIONS_FILE": str(Path(folder) / "questions.md")}), \
		     mock.patch.object(m, "session_pid", return_value=os.getpid()), contextlib.redirect_stdout(io.StringIO()):
			m.write_lock({"pid": os.getpid(), "name": "fixture", "lstart": m.proc_start_time(os.getpid())})
			for name in ("choice.gif", "detail.gif"):
				path = self.code / name
				path.write_bytes(b"GIF89a\x01\0\x01\0")
				self.addCleanup(path.unlink)
			t = m.t_add("Review", "Review", project="extra")
			n = m.q_add("Choose", title="Review", prov={"task": t}, pictures=["choice.gif"])
			ledger.q_edit(n, text="Read [summary](summary.md).")
			before = api.get_question({}, {}, str(n))
			ledger.q_add_pictures(n, ["detail.gif"])
			detail = api.get_question({}, {}, str(n))
			self.assertEqual(before["revision"], detail["revision"])
			self.assertEqual([p["name"] for p in detail["pictures"]], ["choice.gif", "detail.gif"])
			self.assertEqual(detail["messages"][0]["parts"][1]["reference"], "summary.md")
			snap = d._collect_live()
			with mock.patch.object(api, "_live_snapshot", return_value=snap):
				self.assertFalse(api.get_questions({}, {"project": ["home"]})["open"])
				row, = api.get_questions({}, {"project": ["extra"]})["open"]
				task, = api.get_tasks({}, {"project": ["extra"]})["open"]
			self.assertEqual((row["id"], row["has_pictures"], row["attachment_count"]), (n, True, 2))
			self.assertEqual(task["linked_questions"], [{"id": n, "state": "open"}])

	def test_project_reports(self):
		"""Filter before computing model outcomes and both charts, including child transcripts."""
		d, m = self.d, self.m
		api = d._load("dashboard_api_v2")
		api.bind(vars(d))
		now = time.time() - 300
		start = time.strftime("%Y-%m-%dT%H:%M", time.gmtime(now))
		events = [dict(kind="t", event="add", id=7, ts=start, category="code", project_id="extra")]
		ledger = [dict(agent="t7-build", tokens=33, result="good"), dict(agent="other", project_id="home", tokens=11, result="bad"),
		          dict(agent="unknown", tokens=99, result="bad")]
		path = str(self.home / "summary.jsonl")
		stats = [dict(kind="agent:T7 build", file=path, fresh=33, start=start,
		              activity_hours={str(int(now)): {"model": {"reading docs": 7, "reading code": 9}}}),
		         dict(kind="session", project_id="home", fresh=11, start=start,
		              activity_hours={str(int(now)): {"model": {"task tracking": 4, "git": 2}}}),
		         dict(kind="session", fresh=99, start=start)]
		native = tuple(("local", (sid, now, sid, str(cwd), "model", amount, 0, 0, 0, 0.0))
		               for sid, cwd, amount in (("a", self.code, 3), ("b", self.state, 51)))
		snap = dict(_stats_rows=stats, _usage_events=native, token_usage_30d_by_provider={"absent": []},
		            token_usage_24h_15min_by_provider={"absent": []})
		from smk.dashboard import shared
		with mock.patch.object(shared.ledger, "ledger_path", return_value=__file__), mock.patch.object(shared.ledger, "ledger_events", return_value=events), \
		     mock.patch.object(shared.reporting, "jsonl", side_effect=lambda p: ledger if p == m.LEDGER else []), \
		     mock.patch.object(d.P, "discover_sessions", side_effect=lambda p: [{"files": [(path, "agent")]}] if p == str(self.home) else []), \
		     mock.patch.object(d.P, "detect_transcript_format", return_value="stub"), mock.patch.object(d.P, "has_usage_lines", return_value=True), \
		     mock.patch.object(d._metrics, "_claude_usage_rows", return_value=[(now, 33, 0, 0, 0)]) as parsed, \
		     mock.patch.object(d._metrics, "_save_usage_rows"), mock.patch.object(d._metrics, "_load_usage_rows"):
			Path(path).touch()
			self.addCleanup(Path(path).unlink)
			for key, expected, quality in (("extra", 36, 1), ("home", 11, 0)):
				view = d.project_snapshot(snap, key, {"usage", "models"})
				for window in ("24h", "7d"):
					self.assertEqual(api._usage(view, [window, "all"])["totals"]["fresh"], expected)
					self.assertEqual(api._usage(view, [window, "absent"])["totals"]["fresh"], 0)
				self.assertEqual([(r["runs"], r["quality"]) for r in view["model_feedback"]], [(1, quality)])
			self.assertEqual(parsed.call_count, 1)
			self.assertIs(d.project_snapshot(snap, "all"), snap)
			parts, _, _ = d._metrics._project_usage(stats, native)
			total = d._metrics._project_windows(parts, m.CONFIG.get("pricing"))
			self.assertEqual(total["windows"]["daily"]["fresh"], 36 + 11 + 99 + 51)
			self.assertIsNone(parts[None]["stats"][0]["project_id"])

	def test_custom_database_files(self):
		"""Only the named external databases are visible. Home overrides cannot redirect another project's searches."""
		from smk.search import paths
		m, registry = self.m, self.m.PROJECTS
		with tempfile.TemporaryDirectory() as folder:
			root = Path(folder).resolve()
			code, doc, cache = root / "code" / "index.db", root / "doc" / "index.db", root / "helper" / "cache"
			for file in (code, doc, cache, doc.with_name("unrelated.sqlite")):
				file.parent.mkdir(exist_ok=True)
				with contextlib.closing(sqlite3.connect(file)) as db:
					db.execute("create table sample(id integer)")
			conf = {"code_search": {"db": "unused"}, "doc_search": {"db": str(doc)}, "helper_llm": {"embed_db": "~/helper/cache"}}
			metrics = [dict(db="rag/code/index.db", ms=4), dict(db="rag/doc/index.db", ms=9)]
			with mock.patch.dict(os.environ, HOME=str(root), USERPROFILE=str(root), CODE_SEARCH_DB=str(code)), \
			     mock.patch.dict(m.CONFIG, conf), mock.patch.object(m, "STATE", str(root / "state")), \
			     mock.patch.object(registry, "rag", str(root / "rag")), mock.patch("smk.dashboard.shared.reporting.jsonl", return_value=metrics):
				files = paths.indexes(m.PROJECT, m.CONFIG, registry.rag, registry, "extra")
				for kind, name in (("code", "code.sqlite"), ("doc", "docs.sqlite")):
					self.assertEqual(Path(files[kind]), Path(registry.index("extra")) / name)
				rows = self.d._collect_sqlite_stats(project_id="home")["dbs"]
				self.assertEqual({Path(r["path"]): r["avg_query_ms"] for r in rows}, {code: 4, doc: 9, cache: None})
				other = self.d._collect_sqlite_stats(project_id="extra")["dbs"]
				self.assertEqual([Path(r["path"]) for r in other], [cache])

	def test_every_database_of_an_index_folder(self):
		"""Each project's database folder is listed with every SQLite file in it; another project's stays private."""
		registry = self.m.PROJECTS
		with tempfile.TemporaryDirectory() as folder:
			rag = Path(folder).resolve() / "rag"
			with mock.patch.object(registry, "rag", str(rag)), mock.patch.object(registry, "explicit_rag", True):
				made = {}
				for key in ("home", "extra"):
					made[key] = Path(registry.index(key)) / "logs.sqlite"
					made[key].parent.mkdir(parents=True, exist_ok=True)
					with contextlib.closing(sqlite3.connect(made[key])) as db:
						db.execute("create table sample(id integer)")
				for key, other in (("home", "extra"), ("extra", "home")):
					rows = {Path(r["path"]): r for r in self.d._collect_sqlite_stats(project_id=key)["dbs"]}
					self.assertIn(made[key], rows)
					self.assertEqual((rows[made[key]]["label"], rows[made[key]]["project_id"]), ("Session logs", key))
					self.assertNotIn(made[other], rows)
				names = [r["name"] for r in self.d._collect_sqlite_stats()["dbs"] if Path(r["path"]) in made.values()]
				self.assertEqual(len(set(names)), 2, names)

	def test_panel_variants_per_project(self):
		"""`by_project` of a read of all projects equals the `?project=` answer after a write; a failing project leaves the rest."""
		self.d  # the fixture's kit is loaded
		from smk.dashboard import api_core, api_reads, api_views, snapshot

		def get(ids, **query):
			"""Read the panels as the dashboard does."""
			api_core._retire_snapshots()
			answer = api_reads.get_panels({"server_id": "x"}, dict({k: [v] for k, v in query.items()}, ids=[ids]))
			return json.loads(json.dumps(dict(answer), default=str))["panels"]

		def counts_of_extra():
			"""Return the fresh tokens of one project, read over all projects and alone."""
			every = get("usage:7d:all", projects="all")["usage:7d:all"]["data"]
			return (dict(every, **every["by_project"]["extra"])["totals"]["fresh"],
			        get("usage:7d:all", project="extra")["usage:7d:all"]["data"]["totals"]["fresh"])

		ledger = Path(self.m.STATE) / "session-stats.jsonl"
		old = ledger.read_bytes() if ledger.exists() else None
		self.addCleanup(lambda: ledger.unlink(missing_ok=True) if old is None else ledger.write_bytes(old))
		for count in (1, 5):
			ledger.write_text("".join(json.dumps({"ts": time.time(), "kind": "session", "file": "/t/%d.jsonl" % i, "project_id": "extra",
			                                      "fresh": 1, "start": time.strftime("%Y-%m-%dT%H:%M", time.gmtime(time.time() - 120))}) + "\n" for i in range(count)))
			self.assertEqual(counts_of_extra(), (count, count))
		ids = "ledger,usage:7d:all,context,usage:24h:*,sqlite"
		real = snapshot.project_snapshot
		for name, target, fail in (("view", "project_snapshot", lambda snap, key, *a: key == "extra"),
		                           ("panel", "panel_data", lambda view, spec: view.get("_project_id") == "extra" and spec == "usage:7d:all")):
			with self.subTest(failing=name):
				owner = snapshot if name == "view" else api_views
				original = getattr(owner, target)

				def broken(*args):
					"""Fail for one project, otherwise call the original."""
					if fail(*args):
						raise ValueError("broken record of one project")
					return original(*args)
				api_core._retire_snapshots()
				api_views.snapshot_cache._SNAP_CACHE.clear()
				with mock.patch.object(owner, target, broken):
					panels = get(ids, projects="all")
				self.assertEqual([k for k, v in panels.items() if "error" in v], [])
				self.assertEqual(sorted(panels["usage:7d:all"]["data"]["by_project"]), ["home"])
				after = get(ids, projects="all")	# the failure was not remembered
				for spec in ids.split(",")[1:]:
					self.assertEqual(sorted(after[spec]["data"]["by_project"]), ["extra", "home"], spec)

		now = [1e9]
		with mock.patch.object(api_views, "time", SimpleNamespace(time=lambda: now[0])), \
		     mock.patch.object(snapshot, "project_snapshot", wraps=real) as seen:
			counts = []
			for later in (0, 0, 61):
				now[0] += later
				get("usage:7d:all", projects="all")
				counts.append(seen.call_count)
		self.assertEqual((counts[1] - counts[0], counts[2] > counts[1]), (0, True))	# kept within a minute, then computed again
		self.assertNotIn("by_project", get("usage:7d:all", projects="all", project="extra")["usage:7d:all"]["data"])
		self.assertIn("projects_version", api_reads.get_panels({"server_id": "x"}, {"ids": ["ledger"]}))
		series = get("usage:24h:*", projects="all")["usage:24h:*"]["data"]["by_provider"]["all"]["series"]
		self.assertEqual(type(series["fresh"]), list)	# every provider at once: by column
		self.assertEqual(api_views.by_project({"x": {"k": {"a": 1, "b": 2, "c": 4}}}, "x", {"a": 1, "c": 3}), {"a": 1, "c": 3, "by_project": {"k": {"b": 2, "c": 4}}})
		from smk.dashboard import api_panels
		for rows in ({"1": {"state": "waiting"}}, {}):
			with mock.patch.object(api_panels, "_joint_review", return_value=rows):
				self.assertEqual(get("tasks")["tasks"]["data"].get("joint_review"), rows or None)

		from smk.dashboard import shared
		tasks_ledger = shared.ledger
		with mock.patch.object(tasks_ledger, "editable_task_ids", side_effect=RuntimeError("broken")):
			self.assertTrue(get("tasks")["tasks"]["data"].get("incomplete"))	# the list was not built whole
		self.assertNotIn("incomplete", get("tasks")["tasks"]["data"])

		api_core._retire_snapshots()
		from smk.dashboard import shared
		read = {row[0] for part in api_core._snapshot()["_sources"] for row in part}
		state = {os.path.join(self.m.STATE, n) for n in ("agent-runs.jsonl", "codex-runs.jsonl", "copies.json")}
		self.assertLessEqual(state | {self.m.LEDGER, shared.ledger.ledger_path(), self.m.PROCS, self.m.LOCK}, read)
		self.assertNotIn(os.path.join(self.m.STATE, "guard-savings.jsonl"), read)	# a guard event must not renew the project views
		with mock.patch.object(api_reads, "_panel_snapshot", side_effect=AssertionError("collected")) as collected:
			self.assertEqual(get("savings"), {})
			collected.assert_not_called()	# get() answers a failed collection with nothing too
			with self.assertRaisesRegex(api_core.ApiError, "unknown panel savings"):
				api_reads.get_panel({"server_id": "x"}, {}, "savings")

	def test_removed_last_project(self):
		"""A settings file without it: the last project leaves the list and the status-file places are forgotten."""
		self.d  # the fixture's kit is loaded
		from smk.agents import status_files
		from smk.dashboard import shared
		settings = self.kit / "session-master-config.json"
		saved = settings.read_text()
		shared.refresh_projects()

		def put(text):
			"""Write the settings and reload the projects."""
			settings.write_text(text)
			return shared.refresh_projects()
		self.addCleanup(put, saved)
		status_files._PLACES["kept"] = 1
		self.assertTrue(put(json.dumps({"projects": {}})))
		self.assertNotIn("extra", self.m.PROJECTS.rows)
		self.assertNotIn("kept", status_files._PLACES)

	def test_project_databases(self):
		"""Private indexes retain their own query timings and each project sees the shared database."""
		d, m = self.d, self.m
		with tempfile.TemporaryDirectory() as folder, mock.patch.object(m.PROJECTS, "rag", str(Path(folder).resolve() / "rag")), \
				mock.patch.object(m.PROJECTS, "explicit_rag", True):
			folder = Path(folder).resolve()
			files = [("shared.db", str(Path(folder) / "shared.db"))]
			for key in m.PROJECTS.rows:
				for name in ("code.sqlite", "docs.sqlite"):
					path = Path(m.PROJECTS.index(key)) / name
					path.parent.mkdir(parents=True, exist_ok=True)
					files.append((path.relative_to(folder).as_posix(), str(path)))
			for _, path in files:
				with contextlib.closing(sqlite3.connect(path)) as db:
					db.execute("create table sample(id integer)")
			metrics = [dict(db="code.sqlite", ms=ms, project_id=key) for key, ms in (("extra", 5), ("home", 3))]
			from smk.dashboard import shared
			with mock.patch.object(d._metrics, "_discover_sqlite_dbs", return_value=files), mock.patch.object(shared.reporting, "jsonl", return_value=metrics):
				snap = {"sqlite": d._collect_sqlite_stats()}
				self.assertEqual(snap["sqlite"]["db_count"], 5)
				for key, ms in (("extra", 5), ("home", 3)):
					rows = d.project_snapshot(snap, key, {"sqlite"})["sqlite"]["dbs"]
					self.assertCountEqual([r["project_id"] for r in rows], [key, key, None])
					self.assertEqual([r["name"] for r in rows if r["shared"]], ["shared.db"])
					self.assertEqual([r["avg_query_ms"] for r in rows if r["query_count"]], [ms])

	def test_usage(self):
		"""Dashboard totals, groups and chart input must exclude other project rows."""
		d = self.d
		stats = [{"project_id": "extra", "total_in": 11, "fresh": 13}, {"total_in": 200, "fresh": 200}]
		events = (("local", ("m", 1, "s", str(self.code), "model", 3, 2, 1, 0, 0.0)),)
		snap = {"_stats_rows": stats, "_usage_events": events}
		with mock.patch.object(d, "_collect_hourly_tokens_24h", return_value=([], {})) as chart:
			d.project_snapshot(snap, "extra")
			self.assertEqual(chart.call_args[0][0], stats[:1])
			self.assertEqual(chart.call_args[1]["usage_events"], events)

	def test_legacy(self):
		"""An old label matching a new key still means home. Filtering never edits shared data."""
		events = [{"kind": "t", "id": 3, "project": "extra"}]
		self.assertEqual(self.m._submod("ledger").project_ids(events)[("t", "3")], "home")
		snap = {"procs": [{}, {"project_id": "extra"}]}
		self.assertEqual(self.d.project_snapshot(snap, "home")["procs"], [{}])
		self.assertEqual(len(snap["procs"]), 2)


if __name__ == "__main__":
	unittest.main(argv=sys.argv[:1])
