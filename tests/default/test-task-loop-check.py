"""Isolated task-loop-check command tests."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)



def load(name):
	"""Import the kit module NAME from its file."""
	path = kit / (name + ".py")
	if not path.is_file():
		path = kit / name / "__init__.py"	# a package such as providers/
	return tkit.load_path(name, path)


def setUpModule():
	"""Load the task_progress plugin and the providers module once."""
	global kit, tp, providers
	tmp = tempfile.TemporaryDirectory()
	unittest.addModuleCleanup(tmp.cleanup)
	root = Path(__file__).resolve().parents[2]
	kit = Path(tmp.name) / "session-master-kit"
	(kit / "plugins").mkdir(parents=True)
	tkit.copy_kit(str(kit))	# the whole kit tree (a new module or providers/<name>.py needs no test edit)
	shutil.copy(root / "examples/plugins/task_progress.py", kit / "plugins")
	tp = load("plugins/task_progress")
	providers = load("providers")


class LoopCheck(unittest.TestCase):
	"""Tests for the task loop `check` command."""
	def setUp(self):
		"""Create the temp state folder and the snapshot used by the cases."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = Path(tmp.name)
		(self.root / "docs").mkdir()
		ledger = tkit.load("master")._submod("ledger")
		view = patch.dict(os.environ, MASTER_TASKS_FILE=str(self.root / "docs/open-tasks.md"))
		view.start()
		self.addCleanup(view.stop)
		self.book = lf.Progress(self, self.root, tp, range(1, 9))
		lf.append(self.book.path, [dict(kind="t", event="status", id=tid, text=label)
		                           for tid, label in ((2, "blocked"), (3, "in progress"), (6, "idle"))],
		          dict(kind="t", event="done", id=8, text="done"))
		self.book.seed([(3, "in_progress", -300, "high"), (4, "review", 701, "medium"),
			                (5, "blocked", 300, "medium"), (6, "idle", 300, "critical"),
			                (7, "done", 1, "high")])
		api = Mock(project_dir=str(self.root), state_dir=str(self.root), state_path=self.root.joinpath)
		tp.register(api)
		self.command = next(c.args[1] for c in api.command.call_args_list if c.args[0] == "task-loop-check")
		self.owner = dict(pid=12, lstart="start", provider="gpt", fence_token=4)
		self.master = SimpleNamespace(t_load=ledger.t_load, t_num=ledger.t_num, q_field=ledger.q_field,
		                              _submod=lambda name: ledger if name == "ledger" else SimpleNamespace(),
		                              P=providers, CONFIG={}, read_lock=Mock(return_value=self.owner),
		                              GUARD=self.root / "master.guard", lock_ex=Mock(),
		                              session_pid=lambda: 12, owner_state=Mock(return_value="alive"),
		                              _owner_mismatch=Mock(return_value=None))
		self.cache = self.root / "codex-rate-limits-cache.json"
		self.snapshot = {"fetched_at": 999, "probe": {"remaining_pct": 80}}

	def check(self, code=0, args=None):
		"""Run the loop check with ARGS and assert the exit code is CODE."""
		if self.snapshot is not None:
			self.cache.write_text(json.dumps(self.snapshot))
		output = io.StringIO()
		with patch.dict(sys.modules, {"__main__": self.master}), patch.object(tp.time, "time", return_value=1000), \
		     patch("subprocess.Popen", side_effect=AssertionError("external probe")), contextlib.redirect_stdout(output):
			self.assertEqual(self.command(args or []), code)
		return output.getvalue().strip()

	def test_installed_command(self):
		"""Check: installed command."""
		result = subprocess.run([sys.executable, "-IB", str(kit / "master.py"), "task-loop-check", "--help"],
		                        cwd=kit.parent, env={"SESSION_MASTER_DIR": str(self.root), "HOME": str(self.root), "USERPROFILE": str(self.root)},
		                        capture_output=True, text=True, timeout=10)
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertIn("task-loop-check [--pause | --resume]", result.stderr + result.stdout)
		self.assertEqual(result.stdout.count("task-loop-check [--pause"), 1, result.stdout)	# `COMMAND --help` prints the help once and runs nothing

	def test_installed_check_reads_progress(self):
		"""A fresh command must load its ledger host before reading progress."""
		from smk.session import processes
		pid = processes.session_pid(start=os.getpid()) or os.getpid()
		owner = dict(self.owner, pid=pid, lstart=processes.proc_start_time(pid), provider="ollama")
		(self.root / "master.json").write_text(json.dumps(owner))
		env = dict(SESSION_MASTER_DIR=str(self.root), SESSION_MASTER_PID=str(pid), MASTER_QUESTIONS_FILE=str(self.root / "open-questions.md"),
		           HOME=str(self.root), USERPROFILE=str(self.root))
		result = subprocess.run([sys.executable, "-IB", str(kit / "master.py"), "task-loop-check"],
		                        cwd=kit.parent, env=env, capture_output=True, text=True, timeout=10)
		self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
		self.assertEqual(json.loads(result.stdout)["pending"], [6, 1])

	def test_first_background_snapshot_reads_progress(self):
		"""The first background snapshot sees saved progress without a preceding ledger command."""
		env = dict(SESSION_MASTER_DIR=str(self.root), MASTER_QUESTIONS_FILE=str(self.root / "open-questions.md"),
		           HOME=str(self.root), USERPROFILE=str(self.root))
		script = """
import json, sys
sys.path.insert(0, sys.argv[1])
import master
from plugins import task_progress as plugin
activity = {}
_, lines = plugin._loop_snapshot(master._task_progress_api(), master, dict(provider="ollama"), activity=activity)
print(json.dumps([lines, sorted(row["task_id"] for row in activity["stored"])]))
"""
		result = subprocess.run([sys.executable, "-IB", "-c", script, str(kit)],
		                        cwd=kit.parent, env=env, capture_output=True, text=True, timeout=10)
		self.assertEqual(result.returncode, 0, result.stderr)
		lines, stored = json.loads(result.stdout)
		self.assertNotIn("progress ledger unreadable", str(lines))
		self.assertEqual(stored, [3, 4, 5, 6, 7])

	def test_pending_order_and_stall_boundary(self):
		"""Check: pending order and stall boundary."""
		self.assertEqual(json.loads(self.check()), {"pending": [6, 1], "stalled": [3], "unclosed": [7]})

	def test_pause_and_resume(self):
		"""Check: pause and resume."""
		with patch.object(tp, "_loop_quota", side_effect=AssertionError("unexpected quota read")):
			self.assertIn("paused", self.check(args=["--pause"]))
			self.assertIn("paused", self.check())
			self.assertIn("cleared", self.check(args=["--resume"]))
		self.assertIn("pending", self.check())

	def test_invalid_pause_recovery(self):
		"""Check: invalid pause recovery."""
		for content in ("{", "[]", "{}"):
			(self.root / "task-loop-pause.json").write_text(content)
			self.assertIn("invalid pause", self.check(1))
			self.assertIn("invalid pause", self.check(1, ["--resume"]))
			self.check(args=["--pause"])
			self.assertIn("paused", self.check())
			self.check(args=["--resume"])
			self.assertIn("pending", self.check())

	def test_pause_session_identity(self):
		"""Check: pause session identity."""
		self.check(args=["--pause"])
		for change in (dict(fence_token=5), dict(pid=13), dict(lstart="other")):
			self.master.read_lock.return_value = dict(self.owner, **change)
			self.assertIn("pending", self.check())

	def test_switch_requires_verified_owner(self):
		"""Check: switch requires verified owner."""
		for flag in ("--pause", "--resume"):
			self.master.owner_state.return_value = "unknown"
			self.assertIn("unverified", self.check(1, [flag]))
			self.master.owner_state.return_value = "alive"
			self.master.read_lock.side_effect = [self.owner, dict(self.owner, fence_token=5)]
			self.assertIn("master changed", self.check(1, [flag]))
			self.master.read_lock.side_effect = None
			self.assertFalse((self.root / "task-loop-pause.json").exists())

	def test_pause_during_check(self):
		"""Check: pause during check."""
		def interrupt(*args):
			"""Pause the loop in the middle of a check (simulates a concurrent `--pause`)."""
			self.check(args=["--pause"])
			return True

		with patch.object(tp, "_loop_quota", side_effect=interrupt):
			self.assertIn("paused", self.check())

	def test_disabled(self):
		"""Check: disabled."""
		(self.root / "general-settings.json").write_text('{"provider_rules":{"gpt":{"task_loop_enabled":false}}}')
		self.check(args=["--pause"])
		self.check(args=["--resume"])
		self.assertIn("disabled", self.check())

	def test_missing_low_expired_and_invalid_quota(self):
		"""Check: missing low expired and invalid quota."""
		for self.snapshot in (None, {}, {"probe": {"remaining_pct": 5}, "fetched_at": 999},
		                      dict(self.snapshot, fetched_at=940), dict(self.snapshot, reset_epochs=[1000]),
		                      dict(self.snapshot, error=True)):
			self.assertIn("quota low or unconfirmed", self.check())

	def test_gemini_reset_window(self):
		"""Check: gemini reset window."""
		self.owner["provider"] = "gemini"
		self.cache = self.root / "agy-usage-cache.json"
		for epochs, usable in (([998, 999, 1001], True), ([999.5], False), ([998, 1000], False),
		                       ([None], False), ([False], False), (["invalid"], False), ({}, False)):
			with self.subTest(epochs=epochs):
				self.snapshot["reset_epochs"] = epochs
				self.assertEqual("pending" in self.check(), usable)

	def test_codex_past_reset_expires(self):
		"""Check: codex past reset expires."""
		self.snapshot["reset_epochs"] = [998]
		self.assertIn("quota low or unconfirmed", self.check())

	def test_manual_snapshot_expires(self):
		"""Check: manual snapshot expires."""
		self.snapshot = None
		for updated in (999, 700):
			(self.root / "provider-quotas.json").write_text(json.dumps({"gpt": {"remaining_pct": 20, "updated_epoch": updated}}))
			self.assertEqual("pending" in self.check(), updated == 999)

	def test_owner_lost_or_unverified(self):
		"""Check: owner lost or unverified."""
		for state in ("dead", "unknown"):
			self.master.owner_state.return_value = state
			self.assertIn("unverified", self.check(1))
		self.master.owner_state.return_value = "alive"
		self.master._owner_mismatch.return_value = "wrong session"
		self.assertIn("unverified", self.check(1))

	def test_takeover(self):
		"""Check: takeover."""
		for change in (dict(fence_token=5), dict(pid=13), dict(lstart="other")):
			self.master.read_lock.side_effect = [self.owner, dict(self.owner, **change)]
			self.assertIn("master changed", self.check(1))


class LoopPush(unittest.TestCase):
	"""T60: push texts, Stop/prompt hooks, task-loop start|stop|status|run, autostart on claim, quota skip, no duplicate loops."""
	def setUp(self):
		"""Create the temp state folder and the snapshot used by the cases."""
		LoopCheck.setUp(self)
		# Dependency reminders have their own inbox tests. Count only task-loop posts here.
		self.nudge_dependencies = tp._nudge_dependencies
		dependencies = patch.object(tp, "_nudge_dependencies")
		dependencies.start()
		self.addCleanup(dependencies.stop)
		# The recurring review reminder has its own tests; isolate the task-loop push lines here.
		self.master.CONFIG = {"task_loop": {"task_review_nudges": False}}
		self.api = Mock(project_dir=str(self.root), state_dir=str(self.root), state_path=lambda n: str(self.root / n))
		tp.register(self.api)
		self.cmds = {c.args[0]: c.args[1] for c in self.api.command.call_args_list}
		self.hooks = {c.args[0]: c.args[1] for c in self.api.on.call_args_list}
		self.prompt = self.api.on_prompt.call_args.args[0]
		self.stop = self.api.on_stop.call_args.args[0]
		self.master.INBOX = str(self.root / "inbox.jsonl")
		self.master.current_fence_token = lambda: 4
		self.master.terminate = Mock()
		self.master.proc_start_time = lambda pid: "start"
		self.master.detach_kwargs = lambda: {}
		self.master.lease = lambda *a, **k: contextlib.nullcontext()
		self.cache.write_text(json.dumps(self.snapshot))

	def run_in(self, fn, *args, popen=None):
		"""Run FN with the temp master as __main__ and return its output."""
		out = io.StringIO()
		with patch.dict(sys.modules, {"__main__": self.master}), patch.object(tp.time, "time", return_value=1000), \
		     patch("subprocess.Popen", popen or Mock()), contextlib.redirect_stdout(out):
			rc = fn(*args)
		return rc, out.getvalue()

	def test_prompt_and_stop_texts(self):
		"""Prompt lines carry the parallel start and stall texts; the stop nudge is not repeated within the gap."""
		_, _ = 0, ""
		rc, _ = self.run_in(lambda: None)
		lines = self.run_in(self.prompt, "hi", {})[0]
		self.assertTrue(any(l.startswith("Start T6, T1.") or l.startswith("Start T6, T1 (") for l in lines))
		self.assertTrue(any("T3 stalled >20 min: check its agent" in l for l in lines))
		first = self.run_in(self.stop, {})[0]
		self.assertTrue(first)
		self.assertIsNone(self.run_in(self.stop, {})[0], "same stop nudge is not repeated within 30 s")

	def test_prompt_skips_unverified_and_paused_owners_and_names_low_quota(self):
		"""Only a verified, unpaused owner sees the waiting tasks and low-quota reason."""
		self.master.owner_state.return_value = "unknown"
		self.assertIsNone(self.run_in(self.prompt, "hi", {})[0])
		self.master.owner_state.return_value = "alive"
		self.snapshot["probe"]["remaining_pct"] = 3
		self.cache.write_text(json.dumps(self.snapshot))
		self.assertEqual(self.run_in(self.prompt, "hi", {})[0], [
			"Waiting: T6, T1 — quota low or unconfirmed",
			"task loop warning: T5 blocked, no reason: t-est 5 --note REASON"])
		self.assertIsNone(self.run_in(self.stop, {})[0])
		self.snapshot["probe"]["remaining_pct"] = 80
		self.cache.write_text(json.dumps(self.snapshot))
		self.run_in(self.cmds["task-loop"], ["stop"])
		self.assertIsNone(self.run_in(self.prompt, "hi", {})[0])

	def test_start_stop_status_no_duplicate(self):
		"""Check: start stop status no duplicate."""
		popen = Mock()
		self.assertEqual(self.run_in(self.cmds["task-loop"], ["start"], popen=popen)[1].strip(), "task loop started")
		self.assertEqual(popen.call_count, 1)
		(self.root / "task-loop.pid.json").write_text(json.dumps({"pid": 99, "lstart": "x", "fence_token": 5}))
		rc, out = self.run_in(self.cmds["task-loop"], ["start"], popen=popen)
		self.assertEqual(out.strip(), "task loop started", "a loop of an older fence (re-claim) does not block the start")
		self.assertEqual(popen.call_count, 2)
		(self.root / "task-loop.pid.json").write_text(json.dumps({"pid": 99, "lstart": "x", "fence_token": 4}))
		rc, out = self.run_in(self.cmds["task-loop"], ["start"], popen=popen)
		self.assertIn("already running", out)
		self.assertEqual(popen.call_count, 2)
		self.assertIn("running pid 99", self.run_in(self.cmds["task-loop"], ["status"])[1])
		rc, out = self.run_in(self.cmds["task-loop"], ["stop"])
		self.master.terminate.assert_called_once_with(99)
		self.assertTrue((self.root / "task-loop-pause.json").exists())
		self.assertIn("stopped (master.py task-loop start resumes it)", self.run_in(self.cmds["task-loop"], ["status"])[1])
		(self.root / "task-loop.pid.json").unlink()
		self.run_in(self.cmds["task-loop"], ["start"], popen=popen)
		self.assertFalse((self.root / "task-loop-pause.json").exists(), "start clears the stop marker")
		self.assertEqual(popen.call_count, 3)

	def test_start_requires_verified_master(self):
		"""Check: start requires verified master."""
		self.master.owner_state.return_value = "unknown"
		popen = Mock()
		rc, out = self.run_in(self.cmds["task-loop"], ["start"], popen=popen)
		self.assertEqual(rc, 1)
		popen.assert_not_called()

	def test_autostart_on_claim(self):
		"""Check: autostart on claim."""
		claim = self.hooks["master_claim"]
		popen = Mock()
		self.run_in(claim, {"fence_token": 4}, popen=popen)
		self.assertEqual(popen.call_count, 1)
		self.run_in(claim, {"fence_token": 3}, popen=popen)	# stale claim event
		with patch.dict("os.environ", {"SESSION_MASTER_NO_TASK_LOOP": "1"}):
			self.run_in(claim, {"fence_token": 4}, popen=popen)
		self.assertEqual(popen.call_count, 1)
		self.run_in(self.cmds["task-loop"], ["stop"])
		self.run_in(claim, {"fence_token": 4}, popen=popen)	# paused: no autostart
		self.assertEqual(popen.call_count, 1)

	def test_autostart_on_reclaim_while_old_loop_exits(self):
		"""Check: a re-claim (new fence) starts a new loop although the old fence's loop still runs."""
		claim = self.hooks["master_claim"]
		popen = Mock()
		(self.root / "task-loop.pid.json").write_text(json.dumps({"pid": 99, "lstart": "x", "fence_token": 3}))
		self.run_in(claim, {"fence_token": 4}, popen=popen)
		self.assertEqual(popen.call_count, 1)
		(self.root / "task-loop.pid.json").write_text(json.dumps({"pid": 99, "lstart": "x", "fence_token": 4}))
		self.run_in(claim, {"fence_token": 4}, popen=popen)	# same fence already running: no second loop
		self.assertEqual(popen.call_count, 1)

	def test_run_posts_to_inbox_once_and_exits_when_master_dies(self):
		"""Check: run posts to inbox once and exits when master dies."""
		self.master.owner_state.side_effect = ["alive", "dead"]
		with patch.object(tp.time, "sleep"):
			rc, out = self.run_in(self.cmds["task-loop"], ["run"])
		self.assertEqual(rc, 0)
		posts = [json.loads(l) for l in (self.root / "inbox.jsonl").read_text().splitlines()]
		self.assertEqual(posts[0]["from"], "task-loop")
		self.assertEqual(len(posts), 3)	# pending + stalled T3 + unclosed T7
		self.assertFalse((self.root / "task-loop.pid.json").exists())
		self.master.owner_state.side_effect = ["alive", "dead"]
		with patch.object(tp.time, "sleep"):
			self.run_in(self.cmds["task-loop"], ["run"])
		self.assertEqual(len((self.root / "inbox.jsonl").read_text().splitlines()), 3, "deduplicated within 5 min")

	def test_run_second_loop_refused(self):
		"""Check: run second loop refused."""
		self.master.lease = Mock(side_effect=TimeoutError)
		rc, out = self.run_in(self.cmds["task-loop"], ["run"])
		self.assertIn("already running", out)


class Hardening(unittest.TestCase):
	"""Fail-open, self-healing and no-silent-stop cases of the task loop (one or more tests per review finding)."""
	def setUp(self):
		"""Reuse the LoopPush fixture: verified gpt master (fence 4), fresh quota snapshot, tasks T1..T7."""
		LoopPush.setUp(self)
		self.posts = []
		self.master.read_inbox = lambda: (self.posts, 0)

	run_in = LoopPush.run_in

	def inbox(self):
		"""The task-loop posts written to the temp inbox."""
		path = self.root / "inbox.jsonl"
		return [json.loads(l) for l in path.read_text().splitlines()] if path.exists() else []

	def run_clock(self, args, until, interval=None, start=1000, events=None, quota=True):
		"""Run `task-loop ARGS` with a clock that advances on every sleep; the master is alive until the clock reaches UNTIL.
		EVENTS maps a clock time to a function that runs once when the clock reaches it."""
		clock = [start]
		events = dict(events or {})
		if interval:
			self.master.CONFIG["task_loop"]["interval_seconds"] = interval
		self.master.owner_state = Mock(side_effect=lambda lock: "alive" if clock[0] < until else "dead")

		def sleep(seconds):
			"""Advance the fake clock and run the events that are due."""
			clock[0] += seconds
			for at in sorted(t for t in events if t <= clock[0]):
				events.pop(at)()
		out = io.StringIO()
		with patch.dict(sys.modules, {"__main__": self.master}), patch.object(tp.time, "time", side_effect=lambda: clock[0]), \
		     patch.object(tp.time, "sleep", side_effect=sleep), patch.object(tp, "_loop_quota", return_value=quota), \
		     patch("subprocess.Popen", Mock()), contextlib.redirect_stdout(out):
			rc = self.cmds["task-loop"](args)
		return rc, out.getvalue()

	def test_snooze_is_local_and_preserves_activity(self):
		"""Snoozing T3 leaves its clock alone and T1 still stalls. A state change clears the deadline."""
		self.book.update(1, state="in_progress", now=-300)
		rc, out = self.run_in(self.cmds["t-snooze"], ["T3", "60"])
		self.assertEqual(rc, 0, out)
		self.assertIn("snoozed until", self.run_in(self.cmds["t-progress"], [])[1])
		rows = json.loads(self.run_in(self.cmds["t-progress"], ["--json"])[1])
		row = next(r for r in rows if r["task_id"] == 3)
		self.assertEqual((row["snooze_until"], row["updated_at"]), (1060, -300))
		self.assertEqual(json.loads(self.run_in(self.command, [])[1])["stalled"], [1])
		self.assertNotIn("T3 stalled", str(self.run_in(self.prompt, "hi", {})[0]))
		self.assertEqual(tp._loop_tasks(tp._load_ledger_titles(self.root, self.master), rows, 1060)["stalled"], [1, 3])
		self.assertIsNone(tp.compute_view(self.book.row(3), now=1060)["snooze_until"])
		self.assertEqual(self.book.update(3, note="still working", now=1010)["snooze_until"], 1060)
		self.book.change(3, "pause")
		self.assertIsNone(self.book.update(3, state="in_progress", now=1020)["snooze_until"])

	def test_snooze_checks_arguments_owner_and_task(self):
		"""Reject invalid durations, held tasks, missing tasks and a stale master."""
		with contextlib.redirect_stderr(io.StringIO()):
			for value in ("0", "-1", "3.5", "x", "9" * 500):
				self.assertEqual(self.run_in(self.cmds["t-snooze"], ["3", value])[0], 2)
			for tid in ("2", "4", "8", "99"):
				self.assertEqual(self.run_in(self.cmds["t-snooze"], [tid, "60"])[0], 1)
			self.master.read_lock.side_effect = [self.owner, dict(self.owner, fence_token=5)]
			self.assertEqual(self.run_in(self.cmds["t-snooze"], ["3", "60"])[0], 1)
		self.assertIsNone(self.book.row(3)["snooze_until"])

	def test_unassigned_once_per_run(self):
		"""A restart keeps the reminder history, a successor with the same job gets a new reminder."""
		path = self.root / "procs.json"
		job = dict(kind="agent", agent="slow", owner="lead", what="run tests", status="slow.md", run_id="first")
		path.write_text(json.dumps([dict(job, worker_pid=22, worker_lstart="start"), dict(job, agent="linked", tasks=[1]), dict(job, agent="ended", done=True),
		                            dict(job, agent="gone", orphaned=True), dict(job, agent="idle", idle=True),
		                            dict(job, agent="brief", provider="gpt", what="registered by master.py brief")]))
		self.run_clock(["run"], until=1060, quota=False)
		self.assertEqual(sum("has no task:" in p["text"] for p in self.inbox()), 1)
		self.run_clock(["run"], start=100000, until=100030)
		path.write_text(json.dumps([dict(job, run_id="second", worker_pid=23, worker_lstart="start")]))
		self.run_clock(["run"], start=100030, until=100060)
		posts = [p["text"] for p in self.inbox() if "has no task:" in p["text"]]
		self.assertEqual(len(posts), 2)
		self.assertIn("master.py agent-add --from lead slow", posts[0])
		self.assertIn("--status slow.md --task N", posts[0])

	def test_reminder_is_posted_once_when_the_loop_dies_before_its_record(self):
		"""Each reminder kind: the loop ends between the post and the record, the next one records without a second post."""
		tp._nudge_dependencies.side_effect = self.nudge_dependencies
		self.master.read_inbox = lambda: (self.inbox(), 0)
		self.master.CONFIG = {"task_loop": {}}
		job = dict(kind="agent", agent="slow", owner="lead", what="run tests", status="slow.md", run_id="first", worker_pid=22, worker_lstart="start")
		real = tp._write_json
		for name in ("task-loop-unassigned.json", "task-loop-dependencies.json", "task-loop-review.json"):
			def die(path, data, name=name):
				"""Interrupt the write of the named file and pass other writes on."""
				if os.path.basename(path) == name:
					raise KeyboardInterrupt
				real(path, data)

			(self.root / "inbox.jsonl").unlink(missing_ok=True)
			for old in self.root.glob("task-loop*.json"):
				old.unlink()
			with self.subTest(record=name):
				(self.root / "procs.json").write_text(json.dumps([job]))
				with patch.object(tp, "_write_json", die), contextlib.suppress(KeyboardInterrupt):
					self.run_clock(["run"], until=1030)
				marked = [p for p in self.inbox() if p.get("record", "").startswith(name)]
				self.assertTrue(marked, "the loop died after a post")
				# Another job comes first now: its own reminder is not taken for the one that was posted.
				(self.root / "procs.json").write_text(json.dumps([dict(job, agent="next"), job]))
				self.run_clock(["run"], start=1030, until=1060)
				texts = [p["text"] for p in self.inbox()]
				self.assertEqual(texts.count(marked[-1]["text"]), 1)
				self.assertEqual(sum(t.startswith("next has no task:") for t in texts), 1)
				self.assertTrue((self.root / name).exists())

	def clock_stamps(self):
		"""Inbox posts carry the time of the fake clock."""
		real = tp.time.strftime
		return patch.object(tp.time, "strftime", lambda fmt, at=None: real(fmt, at or tp.time.localtime(tp.time.time())))

	def test_line_posted_before_the_loop_died_is_not_posted_again(self):
		"""The loop ends between a post and its record: the next loop takes the record from the inbox, only from its own posts."""
		self.master.read_inbox = lambda: (self.inbox(), 0)
		real = tp._write_json

		def die(path, data):
			"""Interrupt the write of the notified record and pass other writes on."""
			if os.path.basename(path) == "task-loop-notified.json":
				raise KeyboardInterrupt
			real(path, data)

		with self.clock_stamps():
			with patch.object(tp, "_write_json", die), contextlib.suppress(KeyboardInterrupt):
				self.run_clock(["run"], until=1030)
			text, = [p["text"] for p in self.inbox()]
			self.run_clock(["run"], start=1030, until=1060)
			self.assertEqual([p["text"] for p in self.inbox()].count(text), 1)
			(self.root / "task-loop-notified.json").unlink()
			(self.root / "inbox.jsonl").write_text(json.dumps({"from": "other", "text": text, "ts": tp.time.strftime("%Y-%m-%d %H:%M:%S", tp.time.localtime(1000))}) + "\n")
			self.run_clock(["run"], start=1060, until=1090)
		self.assertEqual([p["from"] for p in self.inbox() if p["text"] == text], ["other", "task-loop"])

	def test_recorded_reminder_is_posted_again_when_due(self):
		"""A reminder that was recorded repeats in the same loop although the inbox still holds the earlier post."""
		self.master.read_inbox = lambda: (self.inbox(), 0)
		self.master.CONFIG = {"task_loop": {}}
		self.run_clock(["run"], until=12000, interval=600)
		self.assertGreaterEqual(sum(p.get("record", "").startswith("task-loop-review.json:") for p in self.inbox()), 2)

	def test_native_verification(self):
		"""Only a unique live child verifies its brief and suppresses the hourly reminder."""
		tp._nudge_dependencies.side_effect = self.nudge_dependencies
		lease = {"token": "current"}
		(self.root / "task-loop.lease").write_text(json.dumps(lease))
		self.master.lease = lambda *a, **kw: contextlib.nullcontext(lease)
		self.owner.update(name="lead", thread_id="parent")
		self.master.PROJECT = str(self.root)
		self.master.PROJECTS = None
		path = self.root / "procs.json"
		entry = dict(kind="agent", agent="t3-check-20300101", tasks=[3], owner="lead", provider="codex",
		             what="registered by master.py brief")
		path.write_text(json.dumps([entry]))
		child = dict(agent_id="child", agent_path="/root/check", parent="parent", state="RUNNING")
		provider = providers.get_provider("gpt")
		with patch.object(providers, "iter_providers", return_value=[provider]), patch.object(provider, "native_agent_jobs") as probe:
			for i, jobs in enumerate(([child], [dict(child, state="DONE")], [dict(child, state="UNKNOWN")], [dict(child, parent="other")],
			                          [child, dict(child, agent_id="second")], [child, dict(child, state="DONE")], [])):
				probe.return_value = jobs
				start = 1000 + 3600 * i
				waits = self.root / "task-loop-dependencies.json"
				if waits.exists():	# the growing pause of an unchanged reminder is tested on its own: keep it at one hour here
					saved = json.loads(waits.read_text())
					waits.write_text(json.dumps({k: v[0] if isinstance(v, list) else v for k, v in saved.items()}))
				self.run_clock(["run"], start=start, interval=30, until=start + 60)
				self.assertEqual(probe.call_count, i + 1)
				hourly = [p["text"].split()[0] for p in self.inbox() if "no owner, update" in p["text"]]
				self.assertEqual(hourly.count("T3"), i, jobs)
				self.assertEqual(hourly.count("T5"), i + 1)
				stamp = json.loads((self.root / "reconcile.json").read_text())
				self.assertEqual(stamp["verified_at"], start)
				self.assertEqual(dict(task=3, reason="no-verified-worker") in stamp["drift"], i != 0, jobs)
			start += 60
			self.run_clock(["run"], start=start, until=start + 30)
			self.assertEqual(sum("no owner, update" in p["text"] for p in self.inbox()), len(hourly))
			stamp = json.loads((self.root / "reconcile.json").read_text())
			self.assertEqual(stamp["verified_at"], start)
			probe.side_effect = lambda *a, **kw: (self.root / "task-loop.lease").unlink()
			self.run_clock(["run"], start=start + 60, until=start + 90)
			self.assertEqual(json.loads((self.root / "reconcile.json").read_text()), stamp)
		self.assertEqual(json.loads(path.read_text()), [entry])

	def test_native_identity_and_precedence(self):
		"""Provider IDs verify independent workers but never supersede process or status evidence."""
		entries = [dict(kind="agent", agent=name, agent_id=name, provider="gpt", tasks=[3], **fields)
		           for name, fields in (("live", {}), ("complete", {}), ("reported", dict(final="STATUS: HANDOFF")),
		                                ("launch", dict(launcher_pid=8)), ("process", dict(worker_pid=9)),
		                                ("run", dict(agent_run=True)))]
		jobs = [dict(agent_id=e["agent_id"], parent="parent", state="DONE" if e["agent"] == "complete" else "RUNNING")
		        for e in entries]
		provider = providers.get_provider("gpt")
		self.master.PROJECT = str(self.root)
		self.master.PROJECTS = None
		observed = tp._observe(entries, str(self.root), self.master, 1000)
		with patch.object(providers, "iter_providers", return_value=[provider]), patch.object(provider, "native_agent_jobs", return_value=jobs):
			sample = [facts for _, facts in tp._verification_pairs(observed, self.master, self.owner, 1000)]
		self.assertEqual([facts["state"] for facts in sample], ["RUNNING", "UNKNOWN", "HANDOFF", "REGISTERED", "UNKNOWN", "UNKNOWN"])
		self.assertEqual(sample[0]["drift"], [])
		self.assertEqual(sample[1]["drift"], ["unverified"])
		self.assertFalse(any(e.facts["active"] for e in observed))
		self.assertEqual(tp._busy_tasks(observed[1:2], str(self.root)), {3})

	def test_keep_awake_tracks_work_each_tick(self):
		"""Renew for a running task, then a lone agent, and let the timer lapse when only pending and review tasks remain."""
		self.master.caffeine = Mock()
		path = self.root / "procs.json"
		lease = {"token": "current"}
		(self.root / "task-loop.lease").write_text(json.dumps(lease))
		self.master.lease = lambda *a, **kw: contextlib.nullcontext(lease)
		job = dict(kind="agent", agent="worker", tasks=[3], run_id="bound", worker_pid=22, worker_lstart="start")
		path.write_text(json.dumps([job]))
		self.book.update(3, state="in_progress", actor="worker", origin="agent", owner_run="bound", now=900)
		with patch.dict(os.environ, MASTER_NO_CAFFEINE="0"):
			self.run_clock(["run"], until=1090, events={1030: lambda: path.write_text(json.dumps([dict(job, done=True, worker_exit=1030)]))})
			self.assertEqual(self.book.row(3)["state"], "review")
			stamp = json.loads((self.root / "reconcile.json").read_text())
			self.assertEqual((stamp["fence"], stamp["verified_at"]), (4, 1060))
			self.assertEqual([(v["owner_run"], v["fence"]) for _, v in self.book.corrections()], [("bound", 4)])
			self.master.caffeine.assert_called_once_with(60, quiet=True)
			path.write_text(json.dumps([dict(job, tasks=[])]))
			self.run_clock(["run"], start=1090, until=1150)
			self.assertEqual(self.master.caffeine.call_count, 3)
			self.master.CONFIG["task_loop"]["keep_awake"] = False
			self.run_clock(["run"], start=1150, until=1180)
			self.assertEqual(self.master.caffeine.call_count, 3)

	def test_repair_precheck(self):
		"""Skip both locks for unchanged rows and recheck a finished run after acquiring them."""
		lease = {"token": "mine"}
		(self.root / "task-loop.lease").write_text(json.dumps(lease))
		self.master.lease = lambda *a, **kw: contextlib.nullcontext(lease)
		path = self.root / "procs.json"
		path.write_text("[]")
		job = dict(kind="agent", agent="job", tasks=[3], run_id="bound", done=True)
		self.book.update(3, state="in_progress", origin="agent", owner_run="bound", now=900)
		with patch.object(tp, "_loop_snapshot", return_value=(None, [])) as snapshot:
			self.run_clock(["run"], until=1030)
		repair = snapshot.call_args.kwargs["repair"]
		self.master.owner_state = Mock(return_value="alive")
		titles = tp._load_ledger_titles(self.root, self.master)
		rows = tp._read_progress_rows()
		self.master.lock_ex.reset_mock()
		with patch.object(tp, "_with_ledger_snapshot", wraps=tp._with_ledger_snapshot) as locked:
			self.assertFalse(repair(titles, rows))
			self.master.lock_ex.assert_not_called()
			locked.assert_not_called()
			path.write_text(json.dumps([job]))
			self.master.lock_ex.side_effect = lambda guard: path.write_text("[]")
			with patch.object(tp, "reconcile_owners") as reconcile:
				self.assertFalse(repair(titles, rows))
				reconcile.assert_not_called()
			locked.assert_called_once()
			self.assertEqual(self.book.row(3)["state"], "in_progress")
			path.write_text(json.dumps([job]))
			self.master.lock_ex.side_effect = None
			self.assertEqual(repair(titles, rows), [3])
			self.assertEqual(self.book.row(3)["state"], "review")

	def test_repair_gates_and_registry(self):
		"""Only an eligible lease holder repairs rows and completion checks read the shared registry."""
		lease = {"token": "mine"}
		self.master.lease = lambda *a, **kw: contextlib.nullcontext(lease)
		job = dict(kind="agent", agent="job", tasks=[3], run_id="bound", done=True)
		(self.root / "procs.json").write_text(json.dumps([job]))
		private = self.root / "private"
		private.mkdir()
		(private / "procs.json").write_text("[]")
		self.api.state_path = lambda name: str((private if name == "procs.json" else self.root) / name)
		self.book.update(3, state="in_progress", origin="agent", owner_run="bound", now=900)
		(self.root / "task-loop.lease").write_text(json.dumps(lease))
		self.master.install_pending = lambda kit: True
		with patch.object(tp, "_completion_nudges", return_value={}) as check:
			self.run_clock(["run"], until=1030)
			self.assertEqual(check.call_args.args[0], [job])
		self.master.install_pending = lambda kit: False
		(self.root / "task-loop.lease").write_text('{"token":"other"}')
		self.run_clock(["run"], until=1030)
		self.assertEqual(self.book.row(3)["state"], "in_progress")
		self.api.sqlite.assert_not_called()

	def test_keep_awake_solo_task_and_read_only_checks(self):
		"""A solo running task keeps the machine awake only in the background loop."""
		self.master.caffeine = Mock()
		with patch.dict(os.environ, MASTER_NO_CAFFEINE="0"):
			self.run_in(self.command, [])
			self.run_in(self.prompt, "hi", {})
			self.run_in(self.cmds["task-loop"], ["status"])
			self.master.caffeine.assert_not_called()
			self.run_clock(["run"], until=1060, quota=False)
			self.assertEqual(self.master.caffeine.call_count, 2)
			self.master.owner_state = Mock(return_value="alive")
			self.assertEqual(self.run_in(self.command, ["--pause"])[0], 0)
			self.run_clock(["run"], start=1060, until=1090)
			self.assertEqual(self.master.caffeine.call_count, 2)

	def test_loop1_corrupt_database_keeps_hooks_alive(self):
		"""LOOP-1: a corrupt progress ledger gives a warning; the other lines reach the master at the prompt and the inbox line at
		the stop (the main context hook shows it at the prompt)."""
		self.book.path.write_bytes(b"invalid ledger" * 100)
		self.posts.append({"from": "dashboard", "text": "x"})
		lines = self.run_in(self.prompt, "hi", {})[0]
		self.assertTrue(any(l.startswith(tp.WARNING_PREFIX + "progress ledger unreadable") for l in lines), lines)
		self.assertFalse(any(l.startswith("inbox: ") for l in lines), "no second inbox line next to the main hook's")
		self.assertTrue(any(l.startswith(tp.WARNING_PREFIX + "task ledger unreadable") for l in lines), lines)
		self.assertFalse(any("Start T" in l for l in lines), lines)
		self.assertEqual(self.book.path.read_bytes(), b"invalid ledger" * 100)
		stop = self.run_in(self.stop, {})[0]
		self.assertTrue(stop, "the stop still blocks")
		self.assertTrue(any(l.startswith("inbox: 1 unread") for l in stop), stop)

	def test_loop2_non_utf8_ledger(self):
		"""LOOP-2: a Windows-1252 byte in docs/open-tasks.md does not silence the hooks."""
		path = self.root / "docs/open-tasks.md"
		path.write_bytes(b"## Open\n### T6 | caf\xe9 \x96 task\n- Status: blocked\n")
		lines = self.run_in(self.prompt, "hi", {})[0]
		self.assertTrue(any(l.startswith("Start T6, T1.") or l.startswith("Start T6, T1 (") for l in lines), lines)

	def test_loop3_invalid_pause_fails_open_and_is_repaired(self):
		"""LOOP-3: an empty or corrupt pause file warns instead of silencing; start and claim remove it."""
		pause = self.root / "task-loop-pause.json"
		for content in ("", "{", "[]", '{"pid": 1}'):
			pause.write_text(content)
			(self.root / "task-loop-notified.json").unlink(missing_ok=True)	# warnings repeat only every 30 min
			lines = self.run_in(self.prompt, "hi", {})[0]
			self.assertTrue(any("unreadable pause file" in l for l in lines), content)
			self.assertTrue(any("Start T6" in l for l in lines), content)
			self.assertIn("invalid pause file", self.run_in(self.cmds["task-loop"], ["status"])[1])
		popen = Mock()
		rc, out = self.run_in(self.cmds["task-loop"], ["start"], popen=popen)
		self.assertIn("removed an unreadable pause file", out)
		self.assertIn("task loop started", out)
		self.assertFalse(pause.exists())
		pause.write_text("")
		(self.root / "task-loop-wanted.json").unlink()
		self.run_in(self.hooks["master_claim"], {"fence_token": 4}, popen=popen)
		self.assertFalse(pause.exists(), "claim repairs it")
		self.assertEqual(popen.call_count, 2)

	def test_loop4_unknown_owner_retries(self):
		"""LOOP-4: an unknown master state (failed process check) skips the round; only a dead or changed master ends the loop."""
		states = iter(["unknown", "unknown", "alive", "dead"])
		self.master.CONFIG["task_loop"]["interval_seconds"] = 5
		self.master.owner_state = Mock(side_effect=lambda lock: next(states))
		with patch.object(tp.time, "sleep"):
			rc, _ = self.run_in(self.cmds["task-loop"], ["run"])
		self.assertEqual(rc, 0)
		self.assertEqual(len(self.inbox()), 3, "posted in the round after the unknown one")
		self.master.owner_state = Mock(side_effect=OSError("ps failed"))
		self.master.read_lock = Mock(side_effect=[self.owner, self.owner, dict(self.owner, fence_token=5)])
		with patch.object(tp.time, "sleep"):
			self.assertEqual(self.run_in(self.cmds["task-loop"], ["run"])[0], 0, "a process check that raises is unknown")

	def test_loop5_orphaned_agents_free_their_tasks(self):
		"""LOOP-5: an agent whose session is gone does not count as running: its task is pending again and a nudge says so."""
		(self.root / "procs.json").write_text(json.dumps([{"kind": "agent", "agent": "job-o", "pid": 777, "lstart": "x",
		                                                    "tasks": [6]}]))
		lines = self.run_in(self.prompt, "hi", {})[0]
		self.assertIn("Start T1.", lines)
		self.master.owner_state.side_effect = lambda e: "dead" if e["pid"] == 777 else "alive"
		lines = self.run_in(self.prompt, "hi", {})[0]
		self.assertIn("Start T6, T1.", lines)
		self.assertTrue(any(l.startswith("job-o orphaned") and "T6 open" in l for l in lines), lines)
		self.assertFalse(any(l.startswith("job-o ") for l in self.run_in(self.prompt, "hi", {})[0]), "nudged once")

	def test_loop8_corrupt_notified_file(self):
		"""LOOP-8: a corrupt or non-numeric dedup file never breaks the hooks or the loop."""
		path = self.root / "task-loop-notified.json"
		for content in ("{", "[]", json.dumps({"x": "abc", "stop:y": None})):
			path.write_text(content)
			self.assertTrue(self.run_in(self.stop, {})[0], content)
			self.assertTrue(self.run_in(self.prompt, "hi", {})[0], content)
		json.loads(path.read_text())

	def test_blocker_observations(self):
		"""Check CLI and dashboard waits twice, release the claim, and verify no notification or state writes."""
		from smk.dashboard import snapshot_live
		self.master.STATE = self.master.REPO = str(self.root)
		self.master.read_file_locks = Mock(return_value={"shared.py": dict(owner="editor", pid=45, since="09:20")})
		lf.put(self.book.path, {"T1": dict(lf.values(self.book.path)["T1"], text="Files: shared.py")}, "edit")
		lf.append(self.book.path,
		          [dict(kind="t", event="done", id=tid, text="done") for tid in (2, 3, 4, 6, 7)])
		before = self.book.path.read_bytes()
		with patch.dict(vars(snapshot_live.shared), TP=tp, M=self.master), patch.object(tp, "_reload_config"), \
		     patch.object(tp, "_loop_quota", return_value=True):
			for _ in range(2):
				_, text = self.run_in(self.cmds["task-loop"], ["status"])
				self.assertEqual(text.count("Waiting: T1"), 1)
				self.assertIn("shared.py held by editor", text)
				self.assertIn("PID 45 since 09:20", text)
				self.assertIn("No reason recorded", text)
				self.assertIn("no automatic retry", text)
				blockers = {}
				# A busy inbox can hide recurring reminders, but must not hide task blockers.
				recurring = Mock()
				recurring.describe.side_effect = RuntimeError("busy")
				with patch.dict(self.master.CONFIG, task_loop={"recurring": []}), patch.dict(vars(snapshot_live.shared), submod=lambda name: recurring):
					info = snapshot_live._task_loop_status(self.owner, "alive", ([], None), start_waits=blockers)
				recurring.describe.assert_called_once_with(inbox=([], None))
				self.assertEqual(info["recurring_error"], "Recurring status unavailable")
				self.assertIn("Waiting: T1 — file conflict on shared.py held by editor", info["hints"])
				self.assertIn(blockers[1]["retry_when"], text)
				self.assertNotIn("retry_at", blockers[1])
			error = TimeoutError("guard")
			error.details = dict(pid=53, owner_state="unknown", waited_seconds=2)
			self.master.read_file_locks.side_effect = error
			_, text = self.run_in(self.cmds["task-loop"], ["status"])
			self.assertIn("recorded PID 53 (unknown), waited 2.00 s", text)
			self.assertNotIn("editor", text)
			self.master.read_file_locks.side_effect = None
			self.master.read_file_locks.return_value.clear()
			self.assertNotIn("Waiting: T1", self.run_in(self.cmds["task-loop"], ["status"])[1])
			snapshot_live._task_loop_status(self.owner, "alive", start_waits=blockers)
			self.assertEqual(blockers, {})
		self.assertEqual(before, self.book.path.read_bytes())
		self.assertEqual(self.inbox(), [])
		self.assertFalse((self.root / "task-loop-notified.json").exists())

	def test_waiting_for_capacity(self):
		"""A load or provider check names the condition, never a poll deadline or start time."""
		self.master.load_1min = lambda: 19
		self.master.load_limit_reason = lambda load: "1-minute load 19 > 12"
		_, text = self.run_in(self.cmds["task-loop"], ["status"])
		self.assertIn("1-minute load 19 > 12 | retry when the load returns within the limit", text)
		self.master.load_limit_reason = lambda load: ""
		self.cache.unlink()
		_, text = self.run_in(self.cmds["task-loop"], ["status"])
		self.assertIn("no fresh quota snapshot for gpt", text)
		self.assertNotIn("1-minute load", text)
		self.assertNotIn("retry at", text)

	def test_blocker_replacement(self):
		"""A second allocation replaces provisional file conflicts, and a successful check clears the result."""
		tasks = dict(pending=[1, 2], files={1: ["same"], 2: ["same"]}, stalled=[])
		details = {}
		tp._loop_lines(tasks, blockers=details)
		self.assertIn("also needed by T1", details[2]["reason"])
		limit = dict(kind="quota", reason="quota unavailable", retry_when="a provider has quota")
		lines = tp._loop_lines(tasks, limit_note=limit["reason"], blockers=details, limit=limit)
		self.assertEqual(details, {1: limit, 2: limit})
		self.assertFalse(any(map(tp._loop_blocking, lines)))
		tasks["files"] = {}
		tp._loop_lines(tasks, max_parallel=1, blockers=details)
		self.assertEqual(details[2]["retry_when"], "an agent slot opens")
		tp._loop_lines(tasks, blockers=details)
		self.assertEqual(details, {})

	def test_worker_lease_wait(self):
		"""Report only a current worker's recorded owner. A backoff cap, old run or expired pulse cannot schedule a retry."""
		from smk.base import platform_compat as pc
		from smk.session import observations
		self.master.STATE = str(self.root)
		job = dict(agent="builder", kind="agent", run_id="run", tasks=[1], worker_pid=99, worker_lstart="active")
		(self.root / "procs.json").write_text(json.dumps([job]), encoding="utf-8")
		record = dict(pid=41, lstart="original", acquired=920, token="private")
		with patch.dict(os.environ, SMK_AGENT_JOB="builder", SMK_AGENT_RUN="run"), patch.object(observations, "pulse") as pulse:
			observations.waiting("lock:files.lease", "writer", 0.25, lease=record)
		fields = pulse.call_args.kwargs
		self.assertNotIn("token", fields["lease"])
		path = Path(observations.path(str(self.root), "builder", "run", "wait"))
		path.parent.mkdir(exist_ok=True)
		with patch.object(pc, "lock_process_start", return_value="other"):
			for run, at, active in (("run", 999, True), ("run", 999, True), ("old", 999, False), ("run", 940, False)):
				path.write_text(json.dumps(dict(fields, run_id=run, agent="builder", at=at)), encoding="utf-8")
				_, text = self.run_in(self.cmds["task-loop"], ["status"])
				self.assertEqual("recorded PID 41 (recycled)" in text, active, text)
				self.assertEqual("retry when the lease becomes available" in text, active)
				self.assertNotIn("0.25", text)
			path.unlink()
			self.assertNotIn("lock:files", self.run_in(self.cmds["task-loop"], ["status"])[1])

	def test_loop9_status_names_the_skip_reason(self):
		"""LOOP-9: `task-loop status` says why pushes are skipped."""
		self.snapshot["probe"]["remaining_pct"] = 3
		self.cache.write_text(json.dumps(self.snapshot))
		text = self.run_in(self.cmds["task-loop"], ["status"])[1]
		self.assertIn("pushes skipped: quota low or unconfirmed", text)
		self.assertIn("gpt quota 3% at or below", text)
		self.assertIn("retry when the quota check confirms capacity", text)
		(self.root / "general-settings.json").write_text('{"provider_rules":{"gpt":{"task_loop_enabled":false}}}')
		self.assertIn("pushes skipped: task loop disabled", self.run_in(self.cmds["task-loop"], ["status"])[1])

	def test_loop9_status_starting_until_first_heartbeat(self):
		"""`task-loop status` says "starting" for 30 s after a spawn without a loop record, and "not running" otherwise."""
		status = lambda: self.run_in(self.cmds["task-loop"], ["status"])[1]
		self.assertIn("not running", status())
		(self.root / "task-loop-spawned.json").write_text(json.dumps({"time": 995}))
		self.assertIn("starting (started", status())
		self.run_in(self.cmds["task-loop"], ["stop"])
		self.assertIn("not running; stopped", status())
		(self.root / "task-loop-pause.json").unlink()
		(self.root / "task-loop-spawned.json").write_text(json.dumps({"time": 910}))
		self.assertIn("not running", status())

	def test_slow_tick_keeps_the_previous_heartbeat(self):
		"""A long maintenance step is visible before completion. The heartbeat advances only at the end."""
		pid = self.root / "task-loop.pid.json"
		clock = SimpleNamespace(now=1000)
		clock.time = clock.monotonic = lambda: clock.now
		records = []

		def maintenance():
			"""Inspect the running round after one minute in maintenance."""
			clock.now += 60
			records.append(json.loads(pid.read_text()))

		def sleep(seconds):
			"""Inspect the completed round and stop the fixture."""
			records.append(json.loads(pid.read_text()))
			self.master.owner_state.return_value = "dead"

		clock.sleep = sleep
		original = self.master._submod
		module = SimpleNamespace(loop_step=maintenance, master_model_step=lambda *_: records.append(json.loads(pid.read_text())))
		self.master._submod = lambda name: module if name == "maintenance" else original(name)
		with patch.object(tp, "time", clock), patch.dict(sys.modules, {"__main__": self.master}), patch("subprocess.Popen", Mock()):
			self.assertEqual(self.cmds["task-loop"](["run"]), 0)
		running, next_phase, finished = records
		self.assertEqual((running["beat"], running["phase"], running["tick_started"]), (1000, "maintenance", 1000))
		self.assertEqual((next_phase["beat"], next_phase["phase_started"]), (1000, 1060))
		self.assertEqual(finished["beat"], 1060)
		self.assertNotIn("phase", finished)
		self.assertEqual(finished["last_phase_seconds"]["maintenance"], 60)
		self.api.log.assert_any_call("task loop: slow tick (60.0 s), longest phase maintenance (60.0 s)")

	def test_delay_warning_does_not_restart_or_signal(self):
		"""Status and prompt distinguish a slow round from an overdue heartbeat ahead of the recovery threshold."""
		path = self.root / "task-loop.pid.json"
		rec = dict(pid=99, lstart="start", fence_token=4, beat=850)
		path.write_text(json.dumps(rec))
		self.assertIn("heartbeat overdue", self.run_in(self.cmds["task-loop"], ["status"])[1])
		rec.update(tick_started=880, phase="agents", phase_started=900)
		path.write_text(json.dumps(rec))
		(self.root / "task-loop-wanted.json").write_text(json.dumps({"fence_token": 4, "ts": 0}))
		message = "slow tick (120 s), agents for 100 s"
		self.assertIn(message, self.run_in(self.cmds["task-loop"], ["status"])[1])
		popen = Mock()
		self.assertIn(tp.WARNING_PREFIX + message, self.run_in(self.prompt, "hi", {}, popen=popen)[0])
		self.assertFalse(any(call.args[0][-2:] == ["task-loop", "run"] for call in popen.call_args_list))
		self.master.terminate.assert_not_called()

	def test_loop10_unchanged_lines_back_off(self):
		"""LOOP-10: an unchanged push line is reposted at most every repeat_seconds (30 min), not every inbox gap."""
		rc, _ = self.run_clock(["run"], until=1000 + 2700, interval=200)
		self.assertEqual(rc, 0)
		texts = [p["text"] for p in self.inbox()]
		self.assertEqual(len(texts), 6, texts)	# 3 lines at the start, again 30 min later
		self.assertEqual(texts[:3], texts[3:])

	def test_nudge_switches(self):
		"""Hot dashboard changes govern prompt, stop and inbox without suppressing task processing."""
		settings = self.root / "general-settings.json"
		disabled = {key: {"enabled": False} for key in ("ready", "unclosed", "stalled", "unhandled_answer", "watchdog", "completion")}
		settings.write_text(json.dumps({"task_loop_nudges": disabled}))
		lines = self.run_in(self.prompt, "hi", {})[0] or []
		self.assertFalse(any(tp._loop_blocking(line) for line in lines))
		self.assertFalse(self.run_in(self.stop, {})[0])
		with patch.object(tp, "_nudge_answers") as answers, patch.object(tp, "_completion_nudges") as completion:
			self.run_clock(["run"], until=1030)
			answers.assert_not_called()
			completion.assert_not_called()
		self.assertFalse(self.inbox())
		self.master.owner_state = Mock(return_value="alive")
		self.assertEqual(json.loads(self.run_in(self.cmds["task-loop-check"], [])[1])["pending"], [6, 1])
		disabled["ready"] = {"enabled": True}
		settings.write_text(json.dumps({"task_loop_nudges": disabled}))
		self.assertIn("Start T6, T1", self.run_in(self.stop, {})[0][0])

	def test_nudge_intervals_and_receipts(self):
		"""Independent repeat periods, edited review text and custom reminders survive restarts."""
		self.master.CONFIG["task_loop"]["nudges"] = dict(
			ready=dict(seconds=120), stalled=dict(seconds=3000), unclosed=dict(seconds=180),
			task_review=dict(enabled=True, seconds=120, text="Review open work"),
			custom_one=dict(text="Check notes", seconds=60), custom_two=dict(text="Muted", enabled=False))
		self.run_clock(["run"], until=1090, interval=30)
		self.run_clock(["run"], start=1090, until=1210, interval=30)
		texts = [p["text"] for p in self.inbox()]
		self.assertEqual(sum("Start T6, T1" in text for text in texts), 2)
		self.assertEqual(sum("T7 done/failed" in text for text in texts), 2)
		self.assertEqual(texts.count("Review open work"), 2)
		self.assertEqual(texts.count("Check notes"), 4)
		self.assertEqual(len(texts), 10, texts)

	def test_deleted_review_and_live_changes(self):
		"""Delete the standard review, disable a custom row mid-run and keep other notices."""
		self.master.CONFIG["task_loop"].update(task_review_nudges=True)
		path = self.root / "general-settings.json"
		settings = dict(task_review={"deleted": True}, custom_notes={"text": "Check notes", "seconds": 30})
		path.write_text(json.dumps(dict(task_loop_nudges=settings)))
		def disable():
			"""Simulate a dashboard write during the running task loop."""
			settings["custom_notes"]["enabled"] = False
			path.write_text(json.dumps(dict(task_loop_nudges=settings)))
		self.run_clock(["run"], until=1120, interval=30, events={1030: disable})
		texts = [p["text"] for p in self.inbox()]
		self.assertEqual(texts.count("Check notes"), 1)
		self.assertFalse(any("close released" in text for text in texts))
		self.assertEqual(len(texts), 4, texts)

	def test_loop10_changed_line_reposted_after_inbox_gap(self):
		"""LOOP-10: a line that went away and came back is reposted after inbox_gap_seconds."""
		def set_t7(state):
			"""Return an event that sets the progress state of T7."""
			def run():
				"""Write the state."""
				self.book.update(7, state=state, reopened=state == "idle")
			return run
		self.master.read_inbox = lambda: (self.inbox(), 0)
		with self.clock_stamps():
			self.run_clock(["run"], until=1300, interval=5, events={1050: set_t7("idle"), 1100: set_t7("done")})
		unclosed = [p for p in self.inbox() if p["text"].startswith("T7 done/failed")]
		self.assertEqual(len(unclosed), 2, "posted at 1000, gone at 1050, back at 1100, reposted 120 s after the first post")
	def test_start_line_of_a_task_once_per_repeat(self):
		"""A "Start" line that was away for a while is not posted again; a task not named yet is, at once."""
		def set_task(tid, state):
			"""Return an event that sets the progress state of a task."""
			return lambda: self.book.update(tid, state=state)
		self.book.update(1, state="in_progress")
		self.master.read_inbox = lambda: (self.inbox(), 0)
		with self.clock_stamps():
			self.run_clock(["run"], until=1600, interval=5,
			               events={1100: set_task(6, "in_progress"), 1300: set_task(6, "idle"), 1400: set_task(1, "idle")})
		starts = [p["text"] for p in self.inbox() if p["text"].startswith("Start T")]
		self.assertEqual(starts, ["Start T6.", "Start T1."])

	def starts(self):
		return [p["text"] for p in self.inbox() if p["text"].startswith("Start T")]

	def set_state(self, tid, state):
		"""Return an event that sets the progress state of a task."""
		return lambda: self.book.update(tid, state=state)

	def test_every_task_of_a_start_line_is_read(self):
		"""Three tasks were named: none of them is named again when the first one is taken."""
		lf.append(self.book.path, [dict(kind="t", event="status", id=3, text="idle")])
		self.book.update(3, state="idle")
		self.master.read_inbox = lambda: (self.inbox(), 0)
		with self.clock_stamps():
			self.run_clock(["run"], until=1300, interval=5, events={1100: self.set_state(6, "in_progress")})
		self.assertEqual(len(self.starts()), 1, self.starts())
		self.assertEqual(self.starts()[0].count("T"), 3, self.starts())

	def test_a_task_that_is_not_due_keeps_its_time(self):
		"""T6 is said at 1100 and T1 at 1200; T6 is due again at 2900, however often T1 was said in between."""
		self.book.update(1, state="in_progress")
		self.book.update(6, state="in_progress")
		self.master.read_inbox = lambda: (self.inbox(), 0)
		with self.clock_stamps():
			self.run_clock(["run"], until=2990, interval=5, events={1100: self.set_state(6, "idle"), 1200: self.set_state(1, "idle")})
		self.assertEqual(self.starts()[:3], ["Start T6.", "Start T1.", "Start T6."])

	def test_the_dependency_reminder_and_the_start_line_share_the_receipt(self):
		ready = ("dependency:1:ready", "Start T1: dependencies closed.", "home", 0)
		self.master.read_inbox = lambda: (self.inbox(), 0)
		for since, expected in ((1000, ["Start T1: dependencies closed.", "Start T6."]), (1100, ["Start T6, T1."])):
			with self.subTest(since=since):
				for name in ("inbox.jsonl", "task-loop-notified.json", "task-loop-dependencies.json"):
					(self.root / name).unlink(missing_ok=True)
				with self.clock_stamps(), patch.object(tp, "_nudge_dependencies", self.nudge_dependencies), \
				     patch.object(tp, "_dependency_messages", lambda *a: [ready] if tp.time.time() >= since else []):
					self.run_clock(["run"], until=1300, interval=5)
				self.assertEqual(self.starts(), expected)

	def test_a_start_reminder_of_a_dependency(self):
		"""Named lately: held back, and the tick goes on. It is due after the seconds of the `ready` rule, and a failed post is tried again."""
		self.master.read_inbox = lambda: (self.inbox(), 0)
		self.master.CONFIG["task_loop"]["nudges"] = dict(ready=dict(seconds=100))
		results = []

		def nudge(path, activity, ledger, now, told, rules=None):
			first = told("Start T12: dependencies closed.", "home")
			lock = self.master.read_lock
			if not results:	# the lock is another one: this post fails
				self.master.read_lock = lambda: {"fence_token": -1}
			results.append([first, told("Start T13: dependencies closed.", "home")])
			self.master.read_lock = lock
			tp._write_json(path, {"tick": len(results)})	# as the real one: the record changes after a post
		with self.clock_stamps(), patch.object(tp, "_nudge_dependencies", nudge):
			self.run_clock(["run"], until=1150, interval=5)
		self.assertEqual(results[:2], [[True, False], [True, True]])
		posted = [p["text"][:9] for p in self.inbox()]
		self.assertEqual([posted.count("Start T12"), posted.count("Start T13")], [2, 2], posted)

	def test_loop11_lease_lost_ends_the_loop(self):
		"""LOOP-11: the loop exits when its lease was taken over (its heartbeat thread stops silently then)."""
		(self.root / "task-loop.lease").write_text(json.dumps({"token": "other"}))
		self.master.lease = lambda *a, **k: contextlib.nullcontext({"token": "mine"})
		rc, _ = self.run_clock(["run"], until=10 ** 9, interval=5)
		self.assertEqual(rc, 0)
		self.assertFalse((self.root / "task-loop.pid.json").exists())

	def test_loop11_prompt_restarts_a_missing_or_hung_loop(self):
		"""LOOP-11: a loop that should run but is missing (lease timeout, crash) or hung is restarted by the prompt hook."""
		popen = Mock()

		def loop_launches():
			"""Count task-loop launches separately from process lookups performed by file locks."""
			return sum(call.args[0][-2:] == ["task-loop", "run"] for call in popen.call_args_list)

		self.run_in(self.cmds["task-loop"], ["start"], popen=popen)
		self.assertEqual(loop_launches(), 1)
		lines = self.run_in(self.prompt, "hi", {}, popen=popen)[0]
		self.assertFalse(any("restarted" in l for l in lines), "a just-started loop may still wait for the lease")
		wanted = self.root / "task-loop-wanted.json"
		wanted.write_text(json.dumps({"fence_token": 4, "ts": 0}))
		lines = self.run_in(self.prompt, "hi", {}, popen=popen)[0]
		self.assertIn("task loop: background loop was not running; restarted it", lines)
		self.assertEqual(loop_launches(), 2)
		self.run_in(self.prompt, "hi", {}, popen=popen)
		self.assertEqual(loop_launches(), 2, "at most once per HEAL_GAP_SECONDS")
		wanted.write_text(json.dumps({"fence_token": 4, "ts": 0}))
		(self.root / "task-loop-notified.json").unlink()
		(self.root / "task-loop.pid.json").write_text(json.dumps({"pid": 99, "lstart": "x", "fence_token": 4, "beat": 1}))
		lines = self.run_in(self.prompt, "hi", {}, popen=popen)[0]
		self.assertIn("task loop: background loop was hung; restarted it", lines)
		self.master.terminate.assert_called_once_with(99)
		self.assertEqual(loop_launches(), 3)

	def test_loop11_claim_does_not_spawn_twice(self):
		"""LOOP-11: two claim events of one fence start one waiter."""
		popen = Mock()
		for _ in range(3):
			self.run_in(self.hooks["master_claim"], {"fence_token": 4}, popen=popen)
		self.assertEqual(popen.call_count, 1)

	def test_loop12_stop_survives_reclaim(self):
		"""LOOP-12: `task-loop stop` holds for every later claim (same or other session) until `task-loop start`."""
		self.run_in(self.cmds["task-loop"], ["stop"])
		popen = Mock()
		for change in (dict(fence_token=5), dict(fence_token=6, pid=13, lstart="other")):
			self.owner.update(change)
			self.master.session_pid = lambda: self.owner["pid"]
			self.run_in(self.hooks["master_claim"], {"fence_token": self.owner["fence_token"]}, popen=popen)
			self.assertEqual(popen.call_count, 0, change)
			self.assertIsNone(self.run_in(self.prompt, "hi", {}, popen=popen)[0])
			self.assertIsNone(self.run_in(self.stop, {})[0])
			self.assertIn("stopped", self.run_in(self.cmds["task-loop"], ["status"])[1])
			with patch.object(tp.time, "sleep"):
				self.assertEqual(self.run_in(self.cmds["task-loop"], ["run"])[0], 0)
			self.assertEqual(self.inbox(), [], "a loop started anyway exits at once")
		self.run_in(self.cmds["task-loop"], ["start"], popen=popen)
		self.assertEqual(popen.call_count, 1)
		self.assertFalse((self.root / "task-loop-pause.json").exists())

	def test_loop12_stop_without_verified_master(self):
		"""LOOP-12: stop works even when the master cannot be verified (stop means stop)."""
		self.master.owner_state.return_value = "unknown"
		(self.root / "task-loop.pid.json").write_text(json.dumps({"pid": 99, "lstart": "x", "fence_token": 4}))
		self.master.owner_state = Mock(side_effect=lambda lock: "alive" if lock.get("pid") == 99 else "unknown")
		self.assertEqual(self.run_in(self.cmds["task-loop"], ["stop"])[0], 0)
		self.master.terminate.assert_called_once_with(99)
		self.assertTrue(json.loads((self.root / "task-loop-pause.json").read_text())["stopped"])

	def test_loop14_pid_record_without_start_time(self):
		"""LOOP-14: a pid record without a start time and heartbeat is not trusted (a reused pid is not the loop)."""
		(self.root / "task-loop.pid.json").write_text(json.dumps({"pid": 99, "lstart": "", "fence_token": 4}))
		self.assertIn("not running", self.run_in(self.cmds["task-loop"], ["status"])[1])
		popen = Mock()
		self.assertIn("task loop started", self.run_in(self.cmds["task-loop"], ["start"], popen=popen)[1])
		self.assertEqual(popen.call_count, 1)

	def test_stop_without_start_time(self):
		"""A recent heartbeat permits a pause marker but cannot authorize a signal."""
		(self.root / "task-loop.pid.json").write_text(json.dumps({"pid": 99, "beat": 999, "fence_token": 4}))
		self.assertEqual(self.run_in(self.cmds["task-loop"], ["stop"])[0], 0)
		self.master.terminate.assert_not_called()

	def test_loop14_failed_post_is_retried(self):
		"""LOOP-14: a line whose inbox post failed is not recorded as pushed; the next round posts it."""
		good = self.master.INBOX
		(self.root / "docs/open-tasks.md").touch()
		self.master.INBOX = str(self.root / "docs/open-tasks.md/inbox.jsonl")
		self.master.CONFIG["task_loop"]["interval_seconds"] = 5
		self.master.owner_state = Mock(side_effect=["alive", "dead"])
		rec = {}

		def keep(path, data):
			"""Remember the last pid record written by the loop."""
			if str(path).endswith("task-loop.pid.json"):
				rec.update(data)
			return real(path, data)
		real = tp._write_json
		with patch.object(tp.time, "sleep"), patch.object(tp, "_write_json", side_effect=keep):
			self.run_in(self.cmds["task-loop"], ["run"])
		self.assertIn("inbox post failed", rec.get("error") or "")
		self.master.INBOX = good
		self.master.owner_state = Mock(side_effect=["alive", "dead"])
		with patch.object(tp.time, "sleep"):
			self.run_in(self.cmds["task-loop"], ["run"])
		self.assertEqual(len(self.inbox()), 3)

	def test_m1_stop_chain_blocks_new_inbox_posts(self):
		"""LOOP-M1 (plugin side): after a blocked stop, a stop with stop_hook_active blocks again only for new lines."""
		first = self.run_in(self.stop, {})[0]
		self.assertTrue(first)
		self.assertIsNone(self.run_in(self.stop, {"stop_hook_active": True})[0])
		self.posts.append({"from": "watchdog", "text": "agent x stalled"})
		out = self.run_in(self.stop, {"stop_hook_active": True})[0]
		self.assertEqual(out, ["inbox: 1 unread (#1, watchdog): master.py inbox, act, then master.py ack 1."])
		self.assertIsNone(self.run_in(self.stop, {"stop_hook_active": True})[0], "repeats end the chain")


if __name__ == "__main__":
	unittest.main()
