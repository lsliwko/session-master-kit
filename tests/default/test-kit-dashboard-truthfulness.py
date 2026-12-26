"""Dashboard truthfulness: heartbeat evidence, unavailable recurring status, bounded reads. Fixed clock, no sleeps, no server."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import sys
import unittest
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = Path(__file__).resolve().parents[2]
KIT = ROOT / "session-master-kit"
sys.path.insert(0, str(KIT))
import dashboard as D  # noqa: E402
from smk.agents import state  # noqa: E402
from smk.dashboard import api_core, api_reads, api_views, questions, shared, snapshot_live, tasks  # noqa: E402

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
		status = self.status(lambda **kw: (_ for _ in ()).throw(ValueError("secret /path")))
		self.assertEqual(status["recurring_error"], "Recurring status unavailable")
		self.assertNotIn("recurring", status)
		self.assertNotIn("secret", repr(status))

	def test_success_has_no_error(self):
		"""A readable list has no error key."""
		status = self.status(lambda **kw: [])
		self.assertEqual(status["recurring"], [])
		self.assertNotIn("recurring_error", status)


class PageSource(unittest.TestCase):
	"""The client bounds reads and saves and does not invent progress."""

	def test_reads_and_saves_are_bounded(self):
		"""Every request but the timing log gets an abort signal; the timer is cleared in all paths."""
		api = APP[APP.index("function api("):APP.index("async function viewDigest(")]
		self.assertIn("path !== '/perf' ? new AbortController()", api)
		self.assertIn("init.signal = control.signal", api)
		self.assertIn("finally { clearTimeout(timer); }", api)
		self.assertIn("control.signal.aborted", api)	# a body that never finishes is a timeout too
		self.assertEqual(api.count("new AbortController("), 1)	# the feature check names the class too; only constructor calls count

	def test_timeout_warning_uses_last_data_time(self):
		"""An aborted refresh has a separate warning from a disconnected server."""
		self.assertIn('x-show.important="timedOut && generatedAt && !timeoutClosed"', PAGE)
		self.assertIn("'Refresh timed out. Some panels may still show data from ' + generatedAt", PAGE)
		self.assertIn('x-show="!online && generatedAt"', PAGE)

	def test_cold_statistics_phase_has_a_longer_bound(self):
		"""The live phase keeps the short bound; the statistics phase may take up to 90 s."""
		self.assertIn("const STATS_TIMEOUT_MS = 90000;", APP)
		refresh = APP[APP.index("async refresh()"):APP.index("async load(ids")]
		self.assertIn("'live', READ_TIMEOUT_MS)", refresh)
		self.assertIn("'stats', STATS_TIMEOUT_MS)", refresh)
		self.assertIn("undefined, false, timeoutMs)", APP)

	def test_task_count_waits_for_a_valid_response(self):
		"""Loading and failed reads preserve the last task list and never manufacture a zero count."""
		panel = PAGE.split('data-panel="tasks"', 1)[1].split('data-panel="questions"', 1)[0]
		self.assertIn("d('tasks') ? countTitle('Open tasks', tasksShown().length, d('tasks').open.length) : 'Open tasks'", panel)
		self.assertIn("'Refreshing tasks…' : 'Loading tasks…'", panel)
		self.assertIn("Showing the last task list.", panel)
		self.assertIn('@click="refresh()">Retry</button>', panel)
		batch = APP[APP.index("async loadBatch("):APP.index("serverChanged(server)")]
		self.assertIn("s === 'tasks' && (!Array.isArray(p.data.open) || !Array.isArray(p.data.recent_done))", batch)
		self.assertLess(batch.index("!Array.isArray(p.data.open) || !Array.isArray(p.data.recent_done)"),
		                batch.index("this.panels[s + query] = p"))
		self.assertNotIn("throw new ApiFailure(200, 'incomplete', 'The dashboard returned incomplete task data.')", batch)	# malformed tasks fail alone; the healthy panels of the batch are kept
		self.assertIn("if (tasks) this.taskError = result.error", batch)
		self.assertIn("if (tasks && seq === this.seq) this.tasksRefreshing = false", batch)

	def test_header_time_is_staged_per_refresh(self):
		"""The time is published only after every phase of the same refresh succeeded; a restore of an older value is gone."""
		refresh = APP[APP.index("async refresh()"):APP.index("async loadBatch(")]
		self.assertIn("results.clear();", refresh)
		self.assertIn("if (states.every(s => s.ok))", refresh)
		self.assertIn("this.generatedAt = states.map(s => s.at).sort()[0];", refresh)
		self.assertNotIn("const shown", refresh)
		batch = APP[APP.index("async loadBatch("):APP.index("serverChanged(server)")]
		self.assertIn("if (seq !== this.seq) return false;", batch)	# an older sequence never stages or publishes
		self.assertIn("if (!failed.length) result.at = res.generated_at;", batch)
		self.assertNotIn("this.generatedAt = res.generated_at;", batch.replace("if (!this.generatedAt && !failed.length) this.generatedAt = res.generated_at;", ""))

	def test_failed_panel_keeps_last_data_and_retries(self):
		"""One failed panel keeps its stored entry and the header time; healthy panels of the batch are stored; the next refresh retries."""
		batch = APP[APP.index("async loadBatch("):APP.index("serverChanged(server)")]
		self.assertLess(batch.index("if (seq !== this.seq) return false;"), batch.index("const failed = specs.filter("))	# a stale answer is dropped first
		self.assertIn("p.error || p.version === 'error'", batch)
		self.assertIn("p.unchanged ? !this.panels[s + query] : p.data == null", batch)	# null data never overwrites the stored entry
		self.assertRegex(batch, r"if \(!failed\.includes\(s\) && !p\.unchanged\) \{[^}]*this\.panels\[s \+ query\] = p; this\.receivedAt\[s \+ query\] = Date\.now\(\);\s*\}")
		self.assertEqual(batch.count("this.panels[s + query] = p;"), 1)
		self.assertNotIn("Object.keys(res.panels)", batch)	# only requested specs are read
		self.assertIn("if (!failed.includes('questions') && got.questions", batch)
		self.assertIn("' unavailable' + (failed.every((s) => this.panels[s + query]) ? ' (showing last data)' : '')", batch)	# "last data" only when there is some
		self.assertIn("if (!failed.length && !res.generated_at) throw new ApiFailure(200, 'incomplete'", batch)	# a missing time is reported and retried
		self.assertIn('x-show="online && !generatedAt && !error">Loading data.', PAGE)	# a failed first load is not shown as loading forever
		self.assertIn("if (failed.includes('tasks')) this.taskError = result.error;", batch)
		self.assertLess(batch.index("result.error = 'panel '"), batch.index("return true;"))
		refresh = APP[APP.index("async refresh()"):APP.index("async loadBatch(")]
		self.assertLess(refresh.index("if (states.every(s => s.ok))"), refresh.index("this.error = '';"))
		self.assertIn("this.schedule();", refresh)	# the failed panel is asked again at the next refresh

	def test_server_answers_one_broken_panel_with_an_error_entry(self):
		"""The server shape the client relies on: an error entry for the broken spec, normal entries for the others."""
		reads = (KIT / "smk" / "dashboard" / "api_reads.py").read_text(encoding="utf-8")
		self.assertIn('panels[spec] = {"version": "error", "error": api_core.internal_error("panel", ex)}', reads)
		self.assertIn('except api_core.ApiError as ex:\n\t\t\tif spec != "projects":\n\t\t\t\traise', reads)

	def test_unreadable_ledger_fails_the_panel_and_recovers(self):
		"""A real read failure is an error entry (the page keeps its last data); the next read answers normally again."""
		def boom(*_args, **_kw):
			"""Simulate an unreadable ledger."""
			raise OSError("unreadable")

		with patch.object(shared, "ledger", SimpleNamespace(t_load=boom, ledger_events=boom, question_snapshot=boom)):
			with patch.object(tasks.actions_core, "_load_task_priority_overrides", return_value={}), \
			     patch.object(tasks.actions_core, "_load_task_model_overrides", return_value={}):
				with self.assertRaises(OSError):
					tasks._collect_tasks_detail(progress=({}, {}))
				with self.assertRaises(OSError):
					tasks._collect_recent_done_tasks(progress=({}, {}))
			with self.assertRaises(OSError):
				questions._collect_questions_detail()
		query = {"ids": ["questions,processes"]}
		with patch.object(api_core, "_live_snapshot", side_effect=OSError("unreadable")):
			failed = api_reads.get_panels({"server_id": "s"}, query)["panels"]
		self.assertEqual({k: v["version"] for k, v in failed.items()}, {"questions": "error", "processes": "error"})
		self.assertTrue(all("data" not in v for v in failed.values()))
		with patch.object(api_core, "_live_snapshot", return_value={"generated_at": "t"}), \
		     patch.object(api_views, "panel_data", side_effect=lambda snap, spec: {"rows": []}):
			healthy = api_reads.get_panels({"server_id": "s"}, query)["panels"]
		self.assertEqual({k: "data" in v for k, v in healthy.items()}, {"questions": True, "processes": True})

	def test_scan_refresh(self):
		"""Questions and Docs progress change the SQLite panel version even with the same cached statistics."""
		query = {"ids": ["sqlite"]}
		snap = {"generated_at": "t", "sqlite": {"dbs": []}}
		stages = (dict(processed=0, total=None), dict(processed=0, total=4), dict(processed=3, total=4))
		with patch.object(api_core, "_snapshot", return_value=snap), \
		     patch("smk.dashboard.metrics_sqlite._collect_sqlite_stats", return_value=snap["sqlite"]), \
		     patch("smk.dashboard.embedding_queue.rebuild_status", return_value=dict(running=True, message="")), \
		     patch("smk.dashboard.embedding_queue.question_progress") as questions, \
		     patch("smk.dashboard.embedding_queue.docs_progress") as docs:
			for q, d in [(None, None)] + [(s, None) for s in stages] + [(None, s) for s in stages] + [(None, None)]:
				questions.return_value, docs.return_value = q, d
				panel = api_reads.get_panels({}, query)["panels"]["sqlite"]
				self.assertEqual(panel["data"]["question_scan"], q)
				self.assertEqual(panel["data"]["docs_scan"], d)
				query["known"] = ["sqlite=" + panel["version"]]
			self.assertTrue(api_reads.get_panels({}, query)["panels"]["sqlite"]["unchanged"])
		for key, label in (("question_scan", "Questions scan"), ("docs_scan", "Docs scan")):
			self.assertNotIn(key, snap["sqlite"])
			bar = PAGE.split(f'x-if="q().{key}"', 1)[1].split("</template>", 1)[0]
			self.assertIn(f'scan: () => q().{key}', bar)
			self.assertIn(f'role="progressbar" aria-label="{label}"', bar)
			self.assertIn("scan().processed + ' of ' + scan().total", bar)
			self.assertIn("'progress-bar-indeterminate': scan().total == null", bar)
			self.assertIn('100 * scan().processed / scan().total', bar)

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
		self.assertIn("status().warnings", PAGE)	# task loop warnings are rendered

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
		self.assertIn('''<summary title="The task loop automatically rechecks these differences and fixes those it can verify."><strong x-text="'Drift · ''', PAGE)
		self.assertIn("DRIFT_TEXT[code] || code", PAGE)
		self.assertIn("HEARTBEAT_STALE_SECONDS", PAGE)
		self.assertIn("status().recurring_error", PAGE)
		for code in ("stale-heartbeat", "missing-heartbeat", "future-heartbeat", "worker-unverified"):
			self.assertIn("'%s'" % code, APP)


if __name__ == "__main__":
	unittest.main()
