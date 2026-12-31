#!/usr/bin/env python3
"""Task loop end-to-end tests with real processes (macOS and Linux, Python 3.12+, stdlib only). Each test builds a temp project with
a copy of session-master-kit/ and the task_progress plugin, and stands in for agent sessions with long-lived runner processes whose
command name is `claude` (the kit finds the session as the nearest `claude` ancestor). The runners call the real
`python3 -I session-master-kit/master.py claim / prompt-hook / stop-hook / post / task-loop start|stop|status`, so the background
loop runs as a real detached process. Covered: claim autostart and double start, re-claim by another session with a running loop,
master death, a stop while a started loop still waits for the lease, a stop that survives re-claims, self-healing of a killed
loop from the prompt hook, and stop chains that block again only for new inbox posts. Every test kills the processes it started
and checks that none is left. Run via integration/run.py --only live-task-loop-e2e"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]) else \
	os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# The session stand-in is bash (started as `claude`; Python re-executes itself on some macOS builds and loses that name). It
# hands each request line to EXEC, which runs one command and answers with one JSON line.
RUNNER = '''while IFS= read -r line; do
	printf '%s\\n' "$line" | "$1" -I "$2"
done
'''
EXEC = '''import json, subprocess, sys
req = json.loads(sys.stdin.readline())
try:
	r = subprocess.run(req["argv"], input=req["stdin"].encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=req["env"],
	                   cwd=req["cwd"], timeout=120)
	res = {"rc": r.returncode, "out": r.stdout.decode("utf-8", "replace"), "err": r.stderr.decode("utf-8", "replace")}
except Exception as ex:
	res = {"rc": -1, "out": "", "err": repr(ex)}
sys.stdout.write(json.dumps(res) + "\\n")
sys.stdout.flush()
'''
HOLDER = '''import importlib.util, sys, time
spec = importlib.util.spec_from_file_location("loop_lease_holder", sys.argv[1])
M = importlib.util.module_from_spec(spec)
spec.loader.exec_module(M)
with M.lease(sys.argv[2], 30, "test-holder", timeout=10):
	print("held", flush=True)
	time.sleep(float(sys.argv[3]))
'''
CONFIG = {"plugins": {"enabled": ["task_progress"]},
          "task_loop": {"interval_seconds": 1, "inbox_gap_seconds": 1, "stop_gap_seconds": 1, "stall_seconds": 300}}
DROP_ENV = ("CLAUDE_", "SESSION_MASTER_", "MASTER_", "CODEX_", "GEMINI_")


def wait_for(cond, timeout=100.0, step=0.2):
	"""Poll COND until it returns a true value or TIMEOUT seconds pass; return its last value."""
	end = time.time() + timeout
	while True:
		val = cond()
		if val or time.time() >= end:
			return val
		time.sleep(step)


class Session:
	"""A stand-in agent session: a runner process named `claude` that runs master.py commands as its children."""
	def __init__(self, fx):
		"""Start the runner for the fixture FX."""
		self.fx = fx
		self.proc = subprocess.Popen(["bash", "-c", 'exec -a claude bash "$0" "$1" "$2"', fx.runner, sys.executable, fx.executor],
		                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=fx.root)
		self.pid = self.proc.pid

	def run(self, *args, stdin=""):
		"""Run master.py ARGS (stdin STDIN) inside this session; return (exit code, stdout, stderr)."""
		env = dict(self.fx.env, CLAUDE_SESSION_PID=str(self.pid))
		req = {"argv": [sys.executable, "-I", self.fx.master] + list(args), "stdin": stdin, "env": env, "cwd": self.fx.project}
		self.proc.stdin.write((json.dumps(req) + "\n").encode())
		self.proc.stdin.flush()
		res = json.loads(self.proc.stdout.readline().decode() or '{"rc": -1, "out": "", "err": "runner gone"}')
		return res["rc"], res["out"], res["err"]

	def kill(self):
		"""End the session process (a crashed agent session)."""
		if self.proc.poll() is None:
			self.proc.kill()
		self.proc.wait()
		for f in (self.proc.stdin, self.proc.stdout):
			try:
				f.close()
			except OSError:
				pass


class Fixture:
	"""A temp project with the kit, the task_progress plugin, a small config and isolated state, ledger and HOME."""
	def __init__(self):
		"""Build the project."""
		self.root = os.path.realpath(tempfile.mkdtemp(prefix="kitloop-e2e-"))
		self.project = os.path.join(self.root, "proj")
		kit = os.path.join(self.project, "session-master-kit")
		tkit.copy_kit(kit, tkit.kit_dir(root=SRC), skip=("__pycache__", ".DS_Store", "plugins", ))
		os.makedirs(os.path.join(kit, "plugins"))
		shutil.copy(os.path.join(SRC, "examples", "plugins", "task_progress.py"), os.path.join(kit, "plugins"))
		with open(os.path.join(kit, "session-master-config.json"), "w", encoding="utf-8") as f:
			json.dump(CONFIG, f)
		os.makedirs(os.path.join(self.project, ".claude"))
		docs = os.path.join(self.root, "docs")
		for d in (docs, os.path.join(self.root, "home"), os.path.join(self.root, "sessions")):
			os.makedirs(d)
		q, t = os.path.join(docs, "q.md"), os.path.join(docs, "t.md")
		with open(q, "w") as f:
			f.write("# Open questions\n\n## Open\n\n## Answered\n\n")
		with open(t, "w") as f:
			f.write("# Open tasks\n\n## Open\n\n## Done\n\n")
		self.state = os.path.join(self.root, "state")
		self.plugin_state = os.path.join(self.state, "plugins", "task_progress")
		self.master = os.path.join(kit, "master.py")
		self.runner, self.executor = os.path.join(self.root, "runner.sh"), os.path.join(self.root, "exec.py")
		for path, text in ((self.runner, RUNNER), (self.executor, EXEC)):
			with open(path, "w") as f:
				f.write(text)
		env = {k: v for k, v in os.environ.items() if not k.startswith(DROP_ENV)}
		env.update(HOME=os.path.join(self.root, "home"), CLAUDE_PROJECT_DIR=self.project, CLAUDE_MASTER_DIR=self.state,
		           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_TEST_LOAD="1", MASTER_QUESTIONS_FILE=q, MASTER_TASKS_FILE=t,
		           MASTER_LEDGER_FILE=os.path.join(docs, "ledger.jsonl"), SESSION_MASTER_KIT_LEDGER_OK="1",
		           SESSION_MASTER_CLAUDE_SESSIONS_DIR=os.path.join(self.root, "sessions"), PYTHONIOENCODING="utf-8")
		self.env = env
		self.sessions = []
		self.extra = []

	def session(self):
		"""Start and return a new stand-in session."""
		s = Session(self)
		self.sessions.append(s)
		return s

	def procs(self, *needles):
		"""PIDs of the processes whose command line contains this fixture's folder and all NEEDLES."""
		out = subprocess.run(["ps", "-axo", "pid=,command="], stdout=subprocess.PIPE).stdout.decode("utf-8", "replace")
		pids = []
		for line in out.splitlines():
			pid, _, cmd = line.strip().partition(" ")
			if self.root in cmd and all(n in cmd for n in needles) and pid.isdigit() and int(pid) != os.getpid():
				pids.append(int(pid))
		return pids

	def loops(self):
		"""PIDs of this project's background loop processes."""
		return self.procs("task-loop", "run")

	def lock(self):
		"""The master lock dict."""
		with open(os.path.join(self.state, "master.json"), encoding="utf-8") as f:
			return json.load(f)

	def pstate(self, name):
		"""The plugin state file NAME as a dict (None when missing or unreadable)."""
		try:
			with open(os.path.join(self.plugin_state, name), encoding="utf-8") as f:
				return json.load(f)
		except (OSError, ValueError):
			return None

	def inbox(self):
		"""The master inbox posts."""
		try:
			with open(os.path.join(self.state, "master-inbox.jsonl"), encoding="utf-8") as f:
				return [json.loads(l) for l in f if l.strip()]
		except OSError:
			return []

	def close(self):
		"""Kill every process this fixture started (sessions, lease holders, loops) and remove the folder."""
		for s in self.sessions:
			s.kill()
		for p in self.extra:
			if p.poll() is None:
				p.kill()
			p.wait()
		# The detached loop notices master death on its next fence check.
		# The SMK server a claim starts stays on purpose: stop this fixture's one.
		cli = os.path.join(os.path.dirname(self.master), "kit_cli.py")
		subprocess.run([sys.executable, cli, "server", "--stop", "--dir", self.project], env=self.env, capture_output=True, timeout=300)
		wait_for(lambda: not self.procs(), 75)
		shutil.rmtree(self.root, ignore_errors=True)


@unittest.skipUnless(shutil.which("ps"), "the leftover-process check reads `ps`, which this system lacks")
class LoopE2E(unittest.TestCase):
	"""Real-process scenarios of the background task loop."""
	def setUp(self):
		"""Build the fixture with one pending task."""
		self.fx = Fixture()
		self.addCleanup(self.no_leftovers)
		self.addCleanup(self.fx.close)
		self.a = self.fx.session()
		rc, out, err = self.a.run("ledger-import")
		rc, out, err = self.a.run("t-add", "--title", "Alpha", "Do alpha")
		self.assertEqual(rc, 0, out + err)

	def no_leftovers(self):
		"""After close: no process of this fixture is left."""
		self.assertEqual(self.fx.procs(), [], "leftover processes")

	def claim(self, s, name):
		"""Claim the master role for session S as NAME; return the new fence token."""
		rc, out, err = s.run("claim", name)
		self.assertEqual(rc, 0, out + err)
		lock = self.fx.lock()
		self.assertEqual(lock.get("pid"), s.pid, out + err)
		return lock["fence_token"]

	def one_loop(self, fence):
		"""Wait until exactly one loop process runs and its pid record carries FENCE; return its pid."""
		def ready():
			"""The loop pid when it is the only one and recorded for FENCE."""
			rec = self.fx.pstate("task-loop.pid.json") or {}
			pids = self.fx.loops()
			return pids[0] if pids == [rec.get("pid")] and rec.get("fence_token") == fence else None
		pid = wait_for(ready, 150)
		self.assertTrue(pid, "one loop for fence %s: procs %s record %s" % (fence, self.fx.loops(), self.fx.pstate("task-loop.pid.json")))
		return pid

	def test_claim_autostart_double_start_and_pushes(self):
		"""A claim starts one loop; a second start reports it running; the loop posts the pending task to the inbox."""
		fence = self.claim(self.a, "alpha")
		pid = self.one_loop(fence)
		rc, out, err = self.a.run("task-loop", "start")
		self.assertIn("task loop already running", out, err)
		rc, out, err = self.a.run("task-loop", "status")
		self.assertIn("task loop: running pid %d" % pid, out, err)
		self.assertTrue(wait_for(lambda: [p for p in self.fx.inbox() if "T1" in str(p.get("text"))], 100), self.fx.inbox())
		time.sleep(2)
		self.assertEqual(self.fx.loops(), [pid])

	def register_worker(self, *args):
		"""Register a live fixture process distinct from the master session."""
		worker = self.fx.session()
		pc = tkit.load_path("loop_platform", tkit.kit_path("platform_compat", root=SRC))
		start = pc.process_row(worker.pid)["start"]
		rc, out, err = self.a.run(*args, "--run-id", "fixture-run", "--worker-pid", str(worker.pid), "--worker-start", start)
		self.assertEqual(rc, 0, out + err)

	def test_link_unassigned_agent_and_snooze(self):
		"""The master's inbox suggests a command that links the existing run and starts a snoozable task."""
		self.one_loop(self.claim(self.a, "alpha"))
		args = ("agent-add", "--from", "alpha", "worker", "checks", "--status", "worker.md")
		self.register_worker(*args)
		command = "master.py " + " ".join(args) + " --task N"
		self.assertTrue(wait_for(lambda: any(command in p["text"] for p in self.fx.inbox())), self.fx.inbox())
		rc, out, err = self.a.run(*args, "--task", "1")
		self.assertEqual(rc, 0, out + err)
		rc, out, err = self.a.run("t-snooze", "1", "3600")
		self.assertEqual(rc, 0, out + err)
		self.assertIn("snoozed until", self.a.run("t-progress")[1])
		self.assertEqual(sum(command in p["text"] for p in self.fx.inbox()), 1)

	def test_loop_runs_maintenance(self):
		"""The first round archives old statistics and logs the result without posting it to the master inbox."""
		stats = os.path.join(self.fx.state, "session-stats.jsonl")
		os.makedirs(self.fx.state, exist_ok=True)
		with open(stats, "w", encoding="utf-8") as f:
			f.write(json.dumps({"provider": "claude", "start": "2020-01-01 00:00:00", "requests": 1}) + "\n")
		self.one_loop(self.claim(self.a, "alpha"))
		line = "task loop: maintenance: archived 1 statistics row(s)"
		def logged():
			"""Read the plugin log once the loop has created it."""
			try:
				with open(os.path.join(self.fx.plugin_state, "plugin.log"), encoding="utf-8") as f:
					return line in f.read()
			except FileNotFoundError:
				return False

		self.assertTrue(wait_for(logged, 150), line)
		self.assertFalse(any("task loop: maintenance:" in str(p.get("text")) for p in self.fx.inbox()), self.fx.inbox())
		with open(stats, encoding="utf-8") as f:
			self.assertEqual([json.loads(l).get("kind") for l in f], ["archive_rollup"])

	def test_configured_limit_names_waiting_task_without_posting_to_inbox(self):
		"""The prompt and status name deferred work without creating an unread inbox nudge."""
		cfg = dict(CONFIG, task_loop=dict(CONFIG["task_loop"], max_parallel=1))
		with open(os.path.join(os.path.dirname(self.fx.master), "session-master-config.json"), "w", encoding="utf-8") as f:
			json.dump(cfg, f)
		self.a.run("t-add", "--title", "Beta", "Do beta")
		self.register_worker("agent-add", "--from", "alpha", "job", "checks", "--status", "job.md", "--task", "1")
		self.one_loop(self.claim(self.a, "alpha"))
		rc, out, err = self.a.run("prompt-hook", stdin="{}")
		line = "Waiting: T2 — task_loop.max_parallel 1"
		self.assertIn(line, json.loads(out)["hookSpecificOutput"]["additionalContext"], err)
		_, out, err = self.a.run("task-loop", "status")
		self.assertIn(line, out, err)
		time.sleep(4)
		self.assertFalse(any(line in str(p.get("text")) for p in self.fx.inbox()), self.fx.inbox())

	def test_reclaim_by_other_session_replaces_loop(self):
		"""A re-claim by another session ends the old fence's loop and starts exactly one loop for the new fence."""
		old = self.one_loop(self.claim(self.a, "alpha"))
		b = self.fx.session()
		fence = self.claim(b, "beta")
		new = self.one_loop(fence)
		self.assertNotEqual(old, new)
		self.assertTrue(wait_for(lambda: old not in self.fx.loops(), 75), "old loop still runs")

	def test_same_session_reclaim_keeps_one_loop(self):
		"""A re-claim by the same session (new fence) still ends with exactly one loop."""
		self.one_loop(self.claim(self.a, "alpha"))
		fence = self.claim(self.a, "alpha")
		self.one_loop(fence)

	def test_master_death_ends_loop(self):
		"""When the master session dies, its loop exits and removes its pid record."""
		pid = self.one_loop(self.claim(self.a, "alpha"))
		self.a.kill()
		self.assertTrue(wait_for(lambda: pid not in self.fx.loops(), 100), "loop survived its master")
		self.assertIsNone(self.fx.pstate("task-loop.pid.json"))

	def test_stop_survives_reclaims_until_start(self):
		"""`task-loop stop` ends the loop; re-claims by the same and another session start none; `start` resumes."""
		pid = self.one_loop(self.claim(self.a, "alpha"))
		rc, out, err = self.a.run("task-loop", "stop")
		self.assertIn("stays stopped", out, err)
		self.assertTrue(wait_for(lambda: pid not in self.fx.loops(), 75))
		self.assertIsNone(self.fx.pstate("task-loop.pid.json"), "a stopped loop removes its pid record")
		self.claim(self.a, "alpha")
		b = self.fx.session()
		fence = self.claim(b, "beta")
		time.sleep(3)
		self.assertEqual(self.fx.loops(), [])
		rc, out, err = b.run("task-loop", "status")
		self.assertIn("stopped (master.py task-loop start resumes it)", out, err)
		rc, out, err = b.run("prompt-hook", stdin=json.dumps({"prompt": "go", "hook_event_name": "UserPromptSubmit"}))
		self.assertNotIn("restarted it", out, err)
		time.sleep(1)
		self.assertEqual(self.fx.loops(), [])
		rc, out, err = b.run("task-loop", "start")
		self.assertIn("task loop started", out, err)
		self.one_loop(fence)

	def test_stop_while_start_waits_for_lease(self):
		"""A loop started while another process holds the lease waits; a stop meanwhile makes it exit once it gets the lease."""
		fence = self.claim(self.a, "alpha")
		pid = self.one_loop(fence)
		self.a.run("task-loop", "stop")
		self.assertTrue(wait_for(lambda: pid not in self.fx.loops(), 75))
		holder_py = os.path.join(self.fx.root, "holder.py")
		with open(holder_py, "w") as f:
			f.write(HOLDER)
		holder = subprocess.Popen([sys.executable, "-I", holder_py, self.fx.master, os.path.join(self.fx.plugin_state, "task-loop.lease"),
		                           "6"], stdout=subprocess.PIPE, env=dict(self.fx.env, CLAUDE_SESSION_PID=str(self.a.pid)),
		                          cwd=self.fx.project)
		self.fx.extra.append(holder)
		self.assertEqual(holder.stdout.readline().strip(), b"held")
		rc, out, err = self.a.run("task-loop", "start")
		self.assertIn("task loop started", out, err)
		waiter = wait_for(self.fx.loops, 50)
		self.assertTrue(waiter, "the started loop is not waiting")
		self.assertIsNone(self.fx.pstate("task-loop.pid.json"), "a waiting loop must not write its record yet")
		rc, out, err = self.a.run("task-loop", "stop")
		self.assertIn("stays stopped", out, err)
		holder.wait(100)
		self.assertTrue(wait_for(lambda: not self.fx.loops(), 100), "the waiting loop did not exit after the stop")
		self.assertIsNone(self.fx.pstate("task-loop.pid.json"))

	def test_prompt_hook_heals_killed_loop(self):
		"""A killed loop (stale pid record) is restarted by the next prompt hook once the start is no longer fresh."""
		fence = self.claim(self.a, "alpha")
		pid = self.one_loop(fence)
		self.a.run("task-loop", "stop")
		self.assertTrue(wait_for(lambda: pid not in self.fx.loops(), 75))
		os.unlink(os.path.join(self.fx.plugin_state, "task-loop-pause.json"))
		# Own the replacement so the crash is injected into a verified child.
		loop = subprocess.Popen([sys.executable, "-I", self.fx.master, "task-loop", "run"],
		                        cwd=self.fx.project, env=dict(self.fx.env, CLAUDE_SESSION_PID=str(self.a.pid)))
		self.fx.extra.append(loop)
		pid = self.one_loop(fence)
		self.assertEqual(pid, loop.pid)
		loop.kill()
		loop.wait(timeout=25)
		self.assertTrue(wait_for(lambda: pid not in self.fx.loops(), 50))
		wanted = self.fx.pstate("task-loop-wanted.json")
		self.assertEqual(wanted.get("fence_token"), fence)
		with open(os.path.join(self.fx.plugin_state, "task-loop-wanted.json"), "w") as f:
			json.dump(dict(wanted, ts=time.time() - 3600), f)	# the start is an hour old: no waiter can be pending
		lease = os.path.join(self.fx.plugin_state, "task-loop.lease")
		if os.path.exists(lease):
			os.unlink(lease)	# the killed loop's lease would otherwise hold the new loop for its TTL
		rc, out, err = self.a.run("prompt-hook", stdin=json.dumps({"prompt": "go", "hook_event_name": "UserPromptSubmit"}))
		self.assertIn("background loop was not running; restarted it", out, err)
		self.one_loop(fence)

	def touch_kit_file(self):
		"""Change a kit Python file the way an install does (a harmless appended comment)."""
		with open(os.path.join(self.fx.project, "session-master-kit", "ledger.py"), "a", encoding="utf-8") as f:
			f.write("\n# kit update\n")

	def test_kit_change_replaces_loop(self):
		"""A changed kit file replaces the loop by exactly one new process of the same fence; the old pid is gone."""
		fence = self.claim(self.a, "alpha")
		old = self.one_loop(fence)
		self.touch_kit_file()
		self.assertTrue(wait_for(lambda: old not in self.fx.loops(), 150), "old loop still runs")
		new = self.one_loop(fence)
		self.assertNotEqual(old, new)
		time.sleep(3)
		self.assertEqual(self.fx.loops(), [new])
		rc, out, err = self.a.run("task-loop", "status")
		self.assertIn("task loop: running pid %d" % new, out, err)

	def test_pending_install_keeps_loop(self):
		"""While an install is pending a changed kit file starts no new loop; the loop restarts once the install is done."""
		old = self.one_loop(self.claim(self.a, "alpha"))
		state = tkit.kit_state(os.path.join(self.fx.project, "session-master-kit"), self.fx.env)
		os.makedirs(state, exist_ok=True)
		with open(os.path.join(state, "install.pending"), "w") as f:
			f.write("upgrade")
		self.touch_kit_file()
		time.sleep(6)
		self.assertEqual(self.fx.loops(), [old])
		os.unlink(os.path.join(state, "install.pending"))
		self.assertTrue(wait_for(lambda: old not in self.fx.loops(), 150), "old loop still runs")
		self.one_loop(self.fx.pstate("task-loop-wanted.json")["fence_token"])

	def test_no_kit_change_keeps_pid(self):
		"""Without a kit change the loop keeps its pid."""
		pid = self.one_loop(self.claim(self.a, "alpha"))
		time.sleep(5)
		self.assertEqual(self.fx.loops(), [pid])

	def test_kit_change_keeps_stopped_loop_stopped(self):
		"""A kit change after `task-loop stop` starts no loop."""
		pid = self.one_loop(self.claim(self.a, "alpha"))
		self.a.run("task-loop", "stop")
		self.assertTrue(wait_for(lambda: pid not in self.fx.loops(), 75))
		self.touch_kit_file()
		time.sleep(4)
		self.assertEqual(self.fx.loops(), [])
		rc, out, err = self.a.run("task-loop", "status")
		self.assertIn("not running; stopped", out, err)

	def test_stop_chain_blocks_only_new_inbox_posts(self):
		"""Stop hook: a normal stop blocks with the inbox line; a chained stop blocks again only when a new post arrived."""
		self.claim(self.a, "alpha")
		self.a.run("task-loop", "stop")
		self.assertTrue(wait_for(lambda: not self.fx.loops(), 75))
		tr = os.path.join(self.fx.root, "transcript.jsonl")
		with open(tr, "w") as f:
			f.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "Done."}]}}) + "\n")
		other = self.fx.session()
		rc, out, err = other.run("post", "--from", "helper", "first note")
		self.assertEqual(rc, 0, out + err)

		def stop(active):
			"""Run the stop hook (stop_hook_active ACTIVE); return the reason of a block, else None."""
			payload = {"hook_event_name": "Stop", "session_id": "s1", "transcript_path": tr, "stop_hook_active": active}
			rc, out, err = self.a.run("stop-hook", stdin=json.dumps(payload))
			self.assertEqual(rc, 0, err)
			for line in out.splitlines():
				try:
					obj = json.loads(line)
				except ValueError:
					continue
				if isinstance(obj, dict) and obj.get("decision") == "block":
					return obj.get("reason")
			return None
		first = stop(False)
		self.assertIn("inbox: ", first or "")
		time.sleep(1.2)
		self.assertIsNone(stop(True), "a repeat in the same stop chain must not block")
		rc, out, err = other.run("post", "--from", "helper", "second note")
		self.assertEqual(rc, 0, out + err)
		again = stop(True)
		self.assertIn("inbox: ", again or "", "a new post must block a chained stop")
		self.assertNotIn(again, first)
		time.sleep(1.2)
		self.assertIsNone(stop(True))


if __name__ == "__main__":
	if sys.platform.startswith("win"):
		print("skipped on Windows (needs bash exec -a and ps)")
		sys.exit(0)
	unittest.main(verbosity=2)
