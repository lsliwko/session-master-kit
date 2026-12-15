#!/usr/bin/env python3
"""Regression tests for the state, hook and watcher fixes (file claims between agents, archive, inbox, after-demo watcher, "agent
finished" step, protected-file paths, option checks). Every test builds its own temporary project and state folder.
Usage: python3 test-kit-state-fixes.py [KIT_PROJECT_ROOT] [-v]"""
import atexit
import importlib.util
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
	sys.argv = [sys.argv[0]] + sys.argv[2:]
KIT_SRC = os.path.join(ROOT, "session-master-kit")
TMP = tempfile.mkdtemp(prefix="kit-statefix-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
_KEEP = []	# helper processes started by the tests


def _kill_helpers():
	"""Stop every helper process the tests started."""
	for p in _KEEP:
		try:
			p.kill()
			p.wait(timeout=5)
		except Exception:
			pass


atexit.register(_kill_helpers)


def sleeper():
	"""A live process that stands for the agent session (its pid is the session pid of the project)."""
	p = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(600)"])
	_KEEP.append(p)
	return p


def write(path, text):
	"""Write TEXT to PATH (parents created)."""
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "w", encoding="utf-8", newline="") as f:
		f.write(text)


def read(path):
	"""The text of PATH, "" when missing."""
	try:
		with open(path, encoding="utf-8", errors="replace") as f:
			return f.read()
	except OSError:
		return ""


class Proj:
	"""A temporary project with a copy of the kit, its own state folder and a live session pid."""
	n = 0

	def __init__(self, extra_config=None):
		"""Make the project and its empty state folder."""
		Proj.n += 1
		self.root = os.path.join(TMP, "p%d" % Proj.n)
		self.state = os.path.join(TMP, "s%d" % Proj.n)
		os.makedirs(os.path.join(self.root, "docs", "agent-status"))
		os.makedirs(self.state)
		self.kit = os.path.join(self.root, "session-master-kit")
		shutil.copytree(KIT_SRC, self.kit, ignore=shutil.ignore_patterns("__pycache__", "plugins", ".state", "session-master-config.json",
		                                                              "session-master.json"))
		if extra_config:
			write(os.path.join(self.root, ".claude", "session-master-config.json"), json.dumps(extra_config))
		self.session = sleeper()
		self.env = {k: v for k, v in os.environ.items() if not any(t in k for t in ("MASTER", "PROJECT_DIR", "SESSION_ID", "SESSION_PID", "CODEX",
		                                                                         "GEMINI", "ANTIGRAVITY", "WRITE_GATE", "CONTEXT_CAP", "REREAD", "SMK_"))}
		self.env.update(CLAUDE_MASTER_DIR=self.state, SESSION_MASTER_DIR=self.state, CLAUDE_PROJECT_DIR=self.root,
		                SESSION_MASTER_PROJECT_DIR=self.root, MASTER_NO_STATS="1", MASTER_NO_CAFFEINE="1", MASTER_NO_BUILD_CHECK="1",
		                MASTER_NO_PLUGINS="1", SMK_QUOTA_CACHE_ONLY="1", SESSION_MASTER_NO_TASK_LOOP="1", SESSION_MASTER_HELPER_LLM="0",
		                SESSION_MASTER_PID=str(self.session.pid), SESSION_MASTER_SESSION_ID="sess-A", CLAUDE_CODE_SESSION_ID="sess-A",
		                PYTHONIOENCODING="utf-8", HOME=os.path.join(TMP, "home"), AFTER_DEMO_POLL="0.2")
		os.makedirs(self.env["HOME"], exist_ok=True)

	def run(self, *args, script="master.py", stdin=None, env=None, timeout=60):
		"""Run a kit script of the project copy; the result carries returncode, stdout, stderr."""
		e = dict(self.env)
		e.update(env or {})
		return subprocess.run([sys.executable, "-I", os.path.join(self.kit, script)] + [str(a) for a in args], cwd=self.root, env=e,
		                      input=stdin if stdin is None or isinstance(stdin, str) else json.dumps(stdin), capture_output=True, text=True,
		                      timeout=timeout, errors="replace")

	def p(self, *rel):
		"""Path inside the project."""
		return os.path.join(self.root, *rel)

	def s(self, *rel):
		"""Path inside the state folder."""
		return os.path.join(self.state, *rel)

	def hook(self, tool, path=None, command=None, agent_id=None):
		"""Run the PreToolUse hook for a tool call; return (blocked, text)."""
		inp = {"file_path": path, "content": "x"} if path else {"command": command}
		pay = {"session_id": "sess-A", "hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": inp}
		if agent_id:
			pay["agent_id"] = agent_id
			pay["agent_type"] = "x"
		r = self.run("hook", stdin=pay)
		text = r.stdout + r.stderr
		return (r.returncode != 0 or '"deny"' in text), text

	def registry(self):
		"""The process registry (list of dicts)."""
		try:
			return json.loads(read(self.s("procs.json")) or "[]")
		except ValueError:
			return []


class FileClaims(unittest.TestCase):
	"""Claims of files by agents of one session."""
	def test_h1_owner_decides(self):
		"""Two agents of one session cannot claim the same file; the hook lets only the owner edit a claimed file."""
		P = Proj()
		self.assertEqual(P.run("lock-files", "agent-A", "src/x.py").returncode, 0)
		self.assertNotEqual(P.run("lock-files", "agent-B", "src/x.py").returncode, 0, "B took A's claim")
		self.assertEqual(P.run("lock-files", "agent-A", "src/x.py").returncode, 0, "the owner re-locks its own file")
		self.assertEqual(P.run("lock-files", "agent-A", "src/y.py").returncode, 0)
		y = P.p("src", "y.py")
		self.assertTrue(P.hook("Edit", y, agent_id="agent-B")[0], "B edits a file claimed by A")
		self.assertFalse(P.hook("Edit", y, agent_id="agent-A")[0], "the owner edits its own file")
		self.assertFalse(P.hook("Edit", y)[0], "the session itself (no agent id) keeps passing")

	def test_h1_registered_name_and_windows_path(self):
		"""The claim owner may be the registered job name of the agent id; a Windows-style path names the same claim."""
		P = Proj()
		write(P.p("docs/agent-status/job.md"), "- x\n")
		P.run("agent-add", "--from", "me", "job", "what", "--status", "docs/agent-status/job.md")
		reg = P.registry()
		reg[-1]["agent_id"] = "a1b2c3d4e5"
		write(P.s("procs.json"), json.dumps(reg))
		self.assertEqual(P.run("lock-files", "job", "src/z.py").returncode, 0)
		self.assertFalse(P.hook("Edit", P.p("src", "z.py"), agent_id="a1b2c3d4e5")[0])
		self.assertTrue(P.hook("Edit", "src\\z.py", agent_id="other-agent")[0], "Windows-style relative path")
		self.assertTrue(P.hook("Edit", "src\\z.py", agent_id="other-agent")[0])


class ArchiveAndKeep(unittest.TestCase):
	"""archive and the keep list."""
	def test_h2_m4_running_agent_and_keep_list(self):
		"""archive refuses a RUNNING agent (unless --force) and never removes the folder of a keep-list job."""
		agents = os.path.join(TMP, "agents-cache")
		P = Proj({"tooling": {"agent_cache_dir": agents}})
		wd = os.path.join(agents, "job-20261215")
		write(os.path.join(wd, "unsaved.txt"), "work")
		write(P.p("docs/agent-status/job-20261215.md"), "- started\n")
		r = P.run("agent-add", "--from", "me", "job-20261215", "what", "--status", "docs/agent-status/job-20261215.md", "--work-dir", wd)
		self.assertEqual(r.returncode, 0, r.stderr)
		r = P.run("archive", "job")
		self.assertIn("not archived", r.stdout)
		self.assertTrue(os.path.isdir(wd), "the work folder of a RUNNING agent was removed")
		self.assertFalse(any(e.get("archived") for e in P.registry()))
		write(P.p("docs/agent-status/job-20261215.md"), "- started\n- fix ready to install\nSTATUS: DONE\n")
		P.run("status-all")
		r = P.run("archive", "job")
		self.assertTrue(os.path.isdir(wd), "the folder of a keep-list job was removed: " + r.stdout)
		self.assertIn("keep-list", r.stdout)
		self.assertTrue(any(e.get("archived") for e in P.registry()))


class Inbox(unittest.TestCase):
	"""Posts and inbox reads."""
	def test_m1_invalid_byte_does_not_fail_post(self):
		"""One invalid UTF-8 byte in the inbox: post succeeds and numbers the post by its line."""
		P = Proj()
		self.assertEqual(P.run("post", "--from", "x", "hello").returncode, 0)
		with open(P.s("master-inbox.jsonl"), "ab") as f:
			f.write(b'{"ts":"","from":"y","text":"caf\xe9"}\n')
		r = P.run("post", "--from", "x", "hello2")
		self.assertEqual(r.returncode, 0, r.stderr)
		self.assertIn("posted #3", r.stdout)


class ModuleUnits(unittest.TestCase):
	"""Functions called in-process, in a state folder of their own."""
	@classmethod
	def setUpClass(cls):
		"""Load the kit modules with an isolated environment."""
		iso = os.path.join(TMP, "mod")
		os.makedirs(iso)
		cls.old_env = dict(os.environ)
		os.environ["SESSION_MASTER_DIR"] = os.path.join(iso, "state")
		os.environ["MASTER_LEDGER_FILE"] = os.path.join(iso, "ledger.jsonl")
		cls.kit = os.path.join(iso, "project", "session-master-kit")
		shutil.copytree(KIT_SRC, cls.kit, ignore=shutil.ignore_patterns("__pycache__", "plugins", ".state", "session-master-config.json",
		                                                              "session-master.json"))
		spec = importlib.util.spec_from_file_location("statefix_master", os.path.join(cls.kit, "master.py"))
		cls.M = importlib.util.module_from_spec(spec)
		sys.modules["statefix_master"] = cls.M
		spec.loader.exec_module(cls.M)

	@classmethod
	def tearDownClass(cls):
		"""Restore the environment."""
		os.environ.clear()
		os.environ.update(cls.old_env)

	def test_m9_protected_paths_are_compared_as_paths(self):
		"""The hook's protected-file check compares normalised absolute paths, not path endings."""
		M = self.M
		prot = "/".join(["docs", "handover.md"])
		with mock.patch.object(M, "REPO", os.path.join(TMP, "repo")), mock.patch.object(M, "PROTECTED_FILES", (prot,)):
			repo = M.REPO
			for ok in (prot, repo + "/docs/handover.md", repo + "/docs/./handover.md", repo + "/docs//handover.md", "docs\\handover.md",
			           repo + "/Docs/Handover.md" if M.PC.path_key("A") == "a" else repo + "/docs/x/../handover.md"):
				self.assertTrue(M._is_protected_path(ok), ok)
			for no in ("/other/repo/docs/handover.md", repo + "/xdocs/handover.md", repo + "/docs/handover.md.bak"):
				self.assertFalse(M._is_protected_path(no), no)
			self.assertTrue(M.writes_protected("echo x > docs/./handover.md"))
			self.assertTrue(M.writes_protected("cd docs && echo x > handover.md"))
			self.assertTrue(M.writes_protected("cp /tmp/a docs//handover.md"))
			self.assertFalse(M.writes_protected("cp docs/handover.md /tmp/x"))
			self.assertFalse(M.writes_protected("cat docs/handover.md"))
			self.assertTrue(M.writes_protected("sed -i s/a/b/ docs/handover.md"))

	def test_m17_inbox_looks_up_the_session_once(self):
		"""inbox_collapse asks for the session process once for all posts."""
		M = self.M
		unread = [(i, {"ts": "t", "from": "x", "pid": 1, "text": "post %d" % i}) for i in range(1, 60)]
		lock = {"name": "m", "pid": 5, "lstart": ""}
		calls = []
		with mock.patch.object(M, "owner_state", return_value="alive"), mock.patch.object(M, "session_pid", side_effect=lambda *a: calls.append(1) or 5):
			M.inbox_collapse(unread, False, lock)
		self.assertEqual(len(calls), 1)

	def test_l6_probe_is_not_a_running_watcher(self):
		"""A process that holds the watcher lock for a moment does not make the watcher "running"."""
		M = self.M
		os.makedirs(M.STATE_DIR, exist_ok=True)
		fd = open(M.AFTER_WATCH_LOCK, "a+")
		try:
			self.assertTrue(M.lock_try(fd))
			self.assertFalse(M._watcher_running())
			M._write_json(M.AFTER_WATCH_PID, {"pid": os.getpid(), "lstart": M.proc_start_time(os.getpid())})
			self.assertTrue(M._watcher_running())
			M.lock_un(fd)
		finally:
			fd.close()

	def test_m5_task_key_matches_whole_number(self):
		"""session-stats agent-tokens t1 does not take the row of t14-..."""
		spec = importlib.util.spec_from_file_location("statefix_stats", os.path.join(KIT_SRC, "session-stats.py"))
		S = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(S)
		rows = [{"kind": "agent:T14 other", "file": "agent-aaa.jsonl", "input": 100, "cache_creation": 0, "output": 0, "model": "m", "start": "2"}]
		out = io.StringIO()
		with mock.patch.object(S, "_read_rows", return_value=rows), mock.patch("sys.stdout", out):
			S.agent_tokens("t1")
			self.assertEqual(out.getvalue(), "")
			S.agent_tokens("t14")
		self.assertTrue(out.getvalue().startswith("100 "))


class AfterDemo(unittest.TestCase):
	"""The watcher that runs commands after a demo."""
	def _wait_gone(self, pid, secs=15):
		"""Wait until process PID ends."""
		end = time.time() + secs
		while time.time() < end:
			try:
				os.kill(pid, 0)
			except OSError:
				return True
			time.sleep(0.2)
		return False

	def test_m2_cleared_command_does_not_run(self):
		"""A command cleared while the watcher waits is not run (real watcher process)."""
		P = Proj()
		game = sleeper()
		out = P.s("ran.txt")
		r = P.run("after-demo", "--pid", game.pid, "echo ran >> '%s'" % out)
		self.assertEqual(r.returncode, 0, r.stderr)
		time.sleep(1.0)
		self.assertEqual(P.run("after-demo-clear").returncode, 0)
		game.kill()
		game.wait()
		time.sleep(3.0)
		self.assertFalse(os.path.exists(out), "the cleared command ran")

	def test_m3_killed_watcher_does_not_repeat_a_command(self):
		"""A watcher killed while its command runs: the next watcher does not run that command again."""
		P = Proj()
		game = sleeper()
		out = P.s("ran.txt")
		P.run("after-demo", "--pid", game.pid, "echo ran >> '%s'; sleep 4" % out)
		time.sleep(1.0)
		watcher = next(e["pid"] for e in P.registry() if "after-demo queue watcher" in (e.get("what") or ""))
		game.kill()
		game.wait()
		time.sleep(2.0)
		self.assertEqual(read(out).count("ran"), 1)
		os.kill(watcher, signal.SIGKILL)
		time.sleep(0.5)
		g2 = sleeper()
		P.run("after-demo", "--pid", g2.pid, "true")
		g2.kill()
		g2.wait()
		time.sleep(5.0)
		self.assertEqual(read(out).count("ran"), 1, "the command ran again")


class AgentFinished(unittest.TestCase):
	"""The shared step for a finished agent."""
	def _agent(self, P, job, task=None):
		"""Register agent JOB with a status file."""
		write(P.p("docs/agent-status/%s.md" % job), "- started\n")
		args = ["agent-add", "--from", "me", job, "what", "--status", "docs/agent-status/%s.md" % job]
		self.assertEqual(P.run(*args).returncode, 0)

	def test_m6_m7_m8_status_close(self):
		"""An agent closed through its status file: claims released, working time kept, proc-wait still reports it."""
		P = Proj()
		self._agent(P, "j4")
		self.assertEqual(P.run("lock-files", "j4", "src/a.py").returncode, 0)
		time.sleep(2.2)
		write(P.p("docs/agent-status/j4.md"), "- x\nSTATUS: DONE\n")
		P.run("status-all")
		self.assertIn("no active file locks", P.run("file-locks").stdout, "M8: the claim of the finished agent stayed")
		r = P.run("proc-wait", timeout=30)
		self.assertIn("AGENT j4 DONE", r.stdout, "M6: " + r.stdout)
		r = P.run("agent-done", "j4", "--tokens", "1000", "--model", "m", "--kind", "x")
		self.assertEqual(r.returncode, 0, r.stderr)
		rows = [json.loads(l) for l in read(P.s("token-ledger.jsonl")).splitlines() if l.strip()]
		self.assertGreaterEqual(rows[-1].get("seconds", -1), 2, "M7: " + str(rows[-1]))
		self.assertTrue(P.run("agent-done", "j4", "--tokens", "1000").returncode == 0, "twice")

	def test_l1_unknown_option(self):
		"""agent-done with an unknown option exits 2 and changes nothing."""
		P = Proj()
		self._agent(P, "j5")
		r = P.run("agent-done", "j5", "--tokns", "5")
		self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
		self.assertFalse(any(e.get("done") for e in P.registry()))

	def test_l18_live_unregistered_pid_is_waited_for(self):
		"""proc-wait PID of a live process that is not registered keeps waiting."""
		P = Proj()
		target = sleeper()
		with self.assertRaises(subprocess.TimeoutExpired):
			P.run("proc-wait", target.pid, timeout=4)


class AgentEnd(unittest.TestCase):
	"""Every path that ends an agent: claims, token rows, task events, plugin event, work folder; also when paths follow each other."""
	PLUGIN = ('import json, os\n\n\ndef register(api):\n\tdef rec(p):\n\t\twith open(os.path.join(os.path.dirname(__file__), "events.txt"), "a") as f:\n'
	          '\t\t\tf.write(json.dumps({k: p.get(k) for k in ("event", "agent", "tokens", "model", "kind", "tasks", "reason", "update")}) + "\\n")\n'
	          '\tapi.on("agent_done", rec)\n')

	def setUp(self):
		"""A project with an event-recording plugin, an open task 1 and the agent `job-x` (id `aid123`, work folder, claims)."""
		self.agents = os.path.join(os.path.realpath(TMP), "agents-%d" % Proj.n)
		self.P = P = Proj({"tooling": {"agent_cache_dir": self.agents}})
		P.env["MASTER_NO_PLUGINS"] = "0"
		write(os.path.join(P.kit, "plugins", "rec.py"), self.PLUGIN)
		self.assertEqual(P.run("claim", "boss").returncode, 0)
		self.assertEqual(P.run("t-add", "--title", "A task", "text").returncode, 0)
		self.wd = os.path.join(self.agents, "job-x")
		self.add("job-x")

	def add(self, job):
		"""Register agent JOB for task 1 with a work folder, an agent id and one claim under its name and one under its id."""
		P = self.P
		wd = os.path.join(self.agents, job)
		write(os.path.join(wd, "log.txt"), "x")
		write(P.p("docs/agent-status", job + ".md"), "- started\n")
		r = P.run("agent-add", "--from", "boss", job, "what", "--status", "docs/agent-status/%s.md" % job, "--work-dir", wd, "--task", "1")
		self.assertEqual(r.returncode, 0, r.stderr)
		self.change(job, agent_id="aid123")
		self.assertEqual(P.run("lock-files", job, "src/a.py").returncode, 0)
		self.assertEqual(P.run("lock-files", "aid123", "src/b.py").returncode, 0)

	def change(self, job, **fields):
		"""Set FIELDS on the registry entry of JOB (None removes a field)."""
		reg = self.P.registry()
		for e in reg:
			if e.get("agent") == job:
				e.update(fields)
				for k in [k for k, v in fields.items() if v is None]:
					del e[k]
		write(self.P.s("procs.json"), json.dumps(reg))

	def entry(self, job="job-x"):
		"""The registry entry of JOB."""
		return next(e for e in self.P.registry() if e.get("agent") == job)

	def events(self):
		"""The agent_done events the plugin received."""
		return [json.loads(l) for l in read(os.path.join(self.P.kit, "plugins", "events.txt")).splitlines()]

	def claims(self):
		"""The claimed paths."""
		return sorted(json.loads(read(self.P.s("file-locks.json")) or "{}"))

	def rows(self):
		"""The token ledger rows."""
		return [json.loads(l) for l in read(self.P.s("token-ledger.jsonl")).splitlines()]

	def close_status(self, job="job-x", line="STATUS: DONE"):
		"""Write LINE as the last line of the status file of JOB."""
		write(self.P.p("docs/agent-status", job + ".md"), "- started\n%s\n" % line)

	def orphan(self):
		"""Make the session of the agent look gone (a pid that is not in use)."""
		self.change("job-x", pid=2 ** 22 + 7, lstart="Thu Jan  1 00:00:01 1970")

	def done(self, *args):
		"""Run agent-done for job-x; return its output."""
		r = self.P.run("agent-done", "job-x", *args)
		self.assertEqual(r.returncode, 0, r.stderr)
		return r.stdout

	def test_agent_done(self):
		"""agent-done: claims, registry, token row, task event, plugin event, output order; the folder of an open task stays."""
		out = self.done("--tokens", "1000", "--model", "m", "--kind", "code", "--seconds", "30")
		self.assertTrue(out.startswith("agent job-x marked done (1,000 tokens, m, code)\n"), out)
		self.assertNotIn("src/a.py", self.claims())
		e = self.entry()
		self.assertTrue(e["done"] and e["ended"])
		self.assertNotIn("done_by", e)
		row = self.rows()
		self.assertEqual([(r["agent"], r["tokens"], r["seconds"], r["tasks"]) for r in row], [("job-x", 1000, 30, [1])])
		ev = self.events()
		self.assertEqual([(x["agent"], x["tokens"], x["model"], x["kind"], x["tasks"]) for x in ev], [("job-x", 1000, "m", "code", [1])])
		ledger = [json.loads(l) for l in read(self.P.p("docs", "ledger.jsonl")).splitlines()]
		self.assertEqual([(x["tokens"], x["agent"]) for x in ledger if x.get("event") == "tokens"], [(1000, "job-x")])
		self.assertFalse(any(x.get("event") == "done" for x in ledger), "agent-done closed the task")
		self.assertIn("linked task still open (T1)", out)
		self.assertTrue(os.path.isdir(self.wd))

	def test_agent_done_removes_the_folder(self):
		"""agent-done removes the work folder of an agent without an open task."""
		self.change("job-x", tasks=None)
		self.assertIn("work dir removed", self.done())
		self.assertFalse(os.path.exists(self.wd))

	def test_agent_done_by_id_and_unregistered(self):
		"""agent-done with the agent id closes the entry; an unknown name warns and still sends the event."""
		self.P.run("agent-done", "aid123", "--tokens", "5")
		self.assertTrue(self.entry()["done"])
		r = self.P.run("agent-done", "nobody", "--tokens", "5")
		self.assertIn("not in the registry", r.stderr)
		self.assertEqual([x["agent"] for x in self.events()], ["aid123", "nobody"])

	def seen(self):
		"""(reason, tokens, update) of every received event."""
		return [(x["reason"], x["tokens"], x["update"]) for x in self.events()]

	def test_agent_done_twice(self):
		"""A second agent-done sends no event, except for the first known token count; the end time stays."""
		self.done()
		ended = self.entry()["ended"]
		time.sleep(1.1)
		self.done()
		self.assertEqual(self.seen(), [("agent-done", None, None)])
		self.assertIn("(42 tokens", self.done("--tokens", "42"))
		self.assertIn("(42 tokens", self.done("--tokens", "43"))	# the ledger row stays single (T293)
		self.assertEqual(self.seen(), [("agent-done", None, None), ("agent-done", 42, True)])
		self.assertEqual(self.entry()["ended"], ended)
		self.assertEqual(self.claims(), [])

	def test_status_file(self):
		"""A final STATUS line: claims under name and id released, one event, folder kept by status-all; agent-done adds the token count."""
		self.close_status(line="STATUS: FAILED no disk")
		for _ in range(2):
			self.assertEqual(self.P.run("status-all").returncode, 0)
		self.assertEqual(self.P.run("procs").returncode, 0)
		e = self.entry()
		self.assertEqual((e["done"], e["done_by"], e["final"]), (True, "status file", "STATUS: FAILED no disk"))
		self.assertTrue(e["finished"])
		self.assertEqual(self.claims(), [])
		self.assertEqual(self.seen(), [("status file", None, None)])
		self.assertEqual(self.events()[0]["tasks"], [1])
		self.assertEqual(self.rows(), [])
		self.assertTrue(os.path.isdir(self.wd))
		self.done("--tokens", "7")
		self.done("--tokens", "7")
		self.assertEqual(self.seen(), [("status file", None, None), ("agent-done", 7, True)])
		self.assertEqual(self.entry()["done_by"], "status file")

	def test_proc_wait(self):
		"""proc-wait ends an agent with a final STATUS line like the other paths and announces it once."""
		self.close_status()
		self.assertIn("AGENT job-x DONE (status file)", self.P.run("proc-wait", timeout=30).stdout)
		self.assertEqual(self.seen(), [("status file", None, None)])
		self.assertEqual(self.claims(), [])
		self.assertIn("nothing to watch", self.P.run("proc-wait", timeout=30).stdout)
		self.assertEqual(len(self.events()), 1)

	def test_orphan(self):
		"""An agent whose session is gone: ended + orphaned, claims released, folder kept, no event until it really ends."""
		self.orphan()
		out = self.P.run("proc-wait", timeout=30).stdout
		self.assertIn("AGENT job-x ORPHANED", out)
		e = self.entry()
		self.assertTrue(e["orphaned"] and e["ended"])
		self.assertFalse(e.get("done") or e.get("finished"))
		self.assertEqual((self.claims(), self.events()), ([], []))
		self.assertTrue(os.path.isdir(self.wd))
		self.close_status()
		self.P.run("status-all")
		self.assertEqual(self.seen(), [("status file", None, None)])
		e = self.entry()
		self.assertTrue(e["done"])
		self.assertNotIn("orphaned", e)

	def test_archive(self):
		"""archive: a refused RUNNING agent is untouched; a forced one loses its claims and sends one event; --keep-dir keeps the folder."""
		self.P.run("archive", "job-x")
		self.assertEqual((len(self.claims()), self.events()), (2, []))
		out = self.P.run("archive", "job-x", "--force", "--keep-dir").stdout
		self.assertEqual(out, "archived 1 agent(s): job-x\n")
		self.assertEqual((self.claims(), self.seen()), ([], [("archived", None, None)]))
		e = self.entry()
		self.assertTrue(e["archived"] and e["finished"])
		self.assertNotIn("done", e)
		self.assertTrue(os.path.isdir(self.wd))
		self.P.run("archive", "job-x", "--force")
		self.P.run("status-all")
		self.assertEqual(len(self.events()), 1)

	def test_archive_after_the_end(self):
		"""archive of an agent that already ended sends nothing again and removes its folder as before."""
		self.close_status()
		self.P.run("status-all")
		self.assertIn("work dir removed", self.P.run("archive", "job-x").stdout)
		self.assertEqual(self.seen(), [("status file", None, None)])

	def test_entries_without_marker(self):
		"""Entries done before the marker existed: status-all and archive stay silent, agent-done sends its event once."""
		self.change("job-x", done=True, ended="2026-01-01 00:00:00")
		self.close_status()
		self.P.run("status-all")
		self.assertEqual(self.events(), [])
		self.done("--tokens", "5")
		self.done("--tokens", "5")
		self.assertEqual(self.seen(), [("agent-done", 5, None)])
		self.change("job-x", finished=None, finished_tokens=None)
		self.P.run("archive", "job-x")
		self.assertEqual(len(self.events()), 1)
		self.assertNotIn("finished", self.entry())

	def test_registered_again(self):
		"""The same job name registered again is a new run with its own event."""
		self.done("--tokens", "5")
		self.add("job-x")
		self.assertNotIn("finished", self.entry())
		self.done("--tokens", "6")
		self.assertEqual(self.seen(), [("agent-done", 5, None), ("agent-done", 6, None)])

	def test_parallel_ends(self):
		"""Several commands that notice the same end at the same time send one event."""
		self.close_status()
		cmd = [sys.executable, "-I", os.path.join(self.P.kit, "master.py"), "status-all"]
		ps = [subprocess.Popen(cmd, cwd=self.P.root, env=self.P.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for _ in range(5)]
		self.assertEqual([p.wait(timeout=60) for p in ps], [0] * 5)
		self.assertEqual(self.seen(), [("status file", None, None)])


class SmallFixes(unittest.TestCase):
	"""Small fixes of single commands."""
	def test_l2_brief_write_existing_changes_nothing(self):
		"""brief --write EXISTING exits before it registers the agent."""
		P = Proj()
		wd = os.path.join(TMP, "agents-brief", "somejob")
		f = os.path.join(TMP, "exists-brief.md")
		write(f, "x")
		r = P.run("brief", "somejob", "--write", f, "--work-dir", wd)
		self.assertNotEqual(r.returncode, 0)
		self.assertFalse(os.path.exists(wd), "the work folder was created")
		self.assertEqual([e for e in P.registry() if e.get("agent") == "somejob"], [])

	def test_l14_close_status_only_in_status_folder(self):
		"""close-status refuses a file outside the status folder."""
		P = Proj()
		write(P.p("README.md"), "readme\n")
		r = P.run("close-status", P.p("README.md"), "why")
		self.assertNotEqual(r.returncode, 0)
		self.assertEqual(read(P.p("README.md")), "readme\n")

	def test_l11_reread_guard_counts_per_agent(self):
		"""Three sub-agents reading one file once each do not trigger the nudge; one agent reading it 3 times does."""
		P = Proj()
		f = P.p("data.txt")
		write(f, "x\n")

		def read_as(agent):
			"""Run the hook for one Read by AGENT; return its output."""
			pay = {"session_id": "sess-A", "hook_event_name": "PostToolUse", "tool_name": "Read", "tool_input": {"file_path": f}}
			pay["agent_id"] = agent
			return P.run(script="reread-guard-hook.py", stdin=pay, env={"REREAD_GUARD": "1", "REREAD_GUARD_THRESHOLD": "3"})
		outs = [read_as(a).stdout for a in ("a1", "a2", "a3")]
		self.assertFalse(any("read" in o.lower() and "3" in o for o in outs), outs)
		outs = [read_as("b1").stdout for _ in range(3)]
		self.assertTrue(any("data.txt" in o for o in outs), outs)


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]] + sys.argv[1:])
