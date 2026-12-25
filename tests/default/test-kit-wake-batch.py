#!/usr/bin/env python3
"""Collected wake-ups: posts and ended agents wait one window (task_loop.wake_batch_seconds); urgent ones do not. Fake clock.
Usage: python3 test-kit-wake-batch.py [KIT_PROJECT_ROOT]"""
import contextlib
import io
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
TMP = tempfile.TemporaryDirectory(prefix="kitwake-")
PROJ, STATE = Path(TMP.name, "proj"), Path(TMP.name, "state")
(PROJ / ".claude").mkdir(parents=True)
STATE.mkdir()
tkit.copy_kit(str(PROJ / "session-master-kit"), str(ROOT / "session-master-kit"), skip=("__pycache__", ".DS_Store", "plugins"))
os.environ.update(tkit.fixture_env(TMP.name, SESSION_MASTER_DIR=str(STATE), SESSION_MASTER_PROJECT_DIR=str(PROJ),
	CLAUDE_PROJECT_DIR=str(PROJ), CLAUDE_MASTER_DIR=str(STATE), CLAUDE_SESSION_PID=str(os.getpid()), SESSION_MASTER_PROVIDER="claude",
	SESSION_MASTER_SERVER="off", MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", MASTER_NO_INBOX_HINT="1"))
sys.path.insert(0, str(PROJ / "session-master-kit"))
import master  # noqa: E402,F401
import agent_run  # noqa: E402
from smk.session import batching, home, inbox, master_lock, processes, running  # noqa: E402

tp = tkit.load_path("task_progress_wake", ROOT / "examples/plugins/task_progress.py")
BASE = 1_800_000_000.0


def stamp(t):
	return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))


class Clock:
	"""Wall and monotonic time that only `sleep` moves; `at` runs actions on the way."""
	def __init__(self):
		self.wall, self.mono, self.plan = BASE, 100.0, []

	def sleep(self, seconds):
		self.wall += max(seconds, 0.001)
		self.mono += max(seconds, 0.001)
		for item in [p for p in self.plan if p[0] <= self.mono - 100.0]:
			self.plan.remove(item)
			item[1]()

	def at(self, seconds, action):
		self.plan.append((seconds, action))

	@property
	def passed(self):
		return self.mono - 100.0


class Case(unittest.TestCase):
	def setUp(self):
		for f in STATE.iterdir():
			if f.is_file():
				f.unlink()
		self.clock = Clock()
		self.lock = {"name": "boss", "pid": os.getpid(), "fence_token": 7, "lstart": "x"}
		home.CONFIG.pop("task_loop", None)
		for p in (patch.object(time, "time", lambda: self.clock.wall), patch.object(time, "monotonic", lambda: self.clock.mono),
		          patch.object(time, "sleep", self.clock.sleep), patch.object(home.P, "session_activity", lambda *a: "idle"),
		          patch.object(master_lock, "read_lock", lambda: dict(self.lock)),
		          patch.object(master_lock, "live_lock", lambda **kw: dict(self.lock)),
		          patch.object(agent_run, "M", master, create=True),
		          patch.object(processes, "alive", lambda pid: True), patch.object(master_lock, "master_blocks", lambda *a, **kw: None),
		          patch.object(batching.PC, "pid_alive", lambda pid: True), patch.object(batching.PC, "pid_zombie", lambda pid: False),
		          patch.object(processes, "session_pid", lambda: os.getpid())):
			p.start()
			self.addCleanup(p.stop)

	def post(self, sender="agent-x", text="note", ago=0, **extra):
		entry = dict({"ts": stamp(self.clock.wall - ago), "from": sender, "pid": 1, "text": text}, **extra)
		from smk.base import platform_compat as PC
		PC.state_files().append_jsonl(master_lock.INBOX, [entry], ensure_ascii=False)

	def wait(self, hours=2.0, other_after=None):
		out = io.StringIO()
		with contextlib.redirect_stdout(out):
			rc = inbox.wait_for_posts(os.getpid(), "claude", hours, other_after, 5.0)
		return rc, out.getvalue()


class Window(Case):
	def test_setting(self):
		self.assertEqual(batching.window({}), 300)
		self.assertEqual(batching.window({"task_loop": {"wake_batch_seconds": 0}}), 0)
		for bad in (-1, "60", True, float("nan")):
			self.assertEqual(batching.window({"task_loop": {"wake_batch_seconds": bad}}), 300, bad)

	def test_posts_wait_from_the_first_and_come_together(self):
		self.post(text="first")
		self.clock.at(100, lambda: self.post(text="second"))
		self.clock.at(170, lambda: self.post(text="third"))
		rc, out = self.wait()
		self.assertEqual(rc, 0)
		self.assertTrue(300 <= self.clock.passed <= 310, self.clock.passed)
		for text in ("first", "second", "third"):
			self.assertIn(text, out)

	def test_off_keeps_the_old_delay(self):
		home.CONFIG["task_loop"] = {"wake_batch_seconds": 0}
		self.post()
		self.wait()
		self.assertTrue(600 <= self.clock.passed <= 610, self.clock.passed)

	def test_urgent_posts_take_the_waiting_ones(self):
		for sender, text, extra in (("dashboard", "Answer for Q1: a", {}), ("agent-y", "STOP all agents", {}),
		                            ("services", "server restart failed", {}), ("task-loop", "allowance at 96 %", {}),
		                            ("agent-y", "disk below 25 GB", {}), ("task-loop", "answered", {"answer_id": "Q2"})):
			with self.subTest(text=text):
				self.setUp()
				self.post(text="held one")
				self.clock.at(10, lambda: self.post(sender, text, **extra))
				rc, out = self.wait()
				self.assertLess(self.clock.passed, 20)
				self.assertIn("held one", out)
				self.assertIn(text, out)

	def test_ordinary_words_are_not_urgent(self):
		for text in ("STATUS: STOPPED", "T1: agents done (a): close or next step.", "moved files to disk"):
			self.assertFalse(batching.urgent({"from": "agent", "text": text}), text)

	def test_the_time_limit_delivers_a_held_post(self):
		self.post()
		rc, out = self.wait(hours=60 / 3600)
		self.assertEqual(rc, 0)
		self.assertIn("note", out)
		self.assertTrue(60 <= self.clock.passed <= 70, self.clock.passed)

	def test_off_counts_from_first_sight(self):
		home.CONFIG["task_loop"] = {"wake_batch_seconds": 0}
		self.post(ago=1000)
		self.wait()
		self.assertTrue(600 <= self.clock.passed <= 610, self.clock.passed)

	def test_delivered_urgent_post_does_not_come_again_at_once(self):
		for sender, text in (("agent-y", "STOP"), ("services", "restart failed"), ("agent-y", "allowance report")):
			self.setUp()
			self.post(sender, text)
			self.assertEqual(self.wait()[0], 0)
			start = self.clock.passed
			self.assertEqual(self.wait()[0], 0)
			self.assertTrue(600 <= self.clock.passed - start <= 610, (text, self.clock.passed - start))

	def test_ended_waiter_loses_nothing(self):
		self.post()

		def kill():
			raise KeyboardInterrupt
		self.clock.at(50, kill)
		with self.assertRaises(KeyboardInterrupt):
			self.wait()
		self.assertEqual(inbox.read_inbox()[1], 0)
		self.assertEqual(batching.delivered(7)[1], {})
		self.assertFalse(batching.waiter_live(os.getpid()))
		rc, out = self.wait()
		self.assertIn("note", out)
		self.assertLess(self.clock.passed, 310, "counted from the post, not from the second waiter")
		self.assertEqual(inbox.read_inbox()[1], 0, "delivery is not reading")

	def test_other_waiter_delivery_is_not_repeated(self):
		self.post()
		self.clock.at(20, lambda: batching.mark_delivered(7, [1]))
		rc, out = self.wait(hours=400 / 3600)
		self.assertEqual(rc, 3, out)

	def test_unacked_post_comes_again_later_not_at_once(self):
		self.post(ago=1000)
		self.assertEqual(self.wait()[0], 0)
		start = self.clock.passed
		self.assertEqual(self.wait()[0], 0)
		self.assertTrue(600 <= self.clock.passed - start <= 610, self.clock.passed - start)

	def test_clock_jumps(self):
		self.post(ago=-3600)	# written "in the future": the clock was set back
		self.assertEqual(self.wait()[0], 0)
		self.assertTrue(300 <= self.clock.passed <= 310, self.clock.passed)

	def test_new_master_gets_the_posts(self):
		self.post(ago=500)
		batching.mark_delivered(6, [1])	# the master before
		self.wait()
		self.assertLess(self.clock.passed, 10)

	def test_counts(self):
		self.post(ago=500)
		self.wait()
		hours = batching._load("wake-hours.json")
		self.assertEqual([(r["wakes"], r["nothing"]) for r in hours.values()], [(1, 0)])
		inbox.ack(1)
		self.wait(hours=10 / 3600)
		rows = batching._load("wake-hours.json").values()
		self.assertEqual((sum(r["wakes"] for r in rows), sum(r["nothing"] for r in rows)), (2, 1))


class Stop(Case):
	def setUp(self):
		super().setUp()
		self.owner = self.lock

	def due(self, *posts):
		return batching.stop_due(list(enumerate(posts, 1)), self.owner)

	def test_held_only_while_a_waiter_runs(self):
		fresh = {"ts": stamp(self.clock.wall), "from": "a", "text": "x"}
		self.assertTrue(self.due(fresh), "nobody else would deliver it")
		batching.beat(os.getpid(), 5.0)
		self.assertFalse(self.due(fresh))
		self.assertTrue(self.due(dict(fresh, ts=stamp(self.clock.wall - 320))), "window over")
		self.assertTrue(self.due(fresh, {"ts": stamp(self.clock.wall), "from": "dashboard", "text": "go"}))
		self.clock.wall += 600	# the waiter stopped beating
		self.assertTrue(self.due(dict(fresh, ts=stamp(self.clock.wall))))


class Guards(Case):
	def test_waiter_must_be_this_sessions_and_alive(self):
		batching.beat(os.getpid(), 5.0)
		self.assertTrue(batching.waiter_live(os.getpid()))
		self.assertFalse(batching.waiter_live(os.getpid() + 1))
		with patch.object(batching.PC, "pid_zombie", lambda pid: True):
			self.assertFalse(batching.waiter_live(os.getpid()))

	def test_another_waiters_delivery_never_comes_from_this_one(self):
		self.post()
		self.clock.at(20, lambda: batching.mark_delivered(7, [1]))
		self.assertEqual(self.wait(hours=700 / 3600)[0], 3)

	def test_session_busy_again_before_printing(self):
		self.post(ago=500)
		states = ["idle", "busy"]
		with patch.object(home.P, "session_activity", lambda *a: states.pop(0) if states else "busy"):
			self.assertEqual(self.wait(hours=20 / 3600), (3, "nothing new; start inbox-wait again\n"))

	def test_only_the_master_marks_a_delivery(self):
		self.post(ago=500)
		self.lock["pid"] = os.getpid() + 1
		self.assertEqual(self.wait()[0], 0)
		self.assertEqual(batching.delivered(7)[1], {})

	def test_only_task_loop_posts_of_one_project_are_merged(self):
		line = "T5: agents done (a1): close or next step."
		other = "a1 finished, T5 open: review, t-done or follow up."
		self.assertEqual(batching.merge_state_posts([(1, {"from": "agent", "text": line}), (2, {"from": "agent", "text": other})]), {})
		self.assertEqual(batching.merge_state_posts([(1, {"from": "task-loop", "text": line}),
		                                             (2, {"from": "task-loop", "text": other, "project_id": "p2"})]), {})


class LauncherBase(Case):
	def hold(self, job, rc=0):
		start, out = self.clock.passed, io.StringIO()
		with contextlib.redirect_stdout(out):
			batching.hold_end(job, rc)
		return self.clock.passed - start, out.getvalue()

	def join(self, job):
		def change(data):
			data["jobs"].append(job)
		batching._update("wake-batch.json", change)


class SharedWindow(LauncherBase):
	"""Who opens, joins and ends the common window."""
	def test_only_the_plain_waiter_of_the_master_opens_a_window(self):
		for other_after, pid in ((100.0, os.getpid()), (None, os.getpid() + 1)):
			self.setUp()
			self.lock["pid"] = pid
			self.post()
			self.assertEqual(self.wait(other_after=other_after)[0], 0)
			self.assertEqual(window_data(), {}, (other_after, pid))

	def test_a_window_that_a_post_opened_is_one_wake_up(self):
		batching.posts_window(7, self.clock.wall - 200)
		self.hold("jobA")
		self.assertNotIn("agent-end", str(batching._load("wake-hours.json")))

	def test_the_waiter_sleeps_to_the_end_of_the_window(self):
		self.post(ago=298)
		self.assertEqual(self.wait()[0], 0)
		self.assertLess(self.clock.passed, 3)

	def test_posts_and_old_windows(self):
		"""(window, time of the post) -> (a new window, released)."""
		now = self.clock.wall
		for data, since, want in ((dict(open=True, first=now + 100), now, (True, False)),
		                          (dict(open=False, first=now - 100, closed=now - 10), now - 5, (True, False)),
		                          (dict(open=False, first=now - 100, closed=now - 10), now - 50, (False, True))):
			batching._update("wake-batch.json", lambda d: (d.clear(), d.update(data, fence=7, batch="old", jobs=["x"])))
			released = batching.posts_window(7, since)[1]
			self.assertEqual((window_data()["batch"] != "old", released), want, data)


class Launcher(LauncherBase):
	def test_holds_one_window_and_names_the_others(self):
		self.clock.at(60, lambda: self.join("jobB"))
		seconds, out = self.hold("jobA")
		self.assertTrue(298 <= seconds <= 303, seconds)
		self.assertIn("also ended in this window: jobB", out)

	def test_later_end_does_not_extend(self):
		self.hold("jobA")
		batching._update("wake-batch.json", lambda d: d.update(first=self.clock.wall - 270, open=True))
		seconds = self.hold("jobB")[0]
		self.assertTrue(28 <= seconds <= 33, seconds)

	def test_a_new_master_ends_the_hold(self):
		self.clock.at(30, lambda: self.lock.update(fence_token=8))
		self.assertLess(self.hold("jobA")[0], 40)

	def test_the_window_of_another_master_is_not_joined(self):
		batching._update("wake-batch.json", lambda d: d.update(first=self.clock.wall - 150, open=True, fence=6, jobs=[]))
		self.assertGreater(self.hold("jobA")[0], 290)

	def test_a_window_from_the_future_is_not_joined(self):
		batching._update("wake-batch.json", lambda d: d.update(first=self.clock.wall + 5000, open=True, fence=7, batch="old", jobs=["x"]))
		self.hold("jobA")
		self.assertEqual(batching._load("wake-batch.json")["jobs"], ["jobA"])

	def test_clock_set_back_never_extends(self):
		batching._update("wake-batch.json", lambda d: d.update(first=self.clock.wall + 5000, open=True, fence=7, jobs=[]))
		self.assertLessEqual(self.hold("jobA")[0], 303)
		self.clock.at(self.clock.passed + 10, lambda: setattr(self.clock, "wall", self.clock.wall - 9000))
		self.assertLessEqual(self.hold("jobB")[0], 303)

	def test_failure_is_not_held_and_releases(self):
		self.assertEqual(self.hold("bad", 1)[0], 0)
		self.clock.at(20, lambda: batching.hold_end("bad", 1))
		self.assertLess(self.hold("jobA")[0], 25)

	def test_urgent_post_releases(self):
		self.post("dashboard", "old, already there")
		self.clock.at(30, lambda: self.post("dashboard", "do this"))
		seconds = self.hold("jobA")[0]
		self.assertTrue(30 <= seconds < 35, seconds)

	def test_off_and_not_the_master(self):
		home.CONFIG["task_loop"] = {"wake_batch_seconds": 0}
		self.assertEqual(self.hold("jobA")[0], 0)
		home.CONFIG.pop("task_loop")
		self.lock["pid"] = os.getpid() + 1
		self.assertEqual(self.hold("jobA")[0], 0)

	def test_agent_run_holds_after_its_records_and_without_the_job_lock(self):
		seen = []

		def chain(opts):
			seen.append("records")
			return 0

		def held(job, rc):
			with (STATE / "agent-run-locks" / (job + ".lock")).open("a+b") as f:
				seen.append(("free", bool(master.lock_try(f)), rc))
		brief = STATE / "brief.md"
		brief.write_text("x")
		with patch.object(agent_run, "_run_chain", chain), patch.object(agent_run, "_recover", lambda job: None), \
				patch.object(agent_run.batching, "hold_end", held):
			self.assertEqual(agent_run.main(["job", str(brief)]), 0)
		self.assertEqual(seen, ["records", ("free", True, 0)])


def window_data():
	return batching._load("wake-batch.json")


class OneWindow(LauncherBase):
	def agent_window(self, ago):
		batching._update("wake-batch.json", lambda d: d.update(open=True, fence=7, first=self.clock.wall - ago, batch="b", jobs=["jobA"]))

	def test_agent_first_then_post_end_together(self):
		self.agent_window(200)
		self.post(text="later")
		self.assertEqual(self.wait()[0], 0)
		self.assertTrue(100 <= self.clock.passed <= 102, self.clock.passed)
		self.assertFalse(window_data()["open"], "the delivery ends the window for the held agents")

	def test_post_first_then_agent_ends_with_it(self):
		batching.posts_window(7, self.clock.wall - 200)
		seconds = self.hold("jobA")[0]
		self.assertTrue(100 <= seconds <= 102, seconds)

	def test_an_earlier_post_moves_the_start_back(self):
		self.agent_window(0)
		self.clock.at(10, lambda: batching.posts_window(7, self.clock.wall - 110))
		seconds = self.hold("jobB")[0]
		self.assertTrue(198 <= seconds <= 204, seconds)

	def test_agents_let_the_waiter_deliver_first(self):
		batching.posts_window(7, self.clock.wall - 200)
		beat = lambda: batching.beat(os.getpid(), 5.0)
		for t in range(0, 130, 10):
			self.clock.at(t, beat)
		seconds = self.hold("jobA")[0]
		self.assertTrue(110 <= seconds <= 114, seconds)
		self.clock.plan.clear()
		batching.posts_window(7, self.clock.wall - 200)
		start = self.clock.passed
		for t in range(0, 130, 10):
			self.clock.at(start + t, beat)
		self.clock.at(start + 103, lambda: batching.close_window(7))
		self.assertLess(self.hold("jobB")[0], 107)

	def test_failed_agent_releases_the_waiting_posts(self):
		self.post(text="held")
		self.clock.at(20, lambda: batching.hold_end("bad", 1))
		self.assertEqual(self.wait()[0], 0)
		self.assertLess(self.clock.passed, 30)

	def test_stop_hook_when_the_common_window_is_over(self):
		batching.beat(os.getpid(), 5.0)
		self.agent_window(310)
		post = {"ts": stamp(self.clock.wall - 20), "from": "a", "text": "x"}
		self.assertTrue(batching.stop_due([(1, post)], self.lock))
		self.agent_window(100)
		self.assertFalse(batching.stop_due([(1, post)], self.lock))


class Jobs(Case):
	"""Registry rows, status files and reports of fake jobs."""
	def setUp(self):
		super().setUp()
		import shutil
		shutil.rmtree(PROJ / "docs", ignore_errors=True)
		(PROJ / "docs/agent-status").mkdir(parents=True)

	def finish(self, job, status="STATUS: DONE", report="DONE: all\nQUESTIONS: none\n", kind="code", tasks=(5,)):
		work = STATE / ("work-" + job)
		work.mkdir(exist_ok=True)
		(work / "report.md").write_text(report)
		path = "docs/agent-status/%s.md" % job
		if status:
			(PROJ / path).write_text(status + "\n")
		rows = [r for r in running.read_procs() if r.get("agent") != job]
		rows.append(dict(kind="agent", agent=job, owner="boss", tasks=list(tasks), status=path if status else None, job_kind=kind,
		                 work_dir=str(work), provider="claude", what="x"))
		running.write_procs(rows)


class Chain(Jobs):
	def setUp(self):
		super().setUp()
		from smk.base.flat import submod
		from smk.session import disk_guard
		self.started, self.checked, self.held, self.results, self.during = [], [], [], {}, {}
		self.usable, self.full = (True, ""), None

		def chain(opts):
			self.started.append((opts.job, opts.kind, opts.task, opts.model, str(opts.brief.name)))
			self.during.get(opts.job, lambda: None)()
			rc, fields = self.results.get(opts.job, (0, {}))
			self.finish(opts.job, **fields)
			return rc

		def dry(opts, queued=(), dry=False):
			assert dry
			self.checked.append(opts.job)
			if not opts.brief.is_file():
				raise ValueError("no brief")
		for p in (patch.object(agent_run, "_run_chain", chain), patch.object(agent_run, "_run", dry),
		          patch.object(agent_run, "_recover", lambda job: None),
		          patch.object(submod("provider_quota"), "provider_usable", lambda *a, **kw: self.usable),
		          patch.object(disk_guard, "agent_start", lambda *a: self.full),
		          patch.object(batching, "hold_end", lambda *a: self.held.append(a))):
			p.start()
			self.addCleanup(p.stop)
		for name in "abcde":
			(STATE / (name + ".md")).write_text("x")

	def run_chain(self, *names, extra=()):
		argv = ["a", str(STATE / "a.md"), "--task", "5", "--model", "m1", *extra]
		for name in names:
			argv += ["--then", name, str(STATE / (name + ".md")), "review"]
		out, err = io.StringIO(), io.StringIO()
		with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
			rc = agent_run.main(argv)
		return rc, out.getvalue()

	def jobs(self):
		return [row[0] for row in self.started]

	def ended_at_first(self, reason, rc=0):
		got, out = self.run_chain("b", "c")
		self.assertEqual((got, self.jobs()), (rc, ["a"]), out)
		self.assertIn("b: not started: " + reason, out)
		self.assertIn("c: not started", out)
		self.assertTrue(self.held[0][4], "a chain that ends early is not held")

	def test_ends_well(self):
		rc, out = self.run_chain("b", "c", "d")
		self.assertEqual((rc, self.jobs()), (0, ["a", "b", "c", "d"]), out)
		self.assertEqual(self.started[1], ("b", "review", "5", None, "b.md"), "own kind and model, the same task")
		self.assertEqual(self.checked[:3], ["b", "c", "d"], "every brief is checked before the first start")
		self.assertEqual([line.split(":")[0].strip() for line in out.split("chain:\n")[1].splitlines()], ["a", "b", "c", "d"])
		self.assertEqual(len(self.held), 1)
		self.assertFalse(self.held[0][4])

	def test_fails(self):
		self.results["a"] = (1, {})
		self.ended_at_first("the chain ended", rc=1)

	def test_handoff(self):
		self.results["a"] = (0, dict(status="STATUS: HANDOFF"))
		self.ended_at_first("the chain ended")

	def test_blocked_and_missing_done(self):
		self.results["a"] = (0, dict(status="STATUS: BLOCKED on x"))
		self.ended_at_first("the chain ended")

	def test_a_question_in_the_report(self):
		self.results["a"] = (0, dict(report="QUESTIONS: which way?\n"))
		self.ended_at_first("the chain ended")

	def test_a_post_of_the_job(self):
		self.during["a"] = lambda: self.post("a", "which way?")
		self.ended_at_first("the chain ended")

	def test_stop_order(self):
		self.during["a"] = lambda: self.post("agent-y", "STOP all agents")
		self.ended_at_first("a stop order came")

	def test_lock_lost(self):
		self.during["a"] = lambda: self.lock.update(fence_token=8)
		self.ended_at_first("the master lock is no longer held")

	def test_provider_and_disk_are_checked_again(self):
		self.during["a"] = lambda: setattr(self, "usable", (False, "claude quota is used up"))
		self.ended_at_first("claude quota is used up")
		self.setUp()
		self.during["a"] = lambda: setattr(self, "full", "BLOCKED (disk space)")
		self.ended_at_first("BLOCKED (disk space)")

	def test_a_sweep_needs_no_status_file(self):
		self.results["a"] = (0, dict(status=None, kind="sweep"))
		self.run_chain("b")
		self.assertEqual(self.jobs(), ["a", "b"])

	def test_a_fifth_job_is_refused(self):
		with self.assertRaises(SystemExit):
			self.run_chain("b", "c", "d", "e")
		self.assertEqual(self.started, [])

	def test_a_later_job_that_may_not_start_stops_the_start(self):
		self.usable = (False, "claude quota is used up")
		with self.assertRaises(SystemExit):
			self.run_chain("b")
		self.assertEqual(self.started, [])

	def test_a_bad_later_brief_stops_the_start(self):
		(STATE / "b.md").unlink()
		with self.assertRaises(SystemExit):
			self.run_chain("b")
		self.assertEqual(self.started, [])


class ChainGuards(Chain):
	"""What a chain refuses, what ends it and what each step gets."""
	def test_who_may_start_a_chain(self):
		for change in (patch.object(master_lock, "live_lock", lambda **kw: None),
		               patch.object(processes, "session_pid", lambda: os.getpid() + 1),
		               *(patch.dict(os.environ, {name: "x"}) for name in agent_run.chain.git_gate.AGENT_ENV)):
			with change, self.assertRaises(SystemExit):
				self.run_chain("b")
		with self.assertRaises(SystemExit):
			self.run_chain("b", "b")
		self.assertEqual(self.started, [])

	def test_which_reports_say_that_nothing_is_asked(self):
		from smk.agents import chain
		for text in ("QUESTIONS: none", "DONE: x\nQUESTIONS: none.\nCOST: 1", "- **QUESTIONS:** None.\r\n", "## questions: `none`",
		             "1. _QUESTIONS_: none", "**QUESTIONS**: none", "QUESTIONS: none\n- questions.py: the dialog is new\nquestions-store.py",
		             "QUESTIONS: none\n\nQUESTIONS: none"):
			self.assertTrue(chain._nothing_asked(text), text)
		for text in ("", "DONE: x", "QUESTIONS:", "QUESTIONS: -", "QUESTIONS: n/a", "QUESTIONS none", "QUESTIONS\nnone", "see QUESTIONS: none",
		             "QUESTIONS: none for the master", "QUESTIONS: none, but may I?", "QUESTIONS: which way?"):
			self.assertFalse(chain._nothing_asked(text), text)
		for more in ("QUESTIONS may I delete the old files?", "QUESTIONS for Sam: may I?", "## Questions for Q7: may I?", "question: delete it",
		             "OPEN QUESTIONS", "- **Open questions** below", "3) Questions", "> QUESTIONS -may I?", "__QUESTIONS__ may I", "| QUESTIONS | x |",
		             "QUESTIONS. May I?"):
			self.assertFalse(chain._nothing_asked("QUESTIONS: none\n" + more), more)

	def test_every_report_file_must_say_it(self):
		from smk.agents import chain
		work = STATE / "work-a"
		for report, final, ended_well in (("QUESTIONS: none", None, True), (None, "QUESTIONS: none", True), (None, None, False),
		                                  ("QUESTIONS: none", "QUESTIONS: none", True), ("QUESTIONS: none", "Done, see report.md.", False),
		                                  ("The details.", "QUESTIONS: none", False), ("QUESTIONS: which?", "QUESTIONS: none", False)):
			with self.subTest(report=report, final=final):
				self.finish("a")
				for name, text in (("report.md", report), ("final.md", final)):
					(work / name).unlink(missing_ok=True)
					if text is not None:
						(work / name).write_text(text + "\n")
				ok, line = chain.job_result("a", 0, batching.newest())
				self.assertEqual(ok, ended_well, line)
				self.assertEqual("[no line `QUESTIONS: none` in the report]" in line, not ended_well, line)
		(work / "final.md").unlink(missing_ok=True)

	def test_every_failed_start_check_ends_the_chain(self):
		from smk.agents import chain
		from smk.base.flat import submod
		for failure in (TimeoutError(), OSError(), ValueError(), KeyError(), RuntimeError(""), (False, ""), (False, None)):
			with self.subTest(failure=failure):
				self.started.clear()

				def check(*a, **kw):
					if not self.started:
						return True, ""
					if isinstance(failure, Exception):
						raise failure
					return failure
				with patch.object(submod("provider_quota"), "provider_usable", check):
					self.ended_at_first("")
		for check in (lambda step: "", lambda step: (_ for _ in ()).throw(TimeoutError())):
			started = []
			with patch.object(chain, "job_result", lambda *a: (True, "a: done")):
				chain.run_chain({"since": 0}, "a", 0, [("b", "b.md", "code")], check, started.append)
			self.assertEqual(started, [])

	def test_a_stop_order_in_any_words_ends_the_chain(self):
		for text in ("please stop all agents", "Stop.", "STOP", "now: Stop the chain", "all of you, sTop"):
			with self.subTest(text=text):
				self.started.clear()
				self.during["a"] = lambda: self.post("dashboard", text)
				self.ended_at_first("a stop order")

	def test_a_word_that_only_holds_stop_is_no_stop_order(self):
		for text in ("unstoppable now", "the job stopped early", "a nonstopper"):
			with self.subTest(text=text):
				self.started.clear()
				self.during["a"] = lambda: self.post("dashboard", text)
				self.run_chain("b")
				self.assertEqual(self.jobs(), ["a", "b"])

	@unittest.skipIf(os.name == "nt", "a signal to the own process")
	def test_a_stop_signal_after_the_last_step_is_not_lost(self):
		import signal
		for names, extra in ((("b",), ()), (("b",), ("--group", "g")), ((), ("--group", "g"))):
			with self.subTest(names=names, extra=extra):
				self.held.clear()
				self.during = {names[-1] if names else "a": lambda: signal.raise_signal(signal.SIGTERM)}
				rc, out = self.run_chain(*names, extra=list(extra))
				self.assertEqual(rc, 143, out)
				self.assertTrue(self.held[0][4], "a stopped chain is not held")

	def test_no_status_without_a_sweep_is_not_done(self):
		self.results["a"] = (0, dict(status=None))
		self.ended_at_first("the chain ended")

	def test_a_question_in_the_closing_message(self):
		def closing():
			(STATE / "work-a").mkdir(exist_ok=True)
			(STATE / "work-a" / "final.md").write_text("QUESTIONS: which way?\n")
			self.addCleanup((STATE / "work-a" / "final.md").unlink)
		self.during["a"] = closing
		self.ended_at_first("the chain ended")

	def test_results_that_cannot_be_read_or_posts_from_before(self):
		from smk.agents import chain
		self.finish("a")
		self.post("a", "old")
		self.assertTrue(chain.job_result("a", 0, batching.newest())[0])
		self.assertFalse(chain.job_result("a", 0, batching.newest() - 1)[0])
		with patch.object(running, "read_procs", side_effect=ValueError("torn")):
			self.assertFalse(chain.job_result("a", 0, 0)[0])
		self.during["a"] = lambda: self.post("b", "from the run before")
		self.run_chain("b")
		self.assertFalse(self.held[-1][4], "posts count from the start of their step")

	def test_the_disk_check_gets_the_folder(self):
		from smk.session import disk_guard
		roots = []
		with patch.object(disk_guard, "agent_start", lambda record, root: roots.append(root)):
			self.run_chain("b")
		self.assertTrue(roots and all(roots), roots)

	def test_a_start_check_that_fails_refuses(self):
		from smk.base.flat import submod

		def broken(*a, **kw):
			if self.started:
				raise OSError("no file")
			return True, ""
		with patch.object(submod("provider_quota"), "provider_usable", broken):
			self.ended_at_first("the start checks failed: no file")

	def test_each_step_gets_its_own_folder_and_is_recovered(self):
		recovered, seen = [], []
		first = str(STATE / "w" / "a")
		for name in "ab":
			self.during[name] = lambda: seen.append(os.environ.get("CHAIN_FOLDER"))
		with patch.object(agent_run, "_recover", recovered.append), patch.dict(os.environ, {"CHAIN_FOLDER": first}):
			self.run_chain("b", extra=["--work-dir", first])
			self.assertEqual(os.environ["CHAIN_FOLDER"], first)
		self.assertEqual(seen, [first, str(STATE / "w" / "b")])
		self.assertEqual(recovered, ["a", "b"])

	def test_a_stop_signal_passes_through(self):
		from smk.base import platform_compat as PC

		def stop():
			raise PC.StopRequested(15)
		self.during["b"] = stop
		rc, out = self.run_chain("b", "c")
		self.assertEqual((rc, self.jobs()), (143, ["a", "b"]), out)
		self.assertNotIn("not started", out)

	def test_a_step_that_fails_to_run(self):
		def broken():
			raise ValueError("lost")
		self.during["b"] = broken
		rc, out = self.run_chain("b", "c")
		self.assertEqual(rc, 1, out)
		self.assertIn("b: failed: lost", out)
		self.assertIn("c: not started", out)


class Group(Jobs):
	def setUp(self):
		super().setUp()
		from smk.session import identity
		self.dead = set()
		for p in (patch.object(identity, "identity_state", lambda pid, start, matches=None: "dead" if pid in self.dead else "alive"),
		          patch.object(identity, "process_identity", lambda pid, *a: {"lstart": "s"})):
			p.start()
			self.addCleanup(p.stop)
		batching.group_join("g", "a")
		self.other("b")

	def other(self, job, pid=999001, **fields):
		batching._update("wake-groups.json", lambda d: d["g"]["members"].update({job: dict(pid=pid, lstart="s", **fields)}))

	def done(self, job):
		batching._update("wake-groups.json", lambda d: d["g"]["members"][job].update(done=True, lines=[job + ": STATUS: DONE"]))

	def hold(self, rc=0, failed=None):
		start, out = self.clock.passed, io.StringIO()
		with contextlib.redirect_stdout(out):
			batching.hold_end("a", rc, "g", ["a: line"], failed)
		return self.clock.passed - start, out.getvalue()

	def member(self, job):
		return batching._load("wake-groups.json")["g"]["members"][job]

	def test_the_last_one_ends(self):
		self.clock.at(1000, lambda: self.done("b"))
		seconds, out = self.hold()
		self.assertTrue(1300 <= seconds <= 1306, seconds)
		self.assertIn("a: line", out)
		self.assertIn("b: STATUS: DONE", out)

	def test_a_failure_reports_the_finished_and_keeps_the_running(self):
		self.other("c")
		self.done("b")
		seconds, out = self.hold(rc=1)
		self.assertEqual(seconds, 0)
		self.assertIn("b: STATUS: DONE", out)
		self.assertTrue(self.member("b")["out"])
		self.assertFalse(self.member("c").get("out"))

	def test_a_failure_elsewhere_releases(self):
		self.clock.at(40, lambda: batching.close_window(failure=True))
		seconds, out = self.hold()
		self.assertTrue(40 <= seconds <= 43, seconds)

	def test_released_by_the_one_that_closed_the_group(self):
		self.clock.at(40, lambda: batching._update("wake-groups.json", lambda d: d["g"]["members"]["a"].update(out=True)))
		seconds = self.hold()[0]
		self.assertTrue(338 <= seconds <= 346, "goes on to the common window: %s" % seconds)

	def test_a_dead_member_counts_as_ended(self):
		self.clock.at(40, lambda: self.dead.add(999001))
		seconds, out = self.hold()
		self.assertTrue(340 <= seconds <= 346, seconds)
		self.assertIn("b: launcher gone", out)

	def test_two_hours_at_most(self):
		seconds, out = self.hold()
		self.assertTrue(7500 <= seconds <= 7506, seconds)
		self.assertNotIn("b:", out)

	def test_urgent_post_releases(self):
		self.clock.at(30, lambda: self.post("dashboard", "do this"))
		self.assertLess(self.hold()[0], 35)

	def test_off(self):
		home.CONFIG["task_loop"] = {"wake_batch_seconds": 0}
		self.assertEqual(self.hold()[0], 0)

	def test_held_tasks_get_no_reminder(self):
		self.done("b")
		batching._update("wake-groups.json", lambda d: d["g"].update(held=self.clock.wall))
		agents = [{"agent": "b", "tasks": [4]}]
		self.assertEqual(batching.recent_tasks(agents), {4})

	def test_launcher_joins_and_reports(self):
		calls = []
		brief = STATE / "brief.md"
		brief.write_text("x")

		def chain(opts):
			calls.append(sorted(batching._load("wake-groups.json")["h"]["members"]))
			self.finish("j")
			return 0
		with patch.object(agent_run, "_run_chain", chain), patch.object(agent_run, "_recover", lambda job: None), \
				patch.object(agent_run.batching, "hold_end", lambda *a: calls.append(a)):
			agent_run.main(["j", str(brief), "--group", "h"])
		self.assertEqual(calls[0], ["j"])
		self.assertEqual(calls[1][:3], ("j", 0, "h"))
		self.assertFalse(calls[1][4])


class StateLines(Case):
	def test_one_line_per_task(self):
		rows = [(1, "T5 Title here (in_progress): no owner, update or t-block."), (2, "T5: agents done (a1): close or next step."),
		        (3, "a1 finished, T5 open: review, t-done or follow up."), (4, "T6: agents done (b): close or next step."),
		        (5, "Start T5.")]
		lines = inbox.inbox_collapse([(i, {"from": "task-loop", "ts": "now", "text": t}) for i, t in rows], full=True, merge=True)[1]
		self.assertEqual(len(lines), 3, lines)
		self.assertIn("#1,#2,#3 now task-loop: T5: no owner; agents done (a1); a1 finished: close, next step or t-block.", lines[0])
		self.assertEqual(len(inbox.inbox_collapse([(i, {"from": "task-loop", "ts": "", "text": t}) for i, t in rows], full=True)[1]), 5)

	def test_recent_start_or_end_holds_the_task(self):
		agents = [{"tasks": [1], "added": stamp(self.clock.wall - 30)}, {"tasks": [2], "added": stamp(self.clock.wall - 900)},
		          {"tasks": [3], "added": stamp(self.clock.wall - 900), "ended": stamp(self.clock.wall - 5)}]
		self.assertEqual(batching.recent_tasks(agents), {1, 3})
		self.assertEqual(batching.recent_tasks(agents, {"task_loop": {"wake_batch_seconds": 0}}), set())

	def test_recent_task_gets_no_unowned_reminder(self):
		posted, path = [], str(STATE / "deps.json")
		activity = {"titles": {4: {"open": True, "title": "four", "ledger_status": "in progress"}}, "rows": {4: {"state": "in_progress"}},
		            "agents": [], "recent": {4}}
		tp._nudge_dependencies(path, activity, None, self.clock.wall, lambda t, p: posted.append(t) or True)
		self.assertEqual(posted, [])
		activity["recent"] = set()
		tp._nudge_dependencies(path, activity, None, self.clock.wall, lambda t, p: posted.append(t) or True)
		self.assertEqual(len(posted), 1)


class GroupRecords(Group):
	"""Which groups and members are kept, told and counted."""
	def groups(self):
		return batching._load("wake-groups.json")

	def put(self, name, fence=7, **members):
		batching._update("wake-groups.json", lambda d: d.update({name: dict(fence=fence, members={
			job: dict(pid=999001, lstart="s", **fields) for job, fields in members.items()})}))

	def test_finished_groups_go_and_running_ones_stay(self):
		self.put("over", x=dict(out=True))
		self.put("half", x=dict(out=True), y={})
		self.put("other", fence=6, z={})
		batching.group_join("other", "n")
		self.assertEqual(sorted(self.groups()), ["g", "half", "other"])
		self.assertEqual(sorted(self.groups()["other"]["members"]), ["n"], "not the group of an older master")

	def test_a_failure_is_counted_and_releases(self):
		self.hold(rc=1)
		self.assertEqual(batching._load("wake-hours.json").popitem()[1].get("agent-end"), 1)
		self.assertIn("failed", window_data())
		self.assertNotIn("held", self.groups()["g"])

	def test_two_hours_count_from_the_first_end(self):
		self.done("b")
		self.other("c")
		batching._update("wake-groups.json", lambda d: d["g"].update(held=self.clock.wall - 7000))
		self.assertLess(self.hold()[0], 520)

	def test_a_lock_change_releases(self):
		self.clock.at(40, lambda: self.lock.update(fence_token=8))
		self.assertLess(self.hold()[0], 45)

	def test_a_group_of_an_older_master_is_left_alone(self):
		self.put("g", fence=6, a={})
		self.hold()
		self.assertNotIn("done", self.groups()["g"]["members"]["a"])

	def test_reminders_come_back(self):
		agents = [{"agent": "b", "tasks": [4]}]
		self.done("b")
		batching._update("wake-groups.json", lambda d: d["g"].update(held=self.clock.wall - 7201))
		self.assertEqual(batching.recent_tasks(agents), set(), "after two hours")
		batching._update("wake-groups.json", lambda d: (d["g"].update(held=self.clock.wall), d["g"]["members"]["b"].update(out=True)))
		self.assertEqual(batching.recent_tasks(agents), set(), "after the report")

	def test_a_launch_that_fails_leaves_the_group(self):
		calls = []
		brief = STATE / "brief.md"
		brief.write_text("x")

		def broken(opts):
			raise ValueError("no start")
		with patch.object(agent_run, "_run_chain", broken), patch.object(agent_run, "_recover", lambda job: None), \
				patch.object(agent_run.batching, "hold_end", lambda *a: calls.append(a)), \
				contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
			agent_run.main(["j", str(brief), "--group", "h"])
		self.assertEqual(calls[0][:3], ("j", 1, "h"))

	def test_bad_group_names(self):
		from smk.agents import chain
		for name in ("a b", "a/b", "", "x" * 65):
			with self.assertRaises(ValueError):
				chain.chain_plan("a", [], name)


if __name__ == "__main__":
	unittest.main()
