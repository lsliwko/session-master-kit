"""Dashboard truthfulness: heartbeat evidence, unavailable recurring status, bounded reads. Fixed clock, no sleeps, no server."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
KIT = ROOT / "session-master-kit"
sys.path.insert(0, str(KIT))
import dashboard as D  # noqa: E402
from smk.agents import state  # noqa: E402
from smk.dashboard import shared, snapshot_live  # noqa: E402

NOW = 1800000000
APP = (KIT / "assets" / "v2" / "app.js").read_text(encoding="utf-8")
PAGE = (KIT / "assets" / "v2" / "index.html").read_text(encoding="utf-8")


def observe(beat, **extra):
	"""Return the resolved facts of a live worker whose heartbeat record is BEAT."""
	entry = dict(agent="job", worker_pid=42, worker_lstart="s", **extra)
	with patch.object(state.observations, "read", side_effect=lambda root, e, kind: beat if kind == "beat" else {}):
		return state.resolve(entry, "/p", "/s", line="", now=NOW, probe=lambda row: "alive")


class HeartbeatEvidence(unittest.TestCase):
	"""The reader reports weak liveness evidence and never reclassifies the worker."""

	def test_fresh_heartbeat_has_no_drift(self):
		"""A recent heartbeat is healthy."""
		facts = observe(dict(at=NOW - 5, worker_pid=42))
		self.assertEqual((facts["state"], facts["drift"], facts["heartbeat_age"]), ("RUNNING", [], 5))

	def test_stale_heartbeat_is_reported_but_not_hung(self):
		"""A silent live worker keeps RUNNING and carries the stale code."""
		facts = observe(dict(at=NOW - 120, worker_pid=42))
		self.assertEqual((facts["state"], facts["heartbeat_age"]), ("RUNNING", 120))
		self.assertEqual(facts["drift"], ["stale-heartbeat"])

	def test_future_heartbeat_is_not_fresh(self):
		"""A heartbeat far in the future is invalid evidence and gives no age."""
		facts = observe(dict(at=NOW + 3600, worker_pid=42))
		self.assertEqual(facts["drift"], ["future-heartbeat"])
		self.assertNotIn("heartbeat_age", facts)
		self.assertEqual(observe(dict(at=NOW + 5, worker_pid=42))["drift"], [])	# small clock skew is tolerated

	def test_non_finite_heartbeat_does_not_raise(self):
		"""NaN and infinity are missing evidence, not an exception."""
		for value in (float("nan"), float("inf"), float("-inf")):
			facts = observe(dict(at=value, worker_pid=42), agent_run="r")
			self.assertEqual((facts["state"], facts["drift"]), ("RUNNING", ["missing-heartbeat"]))

	def test_missing_heartbeat_only_when_one_is_expected(self):
		"""A worker without an agent run (no heartbeat writer) raises no warning."""
		self.assertEqual(observe({})["drift"], [])
		self.assertEqual(observe({}, agent_run="r")["drift"], ["missing-heartbeat"])
		self.assertEqual(observe(dict(at=NOW, worker_pid=7), agent_run="r")["drift"], ["missing-heartbeat"])	# another worker's record

	def test_unverified_worker_is_unknown_with_drift(self):
		"""An identity that cannot be probed is UNKNOWN and reported."""
		entry = dict(agent="job", worker_pid=42, worker_lstart="s")
		facts = state.resolve(entry, "/p", "/s", line="", now=NOW, probe=lambda row: "unknown")
		self.assertEqual((facts["state"], facts["drift"]), ("UNKNOWN", ["worker-unverified"]))


class RecurringUnavailable(unittest.TestCase):
	"""A failing recurring list is shown as unavailable, never as nothing configured."""

	def status(self, describe):
		"""Return the task loop status with a configured recurring list and a dead master."""
		tp = SimpleNamespace(_smk_progress_commands=("task-loop",), WAITING_PREFIX="w", _loop_snapshot=None,
		                     _loop_settings=lambda config: dict(max_parallel=2), _short_error=str)
		module = SimpleNamespace(describe=describe)
		with patch.object(shared, "TP", tp), patch.object(shared.M, "CONFIG", dict(task_loop=dict(recurring=[]))), \
		     patch.object(shared, "submod", return_value=module):
			return snapshot_live._task_loop_status({}, "dead")

	def test_failure_sets_fixed_error_without_detail(self):
		"""The error text is fixed and the exception detail is not exposed."""
		status = self.status(lambda: (_ for _ in ()).throw(ValueError("secret /path")))
		self.assertEqual(status["recurring_error"], "Recurring status unavailable")
		self.assertNotIn("recurring", status)
		self.assertNotIn("secret", repr(status))

	def test_success_has_no_error(self):
		"""A readable list has no error key."""
		status = self.status(lambda: [])
		self.assertEqual(status["recurring"], [])
		self.assertNotIn("recurring_error", status)


class PageSource(unittest.TestCase):
	"""The client bounds reads, keeps writes untimed and does not invent progress."""

	def test_reads_are_bounded_writes_are_not(self):
		"""Only GET gets an abort signal; the timer is cleared in all paths."""
		api = APP[APP.index("async function api("):APP.index("async function viewDigest(")]
		self.assertIn("method === 'GET'", api)
		self.assertIn("init.signal = control.signal", api)
		self.assertIn("finally { clearTimeout(timer); }", api)
		self.assertIn("control.signal.aborted", api)	# a body that never finishes is a timeout too
		self.assertEqual(api.count("new AbortController("), 1)	# the feature check names the class too; only constructor calls count

	def test_cold_statistics_phase_has_a_longer_bound(self):
		"""The live phase keeps the short bound; the statistics phase may take up to 90 s."""
		self.assertIn("const STATS_TIMEOUT_MS = 90000;", APP)
		refresh = APP[APP.index("async refresh()"):APP.index("async load(ids")]
		self.assertIn("known, seq, READ_TIMEOUT_MS)", refresh)
		self.assertIn("known, seq, STATS_TIMEOUT_MS);", refresh)
		self.assertIn("undefined, false, timeoutMs)", APP)

	def test_header_time_is_staged_per_refresh(self):
		"""The time is published only after every phase of the same refresh succeeded; a restore of an older value is gone."""
		refresh = APP[APP.index("async refresh()"):APP.index("async load(ids")]
		self.assertIn("this.stage = { seq: seq, at: '' };", refresh)
		self.assertIn("if (ok) { this.error = ''; if (this.stage.seq === seq && this.stage.at) this.generatedAt = this.stage.at; }", refresh)
		self.assertNotIn("const shown", refresh)
		batch = APP[APP.index("async loadBatch("):APP.index("serverChanged(server)")]
		self.assertIn("if (seq !== this.seq) return false;", batch)	# an older sequence never stages or publishes
		self.assertIn("if (this.stage.seq === seq && !this.stage.at) this.stage.at = res.generated_at;", batch)
		self.assertNotIn("this.generatedAt = res.generated_at;", batch.replace("if (!this.generatedAt) this.generatedAt = res.generated_at;", ""))

	def test_progress_needs_a_running_worker(self):
		"""A percent from the clock is shown only with a RUNNING or FINISHING worker; WAITING-only, registered and absent workers show none."""
		pct = APP[APP.index("timeDerived(t) {"):APP.index("dbColor(status)")]
		self.assertIn("w.state === 'RUNNING' || w.state === 'FINISHING'", pct)
		self.assertIn("if (this.progressUnverified(t)) return 0;", pct)
		self.assertIn("!Array.isArray(t.live_workers)) return 'unknown'", pct)
		self.assertIn("'No verified progress · no verified worker'", pct)
		self.assertIn("taskProgressText(t)", PAGE)
		self.assertIn("' (no verified worker)'", APP)

	def test_review_count_is_not_called_merge_ready(self):
		"""The visible count is In review; the legacy API key stays."""
		self.assertNotIn("Ready-to-merge", PAGE + APP)
		self.assertIn("'In review: '", PAGE)
		self.assertIn("hidden by the filter", PAGE)
		self.assertIn("loop().warnings", PAGE)	# task loop warnings are rendered

	def test_token_provenance(self):
		"""Run, mixed and ledger sources get their own text; old hosts without the new fields keep the old text."""
		from smk.dashboard import api_panels
		def chip(**fields):
			"""Return the token chip of a finished task row."""
			item = dict(state="done", tokens_total=158237, **fields)
			with patch.object(api_panels, "_row_project", return_value=""), patch.object(api_panels, "_task_models", return_value=[]):
				return api_panels._task_view(item)["tokens"]
		run = chip(tokens_source="run", tokens_runs=3)
		self.assertIn("fresh tok", run["label"])
		self.assertIn("cache not included", run["title"])
		self.assertNotIn("ledger", run["title"].lower())
		mixed = chip(tokens_source="mixed", tokens_ledger=1000, tokens_measured=2000)
		self.assertIn("Ledger 1,000 + measured fresh 2,000", mixed["title"])
		self.assertIn("Recorded in the ledger", chip(tokens_source="ledger")["title"])
		self.assertEqual(chip(tokens_source="ledger")["label"], chip(tokens_source="ledger", tokens_known=True)["label"])
		self.assertIn("source: none", chip()["title"])	# a host without the new fields: unchanged text
		with patch.object(api_panels, "_row_project", return_value=""), patch.object(api_panels, "_task_models", return_value=[]):
			self.assertEqual(api_panels._task_view(dict(state="done", tokens_known=False))["tokens"]["label"], "tokens n/a")
			self.assertIsNone(api_panels._task_view(dict(state="done"))["tokens"])
		self.assertIn("t.tokens_source === 'run'", APP)
		self.assertIn("t.tokens_ledger", APP)

	def test_page_shows_the_evidence(self):
		"""Drift codes, stale heartbeats and the recurring error are rendered."""
		self.assertIn("DRIFT_TEXT[code] || code", PAGE)
		self.assertIn("HEARTBEAT_STALE_SECONDS", PAGE)
		self.assertIn("loop().recurring_error", PAGE)
		for code in ("stale-heartbeat", "missing-heartbeat", "future-heartbeat", "worker-unverified"):
			self.assertIn("'%s'" % code, APP)


if __name__ == "__main__":
	unittest.main()
