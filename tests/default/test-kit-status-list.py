#!/usr/bin/env python3
"""Status views and periodic status closure in an isolated project."""
import io
import os
import shutil
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)


ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]


class StatusList(unittest.TestCase):
	"""Check status classification, handoff visibility and periodic closure in an isolated project."""
	@classmethod
	def setUpClass(cls):
		"""Load the CLI with private registry and ledger paths."""
		tmp = tempfile.TemporaryDirectory(prefix="kit-status-list-")
		cls.addClassCleanup(tmp.cleanup)
		cls.project = Path(tmp.name).resolve()
		cls.state = cls.project / "state"
		cls.status_dir = cls.project / "docs" / "agent-status"
		cls.tasks = cls.project / "tasks.md"
		cls.questions = cls.project / "questions.md"
		cls.ledger = cls.project / "ledger.jsonl"
		kit = cls.project / "session-master-kit"
		shutil.copytree(ROOT / kit.name, kit, ignore=shutil.ignore_patterns(".state", "__pycache__"))
		env = {k: v for k, v in os.environ.items() if not k.startswith(("SESSION_MASTER", "CLAUDE_", "MASTER_"))}
		env.update(CLAUDE_PROJECT_DIR=str(cls.project), CLAUDE_MASTER_DIR=str(cls.state),
		           CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_PLUGINS="1", MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1",
		           MASTER_TASKS_FILE=str(cls.tasks), MASTER_QUESTIONS_FILE=str(cls.questions), MASTER_LEDGER_FILE=str(cls.ledger),
		           SESSION_MASTER_NO_TASK_LOOP="1", MASTER_TEST_LOAD="1")
		env_patch = patch.dict(os.environ, env, clear=True)
		env_patch.start()
		cls.addClassCleanup(env_patch.stop)
		cls.master = tkit.load_path("kit_status_list", kit / "master.py", register=True)

	def setUp(self):
		"""Start with one open task and two closed tasks in the ledger."""
		for folder in (self.state, self.status_dir):
			shutil.rmtree(folder, ignore_errors=True)
			folder.mkdir(parents=True)
		self.tasks.write_text("# Tasks\n\n## Open\n\n### T3 open\n\n## Done\n\n### T1 done\n\n### T2 done\n", encoding="utf-8")
		for path in (self.questions, self.ledger):
			if path.exists():
				path.unlink()
		lf.append(self.ledger, *(dict(kind="t", id=i, event="add", title="Verify" if i == 3 else "done") for i in (1, 2, 3)),
		          [dict(kind="t", id=i, event="done", text="done") for i in (1, 2)])

	def status(self, name, contents=b"- started\n", age=0):
		"""Write a report with an optional age well away from the display thresholds."""
		path = self.status_dir / (name + ".md")
		path.write_bytes(contents)
		if age:
			stamp = time.time() - age
			os.utime(path, (stamp, stamp))
		return path

	def agent(self, name, **fields):
		"""Build a registry row with a project-relative status path."""
		return dict(kind="agent", agent=name, status="docs/agent-status/" + name + ".md", owner="lead", pid=None, **fields)

	def view(self, *args):
		"""Capture the normal status-all command."""
		out = io.StringIO()
		with redirect_stdout(out):
			self.assertTrue(self.master.tooling_main("status-all", args))
		return out.getvalue()

	def test_terminal_controls(self):
		"""Clean the displayed status excerpt while preserving the handoff and the original file."""
		raw = "STATUS: HANDOFF\t日本語\x1b[2J\x9dtitle\x07!\n".encode()
		path = self.status("worker", raw)
		self.status("other", b"progress\x1b[31m!\n")
		self.master.write_procs([self.agent("worker", tasks=[3]), self.agent("other", orphaned=True)])
		for args in ((), ("--full",)):
			out = self.view(*args)
			self.assertIn("worker HANDOFF", out)
			self.assertIn(" | STATUS: HANDOFF\t日本語 [2J title !", out)
			self.assertIn("master.py brief worker --continue", out)
			self.assertIn(" | progress [31m!", out)
			self.assertNotRegex(out, r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
		self.assertEqual(path.read_bytes(), raw)

	def test_terminal_controls_in_fallback_rows(self):
		"""Keep missing-file diagnostics and unregistered reports readable without changing the input."""
		from smk.agents import unregistered
		raw = "still working\t日本語\x1b[31m!\x9c\n".encode()
		path = self.status("unknown", raw)
		self.master.write_procs([dict(self.agent("absent"), owner="lead\x1b[2J")])
		for args in ((), ("--full",)):
			out = self.view(*args)
			self.assertIn("(lead [2J), no status file", out)
			if args:
				self.assertIn("unknown UNREGISTERED", out)
				self.assertIn(" | still working\t日本語 [31m! ", out)
			self.assertNotRegex(out, r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
		self.assertEqual(path.read_bytes(), raw)
		with redirect_stdout(io.StringIO()) as summary:
			unregistered.unreg_lines(claim_view=True, rows=[("file\x1b[2J.md", 0, False, "UNREGISTERED")])
		self.assertIn("file [2J", summary.getvalue())
		self.assertIn("master.py status-all", summary.getvalue())

	def test_terminal_markers_and_followups(self):
		"""Read latest markers across later notes, token lines and Markdown."""
		for marker in (b"STATUS: DONE (2025-04-05)", b"**STATUS: DONE**", b"- **STATUS:** DONE", b"2. STATUS: DONE"):
			with self.subTest(marker=marker):
				path = self.status("finished", marker + b"\r\n- recorded checks\r\nTOKENS: 9\r\n- support note\r\n")
				self.assertTrue(self.master._looks_finished(str(path)))
				with path.open("ab") as stream:
					stream.write(b"- 2025-04-06 11:00 Follow-up started.\r\n- still working\r\n")
				self.assertFalse(self.master._looks_finished(str(path)))
				with path.open("ab") as stream:
					stream.write(b"- STATUS: FAILED checks\r\n- recorded diagnostics\r\n")
				self.assertTrue(self.master._looks_finished(str(path)))
		self.assertFalse(self.master._looks_finished(str(self.status("reference", b'See "STATUS: DONE" in the instructions.\n'))))

	def test_reported_outcomes_after_registry_closure(self):
		"""Exceptional reports remain visible even after registry closure."""
		agents = []
		expected = []
		for outcome in ("FAILED", "BLOCKED", "HANDOFF", "PARTIAL"):
			for form in ("STATUS: %s: details", "**STATUS: %s**"):
				name = outcome.lower() + ("-plain" if form.startswith("STATUS:") else "-marked")
				self.status(name, (form % outcome + "\r\nTOKENS: 9\r\n").encode(), age=7200)
				agents.append(self.agent(name, done=True, tasks=[3]))
				expected.append(name + " " + outcome)
		self.master.write_procs(agents)
		for args in ((), ("--full",)):
			out = self.view(*args)
			for row in expected:
				self.assertIn(row, out)
			self.assertIn("brief handoff-plain --continue", out)
			self.assertNotIn("NO STATUS LINE", out)

	def test_old_terminal_reports_are_never_quiet(self):
		"""Terminal status markers remain authoritative after the quiet threshold."""
		markers = ("DONE", "FAILED", "BLOCKED", "HANDOFF", "PARTIAL")
		agents = []
		for marker in markers:
			name = marker.lower() + "-report"
			contents = ("- **STATUS:** " + marker + "\n- recorded details\n").encode()
			self.status(name, contents, age=7200)
			self.status("unregistered-" + name, contents, age=7200)
			agents.append(self.agent(name, tasks=[3]))
			foreground = "launcher-" + name
			self.status(foreground, contents, age=7200)
			agents.append(self.agent(foreground, tasks=[3], launcher_pid=os.getpid()))
		self.master.write_procs(agents)
		for args in ((), ("--full",)):
			out = self.view(*args)
			self.assertNotIn("QUIET", out)
			for marker in markers:
				name = marker.lower() + "-report"
				if marker != "DONE" or args:
					self.assertIn("launcher-" + name + " " + marker, out)
				if marker != "DONE":
					self.assertIn(name + " " + marker, out)
			self.assertEqual(any(line.startswith("done-report ") for line in out.splitlines()), bool(args))
			if args:
				self.assertIn("unregistered-handoff-report UNREGISTERED", out)

	def test_blocked_task_note(self):
		"""A progress note explains a blocked task in the status report."""
		self.tasks.write_text("# Tasks\n\n## Open\n\n### T3 | Verify\n- Status: open\n\n## Done\n", encoding="utf-8")
		row = dict(state="blocked", note="Needs sample data", updated_at=1000)
		self.assertNotIn("Needs sample data", self.view())
		lf.put(self.ledger, {"T3/progress": row}, op="progress-state")
		self.assertIn("T3 [blocked: Needs sample data]", self.view())
		registered = patch.object(self.master, "load_plugins", return_value=[{"state": "loaded", "task_progress": object(), "status": [], "name": "task_progress", "warnings": []}])
		registered.start()
		self.addCleanup(registered.stop)
		self.assertIn("T3 [blocked: Needs sample data]", self.view())
		out = io.StringIO()
		with redirect_stdout(out):
			self.master.tooling_main("t-list", [])
		self.assertIn("T3 [blocked: Needs sample data]", out.getvalue())
		self.assertNotIn("note from", out.getvalue())
		lf.put(self.ledger, {"T3/progress": dict(row, note="paused until after review", origin="pause")})
		plugin = tkit.load_path("status_progress", ROOT / "examples/plugins/task_progress.py")
		book = lf.Progress(self, self.project, plugin)
		book.change(3, "resume", ts="2025-01-01T00:00:00Z")
		self.assertEqual(book.row(3)["note"], "")
		self.assertNotIn("paused until after review", self.view())

	def test_blocker_note_time(self):
		"""Keep the note's own time across estimates and show replacements beside dependency waits."""
		from smk.base import timefmt
		_, revisions = lf.modules()

		def record(stamp, note, updated):
			"""Write a progress revision with a separate general update time."""
			row = dict(state="blocked", note=note, updated_at=updated)
			revisions.publish(self.ledger, lf.legacy(revisions.load(self.ledger), by="master", project="home", ts=stamp, op="progress", put={"T3/progress": row}))

		def listing(*args):
			"""Capture t-list with a fixed local day."""
			out = io.StringIO()
			local, today = time.localtime, timefmt.parse_local("2025-05-03T12:00:00")
			with redirect_stdout(out), patch.object(time, "localtime", side_effect=lambda ts=None: local(today if ts is None else ts)):
				self.master.tooling_main("t-list", list(args))
			return out.getvalue()

		record("2025-05-01T08:13:00", "Needs sample data", 1000)
		record("2025-05-03T09:00:00", "Needs sample data", 2000)
		self.assertNotIn("note from", self.view())
		before = self.ledger.read_bytes()
		self.assertIn("[blocked: Needs sample data (note from 2025-05-01)]", listing())
		self.assertIn("- BLOCKED: Needs sample data (note from 2025-05-01)", listing("--full"))
		self.assertEqual(before, self.ledger.read_bytes())
		record("2025-05-03T08:13:00", "Needs review", 3000)
		self.assertIn("[blocked: Needs review (note from 08:13)]", listing("--flat"))
		lf.append(self.ledger, dict(kind="t", id=4, event="add", title="Prepare"),
		          dict(kind="t", id=3, event="block", on=["T4"], reason="Waiting for data", date="2025-05-03"))
		text = listing()
		self.assertIn("retry when T4 closes or reaches pre-release", text)
		self.assertIn("Needs review (note from 08:13) —", text)
		record("2025-05-03", "Check input", 4000)
		self.assertIn("Check input (note from 2025-05-03)", listing())
		record("unknown", "Verify input", 5000)
		record("2025-05-03T12:00:00", "Verify input", 6000)
		self.assertIn("Verify input —", listing())
		record("2025-05-03T12:15:00", "", 7000)
		self.assertNotIn("note from", listing())
		record("2025-05-03T12:30:00", "Verify input", 8000)
		self.assertIn("Verify input (note from 12:30)", listing())

	def test_relink_running_agent(self):
		"""Adding a task link to a foreground run preserves its launch and observed model."""
		entry = self.agent("worker", provider="gpt", brief_model="sonnet", requested_model="gpt-6.2-sol",
		                   observed_model="gpt-6.3-astra", launcher_pid=os.getpid(), worker_pid=123,
		                   launch_effort="high", run_id="run", agent_id="id", agent_run={"provider": "gpt"})
		self.master.write_procs([entry])
		self.master.agent_add("lead", "worker", "linked", entry["status"], tasks=[3], quiet=True)
		row = self.master.read_procs()[0]
		self.assertEqual(row["brief_model"], "gpt-6.3-astra")
		for key in ("observed_model", "requested_model", "launcher_pid", "worker_pid", "agent_run", "launch_effort", "run_id"):
			self.assertEqual(row[key], entry[key])
		self.assertEqual(row["tasks"], [3])

	def test_action_rows_and_full_view(self):
		"""Show action rows first and keep standalone unregistered files in the full view."""
		for name, contents, age in (
			("working", b"STATUS: DONE\nFollow-up started\n- STATUS: RUNNING\n", 0),
			("quiet", b"- paused\n", 7200), ("orphan", b"- lost owner\n", 0),
			("failed", b"**STATUS: FAILED**\n- follow-up note\n", 0), ("finished", b"- **STATUS: DONE**\n- recorded checks\n", 0),
			("working-notes", b"- scratch notes\n", 0), ("working-de", b"- helper report\n", 0),
			("working-notes-other", b"- report of a separate job\n", 0), ("workingcopy", b"- standalone\n", 0),
		):
			self.status(name, contents, age)
		agents = [self.agent(n) for n in ("working", "quiet", "orphan", "failed", "finished", "working-notes-other")]
		agents[2]["pid"] = 123
		self.master.write_procs(agents)
		with patch.object(self.master, "owner_state", return_value="dead"):
			short = self.view()
			full = self.view("--full")
		for row in ("working UNKNOWN", "quiet UNKNOWN", "orphan ORPHANED", "failed FAILED", "working-notes-other UNKNOWN"):
			self.assertIn(row, short)
		self.assertNotIn("workingcopy", short)
		self.assertNotIn("finished RUNNING", short)
		self.assertTrue(short.rstrip().endswith("0 finished without a status line, 1 unregistered (status-all --full)"))
		self.assertIn("workingcopy UNREGISTERED", full)
		self.assertIn("working helper files: working-de.md, working-notes.md", full)
		self.assertNotIn("working-notes UNREGISTERED", full)
		self.assertNotIn("working-de UNREGISTERED", full)
		self.assertTrue(self.master.read_procs()[4]["done"])
		self.master.agent_add("lead", "finished", "follow-up", "docs/agent-status/finished.md", quiet=True)
		self.assertIn("finished UNKNOWN", self.view())
		with self.assertRaisesRegex(SystemExit, "--full"):
			self.view("--other")

	def test_done_registry_needs_result_and_every_task_closed(self):
		"""Use a matching ledger verdict or legacy result, while keeping unproven work visible."""
		agents = [
			self.agent("proven", done=True, tasks=[1], run_id="now"),
			self.agent("legacy", done=True, tasks=[2]),
			self.agent("missing-result", done=True, tasks=[1]),
			self.agent("unknown-result", done=True, tasks=[1], result="?"),
			self.agent("open-task", done=True, tasks=[1, 3], result="good"),
			self.agent("unknown-task", done=True, tasks=[4], result="good"),
			self.agent("unlinked", done=True, result="good"),
			self.agent("old-verdict", done=True, tasks=[1], run_id="new"),
			self.agent("restarted", done=True, tasks=[1], result="good"),
			self.agent("stale-running", done=True, tasks=[3], launcher_pid=os.getpid()),
		]
		for agent in agents:
			self.status(agent["agent"], age=2 * 86400)
		self.status("restarted", b"STATUS: DONE\nFollow-up started\n- next steps\n", age=7200)
		self.status("stale-running", b"STATUS: RUNNING\n", age=7200)
		self.master.write_procs(agents)
		rows = [dict(agent="proven", run_id="now", tasks=[2], result="fixed", feedback={"result": "fixed"}),
		        dict(agent="legacy", result="good"), dict(agent="old-verdict", run_id="old", result="good")]
		lf.add_runs(self.ledger, rows)
		short = self.view()
		for name in ("missing-result", "unknown-result", "open-task", "unknown-task", "unlinked", "old-verdict", "restarted", "stale-running"):
			self.assertIn(name + " DONE NO STATUS LINE", short)
		self.assertNotIn("QUIET", short)
		self.assertTrue(short.rstrip().endswith("2 finished without a status line, 0 unregistered (status-all --full)"), short)
		full = self.view("--full")
		for name in ("proven", "restarted", "stale-running"):
			self.assertIn(name + " DONE NO STATUS LINE", full)
		self.assertNotIn("QUIET", full)

	def test_handoffs_need_open_tasks_and_no_successor(self):
		"""A registered successor settles a handoff in both views; without one it stays actionable."""
		for name in ("waiting", "replaced", "closed", "in-place"):
			self.status(name, b"STATUS: HANDOFF\n- handed over the report\n")
		self.status("in-place", b"STATUS: HANDOFF\n- 2025-04-06 11:00 successor briefed: continue.md\n")
		self.master.write_procs([self.agent("waiting", tasks=[1, 3]), self.agent("replaced", tasks=[3]),
		                         self.agent("closed", tasks=[1, 2]), self.agent("in-place", tasks=[3])])
		self.assertIn("replaced HANDOFF", self.view())
		with redirect_stdout(io.StringIO()):
			self.master.tooling_main("brief", ["successor", "--continues", "replaced", "--task", "3", "--from", "lead",
			                                  "--register-only", "--no-work-dir", "--provider", "claude", "--model", "sonnet"])
			successor = self.master.read_procs()[-1]
			self.master.agent_add("lead", successor["agent"], "continue", successor["status"], quiet=True, by="agent-hook")
		short = self.view()
		self.assertIn("waiting HANDOFF", short)
		self.assertIn("brief waiting --continue", short)
		self.assertIn("t3-successor UNKNOWN", short)
		self.assertIn("in-place UNKNOWN", short)
		self.assertNotIn("replaced HANDOFF", short)
		self.assertNotIn("brief replaced --continue", short)
		self.assertNotIn("closed HANDOFF", short)
		full = self.view("--full")
		self.assertIn("closed HANDOFF", full)
		self.assertIn("replaced HANDOFF", full)
		self.assertNotIn("brief replaced --continue", full)
		self.assertNotIn("brief closed --continue", full)

	def test_only_verified_successors_cover_handoffs(self):
		"""A registered successor settles a handoff; a failed attempt or one of another project does not."""
		pending = ("failed", "conflict", "elsewhere")
		covered = ("live", "completed", "retried", "registered", "unproven")
		agents = []
		for name in pending + covered:
			self.status(name, b"STATUS: HANDOFF\n")
			agents.append(self.agent(name, tasks=[1, 3]))
		paths = {e["agent"]: e["status"] for e in agents}
		self.status("bad", b"STATUS: FAILED\n")
		self.status("ok", b"STATUS: DONE\n")
		self.status("exit", b"STATUS: DONE\n")
		agents.extend([
			self.agent("bad", continues=[paths["failed"], paths["retried"]]),
			self.agent("exit", continues=[paths["conflict"]], worker_rc=1, worker_exit=True),
			self.agent("queued", continues=[paths["registered"]], what="registered by master.py brief"),
			self.agent("bare", continues=[paths["unproven"]], done=True),
			self.agent("other", continues=[paths["elsewhere"]], project_id="other", outcome="DONE"),
			self.agent("working", continues=[paths["live"]], worker_pid=123, worker_lstart="stamp"),
			self.agent("ok", continues=["./" + paths["completed"], paths["retried"]]),
		])
		self.master.write_procs(agents)
		with patch.object(self.master, "owner_state", return_value="alive"):
			short, full = self.view(), self.view("--full")
		for state in ("bad FAILED", "exit FAILED", "queued REGISTERED", "working RUNNING"):
			self.assertIn(state, short)
		for name in pending + covered:
			self.assertEqual(name + " HANDOFF" in short, name in pending, name)
			self.assertIn(name + " HANDOFF", full)
			for view in (short, full):
				self.assertEqual("brief " + name + " --continue" in view, name in pending, name)

	def test_periodic_closes_only_proven_inactive_unkept_reports(self):
		"""Log the close count, keep live/held reports, and retry after the blockers clear."""
		good = self.status("ready", b"- verified\r\n- complete", age=40 * 86400)
		kept = self.status("held", b"- ready to install\n", age=2 * 86400)
		helper_kept = self.status("held-helper")
		self.status("held-helper-notes", b"- waiting for approval\n")
		live = self.status("live", age=40 * 86400)
		worker = self.status("worker")
		unproven = self.status("unproven", age=40 * 86400)
		ended = "2020-01-01 00:00:00"
		agents = [self.agent(name, done=True, ended=ended, result="good", tasks=[1]) for name in ("ready", "held", "live", "worker")]
		agents[3]["worker_pid"] = 32
		agents.extend((self.agent("held-helper", done=True, ended=ended, result="good", tasks=[1]),
		               self.agent("unproven", done=True, ended=ended, tasks=[1]),
		               {"pid": 31, "owner": "lead", "status": "docs/agent-status/live-notes.md"}))
		self.master.write_procs(agents)
		module = self.master._submod("maintenance")
		conf = dict(enabled=True, parts={part: part == "archive" for part in module.PARTS}, interval_hours=1, archive_days=365)
		with patch.object(self.master.PC, "pid_alive", return_value=True), patch.object(module, "settings", return_value=conf):
			self.assertIn("would close 1 finished status file(s)", module.part_archive(conf, True, 10000)[0])
			self.assertFalse(good.read_bytes().endswith(b"STATUS: DONE\r\n"))
			self.assertIn("closed 1 finished status file(s)", module.loop_step(now=10000))
			for path in (kept, helper_kept, live, worker, unproven):
				self.assertNotIn(b"STATUS: DONE", path.read_bytes())
			self.assertTrue(good.read_bytes().endswith(b"\r\nSTATUS: DONE\r\n"))
			self.assertIn("live", [row.get("agent") for row in self.master.read_procs()])
			self.assertIn("unproven", [row.get("agent") for row in self.master.read_procs()])
			with patch.object(self.master.PC, "pid_alive", return_value=False):
				self.assertIn("closed 2 finished status file(s)", module.loop_step(now=13601))
				self.assertIsNone(module.loop_step(now=17202))
		self.assertEqual(good.read_bytes().count(b"STATUS: DONE"), 1)
		self.assertNotIn(b"STATUS: DONE", kept.read_bytes())


if __name__ == "__main__":
	unittest.main(verbosity=2)
