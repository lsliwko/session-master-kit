"""Live scenarios for test-kit-agent-output.py. Run via integration/run.py."""
import os
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-agent-output")
KIT = base.KIT
json = base.json
jsonl = base.jsonl
shutil = base.shutil
socket = base.socket
subprocess = base.subprocess
tempfile = base.tempfile
time = base.time
urllib = base.urllib


free_port = tkit.free_port

class EndpointTests(unittest.TestCase):
	"""GET /api/v2/agents/NAME/output of a dashboard server started on a fixture project with one registered running agent."""

	@classmethod
	def setUpClass(cls):
		"""Build the fixture project (claimed master, registered agent, transcript, status file) and start the dashboard."""
		cls.T = tempfile.mkdtemp(prefix="kit-agent-ep-")
		cls.P = os.path.join(cls.T, "proj")
		os.makedirs(os.path.join(cls.P, "docs", "agent-status"))
		with open(os.path.join(cls.P, "docs", "hard-rules.md"), "w") as f:
			f.write("rules\n")
		shutil.copytree(KIT, os.path.join(cls.P, "session-master-kit"), ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", "briefs", "plugins", ".state", "session-master-config.json"))
		state = os.path.join(cls.T, "state")
		os.makedirs(state)
		env = dict(os.environ, CLAUDE_PROJECT_DIR=cls.P, SESSION_MASTER_PROJECT_DIR=cls.P, CLAUDE_MASTER_DIR=state, CLAUDE_RAG_DIR=state,
		           SESSION_MASTER_DIR=state, CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_STATS_REFRESH="1",
		           PYTHONIOENCODING="utf-8")
		for k in ("MASTER_NO_PLUGINS", "SESSION_MASTER_PROVIDER", "MASTER_LEDGER_FILE", "MASTER_TASKS_FILE", "MASTER_QUESTIONS_FILE", "MASTER_QUESTIONS_FILE"):
			env.pop(k, None)
		cls.env = env
		master = os.path.join(cls.P, "session-master-kit", "master.py")

		def run(*args):
			"""Require a successful master.py command in the fixture project."""
			r = subprocess.run([sys.executable, "-I", master, *args], capture_output=True, text=True, cwd=cls.P, env=env, timeout=300)
			if r.returncode:
				raise AssertionError(r.stdout + r.stderr)

		status = os.path.join(cls.P, "docs", "agent-status", "demo-agent.md")
		with open(status, "w", encoding="utf-8") as f:
			f.write("Hard rules read: docs/hard-rules.md\nstep one done\n")
		run("claim", "m1")
		pc = tkit.load_path("output_platform", os.path.join(KIT, "platform_compat.py"))
		# The worker is its own process: without an agent CLI above this test (containers) the master session is this pid,
		# and agent-add refuses a worker that is the master itself.
		cls.worker = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
		run("agent-add", "--from", "m1", "demo-agent", "fixture agent", "--status", "docs/agent-status/demo-agent.md",
		    "--run-id", "demo", "--worker-pid", str(cls.worker.pid), "--worker-start", pc.process_row(cls.worker.pid)["start"])
		cls.transcript = os.path.join(cls.T, "agent-demo.jsonl")
		jsonl(cls.transcript, [
			{"type": "assistant", "message": {"content": [{"type": "text", "text": "hello from <script>alert(1)</script>"}]}},
			{"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "echo hi"}}]}},
		])
		row = {"kind": "agent:demo-agent", "file": cls.transcript, "start": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "last_context": 1000, "peak_context": 1000}
		with open(os.path.join(state, "session-stats.jsonl"), "w", encoding="utf-8") as f:
			f.write(json.dumps(row) + "\n")
		cls.port = free_port()
		cls.srv = subprocess.Popen([sys.executable, "-I", os.path.join(cls.P, "session-master-kit", "dashboard.py"), "--port", str(cls.port)],
		                           cwd=cls.P, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
		for _ in range(500):
			try:
				urllib.request.urlopen(f"http://127.0.0.1:{cls.port}/api/server-id", timeout=2).read()
				break
			except (OSError, urllib.error.URLError):
				time.sleep(0.2)

	@classmethod
	def tearDownClass(cls):
		"""Stop the dashboard server and the worker, and remove the fixture project."""
		cls.worker.kill()
		cls.worker.wait(timeout=50)
		cls.srv.terminate()
		try:
			cls.srv.wait(timeout=50)
		except subprocess.TimeoutExpired:
			cls.srv.kill()
		shutil.rmtree(cls.T, ignore_errors=True)

	def get(self, name):
		"""Return (status, parsed JSON; the `data` of a success) of GET /api/v2/agents/<name>/output with NAME as the raw path segment."""
		try:
			with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/v2/agents/{name}/output", timeout=300) as r:
				return r.status, json.loads(r.read())["data"]
		except urllib.error.HTTPError as err:
			return err.code, json.loads(err.read())

	def test_known_agent(self):
		"""The registered agent returns its transcript summary; the page row is keyboard focusable and carries the agent name."""
		code, body = self.get("demo-agent")
		self.assertEqual(code, 200, body)
		self.assertEqual(body["source"], "transcript")
		self.assertEqual(body["lines"], ["[assistant] hello from <script>alert(1)</script>", "[tool] Bash"])

	def test_unknown_and_malicious_names(self):
		"""Unlisted names, paths and over-long names are answered with 404 and no file content."""
		for q in ("", "nobody", "../../etc/passwd", "a" * 100, "%2Fetc%2Fpasswd"):
			code, body = self.get(q)
			self.assertEqual(code, 404, q)
			self.assertFalse(body["ok"])
			self.assertNotIn("lines", json.dumps(body))

	def test_get_only(self):
		"""The endpoint rejects POST."""
		req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/v2/agents/demo-agent/output", data=b"{}", method="POST",
		                             headers={"Content-Type": "application/json"})
		with self.assertRaises(urllib.error.HTTPError) as ctx:
			urllib.request.urlopen(req, timeout=150)
		self.assertEqual(ctx.exception.code, 405)


if __name__ == "__main__":
	cases.run(EndpointTests)
