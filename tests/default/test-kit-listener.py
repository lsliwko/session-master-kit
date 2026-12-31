#!/usr/bin/env python3
"""The listener of the master: collected events, READY lines, silent agents, moot posts, one at a time, detached agents."""
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
BOX_ROOT = Path(tempfile.mkdtemp(prefix="kit-listener-"))
PROJECT = BOX_ROOT / "proj"
shutil.copytree(ROOT / "session-master-kit", PROJECT / "session-master-kit",
                ignore=shutil.ignore_patterns("__pycache__", "plugins", "session-master*.json"))
(PROJECT / "session-master-kit" / "session-master-config.json").write_text("{}")
STATE = BOX_ROOT / "state"
STATE.mkdir()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper)
sys.path.pop(0)

for _key in list(os.environ):
	if _key.startswith(("SESSION_MASTER", "SMK_", "CLAUDE", "CODEX", "GEMINI")):
		del os.environ[_key]
os.environ.update(SESSION_MASTER_DIR=str(STATE), SESSION_MASTER_STATE_ROOT=str(BOX_ROOT / "roots"), HOME=str(BOX_ROOT), USERPROFILE=str(BOX_ROOT))
sys.path.insert(0, str(PROJECT / "session-master-kit"))
import master as M  # noqa: E402
import providers as P  # noqa: E402
from smk.agents import listening  # noqa: E402
from smk.hooks import common, main_context  # noqa: E402
from smk.session import detach, agent_asks, batching, identity, inbox, listener, master_lock, moot, running  # noqa: E402

assert Path(M.STATE) == STATE, M.STATE


def tearDownModule():
	shutil.rmtree(BOX_ROOT, ignore_errors=True)


class Base(unittest.TestCase):
	def setUp(self):
		for path in STATE.iterdir():
			shutil.rmtree(path) if path.is_dir() else path.unlink()
		self.rows, self.procs = [], []
		agent_asks._procs[0] = None

	def tearDown(self):
		for p in self.procs:
			p.kill()
			p.wait()

	def agent(self, job, lines="", **more):
		p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
		self.procs.append(p)
		work = Path(tempfile.mkdtemp(dir=BOX_ROOT))
		status = work / "status.md"
		status.write_text(lines, encoding="utf-8")
		row = dict(kind="agent", agent=job, run_id="run-%s-%d" % (job, p.pid), worker_pid=p.pid, provider="claude",
		           worker_lstart=identity.process_identity(p.pid, "worker", M.PROJECT)["lstart"], status=str(status),
		           work_dir=str(work), added=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 5)), tasks=[7], pid=999999)
		row.update(more)
		self.rows.append(row)
		self.save()
		return p, status, work

	def save(self):
		Path(running.PROCS).write_text(json.dumps(self.rows))
		agent_asks._procs[0] = None

	def end(self, p):
		p.kill()
		p.wait()


OLD = time.time() - 3600


class Events(Base):
	def agent(self, job, lines="", **more):
		more.setdefault("added", time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 7200)))
		return super().agent(job, lines, **more)

	def age(self, *paths, when=OLD):
		for path in paths:
			os.utime(path, (when, when))

	def texts(self, watch=None, seen=()):
		return [t for t, _k in (watch or listening.Watch(False)).events({"seen": list(seen)})[0]]

	def test_ready_lines_once(self):
		_p, status, _work = self.agent("j", "- PART 2 READY: a\n- part 3 ready, lower case\n```\nPICTURES READY\n```\nSTATUS: working\n")
		watch = listening.Watch(False)
		tell, _quiet = watch.events({"seen": []})
		self.assertEqual([t.kind for t in tell], ["ready"])
		self.assertIn("agent j (T7): - PART 2 READY: a\n  in: %s" % status, tell[0][0])
		watch.record({}, tell[0][1])
		again = listening.Watch(False)
		self.assertEqual(again.events(again.load())[0], [])
		status.write_text(status.read_text() + "- JOIN 1 READY\n- READY TO INSTALL\n")
		self.assertEqual(len(again.events(again.load())[0]), 2)

	def test_unchanged_file_is_not_read_again(self):
		_p, status, _work = self.agent("j", "work\n")
		watch = listening.Watch(False)
		with mock.patch.object(listening, "run_lines", wraps=listening.run_lines) as read:
			self.texts(watch)
			self.texts(watch)
			self.assertEqual(read.call_count, 1)
			status.write_text("work\nPICTURES READY\n")
			self.assertEqual(len(self.texts(watch)), 1)	# written after the last look
			self.assertEqual(read.call_count, 2)

	def test_words_are_a_setting(self):
		self.agent("j", "DEMO 4 OPEN\nPICTURES READY\n")
		with mock.patch.dict(listening.home.CONFIG, {"listener": {"ready_words": ["DEMO N OPEN"]}}):
			self.assertEqual([t.splitlines()[0] for t in self.texts()], ["agent j (T7): DEMO 4 OPEN"])

	def test_question_line_that_was_posted(self):
		self.agent("j", "- 10:00 QUESTION: which colour do you want?\n")
		posts = [{"inbox_id": 1, "from": "j", "text": "QUESTION: which colour do you want?"}]
		with mock.patch.object(inbox, "read_inbox", return_value=(posts, 0)):
			tell, quiet = listening.Watch(False).events({"seen": []})
		self.assertEqual((tell, len(quiet)), ([], 1))
		with mock.patch.object(inbox, "read_inbox", return_value=([], 0)):
			self.assertEqual(len(self.texts()), 1)

	def silent(self, watch=None, rows=None, seen=()):
		with mock.patch.object(listening.PC, "list_processes", return_value=rows or []):
			return [t for t in (watch or listening.Watch(False)).events({"seen": list(seen)})[0] if t.kind == "silent"]

	def test_silent_once(self):
		_p, status, work = self.agent("j", "work\n")
		log = work / "claude.log"
		log.write_text("x")
		self.age(status)
		self.assertEqual(self.silent(), [])	# the log moves
		self.age(log)
		tell = self.silent()
		self.assertIn("no new status line or log output for", tell[0][0])
		self.assertEqual(self.silent(seen=tell[0][1]), [])
		self.age(log, status, when=OLD + 600)
		self.assertEqual(len(self.silent(seen=tell[0][1])), 1)	# a new silence
		with mock.patch.dict(listening.home.CONFIG, {"listener": {"silent_minutes": 0}}):
			self.assertEqual(self.silent(), [])

	def test_waiting_agent_is_not_silent(self):
		p, status, _work = self.agent("j", "work\n")
		self.age(status)
		row = dict(pid=p.pid + 1, ppid=p.pid, cmd="sleep 60")
		rows = [dict(pid=p.pid, ppid=1, cmd="claude -p"), row]
		self.assertEqual(self.silent(rows=rows), [])
		row["cmd"] = "caffeinate -i"
		self.assertEqual(len(self.silent(rows=rows)), 1)

	def test_hung_command_is_noticed_late(self):
		p, status, _work = self.agent("j", "work\n", added="2000-01-01 00:00:00")
		self.age(status, when=time.time() - 3 * 3600)
		rows = [dict(pid=p.pid, ppid=1, cmd="claude -p"), dict(pid=p.pid + 1, ppid=p.pid, cmd="ssh host")]
		with mock.patch.object(listening, "RECENT", 10 ** 10):
			self.assertEqual(len(self.silent(rows=rows)), 1)

	def test_clock_jump(self):
		_p, status, _work = self.agent("j", "work\n")
		self.age(status)
		watch = listening.Watch(False)
		watch._offset -= 3600
		self.assertEqual(self.silent(watch), [])
		watch._grace = time.monotonic() - 1
		self.assertEqual(len(self.silent(watch)), 1)

	def tick(self, watch):
		out = io.StringIO()
		with mock.patch("sys.stdout", out), mock.patch.object(listening.PC, "list_processes", return_value=[]):
			try:
				watch.tick()
			except listening.Report:
				return out.getvalue()
		return None

	def test_collect_then_report(self):
		self.agent("j", "PICTURES READY\n")
		watch = listening.Watch(False)
		watch.collect = 180
		self.assertIsNone(self.tick(watch))
		watch.since -= 100
		self.agent("k", "PICTURES READY\n")
		self.assertIsNone(self.tick(watch))
		watch.since -= 81
		watch.before = lambda jobs: print("POSTS FIRST")
		text = self.tick(watch)
		self.assertTrue(text.startswith("POSTS FIRST\n2 agent report(s):"), text)

	def test_busy_master_is_left_alone(self):
		self.agent("j", "PICTURES READY\n")
		watch = listening.Watch(False)
		watch.collect, watch.busy = 0, lambda: True
		self.assertIsNone(self.tick(watch))
		watch.since -= listener.DEFAULTS["busy_max_seconds"] + 1
		self.assertIsNotNone(self.tick(watch))

	def test_failed_agent_does_not_wait(self):
		p, _status, _work = self.agent("j", "work\n")
		self.end(p)
		watch = listening.Watch(False)
		watch.record({}, [])
		watch.busy = lambda: True
		self.assertIn("process gone", self.tick(watch))
		self.agent("k", "STATUS: FAILED no disk\n")
		self.assertIn("FAILED", self.tick(watch))

	def test_silent_never_wakes_early(self):
		_p, status, _work = self.agent("j", "work\n")
		self.age(status)
		watch = listening.Watch(False)
		watch.collect = 0
		self.assertIsNone(self.tick(watch))
		watch.quiet_since -= listening.QUIET + 1
		self.assertIn("no new status line", self.tick(watch))

	def test_flush_takes_what_waits(self):
		_p, status, _work = self.agent("j", "work\n")
		self.age(status)
		out = io.StringIO()
		with mock.patch("sys.stdout", out), mock.patch.object(listening.PC, "list_processes", return_value=[]):
			listening.Watch(False).flush()
		self.assertIn("1 agent report(s)", out.getvalue())

	def test_short_report(self):
		p, _status, work = self.agent("j", "STATUS: DONE\n")
		(work / "report.md").write_text("long text\nDONE: 3 files\nmore\n**QUESTIONS:** none\nBLOCKED: no\n" + "x\n" * 500)
		self.end(p)
		text = self.texts()[0]
		self.assertIn("  DONE: 3 files\n  **QUESTIONS:** none\n  BLOCKED: no\n  report: %s" % (work / "report.md"), text)
		self.assertNotIn("long text", text)

	def test_detached_agent_is_not_the_hosts(self):
		with mock.patch.object(listening.processes, "session_pid", return_value=4242):
			self.agent("j", "STATUS: DONE\n", pid=4242, launcher_pid=os.getpid())
			watch = listening.Watch(True)
			self.assertEqual(self.texts(watch), [])
			self.rows[-1]["detached"] = True
			self.save()
			self.assertEqual(len(self.texts(listening.Watch(True))), 1)


class Moot(Base):
	def post(self, text, sender="task-loop"):
		return {"from": sender, "text": text}

	def test_start_under_load(self):
		facts = moot.Facts()
		with mock.patch.object(moot.processes, "load_limit_reason", return_value="load"):
			self.assertTrue(moot.moot(self.post("Start T1, T2."), facts))
			self.assertFalse(moot.moot(self.post("Start T1.", "dashboard"), facts))
		with mock.patch.object(moot.processes, "load_limit_reason", return_value=""):
			self.assertFalse(moot.moot(self.post("Start T1."), facts))

	def test_reported_end(self):
		p, _status, _work = self.agent("j")
		texts = ("j may be done: read its output, agent-done.", "j finished, T7 open: review, t-done or follow up.",
		         "T7: agents done (j): close or next step.", "WATCHDOG j: no sign")
		for text in texts:
			self.assertFalse(moot.moot(self.post(text), moot.Facts(["j"])), text)	# it runs
		self.end(p)
		for text in texts:
			self.assertFalse(moot.moot(self.post(text)), text)	# nobody told yet
			self.assertTrue(moot.moot(self.post(text), moot.Facts(["j"])), text)
		self.assertFalse(moot.moot(self.post("T7: agents done (j, other): close or next step."), moot.Facts(["j"])))
		listening.Watch(False).record({}, ["%s|closed" % self.rows[0]["run_id"]])
		self.assertTrue(moot.moot(self.post(texts[0])))

	def test_gone_leftover_and_answers(self):
		p, _status, _work = self.agent("j")
		text = "WATCHDOG j: finished, but pid %d still runs from its work folder (x)" % p.pid
		self.assertFalse(moot.moot(self.post(text)))
		self.end(p)
		self.assertTrue(moot.moot(self.post(text)))
		facts = moot.Facts()
		facts.answered = lambda: {4}
		facts.in_hand = lambda n: False
		self.assertTrue(moot.moot(self.post("ANSWERED, NOT HANDLED: Q3 x"), facts))
		self.assertFalse(moot.moot(self.post("ANSWERED, NOT HANDLED: Q4 x"), facts))
		facts.in_hand = lambda n: True
		self.assertTrue(moot.moot(self.post("ANSWERED, NOT HANDLED: Q4 x"), facts))
		facts.answered, facts.in_hand = lambda: None, lambda n: False
		self.assertFalse(moot.moot(self.post("ANSWERED, NOT HANDLED: Q3 x"), facts))

	def test_only_the_answer_itself_counts_as_in_hand(self):
		facts = moot.Facts()
		facts._pending, facts._answer_ids = {7}, {7: {"new"}}
		Path(master_lock.LOCK).write_text(json.dumps({"pid": os.getpid(), "fence_token": 1, "name": "m"}))

		def given(text, **more):
			batching.mark_delivered(1, [inbox.post("dashboard", text, quiet=True, **more)])
		given("close Q8, see Q7")
		given("Answer for Q7: the earlier one", answer_id="old")
		self.assertFalse(facts.in_hand(7))
		given("Answer for Q7: this one", answer_id="new")
		self.assertTrue(facts.in_hand(7))

	def test_delivery_drops_them(self):
		me = os.getpid()
		lock = {"pid": me, "fence_token": 1, "name": "m"}
		inbox.post("task-loop", "Start T1.", quiet=True)
		inbox.post("task-loop", "keep", quiet=True)
		out = io.StringIO()
		with mock.patch.object(moot.processes, "load_limit_reason", return_value="load"), \
		     mock.patch.object(master_lock, "master_blocks", return_value=None), mock.patch("sys.stdout", out):
			posts, cur = inbox.read_inbox()
			self.assertTrue(inbox.deliver(me, lock, [(p["inbox_id"], p) for p in posts[cur:]]))
		self.assertIn("keep", out.getvalue())
		self.assertNotIn("Start T1", out.getvalue())
		posts, cur = inbox.read_inbox()
		self.assertEqual([p["text"] for p in posts[cur:] if not p.get("handled")], ["keep"])

	def test_moot_alone_does_not_wake(self):
		inbox.post("task-loop", "Start T1.", quiet=True)
		out = io.StringIO()
		with mock.patch.object(moot.processes, "load_limit_reason", return_value="load"), mock.patch("sys.stdout", out), \
		     mock.patch.object(inbox.processes, "alive", return_value=True), mock.patch.object(inbox.P, "session_activity", return_value="idle"):
			self.assertEqual(inbox.wait_for_posts(999999, None, hours=0.0003, other_after=0, every=0.1), 3)

	def test_old_moot_post_does_not_hurry_others(self):
		with mock.patch.object(inbox.timefmt, "format_local", return_value="2000-01-01T00:00:00Z"):
			inbox.post("task-loop", "Start T1.", quiet=True)
		inbox.post("task-loop", "keep", quiet=True)
		out = io.StringIO()
		with mock.patch.object(moot.processes, "load_limit_reason", return_value="load"), mock.patch("sys.stdout", out), \
		     mock.patch.object(inbox.processes, "alive", return_value=True), mock.patch.object(inbox.P, "session_activity", return_value="idle"):
			start = time.monotonic()
			self.assertEqual(inbox.wait_for_posts(999999, None, hours=0.0005, other_after=600, every=0.1), 0)
		self.assertGreater(time.monotonic() - start, 1.5)	# at the end of the wait, not at once for the old moot post

	def test_inbox_line_repeats_only_when_it_matters(self):
		inbox.post("task-loop", "one", quiet=True)
		first = main_context.inbox_key(main_context.unread_inbox_notice())
		inbox.post("task-loop", "two", quiet=True)
		self.assertEqual(main_context.inbox_key(main_context.unread_inbox_notice()), first)
		inbox.post("dashboard", "hello", quiet=True)
		self.assertNotEqual(main_context.inbox_key(main_context.unread_inbox_notice()), first)


class Lines(Base):
	def test_load_figure_is_no_change(self):
		data = {"session_id": "s1"}
		self.assertTrue(common.changed_lines(data, ["Waiting: T1 \u2014 1-minute load 13.7 > 12"]))
		self.assertEqual(common.changed_lines(data, ["Waiting: T1 \u2014 1-minute load 14.4 > 12"]), [])
		self.assertTrue(common.changed_lines(data, ["Waiting: T1, T2 \u2014 1-minute load 14.4 > 12"]))

	def test_search_line_of_another_project(self):
		line = "SHARED SQLITE RAG (%s): query x"
		self.assertTrue(main_context.provider_block("s2", line % "/a/docs.sqlite", "search"))
		self.assertIsNone(main_context.provider_block("s2", line % "/b/docs.sqlite, /b/code.sqlite", "search"))

	def test_order_of_providers(self):
		self.assertTrue(main_context.provider_block("s3", "PROVIDER ROUTING: a -> x 50% left | b -> y"))
		self.assertIsNone(main_context.provider_block("s3", "PROVIDER ROUTING: b -> y | a -> x 40% left"))
		self.assertTrue(main_context.provider_block("s3", "PROVIDER ROUTING: b -> y | a -> exhausted"))


class One(Base):
	def master(self, provider="claude"):
		Path(master_lock.LOCK).write_text(json.dumps({"pid": 4242, "provider": provider, "name": "m", "fence_token": 1}))

	def other(self):
		p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
		self.procs.append(p)
		lstart = identity.process_identity(p.pid, "listener", M.PROJECT)["lstart"]
		Path(STATE / listener.FILE).write_text(json.dumps({"pid": p.pid, "lstart": lstart, "session": 4242, "asked": False}))
		return p

	def test_one_owner_while_the_start_cannot_be_read(self):
		p = self.other()
		Path(STATE / listener.FILE).write_text(json.dumps({"pid": p.pid, "lstart": None, "session": 4242, "asked": False}))
		row = {"pid": p.pid, "cmd": "python3 -I master.py listen"}
		for found in (row, None):
			with mock.patch.object(listener.PC, "fresh_process_row", return_value=found):
				self.assertEqual(listener.acquire(4242), p.pid, found)
		with mock.patch.object(listener.PC, "fresh_process_row", return_value=dict(row, cmd="vim notes")):	# the number is reused
			self.assertIsNone(listener.acquire(4242))
		q = self.other()
		Path(STATE / listener.FILE).write_text(json.dumps({"pid": q.pid, "lstart": None, "session": 4242}))
		self.end(q)
		self.assertIsNone(listener.acquire(4242))	# a proven exit

	def test_at_most_one(self):
		p = self.other()
		self.assertEqual(listener.acquire(4242), p.pid)
		self.assertIsNone(listener.acquire(4343))	# a new master takes over
		self.assertFalse(listener.superseded())
		self.other()
		self.assertTrue(listener.superseded())
		self.end(self.procs[-1])
		self.assertIsNone(listener.acquire(4242))	# the old one was killed

	def test_missing_is_asked_once(self):
		self.master()
		self.assertIsNone(listener.ask_once())	# never used here
		self.assertIsNone(listener.state_line())
		p = self.other()
		self.assertIsNone(listener.ask_once())
		self.assertIn("runs (pid %d)" % p.pid, listener.state_line())
		self.end(p)
		self.assertIn("NOT RUNNING", listener.state_line())
		self.assertIn(listener.COMMAND, listener.ask_once())
		self.assertIsNone(listener.ask_once())
		self.assertIsNone(listener.acquire(4242))
		listener.release()
		self.assertIsNotNone(listener.ask_once())	# the next time it is gone
		self.master("gpt")
		self.assertFalse(listener.missing())

	def test_damaged_record(self):
		self.master()
		(STATE / listener.FILE).write_text("{broken")
		self.assertTrue(listener.missing())
		self.assertIsNone(listener.acquire(4242))
		self.assertFalse(listener.missing())


class Detach(Base):
	def start(self, script, provider="claude", pid=os.getpid(), **more):
		Path(master_lock.LOCK).write_text(json.dumps({"pid": pid, "provider": provider, "name": "m", "fence_token": 1}))
		path = BOX_ROOT / "child.py"
		path.write_text(script)
		out, err = io.StringIO(), io.StringIO()
		with mock.patch.object(detach.processes, "session_pid", return_value=os.getpid()), \
		     mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
			rc = detach.start(str(path), ["a"], "j", **more)
		return rc, out.getvalue() + err.getvalue()

	def test_returns_while_the_child_runs(self):
		mark = BOX_ROOT / "mark"
		go, started, popen = BOX_ROOT / "go", [], subprocess.Popen

		def keep(*args, **kwargs):
			started.append(popen(*args, **kwargs))
			return started[-1]

		# The child waits for the file the test makes after the call returned, so the result does not depend on speed.
		script = ("import os, time\nwhile not os.path.exists(%r):\n\ttime.sleep(0.05)\n"
		          "open(%r, 'w').write(os.environ['SMK_DETACHED'] + os.environ['SESSION_MASTER_PID'])\n") % (str(go), str(mark))
		with mock.patch.object(detach.subprocess, "Popen", keep):
			rc, text = self.start(script, wait=0)
		self.assertEqual(rc, 0, text)
		self.assertIn("started detached: j", text)
		self.assertFalse(mark.exists())
		go.write_text("")
		started[0].wait(timeout=300)
		self.assertEqual(mark.read_text(), "j%d" % os.getpid())

	def test_refused_start_is_seen(self):
		rc, text = self.start("print('no such model'); raise SystemExit(7)\n")
		self.assertEqual(rc, 7)
		self.assertIn("no such model", text)

	def test_only_master_on_a_woken_host(self):
		self.assertEqual(self.start("", provider="gpt")[0], 2)
		self.assertEqual(self.start("", pid=1)[0], 2)

	def test_no_wake_window(self):
		with mock.patch.dict(detach._state, detached=True), mock.patch.object(batching, "_master_fence") as fence:
			batching.hold_end("j", 0)
			batching.group_join("g", "j")
			fence.assert_not_called()

	def test_late_failure_names_the_job_the_caller_parsed(self):
		agent_run = tkit.load("agent_run")
		log = STATE / "detached" / "j.log"
		log.parent.mkdir()
		note = log.parent / "j.log.1a2b.late"
		note.write_text("")
		with mock.patch.dict(os.environ, {detach.ENV: "j", detach.NOTE_ENV: str(note)}), mock.patch.dict(detach._state), \
				mock.patch.object(agent_run, "_main", return_value=3):
			self.assertEqual(agent_run.main(["--provider", "claude", "j", "brief.md"]), 3)
		self.assertEqual([p["text"].split()[1] for p in inbox.read_inbox()[0]], ["j"])

	def test_late_failure_is_posted(self):
		log = STATE / "detached" / "j.log"
		log.parent.mkdir()
		note = log.parent / "j.log.1a2b.late"
		with mock.patch.dict(detach._state, detached=True, note=str(note)):
			detach.failed_start("j", 3)	# the caller still waits
			self.assertEqual(inbox.read_inbox()[0], [])
			detach.failed_start("j", 3)	# the note is there: the caller has left
			self.assertFalse(note.exists())
		post = inbox.read_inbox()[0][0]
		self.assertIn("did not start", post["text"])
		self.assertTrue(batching.urgent(post))


if __name__ == "__main__":
	unittest.main()
