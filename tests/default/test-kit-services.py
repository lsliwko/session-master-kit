#!/usr/bin/env python3
"""Tests for the services of the master (smk/session/services.py): take-over at claim, verify after a compaction, restart of a dead
service by the task loop, the clean service environment and the watchdog report of programs left by finished agents.

A fixture plugin adds the service `fake` backed by a JSON file: its program is a detached sleeping Python process.
Usage: python3 test-kit-services.py [KIT_PROJECT_ROOT]"""
from pathlib import Path
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
	sys.argv = [sys.argv[0]] + sys.argv[2:]
KIT = os.path.join(ROOT, "session-master-kit")

PLUGIN = r'''
"""Fixture service backed by FAKE (JSON): mode normal | unknown | stopped | foreign | fail."""
import json, os, subprocess, sys
version = "1.0.0"
FAKE = os.environ["FAKE_SERVICE_FILE"]


def _read():
	try:
		with open(FAKE) as f:
			return json.load(f)
	except (OSError, ValueError):
		return {}


def _write(rec):
	with open(FAKE, "w") as f:
		json.dump(rec, f)


def _alive(pid):
	if os.name == "nt":	# signal 0 is Ctrl+C there
		from smk.base import platform_compat as PC
		return PC.pid_alive(pid) is not False
	try:
		os.kill(pid, 0)
	except OSError:
		return False
	try:	# a reaped zombie is not alive
		done, _ = os.waitpid(pid, os.WNOHANG)
		return done == 0
	except ChildProcessError:
		pass
	try:	# nor is a zombie of another parent (Linux): nobody may reap it for a long time
		with open("/proc/%d/stat" % pid, "rb") as f:
			return f.read().rsplit(b")", 1)[1].split()[0] != b"Z"
	except OSError:
		return True


def check():
	rec = _read()
	if rec.get("mode") in ("unknown", "stopped", "foreign"):
		return {"state": rec["mode"], "pid": rec.get("pid"), "detail": "fixture"}
	if rec.get("pid") and _alive(rec["pid"]):
		return {"state": "alive", "pid": rec["pid"], "owner": rec.get("owner")}
	return {"state": "dead"}


def start(env):
	rec = _read()
	if rec.get("mode") == "fail":
		raise OSError("fixture start failure")
	code = ("import sys,time; sys.path.insert(0,sys.argv[1]); from smk.base import suspension as stop\n"
	        "end=time.time()+120\nif stop.ready():\n while not stop.active() and time.time()<end: time.sleep(.1)")
	p = subprocess.Popen([sys.executable, "-I", "-c", code, os.path.dirname(os.path.dirname(__file__))], env=env, stdin=subprocess.DEVNULL,
	                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
	rec.update(pid=p.pid, owner=json.loads(env["SESSION_MASTER_SERVICE_OWNER"]), env=sorted(env))
	rec["starts"] = rec.get("starts", 0) + 1
	_write(rec)
	with open(FAKE + ".pids", "a") as f:
		f.write("%d\n" % p.pid)


def stop():
	rec = _read()
	if rec.get("pid"):
		os.kill(rec["pid"], 15)
		for _ in range(100):
			if not _alive(rec["pid"]):
				break
			import time
			time.sleep(0.05)
	rec["stops"] = rec.get("stops", 0) + 1
	_write(rec)


def register(api):
	api.service("fake", check, start, stop)

	def loop(args):
		from smk.session import services
		posted = []
		lines = services.loop_step(float(args[0]), post=lambda text, lock: posted.append(text))
		print(json.dumps({"lines": lines, "posted": posted}))
		return 0

	api.command("fake-loop", loop, min_args=1)
	if os.environ.get("FAKE_RESUME"):
		def fail(env):
			raise OSError("second service failed")

		def resume(args):
			from smk.cli import emergency
			from unittest.mock import patch
			# The test copy is not installed and has no provider hooks.
			def checking(*args):
				if os.environ["FAKE_RESUME"] == "race":
					emergency.evidence.latch()
			with patch.object(emergency.evidence, "check_files", checking):
				emergency.command("emergency", ["resume"])
			return 0
		api.service("second", lambda: {"state":"dead"}, fail, lambda: None)
		api.command("fake-resume", resume)
'''


class Services(unittest.TestCase):
	"""A temp project with the kit, the fixture plugin and a live stand-in master session process."""

	def setUp(self):
		"""Create the project, the stand-in session processes and the environment."""
		self.T = tkit.temp_dir("kitservices-")
		self.addCleanup(shutil.rmtree, self.T, True)
		self.P = os.path.join(self.T, "proj")
		os.makedirs(os.path.join(self.P, ".claude"))
		self.K = os.path.join(self.P, "session-master-kit")
		tkit.copy_kit(self.K, KIT, skip=(".git", "__pycache__", ".DS_Store", "plugins", ".state", "session-master-config.json"))
		os.makedirs(os.path.join(self.K, "plugins"))
		tkit.write(os.path.join(self.K, "plugins", "fake_service.py"), PLUGIN)
		self.state = os.path.join(self.T, "state")
		self.fake = os.path.join(self.T, "fake.json")
		self.session = self._sleeper()
		self.old = self._sleeper()
		self.env = tkit.fixture_env(self.T, CLAUDE_PROJECT_DIR=self.P, SESSION_MASTER_PROJECT_DIR=self.P, CLAUDE_MASTER_DIR=self.state,
		                            CLAUDE_SESSION_PID=str(self.session.pid), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1",
		                            SESSION_MASTER_NO_TASK_LOOP="1", FAKE_SERVICE_FILE=self.fake, PYTHONIOENCODING="utf-8",
		                            CLAUDE_CODE_MESSAGING_TOKEN="secret-token", CLAUDE_CODE_MESSAGING_SOCKET="/tmp/x.sock",
		                            CLAUDE_CODE_SESSION_ID="sess-1", CODEX_THREAD_ID="thread-1", CODEX_SESSION_ID="codex-1")
		self.addCleanup(self._kill_started)

	def _sleeper(self):
		"""A live process that stands in for a session (stopped at cleanup)."""
		p = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
		self.addCleanup(self._end, p)
		return p

	@staticmethod
	def _end(p):
		"""Stop a stand-in session process."""
		p.stdin.close()
		p.wait(50)

	def _kill_started(self):
		"""Stop every program the fixture service started."""
		try:
			with open(self.fake + ".pids") as f:
				pids = [int(x) for x in f.read().split()]
		except OSError:
			pids = []
		for pid in pids:
			self.kill(pid)

	def kill(self, pid):
		"""Kill PID from a helper process and wait (at most 60 s) until it has ended, gone or a zombie: the fixture's programs are
		detached grandchildren, which the test runner's signal guard does not let this process signal."""
		if os.name == "nt":	# signal 0 is Ctrl+C for the whole console there
			subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, timeout=150)
			subprocess.run([sys.executable, "-I", "-c", "import sys, time\nsys.path.insert(0, sys.argv[2])\nfrom smk.base import platform_compat as PC\n"
			                "end = time.time() + 60\nwhile PC.pid_alive(int(sys.argv[1])) is not False and time.time() < end:\n\ttime.sleep(0.02)",
			                str(pid), self.K], timeout=150)
			return
		subprocess.run([sys.executable, "-I", "-c", "import os, sys, time\npid = int(sys.argv[1])\ntry:\n\tos.kill(pid, int(sys.argv[2]))\n"
		                "except OSError:\n\tpass\nend = time.time() + 300\nwhile time.time() < end:\n\ttry:\n\t\tos.kill(pid, 0)\n"
		                "\texcept OSError:\n\t\tbreak\n\ttry:\n\t\twith open('/proc/%d/stat' % pid, 'rb') as f:\n"
		                "\t\t\tif f.read().rsplit(b')', 1)[1].split()[0] == b'Z':\n\t\t\t\tbreak\n\texcept OSError:\n\t\tpass\n\ttime.sleep(0.02)",
		                str(pid), str(int(getattr(signal, "SIGKILL", 9)))], timeout=450)

	def run_k(self, *args, stdin=None, env=None):
		"""Run master.py ARGS; return (exit code, output)."""
		r = subprocess.run([sys.executable, "-I", os.path.join(self.K, "master.py"), *args], input=stdin, capture_output=True, text=True,
		                   cwd=self.P, env=env or self.env, timeout=600)
		return r.returncode, r.stdout + r.stderr

	def fake_rec(self):
		"""The fixture service record."""
		with open(self.fake) as f:
			return json.load(f)

	def put_fake(self, **rec):
		"""Replace the fixture service record."""
		with open(self.fake, "w") as f:
			json.dump(rec, f)

	def line(self, out):
		"""The `service fake:` line of OUT."""
		found = [l for l in out.splitlines() if l.startswith("service fake:")]
		self.assertEqual(len(found), 1, out)
		return found[0]

	def claim(self, name="M1"):
		"""Claim as NAME; return the service line."""
		code, out = self.run_k("claim", name)
		self.assertEqual(code, 0, out)
		return self.line(out)

	def master_pid(self):
		"""The pid of the master lock (the nearest agent session above the CLI, else CLAUDE_SESSION_PID)."""
		with open(os.path.join(self.state, "master.json")) as f:
			return json.load(f)["pid"]

	def lstart(self, pid):
		"""The process start token the kit records for PID."""
		sys.path.insert(0, self.K)
		try:
			from smk.base import platform_compat as PC
			return PC.fresh_process_row(pid)["start"]
		finally:
			sys.path.pop(0)

	def alive(self, pid):
		"""True while PID runs (zombies count as ended)."""
		if os.name == "nt":	# never os.kill(pid, 0) there
			sys.path.insert(0, self.K)
			try:
				from smk.base import platform_compat as PC
				return PC.pid_alive(pid) is not False
			finally:
				sys.path.pop(0)
		try:
			os.kill(pid, 0)
		except OSError:
			return False
		if os.path.isdir("/proc/self"):	# Linux images may have no ps: the state letter follows the "(name)" field
			try:
				with open("/proc/%d/stat" % pid, "rb") as f:
					return not f.read().rsplit(b")", 1)[1].split()[0].startswith(b"Z")
			except OSError:
				return False
		r = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
		return bool(r.stdout.strip()) and not r.stdout.strip().startswith("Z")

	def test_none_then_own(self):
		"""No program: claim starts it with a clean environment; a second claim of the same session leaves it alone."""
		line = self.claim()
		self.assertIn("started (pid", line)
		rec = self.fake_rec()
		self.assertEqual(rec["owner"]["pid"], self.master_pid())
		self.assertEqual(rec["owner"]["name"], "M1")
		for name in ("CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID",
		             "CODEX_SESSION_ID", "CLAUDE_SESSION_PID"):
			self.assertNotIn(name, sorted(rec["env"]))
		self.assertIn("CLAUDE_PROJECT_DIR", sorted(rec["env"]))
		pid = rec["pid"]
		line = self.claim("M1")
		self.assertIn("owned by this session", line)
		self.assertEqual(self.fake_rec()["pid"], pid)
		self.assertEqual(self.fake_rec()["starts"], 1)
		code, out = self.run_k("procs")
		self.assertIn("service fake: running pid %d" % pid, out)
		self.assertIn("= this master", out)

	def former(self):
		"""The started program, now recorded for a former master; -> its pid."""
		self.claim()
		rec = self.fake_rec()
		rec["owner"] = {"name": "OLD", "fence": 1, "pid": self.old.pid, "lstart": self.lstart(self.old.pid)}
		self.put_fake(**rec)
		return rec["pid"]

	def test_former_master_adopted(self):
		"""A program of this kit version goes on under the new master."""
		pid = self.former()
		line = self.claim("M2")
		self.assertIn("running (pid %d), adopted for this session" % pid, line)
		self.assertEqual(self.fake_rec()["pid"], pid)
		self.assertEqual(self.fake_rec()["starts"], 1)
		self.assertTrue(self.alive(pid))
		self.assertIn("owned by this session", self.claim("M2"))
		code, out = self.run_k("procs")
		self.assertIn("= this master", out)
		code, out = self.run_k("services", "stop", "fake")
		self.assertEqual(code, 0, out)
		self.assertFalse(self.alive(pid), "A11 the adopted service can still be stopped")

	def test_other_version_restarted(self):
		"""A program started by another kit version is restarted from the new master session."""
		old_pid = self.former()
		path = os.path.join(self.state, "services.json")
		with open(path) as f:
			recs = json.load(f)
		recs["fake"]["kit"] = "0.0.1"
		with open(path, "w") as f:
			json.dump(recs, f)
		line = self.claim("M2")
		self.assertIn("restarted for this session (pid %d ->" % old_pid, line)
		rec = self.fake_rec()
		self.assertNotEqual(rec["pid"], old_pid)
		self.assertEqual((rec["owner"]["name"], rec["owner"]["pid"]), ("M2", self.master_pid()))
		self.assertFalse(self.alive(old_pid))

	def test_no_owner_restarted(self):
		"""A program without a recorded owner (started before services existed) is restarted at claim."""
		p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], start_new_session=True)
		with open(self.fake + ".pids", "a") as f:
			f.write("%d\n" % p.pid)
		self.put_fake(pid=p.pid)
		line = self.claim()
		self.assertIn("restarted for this session", line)
		self.assertIn("no recorded owner", line)
		p.wait(50)

	def test_left_alone_states(self):
		"""Unconfirmed, stopped on purpose and foreign programs are never started or stopped; config off says so."""
		for mode, text in (("unknown", "not confirmed"), ("stopped", "stopped on purpose"), ("foreign", "left alone")):
			self.put_fake(mode=mode, pid=4242)
			line = self.claim()
			self.assertIn(text, line)
			self.assertNotIn("starts", self.fake_rec())
			self.assertNotIn("stops", self.fake_rec())
		tkit.write(os.path.join(self.K, "session-master-config.json"), json.dumps({"services": {"fake": {"enabled": False}}}))
		self.put_fake()
		self.assertIn("off (switched off", self.claim())
		self.assertNotIn("starts", self.fake_rec())

	def test_start_failure_keeps_claim(self):
		"""A service that cannot start gives one line; the claim still succeeds."""
		self.put_fake(mode="fail")
		line = self.claim()
		self.assertIn("start failed (fixture start failure); the claim goes on", line)
		code, out = self.run_k("who")
		self.assertIn("M1", out)

	def test_claims_racing(self):
		"""Two claims at the same time leave exactly one running program."""
		outs = []

		def one(name):
			"""Claim as NAME and keep the output."""
			outs.append(self.run_k("claim", name))

		threads = [threading.Thread(target=one, args=(n,)) for n in ("RA", "RB")]
		for t in threads:
			t.start()
		for t in threads:
			t.join(900)
		self.assertTrue(all(code == 0 for code, _ in outs), outs)
		with open(self.fake + ".pids") as f:
			pids = [int(x) for x in f.read().split()]
		self.assertEqual(sum(self.alive(p) for p in pids), 1, (pids, outs))
		self.assertEqual(self.fake_rec()["pid"], [p for p in pids if self.alive(p)][0])

	def test_compaction_verify(self):
		"""After a compaction a running program of another owner is left alone and a dead one is started."""
		self.claim()
		rec = self.fake_rec()
		rec["owner"] = {"name": "OLD", "fence": 1, "pid": self.old.pid, "lstart": self.lstart(self.old.pid)}
		self.put_fake(**rec)
		payload = json.dumps({"hook_event_name": "SessionStart", "source": "compact", "session_id": "sess-1"})
		code, out = self.run_k("session-hook", stdin=payload)
		self.assertEqual(code, 0, out)
		self.assertIn("left alone until the next claim", out)
		self.assertEqual(self.fake_rec()["pid"], rec["pid"])
		self.kill(rec["pid"])
		code, out = self.run_k("session-hook", stdin=payload)
		self.assertIn("service fake: started (pid", out)
		self.assertNotEqual(self.fake_rec()["pid"], rec["pid"])

	def test_loop_restart_backoff(self):
		"""The task loop restarts a dead program once, waits for the back-off, gives up after three tries and skips a stop on purpose."""
		self.claim()
		now = time.time()
		results = []
		for at in (0, 400, 2300, 2400, 2500):	# restart, after 300 s, after 1800 s, give up, silent
			self.kill(self.fake_rec()["pid"])
			code, out = self.run_k("fake-loop", str(now + at))
			self.assertEqual(code, 0, out)
			results.append(json.loads(out.strip().splitlines()[-1]))
		self.assertIn("restarted for M1", results[0]["posted"][0])
		self.assertEqual(results[0]["lines"], results[0]["posted"])
		self.assertIn("restarted", results[1]["posted"][0])
		self.assertIn("restarted", results[2]["posted"][0])
		self.assertIn("not restarted again", results[3]["posted"][0])
		self.assertEqual(results[4]["posted"], [])
		self.assertEqual(self.fake_rec()["starts"], 4)
		code, out = self.run_k("fake-loop", str(now + 2530))	# within TICK_SECONDS of the last round: nothing
		self.assertEqual(json.loads(out.strip().splitlines()[-1])["posted"], [])
		self.put_fake(mode="stopped")
		code, out = self.run_k("fake-loop", str(now + 90000))
		self.assertEqual(json.loads(out.strip().splitlines()[-1])["posted"], [])

	@unittest.skipUnless(os.name == "posix", "plain shell fallback")
	def test_shell_fallback(self):
		"""No interpreter or kit modules are required for the first latch."""
		dir_ = Path(self.P, ".smk")
		dir_.mkdir(exist_ok=True)
		script = Path(self.K, "emergency.sh")
		for args, expected in (([], 0), (["stop"], 1)):
			res = subprocess.run(["/bin/sh", script, *args], env=dict(self.env, PATH=str(dir_)),
			                     cwd=self.T, capture_output=True, text=True, timeout=10)
			self.assertEqual(res.returncode, expected, res)
			if not args:
				self.assertFalse((dir_ / "noservices").exists())
			else:
				self.assertEqual((dir_ / "noservices").read_bytes(), b"")
				self.assertIn("stop not yet confirmed", res.stdout)

	def test_resume_rollback(self):
		"""A second service fails after the first is staged. A fresh stop permits a later successful recovery."""
		self.claim()
		marker = Path(self.P, ".smk", "noservices")
		marker.parent.mkdir(exist_ok=True)
		marker.write_bytes(b'{"v":1,"id":"1234')  # A03 interrupted automatic marker
		report = marker.parent / "emergency" / "report.json"
		for attempt in ("fail", "race", "ok"):
			for cmd in (("emergency", "stop"), ("claim", "quiet"), ("q-add", "--title", attempt, "--", "Ready?")):
				code, out = self.run_k(*cmd)
				self.assertEqual(code, 0, out)
			doc = json.loads(report.read_bytes())
			if attempt == "fail":
				# Rollback must still be exercised with a service in the original inventory.
				doc["items"].append(dict(next(i for i in doc["items"] if i["name"] == "fake"), name="second"))
				report.write_text(json.dumps(doc) + "\n")
			elif attempt == "race":
				self.assertTrue(any(i["state"] == "ended" and "half done" in i["detail"] for i in doc["items"]), "A02")
			code, out = self.run_k("fake-resume", env=dict(self.env, FAKE_RESUME=attempt))
			if attempt == "race":
				self.assertNotEqual(code, 0, out)
				self.assertIn("another stop won", out)
				self.assertTrue(marker.exists(), "A17")
				continue
			self.assertIn("service fake: started pid", out)
			if attempt == "fail":
				self.assertNotEqual(code, 0, out)
				self.assertIn("second service failed", out)
				self.assertTrue(marker.exists())
				self.assertFalse(self.alive(self.fake_rec()["pid"]))
				doc = json.loads(report.read_bytes())
				doc["items"] = [i for i in doc["items"] if i["name"] != "second"]
				doc["items"].append(dict(kind="operation", name="stop", state="half-done", pid=None, run=None,
				                         lstart=None, machine=None, detail="half done: look here first: dashboard"))
				report.write_text(json.dumps(doc) + "\n")
			else:
				self.assertEqual(code, 0, out)  # A01 registered second service was absent from inventory
				self.assertFalse(marker.exists() or marker.with_suffix(".resuming").exists())
				self.assertTrue(self.alive(self.fake_rec()["pid"]))
				self.assertIn("only by task number", Path(self.P, "docs", "handover.md").read_text())

	def test_stop_and_offline(self):
		"""Ordinary and emergency stops survive claim, prompt and the service healer."""
		from concurrent.futures import ThreadPoolExecutor
		self.claim()
		first = self.fake_rec()["pid"]
		code, out = self.run_k("services", "stop", "fake")
		self.assertEqual(code, 0, out)
		self.assertFalse(self.alive(first))
		self.assertIn("stopped on purpose", self.claim())
		code, out = self.run_k("services", "start", "fake")
		self.assertEqual(code, 0, out)
		pid = self.fake_rec()["pid"]
		self.assertNotEqual(pid, first)
		code, out = self.run_k("emergency", "stop")
		self.assertEqual(code, 0, out)
		self.assertFalse(self.alive(pid))
		self.assertTrue(self.alive(self.old.pid))
		self.assertTrue(self.alive(self.session.pid))
		marker = Path(self.P, ".smk", "noservices")
		self.assertTrue(marker.is_file())
		for command in (("session-hook",), ("prompt-hook",), ("claim", "quiet"), ("fake-loop", "500"), ("status-all",)):
			code, out = self.run_k(*command, stdin='{"source":"startup","prompt":"test"}')
			self.assertEqual(code, 0, out)
			if command[0] in ("session-hook", "status-all", "claim"):
				self.assertIn("stopped on purpose", out)
		self.assertEqual(self.fake_rec()["starts"], 2)
		code, out = self.run_k("services", "start", "fake")
		self.assertNotEqual(code, 0)
		self.assertIn("noservices marker exists", out)
		payload = dict(tool_name="Bash", agent_id="fixture", cwd=self.P,
		               tool_input={"command": "echo x > session-master-kit/session-master-config.json"})
		code, out = self.run_k("hook", stdin=json.dumps(payload))
		self.assertIn("BLOCKED", out)
		env = dict(self.env, SESSION_MASTER_SERVER="on")
		def write(n):
			return self.run_k("q-add", "--title", "Concurrent %s" % n, "--", "Question %s?" % n, env=env)
		with ThreadPoolExecutor(2) as pool:
			results = list(pool.map(write, (1, 2)))
		self.assertEqual([r[0] for r in results], [0, 0], results)
		self.assertFalse(Path(self.state, "server.json").exists())
		ledger = Path(env.get("MASTER_LEDGER_FILE") or os.path.join(self.P, "docs", "ledger.jsonl"))
		lines = [json.loads(line) for line in ledger.read_bytes().splitlines()]
		self.assertEqual([r["n"] for r in lines], [1, 2])
		self.assertEqual(sorted(k for r in lines for k in r["put"] if re.fullmatch("Q[0-9]+", k)), ["Q1", "Q2"])
		code, out = self.run_k("q-answer", "1", "--revision", "1", "--", "Yes")
		self.assertEqual(code, 0, out)
		self.assertIn("Yes", ledger.read_text())
		code, out = self.run_k("q-answer", "1", "--revision", "1", "--", "Twice")
		self.assertNotEqual(code, 0, out)
		self.assertNotIn("Twice", ledger.read_text())
		Path(self.state, "services.json").write_text("{")
		code, out = self.run_k("emergency", "check")
		self.assertNotEqual(code, 0)
		self.assertIn("services.json", out)
		self.assertNotIn("installation check failed", out)
		self.assertNotIn("ledger check failed", out)
		self.assertTrue(marker.exists())

	def test_stop_boundaries(self):
		"""Exercise the installed modules on the fixture home, with no real service or worker."""
		code = r'''
import os, sys, signal, tempfile, runpy
from pathlib import Path
from unittest.mock import Mock, patch
sys.path.insert(0, sys.argv[1])
import master
from smk.base import platform_compat as pc, suspension
from smk.cli import emergency as e, finish, service_control as ctl
from smk.hooks import hook_client
from smk.search import log_search, log_words as words
from smk.session import leases, server_client, shared_queue as shared
from smk.upkeep import maintenance, doc_consolidate
ev, jobs = e.evidence, e.jobs
ev.STATE.mkdir(exist_ok=True, parents=True)
mark = ev.MARK
mark.parent.mkdir(exist_ok=True)
with patch.object(hook_client, "_wait_for_server", side_effect=lambda *a: mark.touch()), patch.object(server_client, "queue") as queued:
	hook_client.main(["post-hook", "fixture", os.devnull])
	assert not queued.called, "A14"
with patch.object(log_search, "connect") as connect:
	log_search.cmd_index(Mock(step=True))
	assert not connect.called, "A10"
try:
	with leases.lease(str(ev.STATE / "fixture.lease"), 30, "task-loop", timeout=0):
		raise AssertionError("A20")
except finish.KitError as ex:
	assert str(ex) == suspension.ERROR, "R11"
with patch.object(words, "group_lines", return_value=[]), patch.object(words, "keywords_stamp", return_value="new"), patch.object(words, "meta", return_value=0), patch.object(words, "Write") as write:
	try:
		words.sync_keywords(Mock())
	except words.Stop:
		pass
	assert not write.called, "R14 keyword write"
	with patch.object(words, "build_counted") as build, patch.object(words, "daily_embed") as embed, patch.object(words, "count_words"):
		words.refresh_lists(Mock(), True)
		assert not build.called and not embed.called, "R14 lists"
c, embed = Mock(), Mock()
c.execute.return_value = []
with patch.object(words, "eligible", return_value=["word"]), patch.object(words.log_config, "current"):
	for step in (lambda: words.embed_missing(c, embed, check=False), lambda: words.count_words(c)):
		try:
			step()
			raise AssertionError("C07 continued under marker")
		except words.Stop:
			pass
	assert not embed.called and c.execute.call_count == 1, "C07 only the vector lookup ran"
os.utime(mark, (1, 1))
with patch.object(ev, "read_report", side_effect=lambda: ev.latch() or {"phase":"stopped"}), patch.object(ev, "save"), patch.object(ev, "check", return_value=False):
	try:
		e.resume()
		raise AssertionError("R10 second stop ignored")
	except OSError as ex:
		assert "another stop won" in str(ex) and mark.exists()
ev.STAGE.unlink()
mark.unlink()
with patch.object(maintenance.signals, "emit"), patch.object(doc_consolidate, "loop_step", side_effect=lambda now: mark.touch()), patch.object(maintenance, "_facts_step") as facts:
	maintenance.loop_step()
	assert not facts.called, "A19"
mark.unlink()
finished = dict(id=12, machine="lost", state="running", why=jobs.store.STOPPED, cancel=False, run="saved",
                outs=["result"], argv=["true"], minutes=1, started_ts=1, lost=0, origin_v=1, origin_home=str(ev.ROOT))
with patch.object(jobs.store, "log_file", return_value=os.devnull):
	jobs.service._silent(finished, dict(lost_after=1, lost_max=0))
assert finished["state"] == "running" and finished["run"] == "saved" and not finished["lost"], "D01 keep finished outputs offline"
finished["cancel"] = True
jobs.service._silent(finished, {})
assert finished["state"] == "cancelled", "D01 cancel offline"
ctl.named("keep-awake", True)
helper = runpy.run_path(str(Path(sys.argv[1], "tools", "keep-awake.py")))
with patch.dict(helper["start"].__globals__, command=lambda seconds: None):
	assert helper["start"](pc, str(ev.STATE / "keep-awake.json"), 60) == 1, "A09 named hold"
def drain(proc, deadline, check):
	mark.touch()
	check()
	proc.returncode = 0
	return 0
with tempfile.TemporaryFile() as log, patch.object(pc, "owned_process"), patch.object(pc, "wait_worker", drain), patch.object(pc, "end_leftover_group"):
	finish._run(log, "drain", [], ".", 120)
mark.unlink()
def cut(proc, deadline, check):
	mark.touch()
	proc.returncode = None
	with patch.object(finish.time, "monotonic", side_effect=[0, 0, 61]):
		check()
		check()
	raise AssertionError("A15 no drain limit")
with tempfile.TemporaryFile() as log, patch.object(pc, "owned_process"), patch.object(pc, "wait_worker", cut):
	try:
		finish._run(log, "cut", [], ".", 120)
	except finish.KitError as ex:
		assert "half done" in str(ex)
Path(finish.MARK).touch()
row = dict(id=12, state="cancelled", machine="lost", run="run", origin_v=1, origin_home=str(ev.ROOT),
           why="given up: it may still run on lost", end_works=[["remote", "box", 1, 2]])
with patch.object(ev, "queue_rows", return_value=[row]), patch.object(e.master_lock, "repo_sessions", return_value=[]):
	report = {"items": []}
	with patch.object(e.services, "_watch_rec", return_value={"generation":"g", "pid":None}):
		e._observe(report, {"index-watch":e.services.BUILTIN[0]})
	assert any(i["name"] == "index-watch" for i in report["items"]), "R08"
	assert any(i["kind"] == "job" and i["state"] == "pending" for i in report["items"]), "A21"
	late = Path(server_client.waiting_dir(str(ev.STATE)), "late.json")
	late.parent.mkdir(exist_ok=True)
	late.write_text("{}")
	errors = " ".join(ev.stationary(None))
	assert str(late.parent) not in errors and late.exists(), "R07"
	assert "finish.mark" in errors and "half done" in errors, "A15"
	assert "lost" in errors and "remote" in errors, "A21 A22"
row["why"] = None
with patch.object(jobs.store, "load", return_value={"jobs": [row]}), patch.object(jobs.store, "settings", return_value=([{"name":"remote"}], {})), patch.object(jobs.service, "Worker") as worker:
	jobs.stop_jobs([])
	worker.return_value.end_left.assert_called_once_with([row])
row.update(state="waiting", run=None, hold=True)
with patch.object(ev, "queue_rows", return_value=[row]):
	report = {"items":[ev.item("job", 12, "pending")]}
	e._reconcile(report)
	assert report["items"][0]["state"] == "pending", "R05"
	row.pop("end_works")
	e._reconcile(report)
	assert report["items"][0]["state"] == "ended", "R05"
with patch.object(jobs, "protected", return_value=set()), patch.object(jobs, "state", side_effect=lambda pid, start: "alive" if pid else "dead"):
	rec = dict(pid=81, start="x")
	with patch.object(ctl, "row", side_effect=lambda path: rec if path.name == "keep-awake.json" else {}), patch.object(jobs, "terminate", side_effect=lambda *a, **k: rec.clear()) as end:
		ctl.stop("keep-awake", None)
		assert end.called and end.call_args.args[:2] == (81, "x"), "A09"
	with patch.object(pc, "PLATFORM", "win32"):
		svc = Mock()
		svc.check.side_effect = [dict(state="alive", pid=82)] * 2 + [dict(state="dead")]
		with patch.object(ctl, "records", return_value={"fixture":dict(pid=82, lstart="x", stop_v=1)}), patch.object(ctl, "named"):
			ctl.stop("fixture", svc, True)
			svc.stop.assert_called_once()
		agent = dict(agent="fixture", run_id="r", worker_pid=83, worker_lstart="x", launcher_pid=84, launcher_lstart="y")
		with patch.object(jobs, "agents", return_value=[agent]), patch.object(jobs, "master_command", return_value=True), patch.object(jobs, "_mark"), patch.object(pc, "fresh_process_row", return_value={"ppid":84}), patch.object(pc, "stop_process_wait", return_value=True) as end:
			jobs.stop_agents([])
			assert [c.args[0] for c in end.call_args_list] == [83,84] and end.call_args_list[0].kwargs["group"], "A12"
child = Mock(pid=85)
with patch.object(shared, "os", Mock(name="posix")) as host:
	host.name = "posix"
	del host.waitid
	shared._end_command(child)
	assert [c.args[1] for c in host.killpg.call_args_list] == [signal.SIGTERM, signal.SIGKILL], "A08"
	host.name = "nt"
	with patch.object(shared.subprocess, "run") as run:
		shared._end_command(child)
		assert "/T" in run.call_args.args[0] and run.call_args.kwargs["check"], "A08 Windows"
'''
		r = subprocess.run([sys.executable, "-I", "-c", code, self.K], env=self.env, cwd=self.P, capture_output=True, text=True, timeout=30)
		self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

	def test_no_services_env(self):
		"""SESSION_MASTER_NO_SERVICES=1 turns every check off."""
		code, out = self.run_k("claim", "M1", env=dict(self.env, SESSION_MASTER_NO_SERVICES="1"))
		self.assertEqual(code, 0, out)
		self.assertNotIn("service fake", out)


class Environment(unittest.TestCase):
	"""The provider registry strips per-session variables; the owner record survives; the watchdog names leftovers."""

	@classmethod
	def setUpClass(cls):
		"""Load the kit's provider registry and modules in this process."""
		sys.path.insert(0, KIT)
		cls.P = tkit.kit_loader(os.path.join(KIT, "kit_loader.py")).providers(KIT)
		from smk.session import identity
		from smk.base import platform_compat
		cls.identity, cls.PC = identity, platform_compat

	@classmethod
	def tearDownClass(cls):
		"""Undo the path change."""
		sys.path.remove(KIT)

	def test_service_env(self):
		"""Session ids, thread ids, session pids, messaging sockets and tokens go; folders, API keys and the owner stay."""
		base = {"CLAUDE_CODE_SESSION_ID": "a", "CLAUDE_CODE_MESSAGING_TOKEN": "t", "CLAUDE_CODE_MESSAGING_SOCKET": "s", "CLAUDE_PID": "1",
		        "CLAUDECODE": "1", "CLAUDE_SESSION_PID": "2", "CODEX_SESSION_ID": "c", "CODEX_THREAD_ID": "d",
		        "ANTIGRAVITY_CONVERSATION_ID": "x", "SESSION_MASTER_PID": "3", "SESSION_MASTER_SESSION_ID": "s2", "SESSION_MASTER_FENCE_TOKEN": "4",
		        "SESSION_MASTER_PROJECT_ID": "beta",
		        "CLAUDE_PROJECT_DIR": "/p", "SESSION_MASTER_PROJECT_DIR": "/p", "ANTHROPIC_API_KEY": "k", "PATH": "/bin",
		        self.identity.OWNER_ENV: json.dumps({"name": "M", "fence": 3, "pid": 9, "lstart": "x"})}
		env = self.P.service_env(base)
		self.assertEqual(sorted(env), sorted(["CLAUDE_PROJECT_DIR", "SESSION_MASTER_PROJECT_DIR", "ANTHROPIC_API_KEY", "PATH", self.identity.OWNER_ENV]))
		self.assertEqual(self.identity.env_owner(env)["fence"], 3)
		self.assertNotIn("SESSION_MASTER_PROJECT_ID", sorted(env))

	def test_service_scope_with_projects(self):
		"""A service started from an agent of an added project serves the whole registry: home scope, each project's own hard rules."""
		from smk.project import registry
		root = tempfile.mkdtemp(prefix="svc-reg-")
		self.addCleanup(shutil.rmtree, root, True)
		home, beta = os.path.join(root, "home"), os.path.join(root, "beta")
		os.makedirs(os.path.join(beta, "docs"))
		open(os.path.join(beta, "docs", "beta-rules.md"), "w").close()
		cfg = {"projects": {"beta": {"folder": beta, "hard_rules": "docs/beta-rules.md"}}}
		old = dict(os.environ)
		try:
			os.environ.clear()
			os.environ.update(self.P.service_env(dict(old, SESSION_MASTER_PROJECT_ID="beta")))
			reg = registry.Registry(home, os.path.join(root, "state"), cfg)
		finally:
			os.environ.clear()
			os.environ.update(old)
		self.assertIsNone(reg.selected)
		self.assertEqual(os.path.normpath(reg.own_file("beta", "hard_rules")), os.path.join(registry.canonical(beta), "docs", "beta-rules.md"))

	def test_owner_helpers(self):
		"""owner_of needs a verified lock; same_session ignores the fence."""
		lock = {"name": "M", "pid": 1234, "lstart": "Mon 1", "fence_token": 7}
		me = self.identity.owner_of(lock)
		self.assertEqual(me, {"name": "M", "fence": 7, "pid": 1234, "lstart": "Mon 1"})
		self.assertIsNone(self.identity.owner_of(dict(lock, lstart="0")))
		self.assertTrue(self.identity.same_session(dict(me, fence=8), me))
		self.assertFalse(self.identity.same_session(dict(me, lstart="Tue 2"), me))
		self.assertIsNone(self.identity.env_owner({self.identity.OWNER_ENV: "{bad"}))

	def test_windows_paths(self):
		"""Leftover detection matches work folders through platform_compat on Windows paths (case and separators)."""
		with mock.patch.object(self.PC, "PLATFORM", "win32"):
			self.assertTrue(self.PC.names_path(r'"C:\Python\python.exe" C:\Users\A\Work\JOB-1\loop.py', "c:/users/a/work/job-1"))
			self.assertFalse(self.PC.names_path(r"C:\Users\A\Work\JOB-10\loop.py", r"C:\Users\A\Work\JOB-1"))


class Leftovers(unittest.TestCase):
	"""The watchdog reports a program still running from a finished agent's work folder, once; nothing is stopped."""

	def test_leftover_reported_once(self):
		"""A sleeper started from a finished agent's work folder is named once by the watchdog and keeps running."""
		T = tkit.temp_dir("kitleft-")
		self.addCleanup(shutil.rmtree, T, True)
		proj, state = os.path.join(T, "proj"), os.path.join(T, "state")
		os.makedirs(os.path.join(proj, ".claude"))
		os.makedirs(os.path.join(proj, "docs", "agent-status"))
		tkit.copy_kit(os.path.join(proj, "session-master-kit"), KIT, skip=(".git", "__pycache__", ".DS_Store", "plugins", ".state", "session-master-config.json"))
		work = os.path.join(T, "agents", "job-a")
		os.makedirs(work)
		tkit.write(os.path.join(work, "loop.py"), "import time\ntime.sleep(120)\n")
		sleeper = subprocess.Popen([sys.executable, os.path.join(work, "loop.py")], start_new_session=True)
		self.addCleanup(sleeper.wait, 10)
		self.addCleanup(sleeper.kill)
		session = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
		self.addCleanup(session.wait, 10)
		self.addCleanup(session.stdin.close)
		env = tkit.fixture_env(T, CLAUDE_PROJECT_DIR=proj, CLAUDE_MASTER_DIR=state, CLAUDE_SESSION_PID=str(session.pid), MASTER_NO_CAFFEINE="1",
		                       MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", SESSION_MASTER_NO_SERVICES="1")
		M = os.path.join(proj, "session-master-kit", "master.py")

		def run(*args):
			"""Run master.py ARGS in the fixture project; return its output."""
			r = subprocess.run([sys.executable, "-I", M, *args], capture_output=True, text=True, cwd=proj, env=env, timeout=300)
			return r.stdout + r.stderr

		run("claim", "M1")
		tkit.write(os.path.join(proj, "docs", "agent-status", "job-a.md"), "Hard rules read\n- 10:00 work\nSTATUS: DONE\n")
		run("agent-add", "--from", "M1", "job-a", "fixture job", "--status", "docs/agent-status/job-a.md", "--work-dir", work)
		self.assertIn("archived 1 agent", run("archive", "job-a", "--keep-dir", "--force"))
		code = ("import os, sys, time; sys.path.insert(0, os.path.dirname(sys.argv[1])); import master as M; "
		        "print('\\n'.join(M.watchdog_lines(minutes=9999)))")
		lines = []
		for _ in range(2):
			r = subprocess.run([sys.executable, "-I", "-c", code, M], capture_output=True, text=True, cwd=proj, env=env, timeout=300)
			lines.append(r.stdout + r.stderr)
			subprocess.run([sys.executable, "-I", "-c", "import json,sys; json.dump({'time': 0}, open(sys.argv[1], 'w'))",
			                os.path.join(state, "watchdog-leftovers.json")], check=True)
		if not tkit.kit_loader(os.path.join(KIT, "kit_loader.py")).providers(KIT).PC.cwd_known():
			self.skipTest("no process table on this system")
		self.assertIn("WATCHDOG job-a: finished, but pid %d still runs from its work folder" % sleeper.pid, lines[0])
		self.assertEqual(len(re.search(r"from its work folder \((.*)\)$", lines[0].strip())[1]), 60)	# the command line is cut
		self.assertNotIn("job-a", lines[1])
		self.assertIsNone(sleeper.poll())


if __name__ == "__main__":
	unittest.main()
