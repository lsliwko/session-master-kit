"""Task loop (task_progress plugin): parallel slot math, push line texts, stop blocking, gaps, finished-agent nudge, config."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(__file__).resolve().parents[2]
tp = tkit.load_path("task_progress_under_test", ROOT / "examples/plugins/task_progress.py")


def tasks(pending=(), stalled=()):
	"""A `_loop_tasks` style dict."""
	return {"pending": list(pending), "stalled": list(stalled)}


class Lines(unittest.TestCase):
	"""Line texts and slot math."""
	def test_unlimited_starts_more_than_six_tasks(self):
		"""Missing and zero limits offer every pending task, even with agents already running."""
		pending = tasks(range(1, 9))
		for opts in ({}, {"max_parallel": 0}):
			with self.subTest(opts=opts):
				(line,) = tp._loop_lines(pending, running=7, **opts)
				self.assertEqual(line, "Start T1, T2, T3, T4, T5, T6, T7, T8.")
				self.assertNotIn("free", line, "no limit: no free-slot count")

	def test_free_slots_name_all_runnable_up_to_slots(self):
		"""Check: free slots name all runnable up to slots."""
		line, waiting = tp._loop_lines(tasks([1, 2, 3, 4, 5]), running=2, max_parallel=6)
		self.assertEqual("Start T1, T2, T3, T4.", line)
		self.assertNotIn("T5", line)
		self.assertEqual(waiting, "Waiting: T5 — task_loop.max_parallel 6")

	def test_fewer_tasks_than_slots(self):
		"""Check: fewer tasks than slots."""
		(line,) = tp._loop_lines(tasks([7, 8]), running=0, max_parallel=6)
		self.assertEqual("Start T7, T8.", line)
		(one,) = tp._loop_lines(tasks([7]), running=1)
		self.assertEqual("Start T7.", one)

	def test_configured_limit_names_waiting_tasks(self):
		"""Every deferred task is named with the configured cap and the stop can continue."""
		(line,) = tp._loop_lines(tasks([3, 4, 5, 6, 9]), running=6, max_parallel=6)
		self.assertEqual(line, "Waiting: T3, T4, T5, T6, T9 — task_loop.max_parallel 6")
		self.assertNotIn("Start", line)
		self.assertFalse(tp._loop_blocking(line))
		(over,) = tp._loop_lines(tasks([3]), running=9, max_parallel=6)
		self.assertIn("Waiting: T3 — task_loop.max_parallel 6", over)

	def test_no_pending_no_line(self):
		"""Check: no pending no line."""
		self.assertEqual(tp._loop_lines(tasks(), running=0), [])

	def test_stalled_text_uses_threshold(self):
		"""Check: stalled text uses threshold."""
		self.assertEqual(tp.format_duration(-2.375), "-2.38 s")
		self.assertIn("T3 stalled >20 min", tp._loop_lines(tasks(stalled=[3]))[0])
		self.assertIn("T3 stalled >90.00 s", tp._loop_lines(tasks(stalled=[3]), stall_seconds=90)[0])
		self.assertIn("stalled >10 min", tp._loop_lines(tasks(stalled=[3]), stall_seconds=600)[0])

	def test_blocking_lines(self):
		"""Check: blocking lines."""
		for line in tp._loop_lines(tasks([1], [2]), running=1):
			self.assertTrue(tp._loop_blocking(line))


class Settings(unittest.TestCase):
	"""task_loop.* config with defaults."""
	def test_defaults(self):
		"""Check: defaults."""
		self.assertEqual(tp._loop_settings({}), {"max_parallel": 0, "stop_gap_seconds": 30, "inbox_gap_seconds": 120,
		                                         "interval_seconds": 30, "stall_seconds": 1200, "repeat_seconds": 1800,
		                                         "completion_quiet_seconds": 300, "completion_nudges": True,
		                                         "unhandled_answer_seconds": 600, "keep_awake": True,
		                                         "task_review_nudges": True, "task_review_seconds": 3600})
		self.assertEqual(tp._loop_settings(None)["max_parallel"], 0)

	def test_overrides_and_invalid(self):
		"""Check: overrides and invalid."""
		cfg = {"task_loop": {"max_parallel": 3, "stop_gap_seconds": 10, "stall_seconds": "x", "interval_seconds": -1,
		                     "inbox_gap_seconds": True}}
		got = tp._loop_settings(cfg)
		self.assertEqual((got["max_parallel"], got["stop_gap_seconds"]), (3, 10))
		self.assertEqual((got["stall_seconds"], got["interval_seconds"], got["inbox_gap_seconds"]), (1200, 30, 120))
		self.assertEqual(tp._loop_settings({"task_loop": {"max_parallel": 0}})["max_parallel"], 0)
		self.assertEqual(tp._loop_settings({"task_loop": {"task_review_seconds": -1}})["task_review_seconds"], 3600)
		got = tp._loop_settings({"task_loop": {"task_review_nudges": False, "task_review_seconds": 7200}})
		self.assertEqual((got["task_review_nudges"], got["task_review_seconds"]), (False, 7200))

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
		self.assertEqual(lines, ["T1 done/failed but open: t-done, or t-est --state idle.",
		                         "T2 done/failed but open: t-done, or t-est --state idle."])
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
		"""Only the selected ledger supplies titles, even with a conflicting view."""
		with tempfile.TemporaryDirectory() as d:
			master = tkit.load("master")
			default, moved = Path(d) / "ledger.jsonl", Path(d) / "other.jsonl"
			tasks = Path(d) / "tasks.md"
			tasks.write_text("## Open\n### T9 | ignored\n- Status: open\n")
			lf.append(default, dict(kind="t", id=1, event="add", title="default"))
			lf.append(moved, dict(kind="t", id=2, event="add", title="moved"),
			          dict(kind="t", id=3, event="add", title="old"), dict(kind="t", id=3, event="done", text="ok"))
			with patch.dict(os.environ, MASTER_TASKS_FILE=str(tasks), MASTER_LEDGER_FILE=str(moved)):
				titles = tp._load_ledger_titles(d, master)
				self.assertEqual(sorted(titles), [2, 3])
				self.assertFalse(titles[3]["open"])
				os.environ["MASTER_LEDGER_FILE"] = str(default)
				self.assertEqual(list(tp._load_ledger_titles(d, master)), [1])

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
			{"kind": "agent", "agent": "a1", "worker_pid": 41, "worker_lstart": "one", "tasks": [1]},
			{"kind": "agent", "agent": "a2", "status": "st/a2.md", "tasks": [2]},
			{"kind": "agent", "agent": "a3", "worker_pid": 43, "worker_lstart": "three", "status": "st/a3.md", "tasks": [3]},
			{"kind": "agent", "agent": "a4", "final": "STATUS: DONE", "archived": True, "tasks": [4]},
			{"kind": "dashboard", "pid": 5},
			{"kind": "agent", "agent": "a5", "ended": True, "tasks": [5]},
		]))

	def test_split(self):
		"""Check: split."""
		tp._pc()
		with patch("smk.session.identity.identity_state", return_value="alive"):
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
		                 ["a2 finished, T2 open: review, t-done or follow up."])
		self.assertEqual(tp._finished_lines(finished, running, {2: dict(titles[2], open=False)}, []), [])
		self.assertEqual(len(tp._finished_lines(finished, running, titles, [{"task_id": 2, "state": "in_progress"}])), 1,
		                 "in_progress with only finished agents: nobody works on it, so it is nudged (it is not 'stalled')")
		for state in ("blocked", "review", "done", "failed"):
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
		self.book = lf.Progress(self, self.dir, tp, (7, 8, 9, 120))
		self.procs = self.dir / "procs.json"

	def state(self, tid):
		"""(state, updated_by) of task TID."""
		row = self.book.row(tid)
		return row["state"], row["updated_by"]

	def test_master_status_text_after_agent_start(self):
		"""Agent started T120, the master wrote a status text, the agent finished -> review."""
		self.book.update(120, state="in_progress", actor="job-f", origin="agent", owner_run="run", now=100)
		self.book.update(120, actor="master", note="fixed in clone", now=200)
		self.procs.write_text(json.dumps([{"kind": "agent", "agent": "job-f", "run_id": "run", "tasks": [120], "done": True}]))
		self.assertEqual(tp.reconcile_owners(str(self.procs), str(self.dir), now=300), [120])
		self.assertEqual(self.state(120)[0], "review")

	def test_master_started_task_kept(self):
		"""The master set in_progress itself after the agent finished: kept."""
		self.book.update(7, state="in_progress", actor="job-f", now=100)
		self.book.update(7, state="idle", actor="job-f", now=150)
		self.book.update(7, state="in_progress", actor="master", now=200)
		self.procs.write_text(json.dumps([{"kind": "agent", "agent": "job-f", "tasks": [7], "done": True}]))
		self.assertEqual(tp.reconcile_owners(str(self.procs), str(self.dir), now=300), [])
		self.assertEqual(self.state(7)[0], "in_progress")

	def test_linked_agent_still_running_kept(self):
		"""Another linked agent still runs: kept."""
		self.book.update(8, state="in_progress", actor="job-f", origin="agent", owner_run="run", now=100)
		self.book.update(8, actor="master", note="x", now=200)
		self.procs.write_text(json.dumps([{"kind": "agent", "agent": "job-f", "run_id": "run", "tasks": [8], "done": True},
		                                  {"kind": "agent", "agent": "job-g", "tasks": [8]}]))
		self.assertEqual(tp.reconcile_owners(str(self.procs), str(self.dir), now=300), [])

	def test_corrupt_registry_entries(self):
		"""An invalid registry and a name without a run ID cannot prove ownership."""
		self.book.update(9, state="in_progress", actor="job-f", now=100)
		self.procs.write_text(json.dumps([1, "x", None, {"kind": "agent", "agent": "job-x", "tasks": 5},
		                                  {"kind": "agent", "agent": "job-f", "tasks": [9], "done": True}]))
		self.assertEqual(tp.reconcile_owners(str(self.procs), str(self.dir), now=300), [])


class Hooks(unittest.TestCase):
	"""on_prompt / on_stop through register(): blocking, gaps, finished nudge once, running agents reduce free slots."""
	def setUp(self):
		"""Build the fixture."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = Path(tmp.name)
		(self.root / "docs").mkdir()
		self.blocks(
			"## Open\n" + "".join("### T%d | task\n- Status: open\n" % i for i in range(1, 9)))
		self.book = lf.Progress(self, self.root, tp, (120,))
		self.api = Mock(project_dir=str(self.root), state_dir=str(self.root), state_path=lambda n: str(self.root / n))
		tp.register(self.api)
		self.prompt = self.api.on_prompt.call_args.args[0]
		self.stop = self.api.on_stop.call_args.args[0]
		P = SimpleNamespace(saved_settings=lambda *a: {}, context_limits=lambda *a: {"task_loop_enabled": True})
		self.owner = dict(pid=1, lstart="s", provider="claude", fence_token=1)
		ledger = tkit.load("master")._submod("ledger")
		self.master = SimpleNamespace(t_load=lambda: ("", self.opened, []), t_num=ledger.t_num, q_field=ledger.q_field,
		                              P=P, owner_state=lambda row: "alive", CONFIG={}, read_lock=lambda: self.owner, watchdog_lines=lambda: [])
		self.now = 1000000000.0

	def procs(self, entries):
		"""Write the agent registry."""
		for n, entry in enumerate(entries):
			if entry.get("agent") in ("a1", "a2", "job-a", "new-job"):
				entry.update(worker_pid=100 + n, worker_lstart="fixture")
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
		self.assertEqual("Start T3, T4, T5, T6, T7, T8.", first[0])
		self.assertEqual(self.call(self.prompt, "again", {}), first, "prompt hook repeats every prompt")
		stop = self.call(self.stop, {})
		self.assertTrue(stop and "Start T3" in stop[0])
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

	def test_configured_limit_does_not_block_stop(self):
		"""A start deferred by the configured cap does not block Stop."""
		self.master.CONFIG = {"task_loop": {"max_parallel": 2}}
		self.procs([{"kind": "agent", "agent": "a%d" % i, "tasks": [i]} for i in (1, 2)])
		self.assertIn("Waiting: T3, T4, T5, T6, T7, T8 — task_loop.max_parallel 2", self.call(self.prompt, "hi", {})[0])
		self.assertIsNone(self.call(self.stop, {}))

	def test_prompt_starts_independent_tasks_and_names_shared_files(self):
		"""File conflicts are reported and explicit dependency waits are silent."""
		self.blocks(
			"## Open\n### T1 | lock clash\n- Task: Files: ./shared.py\n- Status: open\n"
			"### T2 | ready\n- Task: edit a file\n  Files: next.py\n- Status: open\n"
			"### T3 | batch clash\n- Task: Files: next.py\n- Status: open\n"
			"### T4 | own copy\n- Status: open\n"
			"### T5 | explicit wait\n- Status: BLOCKED: waits for T2: both edit settings.py\n"
			"### T6 | running\n- Task: Files: third.py\n- Status: open\n"
			"### T7 | registry clash\n- Task: Files: third.py\n- Status: open\n")
		self.procs([{"kind": "agent", "agent": "new-job", "tasks": [6]}])
		self.master.read_file_locks = lambda **kw: {"shared.py": {"owner": "running-job", "pid": 11}}
		self.master.owner_state = lambda lock: "alive"
		lines = self.call(self.prompt, "hi", {})
		self.assertEqual("Start T2, T4.", lines[0])
		self.assertEqual(lines[1:], ["Waiting: T1 — file conflict on shared.py held by running-job",
		                            "Waiting: T3 — file conflict on next.py also needed by T2",
		                            "Waiting: T7 — file conflict on third.py held by new-job"])
		self.master.owner_state = lambda lock: "dead"
		self.assertIn("Start T1, T2, T4", self.call(self.prompt, "hi", {})[0])

	def test_prompt_names_load_and_quota(self):
		"""Resource checks name the waiting task and leave the stop hook unblocked."""
		self.blocks("## Open\n### T1 | pending\n- Status: open\n")
		self.master.load_1min = lambda: 18
		self.master.load_limit_reason = lambda value: f"1-minute load {value:g} > 12"
		self.assertEqual(self.call(self.prompt, "hi", {}), ["Waiting: T1 — 1-minute load 18 > 12"])
		self.assertIsNone(self.call(self.stop, {}))
		self.master.load_limit_reason = lambda value: ""
		with patch.object(tp, "_loop_quota", return_value=False):
			reason, lines = tp._loop_snapshot(self.api, self.master, self.owner)
		self.assertEqual((reason, lines), ("quota low or unconfirmed", ["Waiting: T1 — quota low or unconfirmed"]))
		self.master.watchdog_lines = lambda: ["WATCHDOG: agent worker: active process tree running >45m"]
		with patch.object(tp, "_loop_quota", return_value=False):
			_, lines = tp._loop_snapshot(self.api, self.master, self.owner)
		self.assertIn("WATCHDOG: agent worker: active process tree running >45m", lines)

	def test_no_pending_no_block(self):
		"""Check: no pending no block."""
		self.blocks("## Open\n### T1 | t\n- Status: blocked\n")
		self.assertIsNone(self.call(self.stop, {}))
		self.assertIsNone(self.call(self.prompt, "hi", {}))

	def test_finished_agent_nudged_once(self):
		"""Check: finished agent nudged once."""
		self.blocks("## Open\n### T2 | t\n- Status: blocked\n")
		(self.root / "st.md").write_text("STATUS: DONE\n")
		self.procs([{"kind": "agent", "agent": "job9", "status": "st.md", "tasks": [2]}])
		first = self.call(self.stop, {})
		self.assertEqual(first, ["job9 finished, T2 open: review, t-done or follow up."])
		self.now += 3600
		self.assertIsNone(self.call(self.stop, {}), "nudged once")
		self.assertIsNone(self.call(self.prompt, "hi", {}))

	def test_inbox_gap_default(self):
		"""Check: inbox gap default."""
		self.assertEqual(tp._loop_settings(self.master.CONFIG)["inbox_gap_seconds"], 120)
		self.assertEqual(tp._loop_settings(self.master.CONFIG)["interval_seconds"], 30)

	def blocks(self, text):
		"""Supply the open task blocks returned by the host ledger reader."""
		self.opened = ["### " + block for block in text.split("### ")[1:]]

	def ledger(self, *entries):
		"""Supply (id, ledger status) entries to the host."""
		self.blocks(
			"## Open\n" + "".join("### T%d | task\n- Status: %s\n" % e for e in entries))

	def row(self, tid, state, updated_at, by="master"):
		"""Insert one progress row."""
		self.book.seed([(tid, state, updated_at, "medium")])
		self.book.update(tid, actor=by, now=updated_at)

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
		self.assertIn("T119 stalled >20 min", "\n".join(self.call(self.prompt, "hi", {}) or []))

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
		self.assertIn("T119 stalled", "\n".join(self.call(self.prompt, "hi", {}) or []))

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
		self.assertEqual(first[0], "T120: agents done (job-f): close or next step.")
		self.assertEqual(first[1], "job-f finished, T120 open: review, t-done or follow up.")
		self.now += 600
		second = self.call(self.prompt, "hi", {})
		self.assertEqual(len(second), 1, "the agent nudge once; the close reminder stays like a stalled line, never stalled itself")
		self.assertNotIn("stalled", second[0])

	def test_clean_worker_review_is_informational(self):
		"""Show the report at the next prompt without a Stop block or finished-agent nudge."""
		self.ledger((120, "in progress"))
		report = "DONE: finished\nCHECKS: passed\nJUDGEMENT CALLS: none\nRULES: read\nQUESTIONS: None.\nCOST: 0\nSTATUS: DONE\n"
		self.procs([dict(kind="agent", agent="job-f", tasks=[120], run_id="run-f",
		                 status=self.status_file("f.md", report, 10), worker_exit=self.now, worker_rc=0)])
		self.book.update(120, state="in_progress", actor="job-f", origin="agent", owner_run="run-f", now=self.now - 100)
		self.assertIsNone(self.call(self.stop, {}))
		lines = self.call(self.prompt, "hi", {})
		self.assertEqual(len(lines), 1)
		self.assertTrue(lines[0].startswith(tp.REVIEW_PREFIX + "T120"))
		self.assertIn(report.rsplit("STATUS:", 1)[0].strip(), lines[0])
		self.assertIsNone(self.call(self.prompt, "hi", {}))

	def test_worker_questions_and_failures_still_nudge(self):
		"""An exit failure, a blocker or an actual question still needs the master."""
		self.ledger((120, "in progress"))
		self.book.update(120, state="in_progress", actor="job-f", origin="agent", owner_run="run-f", now=self.now - 100)
		for rc, report in ((0, "QUESTIONS: Which option?\nSTATUS: DONE"), (1, "QUESTIONS: none\nSTATUS: DONE"),
		                                  (0, "QUESTIONS: none\nSTATUS: BLOCKED"), (0, "QUESTIONS: none\nSTATUS: FAILED"),
		                                  (0, "QUESTIONS:\n- Which option?\nCOST: 0\nSTATUS: DONE"), (0, "STATUS: DONE\nMore work")):
			with self.subTest(report=report, rc=rc):
				self.procs([dict(kind="agent", agent="job-f", tasks=[120], run_id="run-f", worker_exit=self.now, worker_rc=rc,
				                 status=self.status_file("f.md", report + "\n", 10))])
				with patch.dict(sys.modules, {"__main__": self.master}), patch.object(tp, "_loop_quota", return_value=True):
					_, lines = tp._loop_snapshot(self.api, self.master, self.owner, now=self.now)
				self.assertFalse(any(line.startswith(tp.REVIEW_PREFIX) for line in lines))
				self.assertTrue(any("job-f finished, T120 open" in line for line in lines), lines)

	def test_a_blocked_stop_takes_the_held_inbox_line_with_it(self):
		"""A stop that is blocked anyway does not wait for the wake window of the inbox line."""
		self.master.read_inbox = lambda: ([{"inbox_id": 1, "from": "agent", "text": "x"}], 0)
		with patch("smk.session.batching.stop_due", return_value=False):
			lines = self.call(self.stop, {})
		self.assertTrue(any("Start T" in l for l in lines) and any(l.startswith("inbox:") for l in lines), lines)

	def test_no_state_post_for_a_task_whose_agent_just_ended(self):
		"""A loop round holds back the lines that only repeat the state of a task with a recent agent."""
		def nested(fn, name, seen):
			for cell in getattr(fn, "__closure__", None) or ():
				inner = cell.cell_contents
				if callable(inner) and id(inner) not in seen and hasattr(inner, "__code__"):
					seen.add(id(inner))
					if inner.__name__ == name:
						return inner
					found = nested(inner, name, seen)
					if found:
						return found
		hooks = [a for c in self.api.mock_calls for a in c.args if hasattr(a, "__closure__")]
		tick = next(filter(None, (nested(f, "_loop_tick", set()) for f in hooks)))
		inbox = self.root / "inbox.jsonl"
		self.master.INBOX, self.master.GUARD = str(inbox), str(self.root / "guard")
		self.master.lock_ex = lambda f: None
		for recent, posted in (({5}, False), (set(), True)):
			with self.subTest(recent=recent), patch.object(tp, "_loop_snapshot", return_value=(None, ["T5: agents done (a1): close or next step."])), \
			     patch("smk.session.batching.recent_tasks", return_value=recent):
				self.call(tick, self.master, self.owner, None, None, lambda name: None)
				self.assertEqual(inbox.exists() and "agents done" in inbox.read_text(), posted)

	def test_a_restarted_loop_names_only_tasks_no_earlier_post_named(self):
		"""A loop killed between a post and its record: a task that arrived meanwhile is named alone."""
		def nested(fn, name, seen):
			for cell in getattr(fn, "__closure__", None) or ():
				inner = cell.cell_contents
				if callable(inner) and id(inner) not in seen and hasattr(inner, "__code__"):
					seen.add(id(inner))
					if inner.__name__ == name:
						return inner
					found = nested(inner, name, seen)
					if found:
						return found
		hooks = [a for c in self.api.mock_calls for a in c.args if hasattr(a, "__closure__")]
		tick = next(filter(None, (nested(f, "_loop_tick", set()) for f in hooks)))
		inbox = self.root / "inbox.jsonl"
		self.master.INBOX, self.master.GUARD = str(inbox), str(self.root / "guard")
		self.master.lock_ex = lambda f: None
		stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.now))
		self.master.read_inbox = lambda **kw: ([{"from": "task-loop", "text": tp.START_PREFIX + "T5 now.", "ts": stamp}], 0)
		with patch.object(tp, "_loop_snapshot", return_value=(None, [tp.START_PREFIX + "T5, T6 now."])), \
		     patch("smk.session.batching.recent_tasks", return_value=set()):
			self.call(tick, self.master, self.owner, None, None, lambda name: None)
		sent = [json.loads(row)["text"] for row in inbox.read_text().splitlines()]
		self.assertEqual(sent, [tp.START_PREFIX + "T6 now."])

	def test_stop_chain_blocks_only_on_new_lines(self):
		"""stop_hook_active: block again only with a line not blocked yet in this chain (new inbox post); repeats never block."""
		posts = [{"from": "dashboard"}]
		self.master.read_inbox = lambda: (posts, 0)
		first = self.call(self.stop, {})
		self.assertTrue(any("inbox: 1 unread (#1, " in l for l in first))
		self.assertIsNone(self.call(self.stop, {"stop_hook_active": True}), "nothing new: the chain ends")
		posts.append({"from": "task-loop"})
		self.now += 5
		self.assertEqual(self.call(self.stop, {"stop_hook_active": True}),
		                 ["inbox: 2 unread (#1..#2, dashboard, task-loop): master.py inbox, act, then master.py ack 2."])
		self.now += 60
		self.assertIsNone(self.call(self.stop, {"stop_hook_active": True}), "a line of this chain never blocks twice, even after the gap")
		self.assertTrue(self.call(self.stop, {}), "a new chain (not active) blocks again after the gap")


if __name__ == "__main__":
	unittest.main()
