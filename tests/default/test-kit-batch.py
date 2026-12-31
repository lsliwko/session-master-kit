#!/usr/bin/env python3
"""`master.py batch`: the batch list, the waiting time (quiet time, running coding agents, latest start, settings), urgent changes,
`start --now`, `delay`, master-only writes, the inbox-wait clock and the joint-review note in t-list. Temp folders only.
Usage: python3 -I test-kit-batch.py [KIT_ROOT]"""
import atexit
import json, os, shutil, subprocess, sys, tempfile, time, unittest
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
T = tempfile.mkdtemp(prefix="kitbatch-")
atexit.register(shutil.rmtree, T, ignore_errors=True)
PROJ = os.path.join(T, "proj")
STATE = os.path.join(T, "state")
os.makedirs(os.path.join(PROJ, ".claude"))
tkit.copy_kit(os.path.join(PROJ, "session-master-kit"), tkit.kit_dir(root=ROOT), skip=("__pycache__", ".DS_Store", ))
ENV = tkit.clean_env(CLAUDE_PROJECT_DIR=PROJ, CLAUDE_MASTER_DIR=STATE, SESSION_MASTER_DIR=STATE, CLAUDE_SESSION_PID=str(os.getpid()),
                     MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", SESSION_MASTER_SERVER="off", PYTHONIOENCODING="utf-8")


def run(*args, **env):
	"""Run master.py in the test project -> (exit code, output)."""
	r = subprocess.run([sys.executable, "-I", os.path.join(PROJ, "session-master-kit", "master.py")] + list(args), stdout=subprocess.PIPE,
	                   stderr=subprocess.STDOUT, env=dict(ENV, **env), cwd=PROJ, timeout=1500)
	return r.returncode, r.stdout.decode("utf-8", "replace")


class Batch(unittest.TestCase):
	"""Adding changes to a batch and deciding when it starts."""
	def setUp(self):
		"""Start from an empty state."""
		shutil.rmtree(STATE, ignore_errors=True)
		for name in ("docs", ".smk"):
			shutil.rmtree(os.path.join(PROJ, name), ignore_errors=True)
		os.makedirs(STATE)
		self.config({})
		self.ok("claim", "boss")
		self.patch = os.path.join(T, "p.patch")
		tkit.write(self.patch, "--- a/x\n+++ b/x\n@@ -0,0 +1 @@\n+x\n")

	def config(self, batch):
		"""Write the batch settings of the test project."""
		tkit.write(os.path.join(PROJ, "session-master-kit", "session-master-config.json"), json.dumps({"batch": dict(batch, auto_check=False)}))	# the detached check would write into the next test's state; test-kit-batch-check.py has it

	def ok(self, *args):
		"""Run a command that must succeed and return its output."""
		code, out = run(*args)
		self.assertEqual(code, 0, out)
		return out

	def record(self):
		"""Return the recorded batches."""
		return json.loads(tkit.read(os.path.join(STATE, "batches.json")))["batches"]

	def age(self, seconds):
		"""Move the recorded times of all changes SECONDS into the past."""
		path = os.path.join(STATE, "batches.json")
		data = json.loads(tkit.read(path))
		for batch in data["batches"].values():
			for change in batch["changes"]:
				change["added"] -= seconds
		tkit.write(path, json.dumps(data))

	def add(self, job, *more):
		"""Add a job's change to the batch."""
		return self.ok("batch", "add", job, "--patch", self.patch, *more)

	def test_quiet_time_and_settings(self):
		"""A batch waits for the quiet time and follows the settings."""
		self.assertIn("a is in batch 1", self.add("a", "--task", "3"))
		out = self.ok("batch")
		self.assertIn("batch 1 [home] waiting", out)
		self.assertIn("10 minutes without a new change", out)
		self.assertIn("a T3 patch", out)
		self.age(9 * 60)
		self.assertNotIn("started", self.ok("batch"))
		self.age(2 * 60)
		self.assertIn("batch 1 started", self.ok("batch"))
		self.assertIn("b is in batch 2", self.add("b"))	# a started batch takes no change
		self.config({"quiet_minutes": 0})
		self.assertIn("batch 2 started", self.ok("batch"))

	def test_running_agent_holds_until_latest_start(self):
		"""A running agent holds the start until the latest start time."""
		self.ok("agent-add", "--from", "boss", "coder", "work", "--status", "docs/agent-status/coder.md", "--no-work-dir")
		self.add("a")
		self.age(30 * 60)
		out = self.ok("batch")
		self.assertIn("still working: coder", out)
		self.assertNotIn("started", out)
		self.age(31 * 60)
		self.assertIn("batch 1 started", self.ok("batch"))

	def test_urgent_start_now_and_delay(self):
		"""An urgent change, `start --now` and `delay` decide the start."""
		self.assertIn("batch 1 started", self.add("a", "--urgent"))
		self.add("b")
		self.assertIn("batch 2 starts", self.ok("batch", "delay", "120", "wait", "for", "c"))
		self.age(70 * 60)	# past the latest start: an explicit delay holds
		out = self.ok("batch")
		self.assertIn("delayed by boss: wait for c", out)
		self.assertNotIn("batch 2 started", out)
		self.assertIn("batch 2 started", self.ok("batch", "start", "--now"))
		self.assertIn("started by boss", self.ok("batch"))
		code, out = run("batch", "start", "--now")
		self.assertNotEqual(code, 0)
		self.assertIn("no waiting batch", out)

	def row(self, agent, **fields):
		"""Change the registry row of AGENT."""
		path = os.path.join(STATE, "procs.json")
		rows = json.loads(tkit.read(path))
		for row in rows:
			if row.get("agent") == agent:
				row.update(fields)
		tkit.write(path, json.dumps(rows))

	def agent(self, name, **fields):
		"""Register an agent with the given record fields."""
		self.ok("agent-add", "--from", "boss", name, "work", "--status", "docs/agent-status/%s.md" % name, "--no-work-dir")
		self.row(name, **fields)

	def test_who_holds_the_start(self):
		"""Only agents that write the listed changes hold the start."""
		self.agent("reader", job_kind="review")
		self.agent("elsewhere", project_id="other")
		self.agent("a", tasks=[7])	# the writer of the listed change
		self.add("a")
		self.assertEqual(self.record()["1"]["changes"][0]["tasks"], [7])
		self.assertIn("10 minutes without a new change", self.ok("batch"))

	def test_quiet_time_counts_from_an_ended_agent_and_the_latest_start_wins(self):
		"""The quiet time runs from the end of the last agent, within the latest start."""
		self.agent("coder", done=True, ended=time.strftime("%Y-%m-%d %H:%M:%S"))
		self.add("a")
		self.age(30 * 60)
		self.assertNotIn("started", self.ok("batch"))	# quiet time runs from the end of the agent
		self.config({"quiet_minutes": 60, "max_minutes": 5})
		self.assertIn("batch 1 started", self.ok("batch"))

	def test_added_again(self):
		"""Adding a job again replaces its change."""
		self.add("a")
		self.age(300)
		first = self.record()["1"]["changes"][0]["added"]
		self.add("a", "--task", "4")
		changes = self.record()["1"]["changes"]
		self.assertEqual([(c["job"], c["added"], c["tasks"]) for c in changes], [("a", first, [4])])

	def test_urgent_after_a_delay_and_bad_arguments(self):
		"""An urgent change starts a delayed batch and bad arguments are refused."""
		self.add("a")
		self.ok("batch", "delay", "600")
		self.assertIn("batch 1 started", self.add("u", "--urgent"))
		self.add("b")
		code, out = run("batch", "delay", "-5")
		self.assertNotEqual(code, 0, out)
		code, out = run("batch", "add", "gone", "--patch", os.path.join(T, "none.patch"))
		self.assertIn("no such patch", out)
		tkit.write(os.path.join(T, "evil.patch"), "--- a/../../x\n+++ b/../../x\n@@ -0,0 +1 @@\n+x\n")
		code, out = run("batch", "add", "evil", "--patch", os.path.join(T, "evil.patch"))
		self.assertIn("unsafe path", out)
		self.assertNotIn("evil", json.dumps(self.record()))

	def test_started_batch_is_announced_once_and_posts_come_through(self):
		"""A started batch is announced once and posts still arrive."""
		self.add("a")
		self.age(11 * 60)
		wait = ("inbox-wait", "--pid", str(os.getpid()), "--hours", "0.003", "--every", "1", "--other-after", "0")
		self.assertIn("started: batch 1", self.ok(*wait))
		self.ok("post", "--from", "worker", "boss", "HELLO-POST")
		out = self.ok(*wait)
		self.assertIn("HELLO-POST", out)
		self.assertNotIn("started: batch", out)

	def test_only_the_master_writes(self):
		"""Only the master session changes the batch records."""
		self.add("a")
		before = self.record()
		for args in (("add", "z", "--patch", self.patch), ("start", "--now"), ("delay", "5")):
			code, out = run("batch", *args, SMK_AGENT_JOB="worker")
			self.assertNotEqual(code, 0, out)
			self.assertIn("master-only", out)
		self.assertEqual(self.record(), before)
		code, out = run("batch", "add", "nocopy")
		self.assertIn("no registered copy", out)

	def test_task_list_and_inbox_wait(self):
		"""The task list and inbox-wait show the batch."""
		self.ok("t-add", "--title", "one", "text")
		self.add("a", "--task", "1")
		self.assertIn("joint review: waiting (batch 1, starts ", self.ok("t-list"))
		self.age(11 * 60)
		out = self.ok("inbox-wait", "--pid", str(os.getpid()), "--hours", "0.005", "--every", "1")
		self.assertIn("started: batch 1", out)
		self.assertIn("joint review: running (batch 1, since ", self.ok("t-list"))


if __name__ == "__main__":
	unittest.main()
