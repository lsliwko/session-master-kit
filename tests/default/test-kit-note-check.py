#!/usr/bin/env python3
"""The compaction guard compares the handover note with the ledger: running agents and tasks in progress, whole words, a limit on the
blocks, the switch. Temp folders only. Usage: python3 -I test-kit-note-check.py [KIT_ROOT]"""
import atexit
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else \
	os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
T = tempfile.mkdtemp(prefix="kitnote-")
atexit.register(shutil.rmtree, T, ignore_errors=True)
PROJ, STATE = os.path.join(T, "proj"), os.path.join(T, "state")
KIT = os.path.join(PROJ, "session-master-kit")
os.makedirs(os.path.join(PROJ, ".claude"))
tkit.copy_kit(KIT, tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store"))
NOTE = os.path.join(PROJ, "docs", "handover.md")
ENV = tkit.clean_env(CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, SESSION_MASTER_DIR=STATE, CLAUDE_SESSION_PID=str(os.getpid()),
                     MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", SESSION_MASTER_SERVER="off", PYTHONIOENCODING="utf-8")
ENV.pop("PRECOMPACT_GUARD_OFF", None)


def master(*args, payload=None):
	"""Run master.py -> (exit code, stdout, stderr)."""
	r = subprocess.run([sys.executable, "-I", os.path.join(KIT, "master.py")] + list(args), input=json.dumps(payload).encode() if payload else b"",
	                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV, cwd=PROJ, timeout=3000)
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


os.environ.update(ENV)
tkit.load_path("kit_master", os.path.join(KIT, "master.py"))	# the kit in this process
from smk.session import note_check  # noqa: E402
from smk.base.flat import submod  # noqa: E402
submod("ledger")
from smk.ledger import database, revisions  # noqa: E402


class Rules(unittest.TestCase):
	"""The choice of the tasks, and errors."""
	def test_which_tasks_are_in_progress(self):
		"""Open tasks with a progress state or a working status; not closed, held or blocked ones."""
		values = {}
		def task(n, stage="open", text=None, state=None, at=0):
			values["T%d" % n] = {"stage": "status" if text else stage}
			if text:
				values["T%d/stage/%d.0" % (n, n)] = {"stage": "status", "text": text}
			if state:
				values["T%d/progress" % n] = {"state": state, "updated_at": at}
		task(1, state="in_progress", at=5)
		task(2, "closed", state="in_progress")
		task(3, "pause", state="in_progress")
		task(4, text="doing: x", state="blocked")
		task(5, text="Working on it")
		task(6, state="idle")
		task(7, state="in_progress", at=9)
		task(8, text="done with the plan")
		self.assertEqual(note_check.in_progress(values), [7, 1, 5])

	def test_ranges_dots_and_held_states(self):
		"""A range names its tasks, a dot in a job name is a dot, a task in review or paused is not in progress."""
		self.assertEqual(note_check._missing_tasks("Tasks T1-T3, T7 \u2013 T8.", [1, 2, 3, 4, 7, 8]), ["T4"])
		self.assertEqual(note_check._missing_tasks("T1..T3", [1, 2, 3]), [])
		self.assertEqual(note_check._missing_tasks("T1-fix T12-T13", [1, 12, 13]), ["T1"])
		self.assertEqual(note_check._missing("jobxa", ["job.a"]), ["job.a"])
		values = {}
		for n, state in ((1, "review"), (2, "paused")):
			values.update({"T%d" % n: {"stage": "status"}, "T%d/stage/1.0" % n: {"stage": "status", "text": "doing"},
			               "T%d/progress" % n: {"state": state}})
		self.assertEqual(note_check.in_progress(values), [])

	def database(self):
		"""A database with one open task that only its progress record puts in progress."""
		path = os.path.join(T, "values.sqlite")
		if os.path.exists(path):
			os.remove(path)
		con = sqlite3.connect(path, autocommit=True)
		con.execute("CREATE TABLE vals (key TEXT PRIMARY KEY, value TEXT)")
		con.executemany("INSERT INTO vals VALUES (?, ?)", [("T1", '{"stage": "open"}'), ("T1/progress", '{"state": "in_progress"}')])
		con.close()
		patch = mock.patch.object(revisions, "database_for", lambda _path: path)
		patch.start()
		self.addCleanup(patch.stop)
		return path

	def test_progress_from_the_database(self):
		"""The read by key takes the progress record."""
		self.database()
		self.assertEqual(note_check.in_progress(note_check._values("ledger")), [1])

	def test_a_locked_database_does_not_hold_the_hook(self):
		"""The read gives up at once."""
		con = sqlite3.connect(self.database(), autocommit=True)
		self.addCleanup(con.close)
		con.execute("BEGIN EXCLUSIVE")
		started = time.monotonic()
		self.assertRaises(sqlite3.OperationalError, note_check._values, "ledger")
		self.assertLess(time.monotonic() - started, database.BUSY_MS * 0.0009)

	def test_any_error_lets_go(self):
		"""A failure inside gives no reason."""
		def agents():
			raise OSError("no registry")
		self.assertEqual(note_check.reasons(__file__, T, True, agents), [])


class Note(unittest.TestCase):
	"""The content of the handover note over the limit."""
	def setUp(self):
		"""A fresh project with a master over the hard limit."""
		for path in (STATE, os.path.join(PROJ, "docs"), os.path.join(PROJ, ".smk")):
			shutil.rmtree(path, ignore_errors=True)
		os.makedirs(STATE)
		os.makedirs(os.path.join(PROJ, "docs", "agent-status"))
		self.config()
		self.ok("claim", "boss")
		self.lock("s1")
		self.transcript = os.path.join(T, "t.jsonl")
		self.context(150000)

	def lock(self, session):
		"""Set the session of the master lock."""
		path = os.path.join(STATE, "master.json")
		record = json.loads(tkit.read(path))
		record["session_id"] = session
		tkit.write(path, json.dumps(record))

	def config(self, **guard):
		"""Write the settings."""
		tkit.write(os.path.join(KIT, "session-master-config.json"),
		           json.dumps({"main_context": {"hard": 100000}, "handover_file": "docs/handover.md", "precompact_guard": guard}))

	def ok(self, *args):
		"""A command that must succeed."""
		code, out, err = master(*args)
		self.assertEqual(code, 0, out + err)
		return out

	def context(self, tokens):
		"""Set the context of the transcript."""
		tkit.write(self.transcript, json.dumps({"type": "assistant", "message": {"model": "claude-x", "usage": {
			"input_tokens": 1, "cache_read_input_tokens": tokens, "cache_creation_input_tokens": 0}}}) + "\n")

	def note(self, text):
		"""Write the handover after the limit was passed."""
		tkit.write(NOTE, text)
		os.utime(NOTE, (4e9, 4e9))

	def agent(self, name, state="RUNNING"):
		"""Register an agent."""
		status = os.path.join("docs", "agent-status", name + ".md")
		tkit.write(os.path.join(PROJ, status), "STATUS: RUNNING\n")
		self.ok("agent-add", "--from", "boss", name, "work", "--status", status)
		if state != "RUNNING":	# written after the registration: the report of this run
			tkit.write(os.path.join(PROJ, status), "STATUS: %s\n" % state)

	def hook(self, event, sid="s1", **more):
		"""Run the hook of EVENT."""
		cmd = {"PreCompact": "event-hook", "Stop": "stop-hook", "UserPromptSubmit": "prompt-hook"}[event]
		code, out, err = master(cmd, payload=dict(more, session_id=sid, transcript_path=self.transcript, hook_event_name=event))
		self.assertEqual(code, 0, out + err)
		return out, err

	def compact(self):
		"""The reason that blocks a compaction, or ''."""
		out = self.hook("PreCompact")[0]
		blocks = [json.loads(line) for line in out.splitlines() if '"block"' in line]
		return blocks[0]["reason"] if blocks else ""

	def test_names_agents_and_tasks_as_whole_words(self):
		"""Running agents and tasks in progress are named; a longer number or name is another one."""
		for title in ("one", "two", "three", "four"):
			self.ok("t-add", "--title", title, "text")
		self.ok("t-status", "1", "doing: build")
		self.ok("t-status", "2", "working on it")
		self.ok("t-status", "3", "started")
		self.ok("t-status", "3", "open again")
		self.ok("t-status", "4", "doing: x")
		self.ok("t-done", "4", "done")
		self.agent("job-a")
		self.agent("job-done", "DONE")
		self.note("T11 T22 job-a-2 xjob-a\n")
		reason = self.compact()
		self.assertIn("the handover does not name running agents job-a and tasks in progress T2, T1", reason)
		self.assertNotIn("T3", reason)
		self.assertNotIn("T4", reason)
		self.assertNotIn("job-done", reason)
		self.note("Agents: job-a. Tasks: T1, (T2)\n")
		self.assertEqual(self.compact(), "")

	def test_a_range_in_the_note_names_its_tasks(self):
		"""`T1-T3` names the three of them."""
		for title in ("one", "two", "three"):
			self.ok("t-add", "--title", title, "text")
		for number in "123":
			self.ok("t-status", number, "doing")
		self.note("Tasks T1-T3 are open.\n")
		self.assertEqual(self.compact(), "")

	def test_blocks_three_times_then_warns(self):
		"""The content blocks a fixed number of times per crossing; a new crossing counts anew."""
		self.ok("t-add", "--title", "one", "text")
		self.ok("t-status", "1", "doing")
		self.note("nothing\n")
		self.assertIn("T1", self.compact())
		self.assertIn("T1", self.hook("Stop")[0])
		self.assertIn("CRITICAL", self.hook("UserPromptSubmit")[0])	# a prompt line does not count
		self.assertIn("T1", self.compact())
		out, err = self.hook("PreCompact")
		self.assertNotIn("block\"", out)
		self.assertIn("WARNING", err)
		self.assertIn("T1", err)
		self.assertNotIn("does not name", self.hook("Stop")[0])
		out = self.hook("UserPromptSubmit")[0]
		self.assertIn("WARNING: the handover does not name", out)
		self.assertNotIn("CRITICAL", out)
		self.context(1000)
		self.assertEqual(self.compact(), "")
		self.context(150000)
		self.compact()	# records the new crossing
		self.note("nothing\n")
		self.assertIn("T1", self.compact())

	def test_a_lock_with_a_thread_only(self):
		"""A lock that names a thread and no session is checked too."""
		self.ok("t-add", "--title", "one", "text")
		self.ok("t-status", "1", "doing")
		self.note("nothing\n")
		path = os.path.join(STATE, "master.json")
		record = json.loads(tkit.read(path))
		record.pop("session_id")
		record["thread_id"] = "s1"
		tkit.write(path, json.dumps(record))
		self.assertIn("T1", self.compact())

	def test_no_content_check_without_a_session_in_the_lock(self):
		"""Without a master claim nothing bounds the count per session, so the content is not asked."""
		self.ok("t-add", "--title", "one", "text")
		self.ok("t-status", "1", "doing")
		self.note("nothing\n")
		for session in ("", None):
			if session is None:
				os.remove(os.path.join(STATE, "master.json"))
			else:
				self.lock(session)
			for sid in ("s0", "s1", "s0", "s1"):
				self.assertNotIn("block\"", self.hook("PreCompact", sid=sid)[0])

	def test_old_note_is_still_blocked_without_end(self):
		"""The file time check has no limit and comes first."""
		self.ok("t-add", "--title", "one", "text")
		self.ok("t-status", "1", "doing")
		tkit.write(NOTE, "old\n")
		os.utime(NOTE, (1, 1))
		for _ in range(5):
			reason = self.compact()
			self.assertIn("not rewritten", reason)
			self.assertNotIn("does not name", reason)

	def test_switch_no_ledger_and_errors(self):
		"""Off by setting; nothing to compare without a ledger; a broken ledger or registry lets go."""
		self.note("nothing\n")
		self.agent("job-a")
		ledger = [os.path.join(root, n) for root, _, names in os.walk(os.path.join(PROJ, "docs")) for n in names if n.startswith("ledger.jsonl")]
		for path in ledger:
			os.remove(path)
		shutil.rmtree(os.path.join(PROJ, ".smk"), ignore_errors=True)
		self.assertEqual(self.compact(), "")	# no ledger
		self.ok("t-add", "--title", "one", "text")
		self.assertIn("job-a", self.compact())
		self.config(check_note=False)
		self.assertEqual(self.compact(), "")
		self.config()
		tkit.write(os.path.join(STATE, "procs.json"), "{broken")
		self.assertEqual(self.compact(), "")

	def test_at_most_fifteen_tasks(self):
		"""Only the tasks worked on last are asked for."""
		for number in range(1, 18):
			self.ok("t-add", "--title", "n%d" % number, "text")
			self.ok("t-status", str(number), "doing")
		self.note("nothing\n")
		reason = self.compact()
		self.assertEqual(reason.count("T1,") + reason.count("T2,"), 0, reason)
		self.assertIn("T17, T16", reason)
		self.assertIn("T3)", reason)


if __name__ == "__main__":
	unittest.main()
