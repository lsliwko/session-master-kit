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
		self.assertEqual(m.agent_runs()[0]["project_id"], "extra")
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
			ledger.q_handled([n])
			m._submod("archiver")._archive_ledger(None)
			ledger.set_question_bookmark(n, True)
			bookmark, = [e for e in m.ledger_events() if e["event"] == "bookmark" and e["id"] == n]
			self.assertEqual(bookmark["project_id"], "extra")
			thread = ledger.question_snapshot(include_bookmarked_archives=True)[3][n]
			self.assertTrue(thread["archived"] and thread["bookmarked"])
			self.assertEqual((thread["project_id"], thread["topic"]), ("extra", "Decision"))
			result = m._submod("question_topics").export(n)
			export = self.code / result["path"]
			self.addCleanup(export.unlink, missing_ok=True)
			self.assertIn("Project extra", export.read_text(encoding="utf-8"))

	def test_automatic_decisions(self):
		"""Matching labels use their own project folders, and export failures leave answers saved."""
		m = self.m
		ledger, topics = m._submod("ledger"), m._submod("question_topics")
		with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {
			"MASTER_LEDGER_FILE": str(Path(folder) / "ledger.jsonl"), "MASTER_TASKS_FILE": str(Path(folder) / "tasks.md"),
			"MASTER_QUESTIONS_FILE": str(Path(folder) / "questions.md")}), \
		     mock.patch.object(m, "session_pid", return_value=os.getpid()), contextlib.redirect_stdout(io.StringIO()):
			m.write_lock({"pid": os.getpid(), "name": "fixture", "lstart": m.proc_start_time(os.getpid())})
			home = ledger.q_add("Home prompt", title="Home", project="home", topic="Review")
			extra = ledger.q_add("Extra prompt", title="Extra", project="extra", topic="Review")
			for n, root in ((home, self.home), (extra, self.code)):
				self.assertEqual(topics.set_auto(n, True)["path"], f"decisions-Q{n}.md")
				self.addCleanup((root / f"decisions-Q{n}.md").unlink, missing_ok=True)
			home_file, extra_file = self.home / f"decisions-Q{home}.md", self.code / f"decisions-Q{extra}.md"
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
		"""Filter before computing groups, model outcomes and both charts, including child transcripts."""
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
				view = d.project_snapshot(snap, key, {"usage", "task-groups", "models", "activities"})
				activities = api._panel_activities(view, [])["data"]["all"]["24h"]
				self.assertEqual({a["name"]: a["weight"] for a in activities},
				                 {"reading docs": 7, "reading code": 9} if key == "extra" else {"task tracking": 4, "git": 2})
				for window in ("24h", "7d"):
					self.assertEqual(api._usage(view, [window, "all"])["totals"]["fresh"], expected)
					self.assertEqual(api._usage(view, [window, "absent"])["totals"]["fresh"], 0)
				self.assertEqual([(r["runs"], r["quality"]) for r in view["model_feedback"]], [(1, quality)])
				groups = {r["group"]: r["daily_tokens"] for r in view["tokens_by_task_group"]}
				self.assertEqual(sum(groups.values()), expected)
				self.assertEqual(groups.get("code"), 33 if key == "extra" else None)
			self.assertEqual(parsed.call_count, 1)
			self.assertIs(d.project_snapshot(snap, "all"), snap)
			parts, tasks, _ = d._metrics._project_usage(stats, native)
			total = d._metrics._project_windows(parts, tasks, m.CONFIG.get("pricing"))
			self.assertEqual(sum(r["daily_tokens"] for r in total["by_task_group"]), 36 + 11 + 99 + 51)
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

	def test_project_databases(self):
		"""Private indexes retain their own query timings and each project sees the shared database."""
		d, m = self.d, self.m
		with tempfile.TemporaryDirectory() as folder, mock.patch.object(m.PROJECTS, "rag", str(Path(folder).resolve() / "rag")):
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
