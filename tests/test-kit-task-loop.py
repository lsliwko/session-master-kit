"""Task loop (task_progress plugin): parallel slot math, push line texts, stop blocking, gaps, finished-agent nudge, config."""
import contextlib
import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
os.environ.pop("MASTER_TASKS_FILE", None)	# the fixtures write their own docs/open-tasks.md (tests/test-kit.sh sets this variable)
spec =importlib.util.spec_from_file_location("task_progress_under_test", ROOT / "examples/plugins/task_progress.py")
tp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tp)


def tasks(pending=(), stalled=()):
	"""A `_loop_tasks` style dict."""
	return {"pending": list(pending), "stalled": list(stalled)}


class Lines(unittest.TestCase):
	"""Line texts and slot math."""
	def test_free_slots_name_all_runnable_up_to_slots(self):
		"""Check: free slots name all runnable up to slots."""
		(line,) = tp._loop_lines(tasks([1, 2, 3, 4, 5]), running=2, max_parallel=6)
		self.assertIn("5 pending, 2 agents running, 4 free slots: start T1, T2, T3, T4 now IN PARALLEL", line)
		self.assertIn("sequence only real conflicts", line)
		self.assertNotIn("T5", line)

	def test_fewer_tasks_than_slots(self):
		"""Check: fewer tasks than slots."""
		(line,) = tp._loop_lines(tasks([7, 8]), running=0, max_parallel=6)
		self.assertIn("2 pending, 0 agents running, 6 free slots: start T7, T8 now IN PARALLEL", line)

	def test_all_slots_busy(self):
		"""Check: all slots busy."""
		(line,) = tp._loop_lines(tasks([3, 4, 5, 6, 9]), running=6, max_parallel=6)
		self.assertEqual(line, "task loop: 5 pending, all 6 slots busy; next: T3, T4, T5")
		self.assertNotIn("start", line)
		self.assertFalse(tp._loop_blocking(line))
		(over,) = tp._loop_lines(tasks([3]), running=9, max_parallel=6)
		self.assertIn("slots busy", over)

	def test_no_pending_no_line(self):
		"""Check: no pending no line."""
		self.assertEqual(tp._loop_lines(tasks(), running=0), [])

	def test_stalled_text_uses_threshold(self):
		"""Check: stalled text uses threshold."""
		self.assertIn("T3 stalled >20 min", tp._loop_lines(tasks(stalled=[3]))[0])
		self.assertIn("T3 stalled >90 s", tp._loop_lines(tasks(stalled=[3]), stall_seconds=90)[0])
		self.assertIn("stalled >10 min", tp._loop_lines(tasks(stalled=[3]), stall_seconds=600)[0])

	def test_blocking_lines(self):
		"""Check: blocking lines."""
		for line in tp._loop_lines(tasks([1], [2]), running=1):
			self.assertTrue(tp._loop_blocking(line))


class Settings(unittest.TestCase):
	"""task_loop.* config with defaults."""
	def test_defaults(self):
		"""Check: defaults."""
		self.assertEqual(tp._loop_settings({}), {"max_parallel": 6, "stop_gap_seconds": 30, "inbox_gap_seconds": 120,
		                                         "interval_seconds": 30, "stall_seconds": 1200, "repeat_seconds": 1800})
		self.assertEqual(tp._loop_settings(None)["max_parallel"], 6)

	def test_overrides_and_invalid(self):
		"""Check: overrides and invalid."""
		cfg = {"task_loop": {"max_parallel": 3, "stop_gap_seconds": 10, "stall_seconds": "x", "interval_seconds": -1,
		                     "inbox_gap_seconds": True}}
		got = tp._loop_settings(cfg)
		self.assertEqual((got["max_parallel"], got["stop_gap_seconds"]), (3, 10))
		self.assertEqual((got["stall_seconds"], got["interval_seconds"], got["inbox_gap_seconds"]), (1200, 30, 120))
		self.assertEqual(tp._loop_settings({"task_loop": {"max_parallel": 0}})["max_parallel"], 6)

	def test_config_reloaded_in_place_on_file_change(self):
		"""A running loop reloads M.CONFIG in place when a config file's mtime changes."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		cfgfile = os.path.join(tmp.name, "c.json")
		Path(cfgfile).write_text("{}")
		M = SimpleNamespace(CONFIG={}, config_paths=lambda: [cfgfile], load_config=lambda: json.loads(Path(cfgfile).read_text()))
		tp._CFG_SEEN.clear()
		tp._reload_config(M)
		self.assertEqual(tp._loop_settings(M.CONFIG)["stall_seconds"], 1200)
		Path(cfgfile).write_text('{"task_loop": {"stall_seconds": 90}}')
		os.utime(cfgfile, (time.time() + 5, time.time() + 5))
		tp._reload_config(M)
		self.assertEqual(tp._loop_settings(M.CONFIG)["stall_seconds"], 90)

	def test_stall_threshold(self):
		"""Check: stall threshold."""
		titles = {1: {"title": "t", "open": True, "ledger_status": "in progress"}}
		rows = [{"task_id": 1, "state": "in_progress", "updated_at": 900, "importance": "high"}]
		self.assertEqual(tp._loop_tasks(titles, rows, 1000)["stalled"], [])
		self.assertEqual(tp._loop_tasks(titles, rows, 1000, stall_seconds=60)["stalled"], [1])


class LedgerStates(unittest.TestCase):
	"""LOOP-6: which ledger statuses count as pending, and progress states that disagree with the ledger."""
	def test_pending_statuses(self):
		"""An empty or "not started" status is pending; held statuses and free texts are not."""
		statuses = {1: "", 2: "open", 3: "TODO next week", 4: "queued", 5: "fixed in clone, waiting for review",
		            6: "blocked by T3", 7: "Paused: author", 8: "Waiting for the author", 9: "done in 10.9"}
		titles = {t: {"title": "x", "open": True, "ledger_status": s} for t, s in statuses.items()}
		titles[10] = {"title": "x", "open": True}	# no status line at all
		self.assertEqual(tp._loop_tasks(titles, [], 0)["pending"], [1, 2, 3, 4, 10])

	def test_terminal_progress_on_open_task_is_unclosed(self):
		"""A task done or failed in t-progress but open in the ledger is reported, not lost."""
		titles = {t: {"title": "x", "open": True, "ledger_status": "open"} for t in (1, 2, 3)}
		rows = [{"task_id": 1, "state": "done"}, {"task_id": 2, "state": "failed"}, {"task_id": 3, "state": "review"}]
		tasks = tp._loop_tasks(titles, rows, 0)
		self.assertEqual((tasks["pending"], tasks["stalled"], tasks["unclosed"]), ([], [], [1, 2]))
		lines = tp._loop_lines(tasks)
		self.assertEqual(lines, ["task loop: task T1 is done or failed in t-progress but still open: t-done it, or t-est "
		                         "--state idle to retry", "task loop: task T2 is done or failed in t-progress but still open: "
		                         "t-done it, or t-est --state idle to retry"])
		self.assertTrue(all(tp._loop_blocking(l) for l in lines))

	def test_pre_release_and_paused_are_skipped(self):
		"""A "DONE, PRE-RELEASE" or "PAUSED" ledger task is never pending, stalled or unclosed, whatever its progress row says."""
		titles = {1: {"title": "x", "open": True, "ledger_status": "DONE, PRE-RELEASE: waits for 2.0"},
		          2: {"title": "x", "open": True, "ledger_status": "DONE, PRE-RELEASE"},
		          3: {"title": "x", "open": True, "ledger_status": "PAUSED: later"},
		          4: {"title": "x", "open": True, "ledger_status": "open"}}
		rows = [{"task_id": 1, "state": "idle"}, {"task_id": 2, "state": "done"},
		        {"task_id": 3, "state": "in_progress", "updated_at": 0}, {"task_id": 4, "state": "idle"}]
		self.assertEqual(tp._loop_tasks(titles, rows, 10 ** 6), {"pending": [4], "stalled": [], "unclosed": []})

	def test_tasks_view_follows_the_kit_setting(self):
		"""The ledger titles come from $MASTER_TASKS_FILE when set (a relocated tasks view), else docs/open-tasks.md."""
		with tempfile.TemporaryDirectory() as d:
			os.makedirs(os.path.join(d, "docs"))
			with open(os.path.join(d, "docs", "open-tasks.md"), "w") as f:
				f.write("# Open tasks\n\n## Open\n\n### T1 | default\n- Status: open\n")
			moved = os.path.join(d, "tasks.md")
			with open(moved, "w") as f:
				f.write("# Open tasks\n\n## Open\n\n### T2 | moved\n- Status: open\n\n## Done\n\n### T3 | old\n")
			with patch.dict(os.environ, {"MASTER_TASKS_FILE": moved}):
				self.assertEqual(sorted(tp._load_ledger_titles(d)), [2, 3])
				self.assertEqual((tp._load_ledger_titles(d)[3]["open"]), False)
			with patch.dict(os.environ, {}, clear=False):
				os.environ.pop("MASTER_TASKS_FILE", None)
				self.assertEqual(list(tp._load_ledger_titles(d)), [1])

	def test_corrupt_rows_and_titles(self):
		"""Corrupt rows and ledger entries are skipped, never raised."""
		titles = {1: None, 2: {"open": True, "ledger_status": None}, 3: {"open": True, "ledger_status": "open"}}
		rows = [None, "x", {"task_id": 3, "state": "in_progress", "updated_at": "junk"}, {"state": "idle"}]
		self.assertEqual(tp._loop_tasks(titles, rows, 1000), {"pending": [2], "stalled": [], "unclosed": []})


class Registry(unittest.TestCase):
	"""Running / finished agents from the registry and the finished-agent nudge."""
	def setUp(self):
		"""Build the fixture."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.dir = Path(tmp.name)
		(self.dir / "st").mkdir()
		(self.dir / "st/a2.md").write_text("Hard rules read\nSTATUS: DONE\n")
		(self.dir / "st/a3.md").write_text("working\n")
		self.procs = self.dir / "procs.json"
		self.procs.write_text(json.dumps([
			{"kind": "agent", "agent": "a1", "tasks": [1]},
			{"kind": "agent", "agent": "a2", "status": "st/a2.md", "tasks": [2]},
			{"kind": "agent", "agent": "a3", "status": "st/a3.md", "tasks": [3]},
			{"kind": "agent", "agent": "a4", "final": "STATUS: DONE", "archived": True, "tasks": [4]},
			{"kind": "dashboard", "pid": 5},
			{"kind": "agent", "agent": "a5", "ended": True, "tasks": [5]},
		]))

	def test_split(self):
		"""Check: split."""
		running, finished = tp._agent_registry(str(self.procs), str(self.dir))
		self.assertEqual([e["agent"] for e in running], ["a1", "a3"])
		self.assertEqual([e["agent"] for e in finished], ["a2"])

	def test_missing_registry(self):
		"""Check: missing registry."""
		self.assertEqual(tp._agent_registry(str(self.dir / "none.json"), str(self.dir)), ([], []))

	def test_finished_nudge(self):
		"""Check: finished nudge."""
		running, finished = tp._agent_registry(str(self.procs), str(self.dir))
		titles = {2: {"title": "x", "open": True, "ledger_status": "open"}}
		self.assertEqual(tp._finished_lines(finished, running, titles, []),
		                 ["agent a2 finished; T2 still open: review its report, t-done or start the follow-up"])
		self.assertEqual(tp._finished_lines(finished, running, {2: dict(titles[2], open=False)}, []), [])
		self.assertEqual(len(tp._finished_lines(finished, running, titles, [{"task_id": 2, "state": "in_progress"}])), 1,
		                 "in_progress with only finished agents: nobody works on it, so it is nudged (it is not 'stalled')")
		for state in ("blocked", "done", "failed"):
			self.assertEqual(tp._finished_lines(finished, running, titles, [{"task_id": 2, "state": state}]), [])
		self.assertEqual(tp._finished_lines(finished, running + [{"agent": "b", "tasks": [2]}], titles, []), [])
		self.assertEqual(tp._finished_lines(finished, running, {}, []), [])


class Reconcile(unittest.TestCase):
	"""reconcile_owners: an in_progress task started by an agent goes back to idle when its linked agents all finished, also after
	the master wrote a status text (updated_by = master) in between."""
	def setUp(self):
		"""Build the fixture."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.dir = Path(tmp.name)
		self.conn = sqlite3.connect(self.dir / "p.db", isolation_level=None)
		self.addCleanup(self.conn.close)
		tp._init_db(self.conn)
		self.procs = self.dir / "procs.json"

	def state(self, tid):
		"""(state, updated_by) of task TID."""
		return self.conn.execute("SELECT state, updated_by FROM task_progress WHERE task_id=?", (tid,)).fetchone()

	def test_master_status_text_after_agent_start(self):
		"""Agent started T120, the master wrote a status text, the agent finished -> idle."""
		tp.upsert_task_progress(self.conn, 120, state="in_progress", actor="job-f", now=100)
		tp.upsert_task_progress(self.conn, 120, actor="master", note="fixed in clone", now=200)
		self.procs.write_text(json.dumps([{"kind": "agent", "agent": "job-f", "tasks": [120], "done": True}]))
		self.assertEqual(tp.reconcile_owners(self.conn, str(self.procs), str(self.dir), now=300), [120])
		self.assertEqual(self.state(120)[0], "idle")

	def test_master_started_task_kept(self):
		"""The master set in_progress itself after the agent finished: kept."""
		tp.upsert_task_progress(self.conn, 7, state="in_progress", actor="job-f", now=100)
		tp.upsert_task_progress(self.conn, 7, state="idle", actor="job-f", now=150)
		tp.upsert_task_progress(self.conn, 7, state="in_progress", actor="master", now=200)
		self.procs.write_text(json.dumps([{"kind": "agent", "agent": "job-f", "tasks": [7], "done": True}]))
		self.assertEqual(tp.reconcile_owners(self.conn, str(self.procs), str(self.dir), now=300), [])
		self.assertEqual(self.state(7)[0], "in_progress")

	def test_linked_agent_still_running_kept(self):
		"""Another linked agent still runs: kept."""
		tp.upsert_task_progress(self.conn, 8, state="in_progress", actor="job-f", now=100)
		tp.upsert_task_progress(self.conn, 8, actor="master", note="x", now=200)
		self.procs.write_text(json.dumps([{"kind": "agent", "agent": "job-f", "tasks": [8], "done": True},
		                                  {"kind": "agent", "agent": "job-g", "tasks": [8]}]))
		self.assertEqual(tp.reconcile_owners(self.conn, str(self.procs), str(self.dir), now=300), [])

	def test_corrupt_registry_entries(self):
		"""Non-dict entries and a non-list `tasks` field do not break the reconcile."""
		tp.upsert_task_progress(self.conn, 9, state="in_progress", actor="job-f", now=100)
		self.procs.write_text(json.dumps([1, "x", None, {"kind": "agent", "agent": "job-x", "tasks": 5},
		                                  {"kind": "agent", "agent": "job-f", "tasks": [9], "done": True}]))
		self.assertEqual(tp.reconcile_owners(self.conn, str(self.procs), str(self.dir), now=300), [9])


class Hooks(unittest.TestCase):
	"""on_prompt / on_stop through register(): blocking, gaps, finished nudge once, running agents reduce free slots."""
	def setUp(self):
		"""Build the fixture."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = Path(tmp.name)
		(self.root / "docs").mkdir()
		(self.root / "docs/open-tasks.md").write_text(
			"## Open\n" + "".join("### T%d | task\n- Status: open\n" % i for i in range(1, 9)))
		with contextlib.closing(sqlite3.connect(self.root / "task_progress.db", isolation_level=None)) as db:
			tp._init_db(db)
		self.api = Mock(project_dir=str(self.root), state_dir=str(self.root), state_path=lambda n: str(self.root / n))
		tp.register(self.api)
		self.prompt = self.api.on_prompt.call_args.args[0]
		self.stop = self.api.on_stop.call_args.args[0]
		P = SimpleNamespace(saved_settings=lambda *a: {}, context_limits=lambda *a: {"task_loop_enabled": True})
		self.owner = dict(pid=1, lstart="s", provider="claude", fence_token=1)
		self.master = SimpleNamespace(P=P, CONFIG={}, read_lock=lambda: self.owner, watchdog_lines=lambda: [])
		self.now = 1000000000.0

	def procs(self, entries):
		"""Write the agent registry."""
		(self.root / "procs.json").write_text(json.dumps(entries))

	def call(self, hook, *args):
		"""Run a hook with a verified master, open quota and a fake clock."""
		with patch.dict(sys.modules, {"__main__": self.master}), patch.object(tp, "_loop_owner", return_value=self.owner), \
		     patch.object(tp, "_loop_quota", return_value=True), patch.object(tp.time, "time", side_effect=lambda: self.now):
			return hook(*args)

	def test_prompt_every_time_stop_blocks_with_gap(self):
		"""Check: prompt every time stop blocks with gap."""
		self.procs([{"kind": "agent", "agent": "a%d" % i, "tasks": [i]} for i in (1, 2)])
		first = self.call(self.prompt, "hi", {})
		self.assertIn("6 pending, 2 agents running, 4 free slots: start T3, T4, T5, T6 now IN PARALLEL", first[0])
		self.assertEqual(self.call(self.prompt, "again", {}), first, "prompt hook repeats every prompt")
		stop = self.call(self.stop, {})
		self.assertTrue(stop and "start T3" in stop[0])
		self.now += 29
		self.assertIsNone(self.call(self.stop, {}), "same stop text within 30 s is not repeated")
		self.now += 2
		self.assertTrue(self.call(self.stop, {}), "repeated after stop_gap_seconds")

	def test_stop_gap_configurable(self):
		"""Check: stop gap configurable."""
		self.master.CONFIG = {"task_loop": {"stop_gap_seconds": 100}}
		self.assertTrue(self.call(self.stop, {}))
		self.now += 60
		self.assertIsNone(self.call(self.stop, {}))
		self.now += 50
		self.assertTrue(self.call(self.stop, {}))

	def test_all_slots_busy_does_not_block_stop(self):
		"""Check: all slots busy does not block stop."""
		self.master.CONFIG = {"task_loop": {"max_parallel": 2}}
		self.procs([{"kind": "agent", "agent": "a%d" % i, "tasks": [i]} for i in (1, 2)])
		self.assertIn("all 2 slots busy; next: T3, T4, T5", self.call(self.prompt, "hi", {})[0])
		self.assertIsNone(self.call(self.stop, {}))

	def test_no_pending_no_block(self):
		"""Check: no pending no block."""
		(self.root / "docs/open-tasks.md").write_text("## Open\n### T1 | t\n- Status: blocked\n")
		self.assertIsNone(self.call(self.stop, {}))
		self.assertIsNone(self.call(self.prompt, "hi", {}))

	def test_finished_agent_nudged_once(self):
		"""Check: finished agent nudged once."""
		(self.root / "docs/open-tasks.md").write_text("## Open\n### T2 | t\n- Status: blocked\n")
		(self.root / "st.md").write_text("STATUS: DONE\n")
		self.procs([{"kind": "agent", "agent": "job9", "status": "st.md", "tasks": [2]}])
		first = self.call(self.stop, {})
		self.assertEqual(first, ["agent job9 finished; T2 still open: review its report, t-done or start the follow-up"])
		self.now += 3600
		self.assertIsNone(self.call(self.stop, {}), "nudged once")
		self.assertIsNone(self.call(self.prompt, "hi", {}))

	def test_inbox_gap_default(self):
		"""Check: inbox gap default."""
		self.assertEqual(tp._loop_settings(self.master.CONFIG)["inbox_gap_seconds"], 120)
		self.assertEqual(tp._loop_settings(self.master.CONFIG)["interval_seconds"], 30)

	def ledger(self, *entries):
		"""Write docs/open-tasks.md with (id, ledger status) ENTRIES in the Open section."""
		(self.root / "docs/open-tasks.md").write_text(
			"## Open\n" + "".join("### T%d | task\n- Status: %s\n" % e for e in entries))

	def row(self, tid, state, updated_at, by="master"):
		"""Insert one progress row."""
		with contextlib.closing(sqlite3.connect(self.root / "task_progress.db", isolation_level=None)) as db:
			db.execute("INSERT OR REPLACE INTO task_progress(task_id,state,updated_at,updated_by,importance) VALUES(?,?,?,?,?)",
			           (tid, state, updated_at, by, "medium"))

	def status_file(self, name, text, age):
		"""Write a status file NAME (relative to the project) whose mtime is AGE seconds before the fake clock."""
		path = self.root / name
		path.write_text(text)
		os.utime(path, (self.now - age, self.now - age))
		return name

	def test_running_agent_with_fresh_status_file_is_not_stalled(self):
		"""A task whose progress row is old but whose linked RUNNING agent wrote its status file recently is not stalled."""
		self.ledger((119, "in progress"))
		self.row(119, "in_progress", self.now - 3600, by="job-a")
		self.procs([{"kind": "agent", "agent": "job-a", "status": self.status_file("a.md", "working\n", 180), "tasks": [119]}])
		self.assertIsNone(self.call(self.prompt, "hi", {}))
		self.status_file("a.md", "working\n", 1500)
		self.assertIn("task T119 stalled >20 min", "\n".join(self.call(self.prompt, "hi", {}) or []))

	def stale_agent(self, **extra):
		"""Register a running agent with a stale status file and an old progress row."""
		self.ledger((119, "in progress"))
		self.row(119, "in_progress", self.now - 3600, by="job-a")
		entry = {"kind": "agent", "agent": "job-a", "status": self.status_file("a.md", "working\n", 3000), "tasks": [119]}
		entry.update(extra)
		self.procs([entry])

	def test_stale_agent_alone_is_stalled(self):
		"""Baseline: every sign of life older than the threshold -> stalled."""
		self.stale_agent()
		self.assertIn("task T119 stalled", "\n".join(self.call(self.prompt, "hi", {}) or []))

	def test_fresh_transcript_or_output_file_is_not_stalled(self):
		"""A registered transcript or output file written recently counts as a sign of life."""
		for key in ("transcript", "output"):
			self.stale_agent(**{key: self.status_file(key + ".txt", "x", 60)})
			self.assertIsNone(self.call(self.prompt, "hi", {}), key)

	def test_fresh_work_dir_file_is_not_stalled(self):
		"""A recently written file in the agent work dir (registry cache, one level deep) counts as a sign of life."""
		work = self.root / "work"
		(work / "sub").mkdir(parents=True)
		for name in ("old.log", "sub/new.log"):
			(work / name).write_text("x")
			os.utime(work / name, (self.now - 3000, self.now - 3000))
		os.utime(work, (self.now - 3000, self.now - 3000))
		os.utime(work / "sub", (self.now - 3000, self.now - 3000))
		self.stale_agent(cache=str(work))
		self.assertIn("stalled", "\n".join(self.call(self.prompt, "hi", {}) or []))
		os.utime(work / "sub/new.log", (self.now - 30, self.now - 30))
		self.assertIsNone(self.call(self.prompt, "hi", {}))

	def test_work_dir_template_env(self):
		"""TASK_LOOP_WORK_DIR with {job} names the work dir when the registry entry has none; a missing dir is ignored."""
		work = self.root / "job-a"
		work.mkdir()
		self.stale_agent()
		with patch.dict(os.environ, {"TASK_LOOP_WORK_DIR": str(self.root / "{job}")}):
			os.utime(work, (self.now - 10, self.now - 10))
			self.assertIsNone(self.call(self.prompt, "hi", {}))
		with patch.dict(os.environ, {"TASK_LOOP_WORK_DIR": str(self.root / "nope-{job}")}):
			self.assertIn("stalled", "\n".join(self.call(self.prompt, "hi", {}) or []))

	def test_newest_mtime_bounded(self):
		"""The scan stops after the entry limit and returns None for a missing dir."""
		d = self.root / "many"
		d.mkdir()
		for i in range(10):
			(d / ("f%d" % i)).write_text("x")
		self.assertIsNotNone(tp._newest_mtime(str(d), limit=3))
		self.assertIsNone(tp._newest_mtime(str(self.root / "missing")))

	def test_linked_agents_all_finished_not_stalled_nudged_once(self):
		"""A task in progress (master wrote the last status) whose only linked agent finished is never "stalled": one finished nudge."""
		self.ledger((120, "fixed in clone, waiting for review"))
		self.row(120, "in_progress", self.now - 3600, by="master")
		self.procs([{"kind": "agent", "agent": "job-f", "status": self.status_file("f.md", "x\nSTATUS: DONE\n", 900),
		             "tasks": [120], "done": True, "ended": "2026-01-01 00:00:00"}])
		first = self.call(self.prompt, "hi", {})
		self.assertEqual(len(first), 2)
		self.assertTrue(first[0].startswith("task loop: T120: all agents done (job-f) -> close it: t-done 120"))
		self.assertEqual(first[1], "agent job-f finished; T120 still open: review its report, t-done or start the follow-up")
		self.now += 600
		second = self.call(self.prompt, "hi", {})
		self.assertEqual(len(second), 1, "the agent nudge once; the close reminder stays like a stalled line, never stalled itself")
		self.assertNotIn("stalled", second[0])

	def test_stop_chain_blocks_only_on_new_lines(self):
		"""stop_hook_active: block again only with a line not blocked yet in this chain (new inbox post); repeats never block."""
		posts = [{"from": "dashboard"}]
		self.master.read_inbox = lambda: (posts, 0)
		first = self.call(self.stop, {})
		self.assertTrue(any("inbox: 1 unread post(s) #1-#1" in l for l in first))
		self.assertIsNone(self.call(self.stop, {"stop_hook_active": True}), "nothing new: the chain ends")
		posts.append({"from": "task-loop"})
		self.now += 5
		self.assertEqual(self.call(self.stop, {"stop_hook_active": True}),
		                 ["inbox: 2 unread post(s) #1-#2 from dashboard, task-loop: read them (master.py inbox), act, then master.py ack 2"])
		self.now += 60
		self.assertIsNone(self.call(self.stop, {"stop_hook_active": True}), "a line of this chain never blocks twice, even after the gap")
		self.assertTrue(self.call(self.stop, {}), "a new chain (not active) blocks again after the gap")


if __name__ == "__main__":
	unittest.main()
