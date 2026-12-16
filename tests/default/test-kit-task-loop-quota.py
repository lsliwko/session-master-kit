"""Task loop quota gate (task_progress `_loop_quota`): fresh snapshots decide. Without one, a provider that has no snapshot
source runs unless its transcripts show an active rate limit, a provider with a snapshot source waits for one, and
`task_loop.require_quota` true/false forces the strict or the open behaviour. Also the unread-inbox line (`_inbox_line`)."""
import importlib.util
import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]


class QuotaGate(unittest.TestCase):
	"""`_loop_quota` for providers with and without a local quota snapshot source."""
	def setUp(self):
		"""Copy the plugin and the quota modules into a temp kit and load the plugin from there."""
		self.tmp = Path(tempfile.mkdtemp(prefix="kitloopquota-"))
		(self.tmp / "plugins").mkdir()
		shutil.copy(ROOT / "examples/plugins/task_progress.py", self.tmp / "plugins/task_progress.py")
		spec = importlib.util.spec_from_file_location("kitcopy", ROOT / "tests" / "kitcopy.py")
		kitcopy = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(kitcopy)
		kitcopy.copy_kit(str(self.tmp))	# the whole kit tree (a new module or providers/<name>.py needs no test edit)
		spec = importlib.util.spec_from_file_location("task_progress_quota_test", self.tmp / "plugins/task_progress.py")
		self.tp = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(self.tp)
		self.state = self.tmp / "state"
		self.state.mkdir()
		self.now = time.time()

	def tearDown(self):
		"""Remove the temp kit."""
		shutil.rmtree(self.tmp, ignore_errors=True)

	def override(self, pct, age=10):
		"""Write a manual quota snapshot for claude with PCT remaining, AGE seconds old."""
		(self.state / "provider-quotas.json").write_text(json.dumps(
			{"claude": {"remaining_pct": pct, "updated_epoch": self.now - age}}), encoding="utf-8")

	def gate_patched(self, config, probe=None, provider="claude"):
		"""Run the gate for PROVIDER with the transcript probes of the module it loads replaced by `probe`."""
		real = importlib.util.module_from_spec

		def load(spec):
			"""Load the module of SPEC; the quota module gets the fake probes."""
			mod = real(spec)
			if spec.name == "task_loop_quota":
				orig = spec.loader.exec_module

				def exec_module(m):
					"""Run the module, then replace its probes."""
					orig(m)
					m.P.get_provider("claude")._probe_claude_native = lambda quota, now=None: probe
					m._probe_recent_rate_limit_errors = lambda prov, now=None: probe
				spec.loader.exec_module = exec_module
			return mod
		with patch.object(self.tp.importlib.util, "module_from_spec", side_effect=load):
			return self.tp._loop_quota(str(self.state), provider, config, {}, self.now)

	def test_no_snapshot_source_default_runs(self):
		"""A provider without a local quota snapshot source runs by default (fails open) unless rate-limited."""
		self.assertTrue(self.gate_patched({}, probe=None))
		self.assertFalse(self.gate_patched({}, probe={"remaining_pct": 0}))

	def test_snapshot_provider_without_snapshot_blocks(self):
		"""A provider that has a snapshot source but no fresh snapshot waits for one by default."""
		for provider in ("gpt", "gemini"):
			self.assertFalse(self.gate_patched({}, probe=None, provider=provider))
			self.assertTrue(self.gate_patched({"task_loop": {"require_quota": False}}, probe=None, provider=provider))

	def test_require_quota_true_is_strict(self):
		"""`require_quota: true` blocks every provider until a fresh snapshot exists."""
		self.assertFalse(self.gate_patched({"task_loop": {"require_quota": True}}, probe=None))
		self.override(90)
		self.assertTrue(self.gate_patched({"task_loop": {"require_quota": True}}, probe=None))

	def test_no_snapshot_require_false_runs(self):
		"""`require_quota: false` without a snapshot and without a rate limit runs."""
		self.assertTrue(self.gate_patched({"task_loop": {"require_quota": False}}, probe=None))

	def test_no_snapshot_require_false_rate_limited_blocks(self):
		"""`require_quota: false` still stops on an active rate limit in the transcripts."""
		self.assertFalse(self.gate_patched({"task_loop": {"require_quota": False}}, probe={"remaining_pct": 0}))

	def test_recovered_note_runs(self):
		"""A probe that only reports a recovered limit (no percentage) runs."""
		self.assertTrue(self.gate_patched({"task_loop": {"require_quota": False}}, probe={"recovered_note": "reset"}))

	def test_fresh_snapshot_decides_both_ways(self):
		"""A fresh snapshot decides: high runs, low blocks, whatever require_quota says."""
		self.override(90)
		self.assertTrue(self.gate_patched({}))
		self.override(1)
		self.assertFalse(self.gate_patched({"task_loop": {"require_quota": False}}))

	def test_stale_snapshot_falls_back(self):
		"""A stale snapshot is ignored: the no-snapshot rules apply."""
		self.override(90, age=900)
		self.assertTrue(self.gate_patched({}))
		self.assertFalse(self.gate_patched({"task_loop": {"require_quota": True}}))
		self.assertTrue(self.gate_patched({"task_loop": {"require_quota": False}}, probe=None))

	def test_require_quota_non_bool_keeps_default(self):
		"""A non-boolean require_quota keeps the provider default."""
		self.assertTrue(self.gate_patched({"task_loop": {"require_quota": "no"}}, probe=None))
		self.assertFalse(self.gate_patched({"task_loop": {"require_quota": "yes"}}, probe=None, provider="gpt"))


class InboxLine(unittest.TestCase):
	"""`_inbox_line`: unread master-inbox posts reach the prompt and stop hooks as one line."""

	def setUp(self):
		"""Load the plugin module."""
		spec = importlib.util.spec_from_file_location("task_progress_inbox_test", ROOT / "examples/plugins/task_progress.py")
		self.tp = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(self.tp)

	def master(self, posts, cur, own=lambda e, lock: False):
		"""A stand-in for the master namespace with `read_inbox` and `_inbox_own`."""
		return SimpleNamespace(read_inbox=lambda: (posts, cur), _inbox_own=own)

	def test_no_unread(self):
		"""All posts read: no line."""
		self.assertIsNone(self.tp._inbox_line(self.master([{"from": "a"}], 1), {}))

	def test_unread_range_senders_and_ack(self):
		"""The line names the unread range, the senders and the ack number."""
		posts = [{"from": "a"}, {"from": "task-loop"}, {"from": "dashboard"}, {"from": "task-loop"}]
		line = self.tp._inbox_line(self.master(posts, 1), {})
		self.assertEqual(line, "inbox: 3 unread post(s) #2-#4 from dashboard, task-loop: read them (master.py inbox), act, "
		                       "then master.py ack 4")

	def test_own_posts_skipped(self):
		"""Posts of the master itself do not count."""
		posts = [{"from": "me"}, {"from": "me"}]
		self.assertIsNone(self.tp._inbox_line(self.master(posts, 0, own=lambda e, lock: e["from"] == "me"), {}))

	def test_own_check_once_per_line(self):
		"""With `session_pid`, the master's own posts are found with one session check for all posts (no process lookup per
		post); posts of another session with the same name still count, corrupt entries are skipped."""
		calls = []
		owner = {"name": "boss", "pid": 7}

		def spid():
			"""Count the session checks."""
			calls.append(1)
			return 7
		posts = [{"from": "boss", "pid": 7}] * 20 + [{"from": "boss", "pid": 8}, "junk", None]
		m = SimpleNamespace(read_inbox=lambda: (posts, 0), session_pid=spid,
		                    _inbox_own=lambda e, lock: self.fail("per-post lookup"))
		self.assertEqual(self.tp._inbox_line(m, owner), "inbox: 1 unread post(s) #21-#21 from boss: read them (master.py inbox), "
		                                              "act, then master.py ack 21")
		self.assertEqual(len(calls), 1)

	def test_unreadable_inbox(self):
		"""An unreadable inbox gives no line and no exception."""
		def broken():
			"""Fail like a missing inbox file."""
			raise OSError("gone")
		self.assertIsNone(self.tp._inbox_line(SimpleNamespace(read_inbox=broken), {}))


if __name__ == "__main__":
	unittest.main()
