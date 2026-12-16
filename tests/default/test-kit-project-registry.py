"""Two synthetic code folders share one private coordination home. No live providers."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock


def load(path):
	"""Load a module from the private kit copy without changing sys.path."""
	spec = importlib.util.spec_from_file_location("fixture_" + path.stem, path)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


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
		           SESSION_MASTER_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1")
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
		self.assertIn("UniqueText", reg.handovers("missing"))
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
		self.assertEqual(json.loads(Path(m.LEDGER).read_text())["project_id"], "extra")
		self.assertEqual({e["project_id"] for e in m.ledger_events()}, {"extra"})
		self.assertEqual({e["kind"] for e in m.ledger_events()}, {"q", "t"})
		with mock.patch.object(m, "proc_alive", return_value=False):
			live = self.d._collect_live()
		self.assertEqual(live["tasks_detail"][0]["project_id"], "extra")
		self.assertEqual(live["questions_detail"][0]["project_id"], "extra")
		self.assertEqual(len(self.d.project_snapshot(live, "extra")["procs"]), 2)
		self.assertFalse(self.d.project_snapshot(live, "home")["tasks_detail"])
		self.assertEqual(sorted(p.name for p in self.code.iterdir()), ["sample.py", "summary.md"])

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
			ledger.q_answer(n, "Approved A", decision={"action": "approve", "option": "A"})
			self.assertEqual(post.call_args.kwargs["project_id"], "extra")
			self.assertEqual(m.project_for_tasks([t]), "extra")
			m._submod("archiver")._archive_ledger(None)
			ledger.set_question_bookmark(n, True)
			self.assertEqual(m.ledger_events()[-1]["project_id"], "extra")
			thread = ledger.question_snapshot(include_bookmarked_archives=True)[3][n]
			self.assertTrue(thread["archived"] and thread["bookmarked"])
			self.assertEqual((thread["project_id"], thread["topic"]), ("extra", "Decision"))
			with mock.patch.object(m, "PROJECT", folder):
				result = m._submod("question_topics").export(n)
				self.assertIn("Project extra", (Path(folder) / result["path"]).read_text())

	def test_usage(self):
		"""Dashboard totals, groups and chart input must exclude other project rows."""
		d = self.d
		stats = [{"project_id": "extra", "total_in": 11, "fresh": 13}, {"total_in": 200, "fresh": 200}]
		events = (("local", ("m", 1, "s", str(self.code), "model", 3, 2, 1, 0, 0.0)),)
		snap = {"_stats_rows": stats, "_usage_events": events}
		with mock.patch.object(d, "_collect_hourly_tokens_24h", return_value=([], {})) as chart:
			scoped = d.project_snapshot(snap, "extra")
			self.assertEqual(chart.call_args[0][0], stats[:1])
			self.assertEqual(chart.call_args[1]["usage_events"], events)
			self.assertEqual(scoped["totals"]["fresh"], 19)
			self.assertEqual(scoped["totals"]["total_in"], 16)
			self.assertNotIn("totals", snap)

	def test_legacy(self):
		"""An old label matching a new key still means home. Filtering never edits shared data."""
		events = [{"kind": "t", "id": 3, "project": "extra"}]
		self.assertEqual(self.m._submod("ledger").project_ids(events)[("t", "3")], "home")
		snap = {"procs": [{}, {"project_id": "extra"}], "file_locks": {"a": {}}, "tokens_by_agent": [{"project_id": "extra"}]}
		self.assertEqual(self.d.project_snapshot(snap, "home")["procs"], [{}])
		self.assertFalse(self.d.project_snapshot(snap, "extra")["file_locks"])
		self.assertEqual(len(snap["procs"]), 2)


if __name__ == "__main__":
	unittest.main(argv=sys.argv[:1])
