"""Observed task-loop health (task_progress `loop_observed`, dashboard `task_loop.observed`): missing, stopped, dead, stale and
running are told apart from the configured settings, and a late heartbeat alone is never a stall. Fixed clock, no sleeps."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "session-master-kit"))
from smk.dashboard import shared, snapshot_live  # noqa: E402

NOW = 1800000000.0
INTERVAL = 60	# hang limit = max(600, 6 * 60) = 600 s


class LoopObserved(unittest.TestCase):
	"""`loop_observed` reads the pid record and the stop marker only."""

	def setUp(self):
		"""Load the plugin and make an empty state folder."""
		self.tp = tkit.load_path("task_progress_observed_test", ROOT / "examples/plugins/task_progress.py")
		self.state = Path(tempfile.mkdtemp(prefix="kitloopobserved-"))
		self.dir = self.state / "plugins" / "task_progress"
		self.dir.mkdir(parents=True)
		self.addCleanup(shutil.rmtree, self.state, True)

	def observe(self, rec=None, owner="alive", stopped=False, config=None):
		"""Write the records, then return the observation for a master whose process check answers OWNER."""
		if rec is not None:
			(self.dir / "task-loop.pid.json").write_text(rec if isinstance(rec, str) else json.dumps(rec), encoding="utf-8")
		if stopped:
			(self.dir / self.tp.PAUSE_FILE).write_text(json.dumps({"stopped": True, "ts": NOW}), encoding="utf-8")
		master = SimpleNamespace(CONFIG=config or {}, owner_state=lambda row: owner)
		return self.tp.loop_observed(str(self.state), master, now=NOW)

	def test_missing_record_is_missing_not_dead(self):
		"""No pid record, an unreadable one or a bad pid is `missing`, with no invented heartbeat age."""
		for rec in (None, "{not json", {"pid": 0, "beat": NOW}, {"pid": True, "beat": NOW}, ["x"]):
			out = self.observe(rec)
			self.assertEqual((out["state"], out["beat_age"], out["late"]), ("missing", None, False), rec)

	def test_stop_marker_does_not_override_process_evidence(self):
		"""A stop request and a live process can coexist until the loop exits."""
		self.assertEqual(self.observe(stopped=True)["state"], "stopped")
		for owner, expected in (("alive", "running"), ("dead", "dead"), ("unknown", "unknown")):
			out = self.observe({"pid": 7, "lstart": "s", "beat": NOW - 5}, owner=owner, stopped=True)
			self.assertEqual((out["state"], out["stop_requested"]), (expected, True))

	def test_fresh_heartbeat_is_running(self):
		"""An alive process with a recent heartbeat runs, age included."""
		out = self.observe({"pid": 7, "lstart": "s", "beat": NOW - 5})
		self.assertEqual((out["state"], out["beat_age"], out["late"]), ("running", 5, False))

	def test_late_heartbeat_is_not_a_stall(self):
		"""Later than the poll interval but inside the hang limit: still running, only marked late."""
		out = self.observe({"pid": 7, "lstart": "s", "beat": NOW - 300}, config={"task_loop": {"interval_seconds": INTERVAL}})
		self.assertEqual((out["state"], out["late"], out["hang_seconds"]), ("running", True, 600))

	def test_delay_requires_a_running_loop_and_consistent_clocks(self):
		"""Distinguish missing progress from a slow phase without trusting future times or a dead PID."""
		rec = dict(pid=7, lstart="s", beat=NOW - 90)
		self.assertIn("heartbeat overdue", self.observe(rec)["delay"])
		rec.update(tick_started=NOW - 60, phase_started=NOW - 45, phase="quota")
		out = self.observe(rec)
		self.assertEqual((out["state"], out["tick_age"], out["phase_age"]), ("running", 60, 45))
		self.assertIn("slow tick", out["delay"])
		for owner in ("dead", "unknown"):
			self.assertNotIn("delay", self.observe(rec, owner))
		for invalid in (NOW + 1, NOW - 61, "bad", None):
			self.assertNotIn("phase", self.observe(dict(rec, phase_started=invalid)))
		self.assertNotIn("delay", self.observe(rec, stopped=True))

	def test_stale_heartbeat_beyond_the_hang_limit(self):
		"""The configured threshold marks a stale heartbeat without claiming the process has hung."""
		for interval, limit in ((60, 600), (180, 1080)):
			for age, expected in ((limit, "running"), (limit + 1, "stale")):
				out = self.observe({"pid": 7, "lstart": "s", "beat": NOW - age}, config={"task_loop": {"interval_seconds": interval}})
				self.assertEqual((out["state"], out["hang_seconds"]), (expected, limit))

	def test_dead_and_unknown_process(self):
		"""A dead process is dead whatever the heartbeat says; a failed check is unknown, not healthy."""
		self.assertEqual(self.observe({"pid": 7, "lstart": "s", "beat": NOW - 1}, owner="dead")["state"], "dead")
		self.assertEqual(self.observe({"pid": 7, "lstart": "s", "beat": NOW - 1}, owner="unknown")["state"], "unknown")

	def test_missing_or_future_heartbeat_time_is_not_health(self):
		"""An alive process with no usable heartbeat time is unknown; without a start time it is not trusted at all."""
		for beat in (None, "x", 0, -1, float("nan"), NOW + 3600):
			out = self.observe({"pid": 7, "lstart": "s", "beat": beat})
			self.assertEqual((out["state"], out["beat_age"]), ("unknown", None), beat)
		self.assertEqual(self.observe({"pid": 7, "beat": NOW - 1})["state"], "running")
		self.assertEqual(self.observe({"pid": 7})["state"], "unknown")
		self.assertEqual(self.observe({"pid": 7, "beat": NOW - 601})["state"], "unknown")


class DashboardObserved(unittest.TestCase):
	"""The snapshot carries the observation next to the configured limit and never leaks error detail."""

	def status(self, loop_observed):
		"""Return the task loop status for a dead master and a plugin offering LOOP_OBSERVED (None = an older plugin)."""
		tp = SimpleNamespace(_smk_progress_commands=("task-loop",), WAITING_PREFIX="w", _loop_snapshot=None,
		                     _loop_settings=lambda config: dict(max_parallel=2), _short_error=str)
		if loop_observed:
			tp.loop_observed = loop_observed
		with patch.object(shared, "TP", tp), patch.object(shared.M, "CONFIG", {}):
			return snapshot_live._task_loop_status({}, "dead")

	def test_observed_sits_beside_the_configured_limit(self):
		"""The configured cap is unchanged and the observation adds a readable heartbeat age."""
		status = self.status(lambda state, master: dict(state="running", beat_age=5.0, hang_seconds=600, late=False))
		self.assertEqual((status["max_parallel"], status["observed"]["state"], status["observed"]["beat_text"]), (2, "running", "5.00 s"))

	def test_no_heartbeat_has_no_text(self):
		"""A missing heartbeat time gives no age text."""
		status = self.status(lambda state, master: dict(state="missing", beat_age=None, hang_seconds=600, late=False))
		self.assertIsNone(status["observed"]["beat_text"])

	def test_failure_is_unknown_without_detail(self):
		"""A failing reader is shown as unknown with a fixed answer and no exception text."""
		status = self.status(lambda state, master: (_ for _ in ()).throw(ValueError("secret /path")))
		self.assertEqual(status["observed"], {"state": "unknown", "beat_age": None, "late": False})
		self.assertNotIn("secret", repr(status))

	def test_older_plugin_claims_nothing(self):
		"""A plugin without the reader gives no observed key."""
		self.assertNotIn("observed", self.status(None))

	def test_page_shows_the_observation(self):
		"""The tasks panel renders the observed state, the heartbeat age and the late-not-stalled note."""
		page = (ROOT / "session-master-kit" / "assets" / "v2" / "index.html").read_text(encoding="utf-8")
		self.assertIn("""x-text="obs().state === 'stale' ? 'Heartbeat stale' : obs().late ? 'Heartbeat late' : cap(obs().state)\"""", page)
		self.assertIn("""x-text="obs().beat_text ? 'Last heartbeat: ' + obs().beat_text + ' ago' : 'No heartbeat time'\"""", page)
		self.assertIn("""x-show="obs().stop_requested && obs().state !== 'stopped'">Stop requested<""", page)


if __name__ == "__main__":
	unittest.main()
