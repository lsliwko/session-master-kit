"""Offline dashboard state, plugin capability and write-generation regressions."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "session-master-kit"))
import dashboard
M = dashboard.M
from smk.dashboard import actions_add, actions_core, actions_tasks, api_core, api_reads, shared, snapshot, snapshot_cache, snapshot_live, task_tokens
from smk.pluginhost import loader


class Reads(unittest.TestCase):
	"""Force the relevant request order without sleeps, a web server or process probes."""

	def setUp(self):
		"""Start with an empty memo and no project file probes."""
		ledger = patch.object(api_core, "_check_ledger")
		ledger.start()
		self.addCleanup(ledger.stop)
		api_core._invalidate()

	def test_overlapping_write(self):
		"""A new reader must finish while the old leader is still collecting."""
		entered, release = threading.Event(), threading.Event()
		results = []
		def collect(live):
			"""Delay publication of the pre-write collection until the fresh one has returned."""
			ticket = snapshot_cache.source_ticket()
			old = not entered.is_set()
			if old:
				entered.set()
				release.wait()
			key = "old" if old else "new"
			snapshot_cache.publish_sources(ticket, {key: 1}, {key: 2})
			return {"key": key}
		with patch.object(snapshot, "collect_snapshot", collect):
			thread = threading.Thread(target=lambda: results.append(api_core._snapshot()))
			thread.start()
			try:
				self.assertTrue(entered.wait(10))
				api_core._invalidate()
				with patch.object(threading.Event, "wait", side_effect=AssertionError("joined a stale flight")):
					self.assertEqual(api_core._snapshot(), {"key": "new"})
			finally:
				release.set()
				thread.join()
			self.assertEqual(results, [{"key": "old"}])
			self.assertEqual(api_core._snapshot(), {"key": "new"})
			self.assertEqual(snapshot_cache._AGENT_SOURCES, {"new": 1})
			self.assertEqual(snapshot_cache._COMPACTION_SOURCES, {"new": 2})
			self.assertFalse(snapshot_cache._SNAP_FLIGHT["events"])

	def test_live_write(self):
		"""A fresh panel read does not wait on a pre-write collection or trigger full statistics."""
		entered, release = threading.Event(), threading.Event()
		def collect():
			"""Allow the second generation to finish first."""
			if entered.is_set():
				return {"questions_detail": [{"id": 42}]}
			entered.set()
			release.wait(10)
			return {"questions_detail": []}
		with patch.object(snapshot_live, "live_snapshot", side_effect=collect), patch.object(api_core, "_snapshot", side_effect=AssertionError):
			old = threading.Thread(target=api_core._live_snapshot)
			old.start()
			try:
				self.assertTrue(entered.wait(10))
				before = api_core._MEMO["live_lock"]
				api_core._invalidate()
				self.assertIsNot(api_core._MEMO["live_lock"], before)
				self.assertEqual(api_reads.get_panel({}, {}, "questions")["open"], [{"id": 42}])
			finally:
				release.set()
				old.join()
			self.assertEqual(api_core._live_snapshot()["questions_detail"], [{"id": 42}])

	def queued_reader(self, collect):
		"""Run a leader blocked in COLLECT, queue a second reader behind it, then write. Return (leader result, queued result)."""
		entered, release, queued = threading.Event(), threading.Event(), threading.Event()
		results = {}
		def read(name):
			"""One live panel read."""
			try:
				results[name] = api_core._live_snapshot()
			except Exception as ex:
				results[name] = ex
		def gated():
			"""Hold the first collection until the queued reader is waiting and the write has happened."""
			if not entered.is_set():
				entered.set()
				self.assertTrue(release.wait(10))
			return collect()
		with patch.object(snapshot_live, "live_snapshot", side_effect=gated):
			leader = threading.Thread(target=read, args=("leader",))
			leader.start()
			self.assertTrue(entered.wait(10))
			api_core._check_ledger.side_effect = lambda: queued.set()	# runs under the memo lock just before the reader takes its lock
			follower = threading.Thread(target=read, args=("queued",))
			follower.start()
			self.assertTrue(queued.wait(10))
			api_core._check_ledger.side_effect = None
			api_core._invalidate()	# the queued reader already holds the pre-write lock
			release.set()
			leader.join(10)
			follower.join(10)
		return results["leader"], results["queued"]

	def test_live_queued_reader_shares_retired_leader(self):
		"""A reader queued before a write takes its leader's collection instead of waiting for another one; later readers collect anew."""
		calls = []
		def collect():
			"""Number each collection."""
			calls.append(1)
			return {"n": len(calls)}
		self.assertEqual(self.queued_reader(collect), ({"n": 1}, {"n": 1}))
		self.assertEqual(len(calls), 1)
		with patch.object(snapshot_live, "live_snapshot", side_effect=collect):
			self.assertEqual(api_core._live_snapshot(), {"n": 2})

	def test_live_queued_reader_after_leader_error(self):
		"""A failed leader leaves nothing to share: the queued reader collects after the write and gets no error."""
		calls = []
		def collect():
			"""Fail first, then succeed."""
			calls.append(1)
			if len(calls) == 1:
				raise ValueError("leader")
			return {"fresh": True}
		leader, queued = self.queued_reader(collect)
		self.assertIsInstance(leader, ValueError)
		self.assertEqual(queued, {"fresh": True})
		self.assertEqual(len(calls), 2)

	def test_live_queued_reader_expired_result(self):
		"""A leader's collection older than the snapshot age is not shared."""
		calls = []
		def collect():
			"""Number each collection."""
			calls.append(1)
			return {"n": len(calls)}
		with patch.object(api_core, "SNAPSHOT_MAX_AGE_S", 0):
			self.assertEqual(self.queued_reader(collect), ({"n": 1}, {"n": 2}))
		self.assertEqual(len(calls), 2)

	def test_task_usage_tiers_once(self):
		"""Tiers of the task rows match _model_tier and are computed once per model in a collection."""
		events = [dict(kind="t", id=n, event="tokens", tokens=100 + n, model=model, agent="job%d" % n)
		          for n, model in enumerate(("claude-opus-5-5", "claude-sonnet-5-5", "claude-opus-5-5", "claude-opus-5-5"), 1)]
		real = task_tokens._model_tier
		with patch.object(task_tokens, "_model_tier", side_effect=real) as tier:
			out = task_tokens._collect_task_usage_by_id(stats_rows=[], events=events, runs=[])
		self.assertEqual(len(out), 4)
		for row in out.values():
			self.assertEqual(row["completed_tier"], real(row["completed_model"], row["completed_provider"]))
			self.assertEqual(row["completed_agent_tiers"], {row["completed_model"]: real(row["completed_model"])})
		self.assertEqual(tier.call_count, len({c.args for c in tier.call_args_list}))
		self.assertLessEqual(tier.call_count, 4)

	def test_live_panels_during_usage(self):
		"""Live and SQLite reads finish before the two usage charts share one delayed calculation."""
		from concurrent.futures import ThreadPoolExecutor
		entered, release = threading.Event(), threading.Event()
		def collect(live, parts=None):
			"""Hold the first usage read until the other chart joins it."""
			entered.set()
			self.assertTrue(release.wait(10))
			return {"token_usage_30d_by_provider": {"all": [{"epoch": 1700000000, "requests": 7}]}}
		live = {"questions_detail": [{"id": 42}]}
		with patch.object(snapshot, "collect_snapshot", side_effect=collect) as full, \
		     patch.object(snapshot_live, "live_snapshot", return_value=live), \
		     patch.object(api_reads.metrics_sqlite, "_collect_sqlite_stats", return_value={"db_count": 3}), \
		     patch.object(api_reads.settings, "_read_general_settings", return_value={}), \
		     ThreadPoolExecutor(max_workers=1) as pool:
			first = pool.submit(api_reads.get_panel, {}, {}, "usage:24h:all")
			try:
				self.assertTrue(entered.wait(10))
				event, = snapshot_cache._SNAP_FLIGHT["events"].values()	# the one computation in flight
				with patch.object(event, "wait", side_effect=AssertionError("fast panel waited on statistics")):
					self.assertIs(api_reads._panel_snapshot({}, ["tasks", "questions", "context", "ledger"], {}), live)
					self.assertEqual(api_reads._panel_snapshot({}, ["sqlite"], {})["sqlite"]["db_count"], 3)
				self.assertFalse(first.done())
				wait = event.wait
				def join(timeout):
					"""Complete the leader only after the follower is waiting for this generation."""
					release.set()
					return wait(timeout)
				with patch.object(event, "wait", side_effect=join):
					second = api_reads.get_panel({}, {}, "usage:7d:all")
			finally:
				release.set()
			self.assertEqual(first.result()["totals"]["requests"], 7)
			self.assertEqual(second["totals"]["requests"], 7)
			full.assert_called_once()

	def test_claims_read_only(self):
		"""Filtering a stale claim in a GET never prunes the shared file."""
		claims = {"old": {"pid": 41}, "new": {"pid": 42}}
		with patch.object(M, "read_file_locks", return_value=claims) as read, \
		     patch.object(M, "owner_state", side_effect=lambda entry: "unknown" if entry["pid"] == 42 else "dead"):
			self.assertEqual(snapshot_live._live_file_locks(), {"new": {"pid": 42}})
			read.assert_called_once_with(prune=False)
			self.assertIn("old", claims)

	def test_follower_paths(self):
		"""An error is shared. A timed-out follower can collect without dropping the leader."""
		event = Mock(error=ValueError("failed"))
		flights = snapshot_cache._SNAP_FLIGHT["events"]
		with patch.dict(flights, {snapshot_cache.current_generation(): event}), patch.object(snapshot, "collect_snapshot", return_value=7) as collect:
			with self.assertRaisesRegex(ValueError, "failed"):
				snapshot.shared_snapshot()
			collect.assert_not_called()
			event.wait.return_value = False
			self.assertEqual(snapshot.shared_snapshot(), 7)
			self.assertIn(event, flights.values())
		with patch.object(snapshot, "collect_snapshot", side_effect=ValueError("leader")):
			with self.assertRaisesRegex(ValueError, "leader"):
				snapshot.shared_snapshot()
		self.assertFalse(flights)

	def test_publish_order(self):
		"""An invalidation before flight registration and an out-of-order completion retire old sources."""
		old = snapshot_cache.current_generation()
		api_core._invalidate()
		with snapshot_cache.generation(old):
			snapshot_cache.publish_sources(snapshot_cache.source_ticket(), {"old": 1}, {"old": 2})
		self.assertFalse(snapshot_cache._AGENT_SOURCES)
		first, second = snapshot_cache.source_ticket(), snapshot_cache.source_ticket()
		snapshot_cache.publish_sources(second, {"live": 1}, {"live": 2})
		snapshot_cache.publish_sources(first, {"old": 1}, {"old": 2})
		self.assertEqual(snapshot_cache.source("agent", "live"), 1)
		self.assertEqual(snapshot_cache.source("compaction", "live"), 2)


class Progress(unittest.TestCase):
	"""Use real plugin registration and a private database with a decoy disabled registration."""

	def setUp(self):
		"""Point both readers at the same private ledger."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = Path(tmp.name)
		self.path = self.root / "ledger.jsonl"
		for guard in (patch.object(M, "STATE", str(self.root)), patch.object(M, "REPO", str(self.root)),
		              patch.object(M, "PROCS", str(self.root / "procs.json")), patch.object(M, "PROJECTS", None),
		              patch.object(loader, "_PLUGINS", None), patch.dict(loader.PLUGIN_CMDS, clear=True),
		              patch.dict(os.environ, MASTER_NO_PLUGINS="", MASTER_LEDGER_FILE=str(self.path)), patch.dict(sys.modules)):
			guard.start()
			self.addCleanup(guard.stop)

	def plugin(self, path, **config):
		"""Load the file through the host, then ask the dashboard what was enabled."""
		with patch.object(loader, "_plugin_conf", return_value=dict(dirs=[str(path)], **config)):
			M.load_plugins(force=True)
			return shared._load_task_progress_plugin()

	def test_custom_disabled_failed(self):
		"""Custom plugin folders work, refused commands and failed or disabled plugins provide no capability."""
		path = self.root / "task_progress.py"
		path.write_text('def register(api): api.command("t-est", print)\ndef compute_view(row, now): return row\n')
		self.assertIsNone(self.plugin(self.root, disabled=["task_progress"]))
		self.assertIsNone(self.plugin(self.root, enabled=[]))
		self.assertEqual(Path(self.plugin(self.root).__file__), path)
		self.assertIs(shared.ledger.progress_plugin(), shared._load_task_progress_plugin())
		with patch.dict(os.environ, MASTER_NO_PLUGINS="1"):
			self.assertIsNone(self.plugin(self.root))
		path.write_text('def register(api): raise ValueError("failed")\n')
		self.assertIsNone(self.plugin(self.root))
		path.write_text('def register(api): pass\ndef compute_view(row, now): return row\n')
		self.assertIsNone(self.plugin(self.root))

	def test_custom_commands(self):
		"""A custom installation with t-est alone must never run an unrelated t-reg."""
		path = self.root / "task_progress.py"
		path.write_text('def register(api): api.command("t-est", print)\ndef compute_view(row, now): return row\n')
		with patch.object(shared, "TP", self.plugin(self.root)), patch.object(actions_core, "_master_env", return_value=({}, {})), \
		     patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "added T3: title", "")) as run:
			self.assertTrue(actions_add._add_task("title", project="Example", est="5m")[0])
			self.assertIn("t-add", run.call_args_list[0].args[0])
			self.assertIn("t-est", run.call_args_list[1].args[0])
			self.assertIn("5m", run.call_args_list[1].args[0])

	def test_stopped_worker(self):
		"""A live owner cannot keep a missing worker active or authorize a durable repair."""
		tp = self.plugin(ROOT / "examples/plugins", enabled=["task_progress"])
		worker = dict(kind="agent", agent="job", tasks=[1], run_id="first", worker_pid=123, worker_lstart="fake")
		row = dict(task_id=1, state="in_progress", origin="agent", owner_run="first", started_at=2)
		ledger = {1: dict(open=True, ledger_status="doing")}
		with patch.object(M, "owner_state", return_value="dead") as identity, patch.object(M, "active_agent", return_value=True):
			self.assertEqual(tp.project_progress([row], ledger, [worker], self.root, M)[0]["state"], "review")
			identity.return_value = "unknown"
			self.assertEqual(tp.project_progress([row], ledger, [worker], self.root, M)[0]["state"], "review")
			identity.return_value = "alive"
			self.assertEqual(tp.project_progress([row], ledger, [worker], self.root, M)[0]["state"], "in_progress")
			self.assertIsNone(tp._repair(row, [worker], self.root, ledger[1]))
		self.assertEqual(tp.project_progress([row], {1: dict(open=False)}, [], self.root, M)[0]["state"], "done")
		self.assertEqual(tp.project_progress([], ledger, [], self.root, M)[0]["state"], "in_progress")
		self.assertEqual(row["state"], "in_progress")

	def stage(self, tp, **fields):
		"""Write a private progress record in the same revision as its task."""
		from smk.ledger import revisions
		state = revisions.State()
		put = {"T1": dict(title="Test", stage="open")}
		tp._stage(state, put, 1, **fields)
		revisions.append(self.path, by="master", project="home", ts="2026-01-01", op="add", put=put)

	def test_read_only(self):
		"""A read can project the current run's exit without modifying history or stored state."""
		tp = self.plugin(ROOT / "examples/plugins", enabled=["task_progress"])
		self.stage(tp, state="in_progress", actor="job", origin="agent", owner_run="first", now=10)
		before = self.path.read_bytes()
		agent = dict(kind="agent", agent="job", run_id="first", tasks=[1], done=True)
		with patch.object(shared, "TP", tp), patch.object(tp, "_load_ledger_titles", return_value={1: {"open": True}}):
			rows, history = task_tokens._load_task_progress_db([agent])
			self.assertEqual(rows[1]["state"], "review")
			self.assertEqual(history[1][0]["state"], "in_progress")
		self.assertEqual(before, self.path.read_bytes())
		with patch.object(shared, "TP", None):
			self.assertEqual(task_tokens._load_task_progress_db(), ({}, {}))

	def test_live_task_preferences(self):
		"""Both panels share one preference read and match standalone collectors with or without progress."""
		from smk.ledger import records, revisions
		tp = self.plugin(ROOT / "examples/plugins", enabled=["task_progress"])
		self.assertIsNotNone(tp)
		events = [dict(kind="t", id=1, event="add", title="Open", importance="high", pref_model="custom"),
		          dict(kind="t", id=2, event="add", title="Closed", pref_provider="codex"),
		          dict(kind="t", id=2, event="done", text="Finished"),
		          dict(kind="t", id=3, event="add", title="Default")]
		revisions.publish(self.path, records.command(revisions.State(), events))
		def preferences(rows):
			"""Compare just the task fields shared by live and standalone panels."""
			return [(r["id"], r["importance"], r["override_provider"], r["override_model"]) for r in rows]
		for plugin in (None, tp):
			with self.subTest(progress=plugin is not None), patch.object(shared, "TP", plugin), \
			     patch.object(snapshot_live, "_task_loop_status", return_value=None):
				with patch.object(shared.ledger.progress, "tasks", wraps=shared.ledger.progress.tasks) as read:
					live = snapshot_live._collect_live()
					read.assert_called_once_with()
				rows = preferences(live["tasks_detail"] + live["recent_done_tasks"])
				self.assertEqual(rows, [(1, "high", "", "custom"), (3, "medium", "", ""), (2, "medium", "codex", "")])
				self.assertEqual(rows, preferences(dashboard._collect_tasks_detail()[1] + dashboard._collect_recent_done_tasks()))

	def test_empty_task_preferences(self):
		"""An empty map is a valid snapshot and must not trigger a fallback read."""
		with patch.object(shared, "TP", None), patch.object(snapshot_live, "_task_loop_status", return_value=None), \
		     patch.object(shared.ledger.progress, "tasks", return_value={}) as read:
			snapshot_live._collect_live()
			read.assert_called_once_with()

	def test_release_keeps_manual_block(self):
		"""A dependency release does not alter an independent progress hold."""
		tp = self.plugin(ROOT / "examples/plugins", enabled=["task_progress"])
		ledger = shared.submod("ledger")
		self.stage(tp, state="blocked", note="manual", now=1)
		with patch.object(M, "post") as post, patch.object(tp, "_load_ledger_titles", return_value={1: {"open": True}}):
			ledger._finish_question_releases({1: dict(announce=True, answers={1: "yes"}, paused=False)}, 2)
			self.assertIn("progress is blocked", post.call_args.args[1])
		self.assertEqual(tp._read_progress_rows()[0]["state"], "blocked")

	def test_ledger_projection(self):
		"""A stale task view cannot schedule work or hide an outstanding answer after a wait clears."""
		tp = self.plugin(ROOT / "examples/plugins", enabled=["task_progress"])
		path = self.root / "ledger.jsonl"
		view = self.root / "tasks.md"
		view.write_text("## Open\n### T1 | Old\n- Status: open\n")
		events = [dict(kind="q", id=3, event="add", title="Choose", text="Which?"),
		          dict(kind="t", id=1, event="add", title="New", text="Work", on=["Q3"])]
		def save():
			"""Replace the isolated ledger with the next fixture revision."""
			from smk.ledger import records, revisions, store
			path.write_bytes(b"")
			Path(store._database_for(path)).unlink(missing_ok=True)	# accept the emptied file
			for event in events:
				revisions.publish(path, records.command(revisions.load(path), [event]))
		with patch.dict(os.environ, MASTER_LEDGER_FILE=str(path), MASTER_TASKS_FILE=str(view)):
			save()
			titles = tp._load_ledger_titles(self.root, M)
			self.assertEqual(titles[1]["title"], "New")
			self.assertEqual(tp._loop_tasks(titles, [], 1)["pending"], [])
			events.append(dict(kind="q", id=3, event="answer", text="Yes", answer_id="reply"))
			save()
			self.assertEqual(tp._loop_tasks(tp._load_ledger_titles(self.root, M), [], 1)["pending"], [1])
			self.assertFalse(shared.ledger.question_snapshot()[3][3]["answer_handled"])
			events.append(dict(kind="q", id=3, event="handled", by="master", answer_id="reply"))
			save()
			self.assertTrue(shared.ledger.question_snapshot()[3][3]["answer_handled"])

	def test_ledger_invalidates_both_views(self):
		"""An independent progress commit invalidates cached task data before its TTL expires."""
		with patch.object(api_core, "_check_ledger", wraps=api_core._check_ledger), \
		     patch.object(snapshot, "shared_snapshot", side_effect=[{"id": 1}, {"id": 2}]):
			self.path.touch()
			api_core._invalidate()
			self.assertEqual(api_core._snapshot(), {"id": 1})
			self.path.write_bytes(b"commit")
			self.assertEqual(api_core._snapshot(), {"id": 2})
			self.assertEqual(api_core._live_snapshot(), {"id": 2})

	def test_partial_writes(self):
		"""Keep a committed ID on registration failure and never prewrite progress on a refused start."""
		with patch.object(shared, "TP", object()), patch.object(actions_core, "_master_env", return_value=({}, {})), \
		     patch.object(subprocess, "run") as run:
			run.side_effect = [subprocess.CompletedProcess([], 1, "added T42: Title\n", "progress failed"),
			                   subprocess.CompletedProcess([], 0, "posted #1", "")]
			ok, result = actions_add._add_task("Title", project="Example", est="5m")
			self.assertTrue(ok)
			self.assertEqual(result["task_id"], 42)
			self.assertIn("t-est 42", result["warnings"][0])
			run.side_effect = subprocess.TimeoutExpired([], 20)
			self.assertIn("before retrying", actions_add._add_task("Title", project="Example")[1]["error"])
			run.reset_mock()
			with patch.object(actions_tasks, "_lookup_open_task", return_value=({"id": 1}, None)):
				self.assertFalse(actions_tasks._start_task(1)[0])
				self.assertEqual(run.call_count, 1)
				self.assertIn("t-status", run.call_args.args[0])


if __name__ == "__main__":
	unittest.main()
