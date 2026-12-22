"""Cross-reader checks with a fixed clock, synthetic identities and isolated stores."""
from contextlib import ExitStack, redirect_stdout, redirect_stderr
from collections import Counter
from io import StringIO
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
import kit as tkit
import ledger_fixture as lf
sys.path.insert(0, str(ROOT / "session-master-kit"))
import dashboard as D
M = D.M
from smk.agents import registry, state
from smk.dashboard import shared, api_panels, snapshot_live
from smk.hooks import agent as hook
from smk.session import observations, leases
from smk.upkeep import agent_completion

tp = tkit.load_path("report_progress", ROOT / "examples/plugins/task_progress.py")
NOW = 1800000000


class Reporting(unittest.TestCase):
	"""Exercise public rows without a server, child process or provider."""

	def setUp(self):
		"""Use one temporary project and a private ledger."""
		self.stack = ExitStack()
		self.addCleanup(self.stack.close)
		enter = self.stack.enter_context
		self.root = Path(enter(tempfile.TemporaryDirectory()))
		self.status = self.root / "docs/agent-status"
		self.status.mkdir(parents=True)
		self.book = lf.Progress(self, self.root, tp, range(1, 10))
		enter(patch.object(registry, "LEDGER", str(self.book.path)))
		self.procs = self.root / "procs.json"
		self.api = Mock(project_dir=str(self.root), state_dir=str(self.root), state_path=self.root.joinpath)
		tp.register(self.api)
		self.commands = {c.args[0]: c.args[1] for c in self.api.command.call_args_list}
		self.events = {c.args[0]: c.args[1] for c in self.api.on.call_args_list}
		for key, value in dict(STATE=str(self.root), REPO=str(self.root), PROCS=str(self.procs), PROJECTS=None,
		                       GUARD=str(self.root / "guard"), CONFIG={}, TOOLING={}).items():
			enter(patch.object(M, key, value))
		enter(patch.object(M, "owner_state", side_effect=lambda row: "dead" if row.get("pid") == 99 else "alive"))
		enter(patch.object(M, "read_lock", return_value={}))
		enter(patch.object(M, "read_inbox", return_value=([], 0)))
		enter(patch.object(M, "read_file_locks", return_value={}))
		enter(patch.object(M, "proc_start_time", return_value="start"))
		enter(patch.object(tp.time, "time", return_value=NOW))
		enter(patch.object(shared, "TP", tp))
		enter(patch.object(shared.reporting, "jsonl", return_value=[]))
		enter(patch.object(D, "_collect_task_usage_by_id", return_value={}))
		enter(patch.object(D, "_collect_tasks_detail", return_value=([], [dict(id=i, state="idle", blockers=[]) for i in range(1, 9)])))
		enter(patch.object(D, "_collect_recent_done_tasks", return_value=[]))
		enter(patch.object(D, "_collect_questions_detail", return_value=([], [], [])))
		enter(patch.object(D, "_add_task_question_links"))
		enter(patch.object(D, "_task_loop_status", return_value={}))
		enter(patch.object(shared.ledger, "ledger_events", return_value=[]))
		enter(patch.object(shared.submod("ledger"), "t_load", return_value=(None, [], [])))
		enter(patch.object(shared.submod("ledger"), "list_task_waits"))
		enter(patch.object(shared.submod("ledger"), "print_unhandled_answers"))
		enter(patch("smk.base.signals.show"))
		enter(patch("smk.agents.overview.closing.close_lines"))
		enter(patch("smk.agents.devices.devices_for_agent", return_value=[]))
		enter(patch.object(tp, "_loop_quota", return_value=True))
		enter(patch.object(tp, "_unusable_providers", return_value={}))
		enter(patch.object(M.P, "context_limits", return_value={"task_loop_enabled": True}))
		self.titles = {i: dict(open=i != 9, ledger_status="open", title=str(i)) for i in range(1, 10)}
		self.titles[9]["closed_revision"] = 12
		enter(patch.object(tp, "_load_ledger_titles", return_value=self.titles))

	def agent(self, i, **extra):
		"""Use a unique name, status and attempt for every job."""
		name = "job%d" % i
		return dict(kind="agent", agent=name, owner="lead", pid=10, lstart="session", what="check",
		            status=str(self.status / (name + ".md")), added="2026-01-01 00:00:00",
		            run_id="run%d" % i, tasks=[i % 8 + 1], **extra)

	def compare(self, agents):
		"""Compare the actual panel, CLI and background snapshot, including non-working rows."""
		self.procs.write_text(json.dumps(agents))
		before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
		for _ in range(2):
			live = snapshot_live._collect_live()
			rows = api_panels._panel_processes(live, None)["rows"]
			states = {row["name"]: row["state"] for row in rows}
			self.assertEqual(len(states), len(agents))
			with redirect_stdout(StringIO()) as out:
				M.status_all(full=True)
			cli = {s.split()[0]: s.split()[1] for s in out.getvalue().splitlines() if s.startswith("job")}
			self.assertEqual(cli, states)
			activity = {}
			tp._loop_snapshot(self.api, M, {"provider": "claude"}, now=NOW, watchdog=False, activity=activity)
			self.assertEqual({job: facts["state"] for job, facts in activity["observations"]}, states)
			self.assertEqual(set(live["_agents"]), {e["agent"] for e in activity["agents"]})
			self.assertEqual({p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}, before)
		return states, activity

	def test_copy_status(self):
		"""A verified worker reports only in its copy, even when the project has an older result."""
		copy = (self.root / "work copy").resolve()
		relative = "docs/agent-status/job1.md"
		report = copy / relative
		report.parent.mkdir(parents=True)
		report.write_bytes(b"STATUS: RUNNING checking output\r\n")
		os.utime(report, (NOW, NOW))
		with patch.dict(os.environ, AGENT_ROOT=str(copy)), patch("smk.base.signals.emit"):
			registry.agent_add("lead", "job1", "check", relative, me=10, tasks=[1], quiet=True)
		entry, = M.read_procs()
		self.assertEqual(entry["status"], str(report))
		entry.update(worker_pid=42, worker_lstart="start", added="2026-01-01 00:00:00")
		(self.root / relative).write_text("STATUS: FAILED older run\n")
		states, activity = self.compare([entry])
		self.assertEqual(states["job1"], "RUNNING")
		self.assertEqual(dict(activity["observations"])["job1"]["line"], "STATUS: RUNNING checking output")
		self.assertEqual(M.agents_stalled(minutes=20), [])
		with redirect_stdout(StringIO()) as out:
			M.status_all(full=True)
		self.assertIn("STATUS: RUNNING checking output", out.getvalue())
		self.assertIn("status file: " + str(report), out.getvalue())
		self.assertIn("[worker pid 42]", out.getvalue())

	def test_verification(self):
		"""Never show a stale owner or a damaged snapshot as a current reconciliation."""
		path = self.root / "plugins/task_progress/reconcile.json"
		path.parent.mkdir(parents=True)
		drift = [dict(task=1, reason="closed-task")]
		with patch.object(M, "read_lock", return_value=dict(fence_token=3)):
			for fence, age, rows, expected in ((3, 60, drift, NOW-60), (3, 121, drift, NOW-121),
			                                   (4, 60, drift, None), (3, -10, drift, None), (3, 60, [None], None)):
				path.write_text(json.dumps(dict(fence=fence, verified_at=NOW-age, drift=rows)))
				sample = snapshot_live._collect_live()
				check = api_panels._panel_processes(sample, None)["verification"]
				self.assertEqual(check["last_verified"], expected)
				self.assertEqual(check["stale"], expected is None or age > 120)
				self.assertEqual(check["drift"], drift if expected else [])

	def test_primary_cohort(self):
		"""Eight active tasks, thirteen live workers, fifty receipts and one stale closed task."""
		agents = [self.agent(i, worker_pid=100+i, worker_lstart="start") for i in range(13)]
		for i, label in enumerate(["DONE"] * 39 + ["BLOCKED"] * 9 + ["FAILED"] * 2, 20):
			row = self.agent(i, done=True, worker_exit=NOW-100)
			Path(row["status"]).write_text("**STATUS: %s**\n" % label)
			agents.append(row)
		for i in range(1, 10):
			self.book.update(i, state="in_progress", now=NOW-5000)
		with ExitStack() as stack:
			for i, resource in enumerate(("lock:device", "load:heavy slot")):
				row = agents[i]
				stack.enter_context(observations.pulse(self.root, row["agent"], row["run_id"], "wait", resource=resource))
			states, activity = self.compare(agents)
			self.assertEqual(Counter(states.values()), dict(RUNNING=11, WAITING=2, DONE=39, BLOCKED=9, FAILED=2))
			self.assertEqual(len({t for e in activity["agents"] for t in e["tasks"]}), 8)
			sample = snapshot_live._collect_live()
			linked = [task["live_workers"] for task in sample["tasks_detail"]]
			self.assertEqual((sum(map(bool, linked)), sum(map(len, linked))), (8, 13))
			self.assertEqual(sum(w["state"] == "WAITING" for group in linked for w in group), 2)
			review = state.reconcile(((e, e.facts) for e in activity["registry"]), activity["stored"], self.titles, NOW, 1)
			self.assertEqual(review["drift"], [dict(task=9, reason="closed-task")])
			self.assertFalse({"job0", "job1"} & {r[0] for r in M.agents_stalled()})
			waiters = activity["agents"][:2]
			self.assertFalse(tp._loop_tasks(self.titles, activity["stored"][:2], NOW, agents=waiters)["stalled"])
			states, activity = self.compare(agents + [self.agent(i, worker_pid=100+i, worker_lstart="start") for i in (13, 14)])
			self.assertEqual(len(activity["agents"]), 15)
			self.assertEqual(len({t for e in activity["agents"] for t in e["tasks"]}), 8)

	def test_exit_and_uncertainty(self):
		"""An owner, a reused worker, a handoff, a restart marker and contradictory receipts."""
		agents = [self.agent(1), self.agent(2, worker_pid=99, worker_lstart="old"), self.agent(3),
		          self.agent(4, done=True), self.agent(5, worker_pid=42, worker_lstart="start"),
		          self.agent(6, done=True, worker_rc=1, worker_exit=NOW), self.agent(7, worker_pid=42)]
		for e, text in zip(agents[2:6], ("HANDOFF", "DONE\nFollow-up started.", "DONE", "DONE")):
			Path(e["status"]).write_text("STATUS: " + text + "\n")
		states, _ = self.compare(agents)
		self.assertEqual(list(states.values()), ["UNKNOWN", "STOPPED", "HANDOFF", "DONE", "FINISHING", "FAILED", "UNKNOWN"])
		self.assertEqual([row["name"] for row in snapshot_live._collect_live()["procs"] if row.get("worker_pid")], ["job5"])
		self.assertFalse(agent_completion.active(agents[0], "unrelated"))
		self.assertTrue(agent_completion.active(agents[4], "unrelated"))

	def test_late_write_and_repair(self):
		"""Only a guarded repair can change stale progress after closure."""
		self.procs.write_text("[]")
		self.book.update(9, state="in_progress", now=10)
		lf.put(self.book.path, {"T9/progress": dict(lf.values(self.book.path)["T9/progress"], revision=None)}, "progress-state")
		before = self.book.path.read_bytes()
		with patch.dict(sys.modules, {"__main__": M}), patch.object(M, "master_blocks", return_value=None), redirect_stderr(StringIO()):
			self.assertEqual(self.commands["t-est"](["9", "--state", "in_progress", "--pct", "100"]), 1)
		self.assertNotIn("t_status", self.events)
		self.assertNotIn("ledger_event", self.events)
		self.assertEqual(before, self.book.path.read_bytes())
		self.assertEqual(tp.reconcile_owners(self.procs, self.root, self.titles), [9])
		self.assertEqual(self.book.row(9)["state"], "done")
		self.assertFalse(tp.reconcile_owners(self.procs, self.root, self.titles))

	def test_batch_state(self):
		"""One transaction changes all selected tasks and their history; closed or missing tasks leave no partial updates."""
		self.book.update(1, state="in_progress", est_seconds=300, now=NOW-10)
		start = self.book.progress.load().n
		self.stack.enter_context(patch.dict(sys.modules, {"__main__": M}))
		self.stack.enter_context(patch.object(M, "master_blocks", return_value=None))
		with redirect_stdout(StringIO()) as out:
			self.assertEqual(self.commands["t-est"](["T1,2,1", "--state", "review", "--note", "ready"]), 0)
		self.assertIn("T1", out.getvalue())
		self.assertIn("T2", out.getvalue())
		self.assertEqual(self.book.progress.load().n, start + 1)
		self.assertEqual([r["task_id"] for r in self.book.progress.history()], [1, 1, 2])
		self.assertEqual(self.book.row(1)["est_seconds"], 300)
		self.assertEqual([self.book.row(n)["state"] for n in (1, 2)], ["review", "review"])
		before = self.book.path.read_bytes()
		with redirect_stderr(StringIO()):
			for ids in ("1,9", "1,999"):
				self.assertEqual(self.commands["t-est"]([ids, "--state", "idle"]), 1)
			self.assertEqual(self.commands["t-est"](["1,", "--state", "idle"]), 2)
		self.assertEqual(before, self.book.path.read_bytes())
		with patch.object(self.book.revisions, "publish", side_effect=OSError("reject")), self.assertRaises(OSError):
			tp._save_updates([(1, {"state": "idle"}), (2, {"state": "idle"})])
		self.assertEqual(self.book.row(1)["state"], "review")

	def test_wait_and_heartbeat_expiry(self):
		"""A lock helper clears on timeout. Stale or foreign signals never suppress alerts."""
		e = self.agent(1, worker_pid=42, worker_lstart="s")
		def observe(now=NOW):
			"""Read the attempt with the controlled process table."""
			return state.resolve(e, self.root, self.root, now=now, probe=M.owner_state)
		def retry(_delay):
			"""Inspect a real contended lease without sleeping."""
			self.assertEqual(observe()["state"], "WAITING")
			self.assertEqual(observe(NOW+61)["state"], "RUNNING")
			raise TimeoutError()
		path = self.root / "resource.lease"
		path.write_text(json.dumps(dict(heartbeat=NOW, ttl=30, holder="other")))
		with patch.dict(os.environ, SMK_AGENT_JOB="job1", SMK_AGENT_RUN="run1"), \
		     observations.pulse(self.root, "job1", "run1", "beat", worker_pid=42), \
		     patch.object(leases.time, "sleep", side_effect=retry):
			with self.assertRaises(TimeoutError):
				leases.lease_acquire(str(path), timeout=5)
			self.assertEqual(observe()["state"], "RUNNING")
			self.assertIn("stale-heartbeat", observe(NOW+61)["drift"])
		self.assertFalse(list((self.root / "observations").glob("*.json")))

	def test_load_wait(self):
		"""A load retry is visible only until the threshold is satisfied."""
		from smk.cli.agent_commands import cmd_wait_load
		entry = self.agent(1, worker_pid=42, worker_lstart="start")
		def retry(seconds):
			"""Inspect the helper from the reader's perspective."""
			facts = state.resolve(entry, self.root, self.root, probe=M.owner_state)
			self.assertEqual((seconds, facts["state"], facts["reason"]), (5, "WAITING", "load below 4"))
		with patch.dict(os.environ, SMK_AGENT_JOB="job1", SMK_AGENT_RUN="run1"), \
		     patch.object(M.PC, "load_average", side_effect=[5, 3]), patch.object(tp.time, "sleep", side_effect=retry):
			cmd_wait_load("wait-load", ["4"])
		self.assertFalse(observations.read(self.root, entry, "wait"))

	def test_lifecycle(self):
		"""A final line while live cannot stop the clock or release a sibling's work."""
		first = self.agent(0, worker_pid=42, worker_lstart="start")
		second = self.agent(8, worker_pid=43, worker_lstart="next")
		self.procs.write_text(json.dumps([first, second]))
		with patch.dict(sys.modules, {"__main__": M}), patch.object(shared.submod("ledger"), "ledger_damaged_lines", return_value=[]):
			for entry in (first, second):
				self.events["worker_started"](entry)
			self.assertEqual(self.book.row(1)["state"], "in_progress")
			Path(first["status"]).write_text("STATUS: DONE\n")
			first.update(worker_exit=NOW, worker_rc=0)
			self.procs.write_text(json.dumps([first, second]))
			self.events["worker_exited"](first)
			self.assertEqual(self.book.row(1)["state"], "in_progress")
			Path(second["status"]).write_text("STATUS: FAILED checks\n")
			second.update(worker_exit=NOW, worker_rc=1)
			self.procs.write_text(json.dumps([first, second]))
			self.events["worker_exited"](second)
			row = self.book.row(1)
			self.assertEqual(row["state"], "review")
			self.assertEqual(row["note"], "job8 exited")
			self.assertIn("FAILED", tp._facts(second, self.root)["line"])

	def test_hook_and_registration(self):
		"""A named bracketed path wins. Ambiguous references and escapes register nothing."""
		def launch(prompt):
			"""Feed a normalized hook without starting an agent."""
			payload = dict(tool_name="Agent", tool_input=dict(prompt=prompt))
			with patch.object(sys, "stdin", StringIO("{}")), patch.object(M.P, "normalize_hook_payload", return_value=("claude", payload)), \
			     patch.object(M.P, "emit_post_tool_noop"), patch.object(M.P, "protocol_owner", return_value=None), \
			     patch.object(M, "session_pid", return_value=10), patch.object(hook.master_lock, "session_owner_name", return_value="lead"), \
			     patch.dict(os.environ, MASTER_NO_CAFFEINE="1"), patch("smk.base.signals.emit"):
				hook.agent_hook()
		p = self.status / "sample.md"
		launch("Status file: (%s) see docs/agent-status/other.md" % p)
		self.assertEqual(M.read_procs()[0]["status"], "docs/agent-status/sample.md")
		launch("docs/agent-status/first.md docs/agent-status/second.md")
		launch("Status file: docs/agent-status/sample.brief.md")
		self.assertEqual(len(M.read_procs()), 1)
		with self.assertRaises(registry.KitError):
			registry.agent_add("lead", "invalid", "work", "../outside.md", me=10)
		with tempfile.TemporaryDirectory(prefix="work copy ") as directory, patch("smk.base.signals.emit"):
			copy = Path(directory).resolve()
			report = copy / "docs/agent-status/copy-20260101.md"
			prompt = f"**Status file**: `{report}`"
			launch(prompt)
			self.assertEqual(len(M.read_procs()), 1)
			registry.agent_add("lead", "copy", "check", report.relative_to(copy).as_posix(), me=10, tasks=[2],
			                   status_root=copy, brief_path="copy.md", quiet=True)
			launch(prompt)
			_, entry = M.read_procs()
			self.assertEqual((entry["agent"], entry["by"], entry["status"]), ("copy", "agent-hook", str(report)))

	def test_recurring_retry(self):
		"""Show a denial once, wait, then recover through the next verified owner."""
		rules = M._submod("recurring_nudges")
		with patch.dict(M.CONFIG, task_loop=dict(recurring=[dict(id="daily", text="Review")])), \
		     patch.object(rules, "open_task", return_value=None), \
		     patch.object(M, "current_fence_token", return_value=1) as fence, \
		     patch.object(rules, "add_now", side_effect=[RuntimeError("master lock"), 4]) as add:
			rules.run_due(NOW, owner=dict(fence_token=1))
			row, = rules.describe(NOW)
			self.assertEqual((row["failures"], row["next_retry"], row["last_attempt"]), (1, NOW+60, NOW))
			rules.run_due(NOW+1, owner=dict(fence_token=1))
			self.assertEqual(add.call_count, 1)
			fence.return_value = 2
			rules.run_due(NOW+2, owner=dict(fence_token=2))
			self.assertIsNone(rules.describe(NOW+2)[0]["error"])
			rules.run_due(NOW+3, owner=dict(fence_token=2))
			self.assertEqual(add.call_count, 2)


if __name__ == "__main__":
	unittest.main()
