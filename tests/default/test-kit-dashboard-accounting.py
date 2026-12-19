#!/usr/bin/env python3
"""Offline regressions for dashboard pricing, task clocks and request-time usage."""
import datetime
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(__file__).resolve().parents[2]


def load(path):
	"""Load a kit file without installing it or interacting with a live session."""
	return tkit.load_path(path.stem, path)


D = load(Path(tkit.kit_path("dashboard", root=ROOT)))
M, DM = D.M, D._metrics
API = D._load("dashboard_api_v2")
API.bind(vars(D))
from smk.dashboard import shared  # noqa: E402
TP = load(ROOT / "examples/plugins/task_progress.py")
NOW = 1800000432


def stamp(seconds):
	"""Render a fixture epoch in UTC."""
	return datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc).isoformat()


class DashboardAccounting(unittest.TestCase):
	"""Check accounting from recorded events and transcripts to dashboard rows."""

	def test_standard_rates(self):
		"""Model IDs keep their own list rates, and configuration overrides still win."""
		for model, rates in (
			("claude-opus-5-5", (4, .2, 5, 20)),
			("claude-fable-5-2", (8, .2, 10, 40)),
			("claude-sonnet-5-5", (2, .1, 2.5, 10)),
			("claude-haiku-5-5", (.1, .01, .125, .5)),
			("claude-opus-4-1", (15, 1.5, 18.75, 75)),
			("gpt-6.3-astra", (8, .4, 10, 40)),
		):
			self.assertEqual(D.P.model_rates(model), rates)
		self.assertEqual(D.P.model_rates("claude-opus-5-5", {"opus": [1, 2, 3, 4]}), (1, 2, 3, 4))

	def test_task_prices_use_token_split(self):
		"""A matched agent contributes cache hits, cache writes and output at their own prices."""
		model = "claude-opus-5-5"
		stats = [dict(agent_id="worker", kind="agent", start=stamp(NOW - 300), model=model,
		              input=10000, cache_read=100000, cache_creation=20000, output=30000)]
		runs = [dict(agent="worker", time=stamp(NOW), agent_id="worker", tasks=[1, 2], model=model, tokens=60000)]
		with patch.object(shared.reporting, "jsonl", side_effect=lambda p: runs if p == M.LEDGER else []), \
		     patch.object(M, "read_procs", return_value=[]), patch.object(shared.ledger, "ledger_events", return_value=[]):
			tasks = D._collect_task_usage_by_id(stats)
		for task in tasks.values():
			self.assertEqual((task["tokens_total"], task["tokens_output"], task["tokens_est_usd"]), (30000, 15000, .38))

	def test_short_startup_is_not_the_agent_run(self):
		"""A short unrelated rollout overlapping a long job's start leaves the recorded task charge intact."""
		model = "gpt-6.3-astra"
		stats = [dict(kind="session", provider="gpt", model=model, start=stamp(NOW - 810), duration_s=7, fresh=500)]
		run = dict(agent="worker", time=stamp(NOW), tasks=[1], model=model, tokens=50000, seconds=800)
		evs = [dict(kind="t", event="tokens", id=1, agent="worker", ts=stamp(NOW), model=model, tokens=50000, seconds=800)]
		with patch.object(shared.reporting, "jsonl", side_effect=lambda p: [run] if p == M.LEDGER else []), \
		     patch.object(M, "read_procs", return_value=[]), patch.object(shared.ledger, "ledger_events", return_value=evs):
			self.assertEqual(D._collect_task_usage_by_id(stats)[1]["tokens_total"], 50000)

	def test_snooze_end_on_task_card(self):
		"""The Tasks panel shows the local end time only while the snooze is active."""
		row = dict(task_id=1, state="in_progress", snooze_until=NOW)
		end = datetime.datetime.fromtimestamp(NOW).strftime("%Y-%m-%d %H:%M:%S")
		self.assertIn("Stalls snoozed until " + end, API._task_view(TP.compute_view(row, NOW - 1))["parts"])
		self.assertNotIn("snoozed", str(API._task_view(TP.compute_view(row, NOW))["parts"]))

	def test_review_clock_and_migration(self):
		"""Review freezes elapsed time and ETA, including review intervals in an existing database."""
		with tempfile.TemporaryDirectory() as root:
			book = lf.Progress(self, root, TP, (1,))
			book.update(1, state="in_progress", now=100)
			book.update(1, state="review", now=150)
			book.update(1, state="in_progress", remaining_seconds=600, now=2150)
			book.update(1, state="review", now=2200)
			review = TP.compute_view(book.row(1), now=9000)
			self.assertEqual((review["elapsed_seconds"], review["est_seconds"], review["eta_epoch"]), (100, 650, None))
			restarted = book.update(1, state="in_progress", now=9000)
			self.assertEqual(restarted["eta_epoch"], 9550)
			review = book.update(1, state="review", now=9100)
			self.assertEqual((review["elapsed_seconds"], review["eta_epoch"]), (200, None))

			# Older progress rows included the first 2,000 seconds of review in active time.
			from io import BytesIO
			from smk.install.ledger_upgrade import Conversion
			with sqlite3.connect(":memory:", isolation_level=None) as conn:
				conn.execute("CREATE TABLE task_progress(task_id, state, updated_at, updated_by, accumulated_seconds, est_seconds, started_at)")
				conn.execute("INSERT INTO task_progress VALUES(1, 'review', 2200, 'master', 2100, 2650, 2200)")
				conn.execute("CREATE TABLE task_progress_history(id, task_id, ts, actor, state, est_seconds, remaining_seconds)")
				conn.executemany("INSERT INTO task_progress_history VALUES(?, 1, ?, 'master', ?, ?, ?)",
				                 [(1, 100, "in_progress", None, None), (2, 150, "review", None, None),
				                  (3, 2150, "in_progress", 2650, 600), (4, 2200, "review", 2650, 550)])
				for _ in range(2):
					conversion = Conversion(BytesIO())
					conversion.put("add", 100, {"T1": {"title": "Task"}})
					conversion.progress(conn)
					review = TP.compute_view(book.progress.row(conversion.state.values, 1), now=9000)
					self.assertEqual((review["elapsed_seconds"], review["est_seconds"], review["eta_epoch"]), (100, 650, None))

	def test_follow_up_receipts(self):
		"""Substitute per-run durations and include a completed middle run without a task time event."""
		runs = [dict(job="worker", ended=stamp(NOW + ago), seconds=duration)
		        for ago, duration in ((0, 10), (1000, 20), (2000, 30))]
		events = [dict(kind="t", event="tokens", id=1, agent="worker", ts=stamp(NOW + offset), seconds=duration)
		          for offset, duration in ((0, 10), (1980, 2000))]
		with patch.object(shared.reporting, "jsonl", side_effect=lambda p: runs if p.endswith("codex-runs.jsonl") else []):
			fixed = DM._task_events_with_run_seconds(events)
		self.assertEqual(sum(row["seconds"] for row in fixed), 60)
		self.assertEqual(M.task_token_summary(fixed)[1]["elapsed"], 60)

	def test_registered_brief_is_not_running(self):
		"""A Codex brief is visible in Processes but stays out of running Context until there is a launch."""
		brief = dict(kind="agent", agent="queued", provider="gpt", what="registered by master.py brief")
		worker = dict(kind="agent", agent="worker", provider="gpt", what="foreground worker", worker_pid=55, worker_lstart="start")
		with patch.object(M, "read_procs", return_value=[brief, worker]), patch.object(M, "owner_state", return_value="alive"), \
		     patch.object(M, "active_agent", side_effect=lambda e, state: state == "RUNNING"), \
		     patch.object(M, "read_lock", return_value={}), patch.object(shared.reporting, "jsonl", return_value=[]), \
		     patch.object(D, "_collect_task_usage_by_id", return_value={}), patch.object(D, "_collect_tasks_detail", return_value=([], [])), \
		     patch.object(D, "_collect_recent_done_tasks", return_value=[]), patch.object(D, "_collect_questions_detail", return_value=([], [], [])), \
		     patch.object(D, "_add_task_question_links"), patch.object(D, "_task_loop_status", return_value={}), \
		     patch.object(M, "read_file_locks", return_value={}), patch.object(M, "read_inbox", return_value=([], 0)), \
		     patch.object(shared.ledger, "ledger_events", return_value=[]):
			live = D._collect_live()
		self.assertEqual([row["state"] for row in live["procs"]], ["REGISTERED", "RUNNING"])
		self.assertEqual([row["name"] for row in live["procs"] if row.get("unassigned")], ["worker"])
		self.assertEqual(list(live["_agents"]), ["worker"])

	def test_live_codex_reads_current_rollout(self):
		"""A foreground log binds its Codex rollout and exposes fresh, cached and context counts."""
		with tempfile.TemporaryDirectory() as folder:
			log, transcript = Path(folder) / "codex.log", Path(folder) / "rollout-worker.jsonl"
			log.write_text("model: gpt-6.3-astra\nsession id: worker\n", encoding="utf-8")
			events = [dict(type="session_meta", timestamp=stamp(NOW), payload=dict(id="worker", cwd=folder)),
			          dict(type="turn_context", timestamp=stamp(NOW), payload=dict(model="gpt-6.3-astra")),
			          dict(type="event_msg", timestamp=stamp(NOW), payload=dict(type="token_count", info=dict(last_token_usage={
			               "input_tokens": 1000, "cached_input_tokens": 700, "cache_write_input_tokens": 100, "output_tokens": 10})))]
			transcript.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
			with patch.object(M, "PROJECTS", None), patch.object(M, "PROJECT", folder), patch.object(M, "STATE", folder), \
			     patch.object(D.P.get_provider("gpt"), "_sessions_dir", return_value=folder):
				row = D._live_codex_stats(dict(agent="worker", work_dir=folder))
		self.assertEqual((row["model"], row["requests"], row["last_context"], row["fresh"], row["total_in"]),
		                 ("gpt-6.3-astra", 1, 1000, 310, 1000))

	def test_usage_windows_share_request_timestamps(self):
		"""A long session's requests are counted in the same Providers, Efficiency and Token Usage windows."""
		with tempfile.TemporaryDirectory() as folder:
			path = Path(folder) / "session.jsonl"
			model = "claude-opus-5-5"
			requests = [(NOW - 2 * 86400, 8000), (NOW - 86400 - 1, 4000), (NOW - 86400 + 1, 2000), (NOW - 60, 1000)]
			path.write_text("".join(json.dumps(dict(type="assistant", timestamp=stamp(ts), message={
				"id": str(i), "model": model, "usage": {"input_tokens": n, "cache_read_input_tokens": n, "output_tokens": n}}))
				+ "\n" for i, (ts, n) in enumerate(requests)), encoding="utf-8")
			os.utime(path, (NOW, NOW))
			stats = [dict(kind="session", file=str(path), session="session", provider="claude", model=model,
			              start=stamp(requests[0][0]), duration_s=2 * 86400, fresh=30000)]
			discovered = [dict(provider="claude", sid="session", files=[(str(path), "session")])]
			with patch.object(D.P, "discover_sessions", return_value=discovered), patch.object(M, "PROJECTS", None), \
			     patch.object(shared.reporting, "jsonl", return_value=[]), patch.object(M, "read_procs", return_value=[]), \
			     patch.object(M, "read_lock", return_value={}), patch.object(shared.ledger, "ledger_path", return_value=str(path.parent / "missing")), \
			     patch.object(DM, "_load_usage_rows"), patch.object(DM, "_save_usage_rows"), patch.object(DM.time, "time", return_value=NOW):
				windows, rolling = {}, {}
				DM._collect_hourly_tokens_24h(stats, now=NOW, window_days=30, usage_events=(),
				                             request_windows=windows, rolling_series=rolling)
				report = DM._collect_window_breakdowns(DM._with_request_windows(stats, windows))
				for key, window, tokens, usd in (("daily", "24h", 6000, .0726), ("weekly", "7d", 30000, .363)):
					self.assertEqual(sum(row["fresh"] for row in rolling[window]["all"]), tokens)
					self.assertEqual(report["windows"][key]["fresh"], tokens)
					self.assertEqual(report["by_provider"]["claude"]["tokens_" + window], tokens)
					self.assertAlmostEqual(report["by_provider"]["claude"]["usd_" + window], usd)

	def task(self, view, workers=(), events=(), project="sample", estimate=1800):
		"""Read a single open task with isolated ledger, registry and progress data."""
		block = "### T1 | Pending\n- Status: open (2027-01-01)"
		if project:
			block += "\n- Project: " + project
		with patch.object(shared.ledger, "ledger_events", return_value=list(events)), patch.object(shared.reporting, "jsonl", return_value=[]), \
		     patch.object(shared.ledger, "editable_task_ids", return_value=set()), patch.object(M, "read_procs", return_value=[]), \
		     patch.object(shared.reporting, "similar_estimate", return_value=(estimate, "category")), \
		     patch.object(shared.ledger, "t_load", return_value=("", [block], [])), patch("time.time", return_value=NOW), \
		     patch.object(D, "_load_task_progress_db", return_value=({1: view}, {})):
			usage = D._collect_task_usage_by_id([]) if events else {}
			return D._collect_tasks_detail(task_usage=usage, workers=workers)[1][0]

	def test_new_agent_progress(self):
		"""Neither short historical samples nor earlier work imply a nearly complete new run."""
		worker = dict(agent="worker", tasks=[1], added=stamp(NOW - 120), agent_id="a")
		for elapsed, estimate in ((120, 60), (7200, 1800)):
			with self.subTest(elapsed=elapsed):
				view = TP.compute_view(dict(task_id=1, state="in_progress", started_at=NOW - elapsed), now=NOW)
				row = self.task(view, [worker], estimate=estimate)
				self.assertEqual((row["progress_pct"], row["remaining_seconds"]), (7, 1680))
				self.assertFalse(row["over_estimate"])
				self.assertEqual(row["elapsed_seconds"], elapsed)
		view.update(progress_source="explicit", progress_pct=93)
		self.assertEqual(self.task(view, [worker])["progress_pct"], 93)

	def test_running_models(self):
		"""Live model chips precede any token report and distinguish observed and requested models."""
		workers = [dict(agent="one", tasks=[1], provider="gpt", agent_id="a", observed_model="gpt-6.2-sol", brief_model="sonnet"),
		           dict(agent="two", tasks=[1], provider="gpt", launcher_pid=10, requested_model="gpt-6.3-astra"),
		           dict(agent="three", tasks=[2], brief_model="other")]
		row = self.task(TP.compute_view(dict(task_id=1, state="in_progress")), workers + workers)
		self.assertEqual([m["label"] for m in API._task_view(row)["models"]], ["gpt-6.2-sol", "gpt-6.3-astra"])
		self.assertEqual((row["tokens_total"], row["completed_model"]), (0, ""))

	def test_blocked_note(self):
		"""A progress-only block names its reason without creating a dependency."""
		row = self.task(TP.compute_view(dict(task_id=1, state="blocked", note="Need test data")))
		self.assertEqual(row.get("block_reason"), "Need test data")
		self.assertFalse(row["waits_for"])

	def test_worker_after_resume(self):
		"""A legacy pause note cannot override a later resume and agent link or clear a newer block."""
		events = [dict(kind="t", id=1, event="status", text="paused until after review", ts=stamp(NOW - 800)),
		          dict(kind="t", id=1, event="resume", ts=stamp(NOW - 400))]
		worker = dict(agent="worker", tasks=[1], added=stamp(NOW - 120), agent_id="a")
		view = TP.compute_view(dict(task_id=1, state="blocked", updated_at=NOW - 800, note=events[0]["text"]))
		row = self.task(view, [worker], events)
		self.assertEqual(row["state"], "in_progress")
		self.assertNotIn("paused", row["note"].lower())
		self.assertEqual(row["elapsed_seconds"], 120)
		self.assertEqual(self.task(view, [], events)["state"], "idle")
		self.assertEqual(self.task(view, [worker], events[:1])["state"], "blocked")
		view.update(updated_at=NOW - 1, note="Need test data")
		self.assertEqual(self.task(view, [worker], events)["state"], "blocked")

	def test_missing_project(self):
		"""Legacy tasks without a project belong in the unassigned filter, outside named projects."""
		row = self.task(TP.compute_view(dict(task_id=1, state="idle")), project="")
		self.assertEqual(row["project"], shared.ledger.PROJECT_UNDECIDED)
		self.assertEqual(API._task_view(row)["parts"][0], shared.ledger.PROJECT_UNDECIDED)

	def test_recorded_work_after_pause(self):
		"""An older pause remains visible while the task displays its later review progress."""
		block = "### T1 | Pending\n- Status: PAUSED (2027-01-01)"
		events = [dict(kind="t", event="pause", id=1, ts=stamp(NOW - 600)),
		          dict(kind="t", event="tokens", id=1, ts=stamp(NOW), seconds=120, agent="worker")]
		view = dict(state="review", importance="medium", est_seconds=600, elapsed_seconds=100, progress_pct=100)
		with patch.object(shared.ledger, "ledger_events", return_value=events), patch.object(shared.reporting, "jsonl", return_value=[]), \
		     patch.object(M, "read_procs", return_value=[]), patch.object(shared.ledger, "t_load", return_value=("", [block], [])), \
		     patch.object(D, "_load_task_progress_db", return_value=({1: view}, {})):
			_, rows = D._collect_tasks_detail(task_usage=D._collect_task_usage_by_id([]))
		self.assertEqual((rows[0]["state"], rows[0]["paused"], rows[0]["elapsed_seconds"]), ("review", True, 120))
		self.assertIn("Paused in ledger", API._task_view(rows[0])["parts"])


if __name__ == "__main__":
	unittest.main(verbosity=2)
