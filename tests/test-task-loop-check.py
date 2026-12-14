"""Isolated task-loop-check command tests, without provider or process probes."""
import contextlib
import importlib.util
import io
import json
import sqlite3
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


def load(name):
	path = kit / (name + ".py")
	spec = importlib.util.spec_from_file_location(name, path)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


def setUpModule():
	global kit, tp, providers
	tmp = tempfile.TemporaryDirectory()
	unittest.addModuleCleanup(tmp.cleanup)
	root = Path(__file__).resolve().parents[1]
	kit = Path(tmp.name) / "session-master-kit"
	(kit / "plugins").mkdir(parents=True)
	for script in ("master.py", "master_lock.py", "master_state.py", "master_hooks.py", "master_tooling.py", "master_plugins.py", "providers.py", "provider_quota.py"):
		shutil.copy(root / "session-master-kit" / script, kit)
	shutil.copy(root / "examples/plugins/task_progress.py", kit / "plugins")
	tp = load("plugins/task_progress")
	providers = load("providers")


class LoopCheck(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = Path(tmp.name)
		(self.root / "docs").mkdir()
		status = ["open", "blocked", "in progress", "open", "open", "idle", "open"]
		(self.root / "docs/open-tasks.md").write_text(
			"## Open\n" + "".join(f"### T{i} | task\n- Status: {s}\n" for i, s in enumerate(status, 1))
			+ "## Done\n### T8 | done\n- Status: open\n")
		with contextlib.closing(sqlite3.connect(self.root / "task_progress.db", isolation_level=None)) as db:
			tp._init_db(db)
			db.executemany("INSERT INTO task_progress(task_id,state,updated_at,importance) VALUES(?,?,?,?)",
			               [(3, "in_progress", 700, "high"), (4, "review", 701, "medium"),
			                (5, "blocked", 300, "medium"), (6, "idle", 300, "critical"),
			                (7, "done", 1, "high")])
		api = Mock(project_dir=str(self.root), state_dir=str(self.root), state_path=self.root.joinpath)
		tp.register(api)
		self.command = next(c.args[1] for c in api.command.call_args_list if c.args[0] == "task-loop-check")
		self.owner = dict(pid=12, lstart="start", provider="gpt", fence_token=4)
		self.master = SimpleNamespace(P=providers, CONFIG={}, read_lock=Mock(return_value=self.owner),
		                              GUARD=self.root / "master.guard", lock_ex=Mock(),
		                              session_pid=lambda: 12, owner_state=Mock(return_value="alive"),
		                              _owner_mismatch=Mock(return_value=None))
		self.cache = self.root / "codex-rate-limits-cache.json"
		self.snapshot = {"fetched_at": 999, "probe": {"remaining_pct": 80}}

	def check(self, code=0, args=None):
		if self.snapshot is not None:
			self.cache.write_text(json.dumps(self.snapshot))
		output = io.StringIO()
		with patch.dict(sys.modules, {"__main__": self.master}), patch.object(tp.time, "time", return_value=1000), \
		     patch("subprocess.Popen", side_effect=AssertionError("external probe")), contextlib.redirect_stdout(output):
			self.assertEqual(self.command(args or []), code)
		return output.getvalue().strip()

	def test_installed_command(self):
		result = subprocess.run([sys.executable, "-IB", str(kit / "master.py"), "task-loop-check", "--help"],
		                        cwd=kit.parent, env={"SESSION_MASTER_DIR": str(self.root)},
		                        capture_output=True, text=True, timeout=10)
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertIn("usage: master.py task-loop-check", result.stderr + result.stdout)

	def test_pending_order_and_stall_boundary(self):
		self.assertEqual(json.loads(self.check()), {"pending": [6, 1], "stalled": [3]})

	def test_pause_and_resume(self):
		with patch.object(tp, "_loop_quota", side_effect=AssertionError("unexpected quota read")):
			self.assertIn("paused", self.check(args=["--pause"]))
			self.assertIn("paused", self.check())
			self.assertIn("cleared", self.check(args=["--resume"]))
		self.assertIn("pending", self.check())

	def test_invalid_pause_recovery(self):
		for content in ("{", "[]", "{}"):
			(self.root / "task-loop-pause.json").write_text(content)
			self.assertIn("invalid pause", self.check(1))
			self.assertIn("invalid pause", self.check(1, ["--resume"]))
			self.check(args=["--pause"])
			self.assertIn("paused", self.check())
			self.check(args=["--resume"])
			self.assertIn("pending", self.check())

	def test_pause_session_identity(self):
		self.check(args=["--pause"])
		for change in (dict(fence_token=5), dict(pid=13), dict(lstart="other")):
			self.master.read_lock.return_value = dict(self.owner, **change)
			self.assertIn("pending", self.check())

	def test_switch_requires_verified_owner(self):
		for flag in ("--pause", "--resume"):
			self.master.owner_state.return_value = "unknown"
			self.assertIn("unverified", self.check(1, [flag]))
			self.master.owner_state.return_value = "alive"
			self.master.read_lock.side_effect = [self.owner, dict(self.owner, fence_token=5)]
			self.assertIn("master changed", self.check(1, [flag]))
			self.master.read_lock.side_effect = None
			self.assertFalse((self.root / "task-loop-pause.json").exists())

	def test_pause_during_check(self):
		def interrupt(*args):
			self.check(args=["--pause"])
			return True

		with patch.object(tp, "_loop_quota", side_effect=interrupt):
			self.assertIn("paused", self.check())

	def test_disabled(self):
		(self.root / "general-settings.json").write_text('{"provider_rules":{"gpt":{"task_loop_enabled":false}}}')
		self.check(args=["--pause"])
		self.check(args=["--resume"])
		self.assertIn("disabled", self.check())

	def test_missing_low_expired_and_invalid_quota(self):
		for self.snapshot in (None, {}, {"probe": {"remaining_pct": 5}, "fetched_at": 999},
		                      dict(self.snapshot, fetched_at=940), dict(self.snapshot, reset_epochs=[1000]),
		                      dict(self.snapshot, error=True)):
			self.assertIn("quota low or unconfirmed", self.check())

	def test_gemini_reset_window(self):
		self.owner["provider"] = "gemini"
		self.cache = self.root / "agy-usage-cache.json"
		for epochs, usable in (([998, 999, 1001], True), ([999.5], False), ([998, 1000], False),
		                       ([None], False), ([False], False), (["invalid"], False), ({}, False)):
			with self.subTest(epochs=epochs):
				self.snapshot["reset_epochs"] = epochs
				self.assertEqual("pending" in self.check(), usable)

	def test_codex_past_reset_expires(self):
		self.snapshot["reset_epochs"] = [998]
		self.assertIn("quota low or unconfirmed", self.check())

	def test_manual_snapshot_expires(self):
		self.snapshot = None
		for updated in (999, 700):
			(self.root / "provider-quotas.json").write_text(json.dumps({"gpt": {"remaining_pct": 20, "updated_epoch": updated}}))
			self.assertEqual("pending" in self.check(), updated == 999)

	def test_owner_lost_or_unverified(self):
		for state in ("dead", "unknown"):
			self.master.owner_state.return_value = state
			self.assertIn("unverified", self.check(1))
		self.master.owner_state.return_value = "alive"
		self.master._owner_mismatch.return_value = "wrong session"
		self.assertIn("unverified", self.check(1))

	def test_takeover(self):
		for change in (dict(fence_token=5), dict(pid=13), dict(lstart="other")):
			self.master.read_lock.side_effect = [self.owner, dict(self.owner, **change)]
			self.assertIn("master changed", self.check(1))


class LoopPush(unittest.TestCase):
	"""T60: push texts, Stop/prompt hooks, task-loop start|stop|status|run, autostart on claim, quota skip, no duplicate loops."""
	def setUp(self):
		LoopCheck.setUp(self)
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
		out = io.StringIO()
		with patch.dict(sys.modules, {"__main__": self.master}), patch.object(tp.time, "time", return_value=1000), \
		     patch("subprocess.Popen", popen or Mock()), contextlib.redirect_stdout(out):
			rc = fn(*args)
		return rc, out.getvalue()

	def test_prompt_and_stop_texts(self):
		_, _ = 0, ""
		rc, _ = self.run_in(lambda: None)
		lines = self.run_in(self.prompt, "hi", {})[0]
		self.assertTrue(any("pending tasks: start T6 now" in l for l in lines))
		self.assertTrue(any("task T3 stalled >5 min: check with sub-agent" in l for l in lines))
		first = self.run_in(self.stop, {})[0]
		self.assertTrue(first)
		self.assertIsNone(self.run_in(self.stop, {})[0], "same stop nudge is not repeated within 120 s")

	def test_no_push_when_unverified_paused_or_low_quota(self):
		self.master.owner_state.return_value = "unknown"
		self.assertIsNone(self.run_in(self.prompt, "hi", {})[0])
		self.master.owner_state.return_value = "alive"
		self.snapshot["probe"]["remaining_pct"] = 3
		self.cache.write_text(json.dumps(self.snapshot))
		self.assertIsNone(self.run_in(self.prompt, "hi", {})[0])
		self.snapshot["probe"]["remaining_pct"] = 80
		self.cache.write_text(json.dumps(self.snapshot))
		self.run_in(self.cmds["task-loop"], ["stop"])
		self.assertIsNone(self.run_in(self.prompt, "hi", {})[0])

	def test_start_stop_status_no_duplicate(self):
		popen = Mock()
		self.assertEqual(self.run_in(self.cmds["task-loop"], ["start"], popen=popen)[1].strip(), "task loop started")
		self.assertEqual(popen.call_count, 1)
		(self.root / "task-loop.pid.json").write_text(json.dumps({"pid": 99, "lstart": "x"}))
		rc, out = self.run_in(self.cmds["task-loop"], ["start"], popen=popen)
		self.assertIn("already running", out)
		self.assertEqual(popen.call_count, 1)
		self.assertIn("running pid 99", self.run_in(self.cmds["task-loop"], ["status"])[1])
		rc, out = self.run_in(self.cmds["task-loop"], ["stop"])
		self.master.terminate.assert_called_once_with(99)
		self.assertTrue((self.root / "task-loop-pause.json").exists())
		self.assertIn("session paused", self.run_in(self.cmds["task-loop"], ["status"])[1])
		(self.root / "task-loop.pid.json").unlink()
		self.run_in(self.cmds["task-loop"], ["start"], popen=popen)
		self.assertFalse((self.root / "task-loop-pause.json").exists(), "start clears the session pause")
		self.assertEqual(popen.call_count, 2)

	def test_start_requires_verified_master(self):
		self.master.owner_state.return_value = "unknown"
		popen = Mock()
		rc, out = self.run_in(self.cmds["task-loop"], ["start"], popen=popen)
		self.assertEqual(rc, 1)
		popen.assert_not_called()

	def test_autostart_on_claim(self):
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

	def test_run_posts_to_inbox_once_and_exits_when_master_dies(self):
		self.master.owner_state.side_effect = ["alive", "dead"]
		with patch.object(tp.time, "sleep"):
			rc, out = self.run_in(self.cmds["task-loop"], ["run"])
		self.assertEqual(rc, 0)
		posts = [json.loads(l) for l in (self.root / "inbox.jsonl").read_text().splitlines()]
		self.assertEqual(posts[0]["from"], "task-loop")
		self.assertEqual(len(posts), 2)	# pending + stalled T3
		self.assertFalse((self.root / "task-loop.pid.json").exists())
		self.master.owner_state.side_effect = ["alive", "dead"]
		with patch.object(tp.time, "sleep"):
			self.run_in(self.cmds["task-loop"], ["run"])
		self.assertEqual(len((self.root / "inbox.jsonl").read_text().splitlines()), 2, "deduplicated within 5 min")

	def test_run_second_loop_refused(self):
		self.master.lease = Mock(side_effect=TimeoutError)
		rc, out = self.run_in(self.cmds["task-loop"], ["run"])
		self.assertIn("already running", out)


if __name__ == "__main__":
	unittest.main()
