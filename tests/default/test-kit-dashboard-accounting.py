#!/usr/bin/env python3
"""Offline regressions for dashboard pricing, task clocks and request-time usage."""
import datetime
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
from types import SimpleNamespace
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


class LedgerPanel(unittest.TestCase):
	"""Run the panel against private, deterministic revision and lock fixtures."""

	def setUp(self):
		"""Use a separate ledger and state directory for each test."""
		self.ledger = shared.ledger
		from smk.ledger import host, revisions, store
		self.store, self.rev = store, revisions
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		self.path = Path(folder.name) / "ledger.jsonl"
		for scope in (host.read_scope(STATE=folder.name), patch.object(shared.M, "PROJECT", folder.name),
		              patch.dict(os.environ, MASTER_LEDGER_FILE=str(self.path))):
			scope.__enter__()
			self.addCleanup(scope.__exit__, None, None, None)

	def panel(self):
		"""Feed the existing replay result into the same panel dispatch as the live dashboard."""
		from smk.dashboard import snapshot_live
		metrics = snapshot_live.ledger_file(self.ledger.ledger_path())
		with patch.object(self.store.time, "time", return_value=NOW):
			self.ledger.ledger_events(False, metrics=metrics)
		return API.panel_data({"ledger_metrics": [metrics]}, "ledger")["files"][0]

	def preview(self, row, status=200, query=""):
		"""Dispatch the same GET used by the file link without a server or desktop."""
		headers, statuses = {}, []
		output = io.BytesIO()

		def write(chunk):
			"""Fail if the dashboard tries to send the whole large file at once."""
			self.assertLessEqual(len(chunk), 65536)
			return output.write(chunk)

		handler = SimpleNamespace(path="/api/v2/ledgers/" + row["id"] + "/file" + query, headers={}, wfile=SimpleNamespace(write=write),
		                          send_response=statuses.append, send_header=headers.__setitem__, end_headers=lambda: None)
		API.handle(handler, "GET", {})
		self.assertEqual(statuses, [status])
		self.assertEqual(headers["Content-Type"], "text/plain; charset=utf-8")
		self.assertEqual(headers["Cross-Origin-Resource-Policy"], "same-origin")
		self.assertEqual((headers["Cache-Control"], headers["X-Content-Type-Options"]), ("no-store", "nosniff"))
		self.assertEqual(int(headers["Content-Length"]), output.tell())
		return output.getvalue()

	def snapshot(self, file_id, status=200, *, server_id="current", origin="http://127.0.0.1:8765", **extra):
		"""Submit the panel action through the dispatcher without opening a socket."""
		body = json.dumps(dict(server_id=server_id, **extra)).encode()
		headers = {"Host": "127.0.0.1:8765", "Origin": origin, "Content-Type": "application/json", "Content-Length": str(len(body))}
		statuses, response = [], {}
		handler = SimpleNamespace(path="/api/v2/ledgers/" + file_id + "/snapshot", headers=headers,
		                          server=SimpleNamespace(server_port=8765), rfile=io.BytesIO(body), wfile=io.BytesIO(),
		                          send_response=statuses.append, send_header=response.__setitem__, end_headers=lambda: None)
		API.handle(handler, "POST", dict(server_id="current", write_lock=threading.Lock(), restarting=threading.Event()))
		payload = json.loads(handler.wfile.getvalue())
		self.assertEqual(statuses, [status], payload)
		self.assertEqual(payload["ok"], status == 200)
		if status == 200:
			return payload["data"]["created"]

	def test_manual_snapshot(self):
		"""Compact a small ledger without changing its state, history or next revision."""
		self.path.touch()
		file_id = self.panel()["id"]
		self.assertIs(self.snapshot(file_id), False)
		self.assertFalse(Path(str(self.path) + ".history").exists())
		args = dict(by="worker", project="home", op="advance")
		for n in (2, 3):
			self.rev.append(self.path, ts=stamp(NOW - 10 + n), put={"next/T": n}, **args)
		before = self.rev.load(self.path)
		history = list(self.rev.history(self.path))
		self.assertIs(self.snapshot(file_id), True)
		self.assertEqual(self.path.read_bytes(), b"")
		row = self.panel()
		self.assertEqual((row["lines"], row["since_snapshot"], row["active_bytes"]), (2, 0, 0))
		self.assertIs(self.snapshot(file_id), False)
		self.assertEqual(vars(self.rev.load(self.path)), vars(before))
		self.assertEqual(list(self.rev.history(self.path)), history)
		next_row = self.rev.append(self.path, ts=stamp(NOW), put={"next/T": 4}, **args)
		self.assertEqual(next_row["n"], 3)
		self.assertEqual(list(self.rev.history(self.path)), history + [next_row])
		self.assertEqual(self.rev.load(self.path).values["next/T"], 4)

	def test_snapshot_rejections(self):
		"""Reject a stale server, wrong origin, path override or stale file ID before any write."""
		self.rev.append(self.path, ts=stamp(NOW), by="worker", project="home", op="advance", put={"next/T": 2})
		before = self.path.read_bytes()
		file_id = self.panel()["id"]
		self.snapshot(file_id, 409, server_id="stale")
		self.snapshot(file_id, 403, origin="")
		self.snapshot(file_id, 400, path=str(self.path))
		with patch.dict(os.environ, MASTER_LEDGER_FILE=str(self.path.with_name("other.jsonl"))):
			other_id = self.panel()["id"]
		self.snapshot(other_id, 404)
		self.assertEqual(self.path.read_bytes(), before)
		self.assertFalse(Path(str(self.path) + ".history").exists())

	def test_snapshot_retry(self):
		"""A failed snapshot write leaves the tail intact and a retry seals it exactly once."""
		row = self.rev.append(self.path, ts=stamp(NOW), by="worker", project="home", op="advance", put={"next/T": 2})
		file_id = self.panel()["id"]
		before = self.path.read_bytes()
		write = self.rev.state_files.write_file

		def fail(path, data):
			"""Interrupt only the snapshot publication after the history segment is written."""
			if str(path).endswith(".snapshot"):
				raise OSError("interrupted")
			return write(path, data)

		with patch.object(self.rev.state_files, "write_file", side_effect=fail):
			self.snapshot(file_id, 500)
		self.assertEqual(self.path.read_bytes(), before)
		self.assertEqual(list(self.rev.history(self.path)), [row])
		self.assertIs(self.snapshot(file_id), True)
		self.assertEqual(self.path.read_bytes(), b"")
		self.assertEqual(self.panel()["since_snapshot"], 0)
		self.assertEqual(list(self.rev.history(self.path)), [row])

	def test_auto_seal_snapshot_retry(self):
		"""A snapshot write that fails in the automatic seal of a write is finished by the next write, not left for a full replay."""
		args = dict(by="worker", project="home", op="advance")
		write = self.rev.state_files.write_file

		def fail(path, data):
			"""Interrupt only the snapshot publication after the history segment is written."""
			if str(path).endswith(".snapshot"):
				raise OSError("interrupted")
			return write(path, data)

		with patch.object(self.rev, "SEGMENT_BYTES", 1):
			first = self.rev.append(self.path, ts=stamp(NOW - 10), put={"next/T": 2}, **args)
			with patch.object(self.rev.state_files, "write_file", side_effect=fail), self.assertRaisesRegex(Exception, "interrupted"):
				self.rev.append(self.path, ts=stamp(NOW - 5), put={"next/T": 3}, **args)
			last = self.rev.append(self.path, ts=stamp(NOW), put={"next/T": 4}, **args)
		segment, = sorted(Path(str(self.path) + ".history").glob("*.jsonl"))
		self.assertTrue(segment.with_suffix(".snapshot").is_file())
		self.assertEqual(list(self.rev.history(self.path)), [first, last])
		self.assertEqual(self.panel()["since_snapshot"], 1)

	@unittest.skipIf(os.name == "nt", "symbolic links need extra rights on Windows")
	def test_snapshot_refuses_redirected_past_values(self):
		"""A linked `.past` file in the history refuses the snapshot like a linked segment."""
		args = dict(by="worker", project="home", op="advance", put={"next/T": 2})
		with patch.object(self.rev, "SEGMENT_BYTES", 1):
			self.rev.append(self.path, ts=stamp(NOW - 10), **args)
			self.rev.append(self.path, ts=stamp(NOW - 5), **args)
		segment = sorted(Path(str(self.path) + ".history").glob("*.jsonl"))[0]
		outside = self.path.with_name("outside.past")
		outside.write_bytes(b"kept")
		segment.with_suffix(".past").symlink_to(outside)
		self.rev.append(self.path, ts=stamp(NOW), **args)
		before = self.path.read_bytes()
		self.snapshot(self.panel()["id"], 404)
		self.assertEqual(self.path.read_bytes(), before)
		self.assertEqual(outside.read_bytes(), b"kept")

	def test_configured_ledger_locations(self):
		"""Runtime, upgrade and dashboard agree even when the ledger lives outside the project."""
		from smk.dashboard import machine
		from smk.install.ledger_upgrade import Upgrade
		from smk.ledger import host
		root = self.path.parent
		project = root / "site"
		project.mkdir()
		with patch.dict(os.environ, HOME=str(root), USERPROFILE=str(root)):
			del os.environ["MASTER_LEDGER_FILE"]
			for name, expected in (("state/nested.jsonl", project / "state/nested.jsonl"),
			                       ("~/custom.jsonl", root / "custom.jsonl"), (str(self.path), self.path)):
				tooling = {"ledger_file": name}
				with host.read_scope(REPO=str(project), TOOLING=tooling):
					upgrade = Upgrade(project, project / "session-master-kit", {"tooling": tooling}, root)
					self.assertEqual(upgrade.path, expected)
					self.assertEqual(Path(self.ledger.ledger_path()), expected)
					expected.parent.mkdir(exist_ok=True)
					self.rev.append(expected, ts=stamp(NOW), by="worker", project="home", op="advance", put={"next/T": 2})
					self.assertEqual(self.preview(self.panel()), expected.read_bytes())
					with patch.object(self.rev, "load", wraps=self.rev.load) as load:
						machine.panels((str(project), str(root), {"tooling": tooling}), ["tasks"])
						load.assert_called_once_with(str(expected))

	def test_large_ledger_link(self):
		"""The entire ledger remains readable above the ordinary question preview limit."""
		paths = shared.submod("question_paths")
		self.rev.append(self.path, ts=stamp(NOW), by="worker", project="home", op="advance",
		                put={"next/T": 2}, session="x" * paths.PREVIEW_MAX_BYTES)
		row = self.panel()
		self.assertGreater(row["active_bytes"], paths.PREVIEW_MAX_BYTES)
		self.assertEqual(self.preview(row), self.path.read_bytes())
		body, _ = paths.QuestionPaths(shared.M.PROJECT).preview(str(self.path))
		self.assertIn(b"preview limit", body)

	def test_file_rows_and_preview(self):
		"""Keep metrics separate and restrict a link to the configured ledger even after a change."""
		args = dict(by="worker", project="home", op="advance", put={"next/T": 2})
		self.rev.append(self.path, ts=stamp(NOW - 100), **args)
		first = self.panel()
		other = self.path.with_name("other ledger.jsonl")
		with patch.dict(os.environ, MASTER_LEDGER_FILE=str(other)):
			self.rev.append(other, ts=stamp(NOW - 10), **args)
			self.rev.append(other, ts=stamp(NOW - 5), **args)
			self.store._with_ledger_lock(lambda: None)
			second = self.panel()
			self.assertEqual(self.preview(second), other.read_bytes())
			self.preview(first, 404)
		rows = API.panel_data({"ledger_metrics": [first, second]}, "ledger")["files"]
		self.assertEqual([(r["name"], r["lines"], r["samples"], r["lines_per_second"]) for r in rows],
		                 [(self.path.name, 1, 0, 0), (other.name, 2, 1, .1)])
		self.assertEqual(self.preview(first), self.path.read_bytes())
		self.preview(second, 404)
		self.preview(first, 404, "?path=other%20ledger.jsonl")
		self.preview(first, 404, "?project=all")
		self.path.unlink()
		self.preview(first, 404)
		self.path.mkdir()
		self.preview(first, 404)
		self.path.rmdir()
		if os.name != "nt":
			self.path.symlink_to(other)
			self.preview(first, 404)

	def test_rate_and_snapshot_fallback(self):
		"""Count revisions even when they overwrite one record or the newest snapshot fails verification."""
		empty = self.panel()
		self.assertEqual((empty["lines"], empty["active_bytes"], empty["since_snapshot"], empty["lines_per_second"]), (0, None, None, None))
		args = dict(by="worker", project="home", op="advance", put={"next/T": 2})
		self.rev.append(self.path, ts=stamp(NOW - 100), **args)
		self.rev.append(self.path, ts=stamp(NOW - 90), **args)
		first = self.panel()
		self.assertEqual((first["lines"], first["since_snapshot"], first["interval_s"], first["lines_per_second"]), (2, None, 100, .01))
		with patch.object(self.rev, "SEGMENT_BYTES", 1):
			self.rev.append(self.path, ts=stamp(NOW - 40), **args)
			self.rev.append(self.path, ts=stamp(NOW - 10), **args)
		old, new = sorted(Path(str(self.path) + ".history").glob("*.snapshot"))
		os.utime(old, (NOW - 50, NOW - 50))
		os.utime(new, (NOW - 20, NOW - 20))
		with patch.object(self.rev, "_verified", side_effect=AssertionError("unnecessary history read")):
			current = self.panel()
		self.assertEqual((current["active_bytes"], current["lines"], current["since_snapshot"]), (self.path.stat().st_size, 4, 1))
		self.assertEqual((current["snapshot_mtime"], current["interval_s"], current["lines_per_second"]),
		                 (self.store.timefmt.format_utc(NOW - 20), 20, .05))
		new.write_bytes(b"invalid")
		fallback = self.panel()
		self.assertEqual((fallback["lines"], fallback["since_snapshot"], fallback["interval_s"], fallback["lines_per_second"]), (4, 2, 50, .04))
		os.utime(old, (NOW + 1, NOW + 1))
		self.assertIsNone(self.panel()["lines_per_second"])

	def test_lock_measurements(self):
		"""Use separate clocks for waiting and holding. Nested calls and failed acquisitions supply no additional sample."""
		lock = self.store._with_ledger_lock
		empty = self.panel()
		self.assertEqual((empty["samples"], empty["wait_avg_ms"], empty["hold_p95_ms"]), (0, None, None))
		files = self.store.PC.state_files()
		with patch.object(files, "locked", side_effect=files.LockTimeout("busy")), self.assertRaises(files.LockTimeout):
			lock(lambda: None)
		with patch.object(files.time, "monotonic", return_value=1) as clock:
			def acquire(_file):
				"""Advance by a quarter second on the first acquisition."""
				clock.return_value = max(1.25, clock.return_value)
				return True

			def work():
				"""Complete a nested call three quarters of a second later."""
				clock.return_value = 2
				return lock(lambda: 7)

			with patch.object(files.PC, "lock_try", side_effect=acquire):
				self.assertEqual(lock(work), 7)
		one = self.panel()
		self.assertEqual((one["samples"], one["wait_avg_ms"], one["hold_p95_ms"]), (1, 250, 750))
		with patch.object(files, "update_json", side_effect=OSError("unwritable")):
			self.assertEqual(lock(lambda: 42), 42)
			with self.assertRaisesRegex(ValueError, "unchanged"):
				lock(lambda: int("unchanged"))
		self.assertEqual(self.panel()["samples"], 1)

	def test_sample_window(self):
		"""Use nearest-rank percentiles and skip damaged data without growing the sample file."""
		path = Path(self.store._sample_path())
		path.write_text(json.dumps([[n, 2 * n] for n in range(1, 21)] + [[-1, 4], ["bad", 0], None, [10**400, 0]]), encoding="utf-8")
		stats = self.panel()
		self.assertEqual((stats["samples"], stats["wait_avg_ms"], stats["wait_p95_ms"]), (20, 10.5, 19))
		self.assertEqual((stats["hold_avg_ms"], stats["hold_p95_ms"]), (21, 38))
		limit = stats["sample_limit"]
		path.write_text(json.dumps([[9999, 9999]] + [[1, 2]] * (limit - 1)), encoding="utf-8")
		self.store._with_ledger_lock(lambda: None)
		rows = json.loads(path.read_text(encoding="utf-8"))
		self.assertEqual(len(rows), limit)
		self.assertNotIn([9999, 9999], rows)
		with patch.dict(os.environ, MASTER_LEDGER_FILE=str(self.path) + ".other"):
			self.assertEqual(self.panel()["samples"], 0)


if __name__ == "__main__":
	unittest.main(verbosity=2)
