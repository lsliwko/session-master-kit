#!/usr/bin/env python3
"""Tests for the live-sign aware agent watchdog and for forwarding agent DONE reports to the current master.
Usage: python3 test-kit-agent-watch.py [KIT_PROJECT_ROOT]"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import warnings
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fixture_cli

warnings.simplefilter("ignore")
ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
	sys.argv = [sys.argv[0]] + sys.argv[2:]
KIT = os.path.join(ROOT, "session-master-kit")
PAYLOAD = json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": "hi"})
REPORT = ["- 2026-12-14 10:00 work", "DONE: built it", "CHECKS: tests pass", "JUDGEMENT CALLS: none", "RULES: read", "QUESTIONS: none", "COST: none",
          "STATUS: DONE"]


def put(path, text):
	"""Write TEXT to PATH and close the file."""
	with open(path, "w") as f:
		f.write(text)


def put_json(path, data):
	"""Write DATA as JSON to PATH and close the file."""
	with open(path, "w") as f:
		json.dump(data, f)


class Fx(unittest.TestCase):
	"""A temp project with a copy of the kit; the parent of the in-process CLI is the master session (CLAUDE_SESSION_PID)."""

	def setUp(self):
		"""Create the temp project, the kit copy and the environment of the master session."""
		self.T = tempfile.mkdtemp(prefix="kitwatch-")
		self.addCleanup(shutil.rmtree, self.T, True)
		self.P = os.path.join(self.T, "proj")
		os.makedirs(os.path.join(self.P, "docs", "agent-status"))
		tkit.copy_kit(os.path.join(self.P, "session-master-kit"), KIT, skip=(".git", "__pycache__", ".DS_Store", "briefs", "plugins", ".state", "session-master-config.json", ))
		self.state = os.path.join(self.T, "state")
		self.env = tkit.fixture_env(self.T, CLAUDE_PROJECT_DIR=self.P, SESSION_MASTER_PROJECT_DIR=self.P, CLAUDE_MASTER_DIR=self.state, CLAUDE_RAG_DIR=self.state,
		                            CLAUDE_SESSION_PID=str(os.getppid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", PYTHONIOENCODING="utf-8")
		self.M = os.path.join(self.P, "session-master-kit", "master.py")

	def run_k(self, *args, stdin=None):
		"""Run master.py ARGS in the fixture; return (exit code, stdout + stderr)."""
		r = fixture_cli.run([sys.executable, "-I", self.M, *args], input=stdin, capture_output=True, text=True, cwd=self.P, env=self.env, timeout=300)
		if args[0] == "claim":
			self.assertEqual(r.returncode, 0, r.stderr)
		return r.returncode, r.stdout + r.stderr

	def status(self, job, lines, age=0):
		"""Write the status file of JOB; AGE seconds old."""
		p = os.path.join(self.P, "docs", "agent-status", job + ".md")
		put(p, "\n".join(lines) + "\n")
		if age:
			os.utime(p, (time.time() - age, time.time() - age))
		return p

	def age_registry(self, seconds):
		"""Move every registry entry's `added` time SECONDS into the past."""
		p = os.path.join(self.state, "procs.json")
		with open(p) as f:
			data = json.load(f)
		old = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - seconds))
		for e in data:
			e["added"] = old
		put_json(p, data)

	def stalled_agent(self, job, owner="tester"):
		"""A registered agent with a 25 minute old status file."""
		self.run_k("claim", "tester")
		self.run_k("agent-add", "--from", owner, job, "work", "--status", "docs/agent-status/%s.md" % job)
		self.age_registry(3600)
		self.status(job, ["- working"], age=1500)
		work = os.path.join(self.P, ".smk", "agents", job)	# the job's work folder, as old as the registration: no sign of life
		if os.path.isdir(work):
			os.utime(work, (time.time() - 3600,) * 2)


class TestWatchdogLiveSigns(Fx):
	"""Watchdog: a quiet status file is not announced while the agent shows live signs."""
	def test_completed_worker_pid_reused(self):
		"""A protected process can have a readable start token even when the liveness probe fails."""
		def check():
			"""Exercise the real state resolver and watchdog with synthetic process records."""
			tkit.load_path("watchdog_master", self.M, register=True)
			from smk.agents import overview
			entry = dict(kind="agent", agent="job", added="2020-01-01 00:00:00", done=True, outcome="DONE",
			             worker_pid=10001, worker_lstart="old")
			row = dict(pid=10001, ppid=1, start="new", age=10, cmd="other")
			with mock.patch.object(overview.running, "read_procs", return_value=[entry]), \
			     mock.patch.object(overview.PC, "pid_alive", return_value=None) as alive, \
			     mock.patch.object(overview.PC, "fresh_process_row", return_value=row), \
			     mock.patch.object(overview.PC, "list_processes", return_value=[row]):
				self.assertEqual(overview.agents_stalled(20), [])
				entry["done"] = False
				self.assertIn("no status file", overview.agents_stalled(20)[0][1])
				entry["done"] = True
				entry["worker_lstart"] = "0"
				self.assertIn("no status file", overview.agents_stalled(20)[0][1])
				entry["worker_lstart"] = "old"
				del row["start"]
				self.assertIn("no status file", overview.agents_stalled(20)[0][1])
				for start in ("", "0", "old"):
					row["start"] = start
					self.assertIn("no status file", overview.agents_stalled(20)[0][1])
				alive.return_value = True
				row["age"] = 3000
				self.assertEqual(overview.registry.agent_state(entry), "FINISHING")
				self.assertIn(">45m", overview.agents_stalled(20)[0][1])
				row["cmd"] = "x" * 100
				self.assertTrue(overview.agents_stalled(20)[0][1].endswith(": " + "x" * 60))
				self.assertNotIn("x" * 61, overview.agents_stalled(20)[0][1])
				row["cmd"] = "other"
				entry.update(done=False, outcome=None)
				row["age"] = 1800
				self.assertEqual(overview.registry.agent_state(entry), "RUNNING")
				self.assertIn("no status file", overview.agents_stalled(20)[0][1])
		result = fixture_cli.run([sys.executable, "-I", self.M], cwd=self.P, env=self.env, entry=check, capture_output=True, text=True)
		self.assertEqual(result.returncode, 0, result.stderr)

	def test_quiet_agent_is_announced(self):
		"""Check: quiet agent is announced."""
		self.stalled_agent("quietjob")
		rc, out = self.run_k("prompt-hook", stdin=PAYLOAD)
		self.assertIn("WATCHDOG", out)
		self.assertIn("quietjob", out)

	def overrun_fixture(self, job, task=False):
		"""A registered agent with a synthetic worker; its process table has a 46 minute old tree below the worker."""
		self.env["SESSION_MASTER_NO_TASK_LOOP"] = "1"
		if task:
			plugins = os.path.join(self.P, "session-master-kit", "plugins")
			os.makedirs(plugins, exist_ok=True)
			shutil.copy(os.path.join(ROOT, "examples", "plugins", "task_progress.py"), plugins)
		self.run_k("claim", "tester")
		if task:
			self.assertEqual(self.run_k("t-add", "--title", "Long task", "Run checks")[0], 0)
		self.run_k("agent-add", "--from", "tester", job, "work", "--status", "docs/agent-status/%s.md" % job, *(["--task", "1"] if task else []))
		self.age_registry(3600)
		reg = os.path.join(self.state, "procs.json")
		with open(reg) as f:
			entries = json.load(f)
		entries[0].update(worker_pid=10001, worker_lstart="worker")
		put_json(reg, entries)
		return [
			dict(pid=10001, ppid=1, start="worker", age=2800, cmd="provider"),
			dict(pid=10002, ppid=10001, start="shell", age=2790, cmd="bash tests.sh"),
			dict(pid=10003, ppid=10002, start="test", age=2761, cmd="python3 tests/run-parallel.py"),
			dict(pid=10004, ppid=1, start="other", age=5000, cmd="unrelated process"),
		]

	def overrun_lines(self, rows, state):
		"""Watchdog lines of the fixture for the agent state STATE and the process table ROWS."""
		out = {}

		def check():
			"""Load the real watchdog in the fixture, then substitute the process table."""
			tkit.load_path("watchdog_master", self.M, register=True)
			from smk.agents import overview
			with mock.patch.object(overview.PC, "list_processes", return_value=rows), \
			     mock.patch.object(overview.registry, "agent_state", return_value=state):
				out["lines"] = overview.watchdog_lines(mark=False)
		result = fixture_cli.run([sys.executable, "-I", self.M], cwd=self.P, env=self.env, entry=check, capture_output=True, text=True)
		self.assertEqual(result.returncode, 0, result.stderr)
		return out["lines"]

	def test_overrun_reports_deepest_child_of_a_quiet_agent(self):
		"""A process tree older than 45 minutes is reported, with its deepest child, when nothing was reported for 45 minutes."""
		rows = self.overrun_fixture("longworker")
		self.status("longworker", ["working"], age=2900)
		for state in ("RUNNING", "FINISHING"):
			lines = self.overrun_lines(rows, state)
			self.assertEqual(len(lines), 1, lines)
			self.assertIn(">45m", lines[0])
			self.assertIn("python3 tests/run-parallel.py", lines[0])
			self.assertNotIn("unrelated", lines[0])

	def test_overrun_timer_restarts_on_a_status_line(self):
		"""A new status line restarts the 45 minute timer: an agent that reports is not overrunning, however old its process tree."""
		rows = self.overrun_fixture("reporter")
		self.status("reporter", ["- 10:00 started", "- 10:40 still measuring"], age=600)
		self.assertEqual(self.overrun_lines(rows, "RUNNING"), [])

	def test_overrun_timer_restarts_on_a_progress_note(self):
		"""A progress note (t-est N --note) on the agent's task restarts the timer too."""
		rows = self.overrun_fixture("noter", task=True)
		self.status("noter", ["- 10:00 started"], age=2900)
		self.assertEqual(len(self.overrun_lines(rows, "RUNNING")), 1)
		rc, out = self.run_k("t-est", "1", "--state", "in_progress", "--by", "noter", "--note", "batch 3 of 8")
		self.assertEqual(rc, 0, out)
		self.assertEqual(self.overrun_lines(rows, "RUNNING"), [])

	def test_overrun_is_silent_while_the_log_is_written(self):
		"""An agent whose registered log was written in the last 45 minutes is not overrunning; an older or missing log changes nothing."""
		rows = self.overrun_fixture("logger")
		self.status("logger", ["working"], age=2900)
		log = os.path.join(self.T, "claude.log")
		put(log, "x\n")
		reg = os.path.join(self.state, "procs.json")
		with open(reg) as f:
			entries = json.load(f)
		entries[0]["log"] = log
		put_json(reg, entries)
		for age, count in ((2600, 0), (2800, 1)):
			os.utime(log, (time.time() - age, time.time() - age))
			lines = self.overrun_lines(rows, "RUNNING")
			self.assertEqual(sum(">45m" in line for line in lines), count, (age, lines))
		os.remove(log)
		self.assertIn(">45m", self.overrun_lines(rows, "RUNNING")[0])
		entries[0]["log"] = None
		put_json(reg, entries)
		self.assertIn(">45m", self.overrun_lines(rows, "RUNNING")[0])

	def leftovers(self, rows, entries):
		"""Keys and texts of leftover_programs() for the registry ENTRIES and the process table ROWS."""
		out = {}
		os.makedirs(self.state, exist_ok=True)
		scanned = os.path.join(self.state, "watchdog-leftovers.json")
		if os.path.exists(scanned):
			os.remove(scanned)	# every call scans

		def check():
			"""Load the real watchdog in the fixture, then substitute the registry, the states and the process table."""
			tkit.load_path("watchdog_master", self.M, register=True)
			from smk.agents import overview
			with mock.patch.object(overview.running, "read_procs", return_value=entries), \
			     mock.patch.object(overview.processes, "command_rows", return_value=rows), \
			     mock.patch.object(overview.registry, "agent_state", side_effect=lambda e: e["state"]):
				out["found"] = overview.leftover_programs()
		result = fixture_cli.run([sys.executable, "-I", self.M], cwd=self.P, env=self.env, entry=check, capture_output=True, text=True)
		self.assertEqual(result.returncode, 0, result.stderr)
		return out["found"]

	def leftover_fixture(self):
		"""A finished agent `old`, a live successor in its own folder, and processes that name the folder of `old`."""
		old, new = os.path.join(self.T, "agents", "old"), os.path.join(self.T, "agents", "new")
		done = dict(kind="agent", agent="old", work_dir=old, state="DONE", launcher_pid=20000, launcher_lstart="gone")
		live = dict(kind="agent", agent="new", work_dir=new, state="RUNNING", launcher_pid=20001, launcher_lstart="L",
		            worker_pid=20002, worker_lstart="W")
		row = lambda pid, ppid, start, cmd: dict(pid=pid, ppid=ppid, start=start, age=10, cmd=cmd)
		rows = [row(20001, 1, "L", "launcher %s/follow.md" % old), row(20002, 20001, "W", "worker"),
		        row(20003, 20002, "a", "bash %s/run.sh" % old), row(20004, 20003, "b", "python3 %s/test.py" % old),
		        row(20009, 1, "c", "python3 %s/loop.py" % old)]
		return done, live, rows

	def found_pids(self, rows, entries):
		"""The process ids named by the leftover posts."""
		return [int(why.split("but pid ")[1].split()[0]) for _agent, why, _key in self.leftovers(rows, entries)]

	def test_finished_start_chain(self):
		"""Only the launcher chain gets five minutes to exit, even with a child still running."""
		done, live, rows = self.leftover_fixture()
		work = done["work_dir"]
		status = os.path.join(self.T, "finished.md")
		with open(status, "w", encoding="utf-8") as f:
			f.write("STATUS: DONE\n")
		done.update(status=status, launcher_pid=21002, launcher_lstart="run")
		rows = [dict(pid=21000 + i, ppid=20999 + i, start=start, cmd=cmd, age=600)
		        for i, (start, cmd) in enumerate([("shell", "-zsh -c bash %s/start.sh" % work),
		            ("wrapper", "bash %s/start.sh" % work), ("run", "python3 agent_run.py %s" % work),
		            ("provider", "python3 claude-agent.py %s" % work), ("child", "python3 %s/loop.py" % work)])]
		self.assertEqual(self.found_pids(rows, [done]), [21004])
		os.utime(status, (time.time() - 301,) * 2)	# the five minutes are over
		self.assertEqual(self.found_pids(rows, [done]), [r["pid"] for r in rows])
		os.utime(status, (1, 1))
		self.assertEqual(self.found_pids(rows, [done]), [r["pid"] for r in rows])

	def test_processes_below_a_live_agent_are_no_leftovers(self):
		"""Launcher, worker and every descendant of a live agent are left alone in a finished agent's folder; an orphan is posted."""
		done, live, rows = self.leftover_fixture()
		self.assertEqual(self.found_pids(rows, [done, live]), [20009])
		self.assertEqual(self.found_pids(rows, [done, dict(live, work_dir=None)]), [20009])	# an agent without a work folder
		no_worker = dict(live, worker_pid=None, worker_lstart=None)
		self.assertEqual(self.found_pids(rows, [done, no_worker]), [20009])	# the launcher alone
		no_launcher = dict(live, launcher_pid=None, launcher_lstart=None)
		self.assertEqual(self.found_pids(rows, [done, no_launcher]), [20001, 20009])	# the worker alone

	def test_only_a_proven_live_agent_hides_processes(self):
		"""A finished or archived agent, a reused pid or a pid without a start time protects nothing."""
		done, live, rows = self.leftover_fixture()
		everything = [20001, 20003, 20004, 20009]
		for other in (dict(live, state="DONE"), dict(live, archived="2026-01-01"),
		              dict(live, launcher_lstart="X", worker_lstart="Y"), dict(live, launcher_lstart=None, worker_lstart=None)):
			self.assertEqual(self.found_pids(rows, [done, other]), everything, other)
		self.assertEqual(self.found_pids(rows, [dict(done, launcher_pid=20001, launcher_lstart="L")]), everything)

	def test_every_unfinished_state_keeps_its_processes(self):
		"""A waiting, finishing or registered (launcher only) agent hides its process tree like a running one."""
		done, live, rows = self.leftover_fixture()
		for state in ("WAITING", "FINISHING"):
			self.assertEqual(self.found_pids(rows, [done, dict(live, state=state)]), [20009], state)
		registered = dict(live, state="REGISTERED", worker_pid=None, worker_lstart=None)
		self.assertEqual(self.found_pids(rows, [done, registered]), [20009])

	def test_the_owner_session_of_a_live_agent_hides_nothing(self):
		"""The `pid` of a registry entry is the master session: a leftover below that session is still posted."""
		done, live, rows = self.leftover_fixture()
		session = dict(pid=30000, ppid=1, start="S", age=10, cmd="master session")
		rows = [session] + rows[:-1] + [dict(rows[-1], ppid=30000)]
		self.assertEqual(self.found_pids(rows, [done, dict(live, pid=30000, lstart="S")]), [20009])

	def test_leftover_key_changes_with_a_reused_pid(self):
		"""The same process keeps its key from round to round; another process with that pid gets a new one."""
		done, _live, rows = self.leftover_fixture()
		first = self.leftovers(rows[-1:], [done])[0][2]
		self.assertEqual(self.leftovers(rows[-1:], [done])[0][2], first)
		self.assertNotEqual(self.leftovers([dict(rows[-1], start="later")], [done])[0][2], first)

	def test_unreadable_process_table_is_silent(self):
		"""No process list, no post."""
		done, live, _rows = self.leftover_fixture()
		self.assertEqual(self.leftovers([], [done, live]), [])

	def test_waiting_agent_is_never_stalled(self):
		"""An agent that waits (a shared device, a lock) raises neither the overrun nor the quiet-status alarm."""
		rows = self.overrun_fixture("waiter")
		self.status("waiter", ["- 10:00 started", "STATUS: WAITING for the shared test device (held by another job)"], age=7200)
		self.assertEqual(self.overrun_lines(rows, "WAITING"), [])

	def test_declared_wait_resolves_to_waiting(self):
		"""`STATUS: WAITING <what>` as the latest status line of a live worker is the WAITING state, with the reason."""
		def check():
			"""Resolve a synthetic live worker with a declared wait."""
			tkit.load_path("watchdog_master", self.M, register=True)
			from smk.agents import state
			entry = dict(kind="agent", agent="waiter", added="2026-01-01 00:00:00", worker_pid=10001, worker_lstart="w")
			alive = lambda row: "alive"
			got = state.resolve(entry, self.P, line="STATUS: WAITING for the shared test device", probe=alive)
			self.assertEqual(got["state"], "WAITING")
			self.assertTrue(got["active"])
			self.assertIn("shared test device", got["reason"])
			self.assertEqual(state.resolve(entry, self.P, line="STATUS: RUNNING", probe=alive)["state"], "RUNNING")
		result = fixture_cli.run([sys.executable, "-I", self.M], cwd=self.P, env=self.env, entry=check, capture_output=True, text=True)
		self.assertEqual(result.returncode, 0, result.stderr)

	def test_snooze_silences_only_linked_quiet_agents(self):
		"""The prompt hook still reports other quiet agents, and resumes on a progress state change."""
		self.env["SESSION_MASTER_NO_TASK_LOOP"] = "1"
		plugins = os.path.join(self.P, "session-master-kit", "plugins")
		os.makedirs(plugins, exist_ok=True)
		shutil.copy(os.path.join(ROOT, "examples", "plugins", "task_progress.py"), plugins)
		self.run_k("claim", "tester")
		rc, out = self.run_k("t-add", "--title", "Slow task", "Run checks")
		self.assertEqual(rc, 0, out)
		for job, args in (("slow", ["--task", "1"]), ("other", [])):
			self.run_k("agent-add", "--from", "tester", job, "work", "--status", self.status(job, ["working"], age=7200), *args)
		self.assertEqual(self.run_k("t-est", "1", "--state", "in_progress")[0], 0)
		rc, out = self.run_k("t-snooze", "1", "3600")
		self.assertEqual(rc, 0, out)
		out = self.run_k("prompt-hook", stdin=PAYLOAD)[1]
		self.assertIn("WATCHDOG other", out)
		self.assertNotIn("WATCHDOG slow", out)
		self.run_k("t-est", "1", "--state", "review")
		self.assertIn("WATCHDOG slow", self.run_k("prompt-hook", stdin=PAYLOAD)[1])

	def test_recent_work_file_suppresses_the_nag(self):
		"""Check: recent work file suppresses the nag."""
		self.stalled_agent("filejob")
		d = os.path.join(self.P, "tools", "filejob")
		os.makedirs(d)
		put(os.path.join(d, "run.log"), "still going\n")
		rc, out = self.run_k("prompt-hook", stdin=PAYLOAD)
		self.assertNotIn("WATCHDOG", out)

	def test_old_work_file_does_not_suppress_the_nag(self):
		"""Check: old work file does not suppress the nag."""
		self.stalled_agent("oldfilejob")
		d = os.path.join(self.P, "tools", "oldfilejob")
		os.makedirs(d)
		f = os.path.join(d, "run.log")
		put(f, "x\n")
		os.utime(f, (time.time() - 1800, time.time() - 1800))
		rc, out = self.run_k("prompt-hook", stdin=PAYLOAD)
		self.assertIn("WATCHDOG", out)

	def test_watchdog_prompt_switch(self):
		"""Turning off watchdog notifications leaves the alert available after re-enabling."""
		self.stalled_agent("watchswitch")
		settings = os.path.join(self.state, "general-settings.json")
		put_json(settings, {"task_loop_nudges": {"watchdog": {"enabled": False}}})
		self.assertNotIn("WATCHDOG", self.run_k("prompt-hook", stdin=PAYLOAD)[1])
		put_json(settings, {"task_loop_nudges": {"watchdog": {"enabled": True}}})
		self.assertIn("WATCHDOG", self.run_k("prompt-hook", stdin=PAYLOAD)[1])

	def test_registered_live_process_suppresses_the_nag(self):
		"""Check: registered live process suppresses the nag."""
		self.stalled_agent("procjob")
		pr = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
		self.addCleanup(pr.wait)
		self.addCleanup(pr.kill)
		self.run_k("proc-add", "--from", "tester", str(pr.pid), "procjob long test run")
		rc, out = self.run_k("prompt-hook", stdin=PAYLOAD)
		self.assertNotIn("WATCHDOG", out)

	@unittest.skipUnless(shutil.which("ps"), "command lines come from `ps`, which this system lacks")
	def test_command_line_naming_the_job_suppresses_the_nag(self):
		"""Check: command line naming the job suppresses the nag."""
		self.stalled_agent("cmdjob")
		pr = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()", "/x/agents/cmdjob/kit"], stdin=subprocess.PIPE, cwd=self.P)
		self.addCleanup(pr.wait)
		self.addCleanup(pr.kill)
		rc, out = self.run_k("prompt-hook", stdin=PAYLOAD)
		self.assertNotIn("WATCHDOG", out)

	def test_live_signs_expire_after_the_long_limit(self):
		"""Check: live signs expire after the long limit."""
		self.stalled_agent("longjob")
		d = os.path.join(self.P, "tools", "longjob")
		os.makedirs(d)
		put(os.path.join(d, "run.log"), "x\n")
		put_json(os.path.join(self.P, "session-master-kit", "session-master-config.json"), {"tooling": {"watchdog_live_minutes": 8}})
		rc, out = self.run_k("prompt-hook", stdin=PAYLOAD)
		self.assertIn("WATCHDOG", out)

	def test_default_threshold_is_task_loop_stall_seconds(self):
		"""A status file quiet for 10 minutes is not announced with the default 1200 s; a lower task_loop.stall_seconds announces it."""
		self.stalled_agent("slowjob")
		self.status("slowjob", ["- working"], age=600)
		self.assertNotIn("WATCHDOG", self.run_k("prompt-hook", stdin=PAYLOAD)[1])
		put_json(os.path.join(self.P, "session-master-kit", "session-master-config.json"), {"task_loop": {"stall_seconds": 300}})
		self.assertIn("WATCHDOG", self.run_k("prompt-hook", stdin=PAYLOAD)[1])

	def test_registered_cache_dir_or_transcript_suppresses_the_nag(self):
		"""A recently changed registry `cache` dir or `transcript` file counts as a live sign."""
		for key, make in (("cache", os.makedirs), ("transcript", lambda p: put(p, "x\n"))):
			self.stalled_agent(key + "job")
			path = os.path.join(self.T, key + "-path")
			make(path)
			reg = os.path.join(self.state, "procs.json")
			with open(reg) as f:
				data = json.load(f)
			for e in data:
				if e.get("agent") == key + "job":
					e[key] = path
			put_json(reg, data)
			self.assertNotIn("WATCHDOG", self.run_k("prompt-hook", stdin=PAYLOAD)[1], key)

	def test_missing_status_file_is_still_announced(self):
		"""Check: missing status file is still announced."""
		self.run_k("claim", "tester")
		self.run_k("agent-add", "--from", "tester", "nofile", "work", "--status", "docs/agent-status/nofile.md")
		self.age_registry(3600)
		d = os.path.join(self.P, "tools", "nofile")
		os.makedirs(d)
		put(os.path.join(d, "run.log"), "x\n")
		rc, out = self.run_k("prompt-hook", stdin=PAYLOAD)
		self.assertIn("no status file", out)


class TestDoneReportForwarding(Fx):
	"""Final agent reports are posted once to the inbox of the current master."""
	def inbox_text(self):
		"""Return the full inbox listing of the fixture project."""
		return self.run_k("inbox", "--full")[1]

	def test_report_reaches_current_master_once(self):
		"""Check: report reaches current master once."""
		self.run_k("claim", "newmaster")
		self.run_k("agent-add", "--from", "oldmaster", "jobx", "work", "--status", "docs/agent-status/jobx.md")
		self.status("jobx", REPORT)
		rc, out = self.run_k("status-all")
		txt = self.inbox_text()
		self.assertIn("AGENT jobx DONE", txt)
		self.assertIn("CHECKS: tests pass", txt)
		self.assertIn("agent-report", txt)
		self.run_k("status-all")
		self.run_k("prompt-hook", stdin=PAYLOAD)
		self.assertEqual(self.inbox_text().count("AGENT jobx DONE"), 1)

	def test_watchdog_hook_forwards_without_proc_wait(self):
		"""Check: watchdog hook forwards without proc wait."""
		self.run_k("claim", "newmaster")
		self.run_k("agent-add", "--from", "oldmaster", "jobh", "work", "--status", "docs/agent-status/jobh.md")
		self.status("jobh", ["- working", "STATUS: FAILED could not compile"])
		put_json(os.path.join(self.state, "general-settings.json"), {"task_loop_nudges": {"watchdog": {"enabled": False}}})
		self.run_k("prompt-hook", stdin=PAYLOAD)
		txt = self.inbox_text()
		self.assertIn("AGENT jobh FAILED", txt)
		self.assertIn("STATUS: FAILED could not compile", txt)

	def test_no_post_when_owner_is_master(self):
		"""Check: no post when owner is master."""
		self.run_k("claim", "newmaster")
		self.run_k("agent-add", "--from", "newmaster", "joby", "work", "--status", "docs/agent-status/joby.md")
		self.status("joby", REPORT)
		self.run_k("status-all")
		self.assertNotIn("AGENT joby", self.inbox_text())

	def test_no_post_after_agent_done(self):
		"""Check: no post after agent done."""
		self.run_k("claim", "newmaster")
		self.run_k("agent-add", "--from", "oldmaster", "jobz", "work", "--status", "docs/agent-status/jobz.md")
		self.run_k("agent-done", "jobz", "--tokens", "10", "--model", "m", "--kind", "code")
		self.status("jobz", REPORT)
		self.run_k("status-all")
		self.assertNotIn("AGENT jobz", self.inbox_text())

	def test_old_finished_status_files_are_not_replayed(self):
		"""Check: old finished status files are not replayed."""
		self.run_k("claim", "newmaster")
		self.run_k("agent-add", "--from", "oldmaster", "jobold", "work", "--status", "docs/agent-status/jobold.md")
		self.status("jobold", REPORT, age=3 * 86400)
		self.run_k("status-all")
		self.assertNotIn("AGENT jobold", self.inbox_text())


if __name__ == "__main__":
	unittest.main(verbosity=2)
