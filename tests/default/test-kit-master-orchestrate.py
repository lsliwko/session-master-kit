#!/usr/bin/env python3
"""The example plugin master_orchestrate: the master session is kept to orchestration; everyone else is untouched."""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper)
sys.path.pop(0)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PLUGIN = os.path.join(ROOT, "examples", "plugins", "master_orchestrate.py")
CASES = os.path.join(ROOT, "tests", "data", "orchestrate-cases.json")
SETTINGS = "session-master-%s.json" % "config"
CODE_WRITE = {"file_path": "/p/src/Main.java", "old_string": "a", "new_string": "b"}


def clean_env(**extra):
	env = {k: v for k, v in os.environ.items() if not k.startswith(("SESSION_MASTER", "SMK_", "CLAUDE", "CODEX"))}
	return dict(env, SESSION_MASTER_WORK_ZONE="off", **extra)	# the fixture writes in temp folders


def copy_kit(to):
	shutil.copytree(os.path.join(ROOT, "session-master-kit"), to, ignore=shutil.ignore_patterns("__pycache__", "plugins"))


def load():
	spec = importlib.util.spec_from_file_location("master_orchestrate", PLUGIN)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


class Cases(unittest.TestCase):
	def test_thirty_calls(self):
		plugin = load()
		with open(CASES, encoding="utf-8") as f:
			cases = json.load(f)
		self.assertEqual(30, len(cases))
		for want, rule, tool, inp in cases:
			with self.subTest(tool=tool, input=inp):
				findings = plugin.classify(tool, inp, "/p", plugin.DEFAULTS)[0]
				refusal, hint = plugin.message(findings, plugin.DEFAULTS)
				self.assertEqual(want, "refuse" if refusal else "hint" if hint else "pass", findings)
				if rule:
					self.assertEqual(rule, findings[0][0], findings)


class Hook(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		cls.tmp = os.path.realpath(tempfile.mkdtemp(prefix="orchestrate-"))
		cls.project = os.path.join(cls.tmp, "project")
		cls.kit = os.path.join(cls.project, "session-master-kit")
		copy_kit(cls.kit)
		os.makedirs(os.path.join(cls.kit, "plugins"))
		shutil.copy(PLUGIN, os.path.join(cls.kit, "plugins"))
		cls.state = os.path.join(cls.tmp, "state")
		os.makedirs(cls.state)

	@classmethod
	def tearDownClass(cls):
		shutil.rmtree(cls.tmp, ignore_errors=True)

	def setUp(self):
		self.configure({})
		self.lock("sid-master")
		shutil.rmtree(os.path.join(self.state, "plugins"), ignore_errors=True)

	def env(self, **extra):
		return clean_env(SESSION_MASTER_DIR=self.state, SESSION_MASTER_PROJECT_DIR=self.project, **extra)

	def configure(self, section):
		with open(os.path.join(self.kit, SETTINGS), "w", encoding="utf-8") as f:
			json.dump({"plugins": {"master_orchestrate": section}}, f)

	def lock(self, session, pid=None, start=None):
		with open(os.path.join(self.state, "master.json"), "w", encoding="utf-8") as f:
			json.dump({"name": "m", "pid": pid or os.getpid(), "session_id": session, "fence_token": 1, "lstart": start or "x"}, f)

	def run_kit(self, args, payload=None, **env):
		return subprocess.run([sys.executable, "-I", os.path.join(self.kit, args[0]), *args[1:]], input=json.dumps(payload) if payload else "",
		                      capture_output=True, text=True, env=self.env(**env), cwd=self.project, timeout=150)

	def hook(self, tool="Edit", inp=None, session="sid-master", script="master.py", env=None, **more):
		payload = dict({"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": inp or CODE_WRITE, "session_id": session, "cwd": self.project}, **more)
		args = [script, "hook"] if script == "master.py" else [script]
		return self.run_kit(args, payload, **(env or {}))

	def refused(self, result):
		self.assertEqual(2, result.returncode, result.stdout + result.stderr)
		self.assertIn("master_orchestrate", result.stderr)

	def passed(self, result):
		self.assertEqual(0, result.returncode, result.stdout + result.stderr)
		self.assertNotIn("master_orchestrate", result.stderr)

	def test_master_claude(self):
		self.refused(self.hook())
		self.refused(self.hook("Read", {"file_path": "/p/a.png"}))
		self.passed(self.hook("Write", {"file_path": os.path.join(self.project, "docs", "handover.md"), "content": "x"}))

	def test_master_codex(self):
		codex = {"turn_id": "t1", "model": "gpt-x", "permission_mode": "default", "tool_use_id": "u1"}
		self.refused(self.hook("view_image", {"path": "/p/a.png"}, **codex))
		self.refused(self.hook("Bash", {"command": "echo 1 > a.py"}, **codex))
		patch = {"command": "*** Begin Patch\n*** Add File: a.py\n+x\n*** End Patch"}
		self.refused(self.hook("apply_patch", patch, script="codex-patch-hook.py", **codex))

	def test_sub_agent_of_the_master_passes(self):
		self.passed(self.hook(agent_id="a1", agent_type="default"))

	def test_started_agent_passes(self):
		self.passed(self.hook(session="sid-agent", env={"SMK_AGENT_JOB": "job"}))

	def test_other_session_passes(self):
		self.passed(self.hook(session="sid-other"))

	def test_lock_lost(self):
		self.lock("sid-new-master")
		self.passed(self.hook())
		os.remove(os.path.join(self.state, "master.json"))
		self.passed(self.hook())

	def test_levels(self):
		self.configure({"code": "off"})
		self.passed(self.hook())
		self.configure({"code": "hint"})
		result = self.hook()
		self.passed(result)
		self.assertIn("HINT", json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"])

	@staticmethod
	def program(lines, form="heredoc"):
		body = "\n".join("a%d=%d" % (i, i) for i in range(lines))
		return {"command": "python3 - <<'E'\n%s\nE" % body if form == "heredoc" else "python3 -c '%s'" % body}

	def test_inline_default_is_a_hint(self):
		for section in ({}, {"investigate": "refuse"}):
			self.configure(section)
			result = self.hook("Bash", self.program(16))
			self.passed(result)
			self.assertIn("HINT: inline python3 program", result.stdout)
		self.configure({"inline": "off"})
		self.assertEqual("", self.hook("Bash", self.program(16)).stdout)

	def test_inline_refused(self):
		self.configure({"inline": "refuse", "investigate": "off"})
		for form in ("heredoc", "-c"):
			result = self.hook("Bash", self.program(16, form))
			self.refused(result)
			self.assertIn('master-allow "why it is urgent" --minutes 10', result.stderr)
			self.assertIn("at most 60", result.stderr)
			self.assertNotIn("Last way", result.stderr)
			at_limit = self.hook("Bash", self.program(15, form))
			self.passed(at_limit)
			self.assertEqual("", at_limit.stdout)
		self.passed(self.hook("Bash", self.program(16), agent_id="a1"))
		self.passed(self.hook("Bash", self.program(16), session="sid-agent", env={"SMK_AGENT_JOB": "job"}))

	def test_search_row_hint(self):
		self.configure({"search_hint_after": 3})
		results = [self.hook("Bash", {"command": "grep -rn foo src/"}) for _ in range(3)]
		self.assertEqual(["", ""], [r.stdout for r in results[:2]])
		self.assertIn("Many searches", results[2].stdout)
		self.assertEqual(0, results[2].returncode)

	def test_failed_check_passes_and_is_logged_once(self):
		self.configure({"large_file_lines": "many", "inline_lines": "many"})
		command = {"command": "python3 -c 'print(1)' > a.py"}
		self.passed(self.hook("Bash", command))
		self.passed(self.hook("Bash", command))
		with open(os.path.join(self.state, "plugins", "master_orchestrate", "plugin.log"), encoding="utf-8") as f:
			self.assertEqual(1, f.read().count("check failed"))

	def test_sub_agent_cannot_allow(self):
		self.refused(self.hook("Bash", {"command": 'python3 -I session-master-kit/master.py master-allow "x"'}, agent_id="a1"))

	def test_exception_with_reason(self):
		code = ("import importlib.util as u,json,sys;s=u.spec_from_file_location('m',sys.argv[1]);m=u.module_from_spec(s);s.loader.exec_module(m);"
		        "m.attach_facade(m);p=m.session_pid();print(json.dumps([p,m.proc_start_time(p)]))")
		found = subprocess.run([sys.executable, "-I", "-c", code, os.path.join(self.kit, "master.py")], capture_output=True, text=True,
		                       env=self.env(SESSION_MASTER_PID=str(os.getpid())), cwd=self.project, timeout=150)
		pid, start = json.loads(found.stdout.splitlines()[-1])
		self.lock("sid-master", pid, start)
		env = {"SESSION_MASTER_PID": str(os.getpid())}
		self.assertEqual(2, self.run_kit(["master.py", "master-allow", "x", "--minutes", "600"], **env).returncode)
		self.configure({"inline": "refuse"})
		held = [("Edit", None), ("Read", {"file_path": "/p/a.png"}), ("Bash", self.program(16))]
		for tool, inp in held:
			self.refused(self.hook(tool, inp))
		done = self.run_kit(["master.py", "master-allow", "agents are down", "--minutes", "5"], **env)
		self.assertEqual(0, done.returncode, done.stdout + done.stderr)
		for tool, inp in held:
			self.passed(self.hook(tool, inp))
		status = self.run_kit(["master.py", "status"], **env)
		self.assertIn("master-allow today: 1", status.stdout)
		self.assertIn("agents are down", status.stdout)


class CodexSpawn(unittest.TestCase):
	"""The names and the input that Codex 0.177.3 gives its PreToolUse hooks (recorded from a run)."""
	RECORDED = {"tool_name": "collaborationspawn_agent", "tool_input": {"task_name": "sub", "fork_turns": "none", "message": "gAAAAAB" + "x" * 120}}

	def test_template_matchers_cover_the_real_names(self):
		with open(os.path.join(ROOT, "session-master-kit", "templates", "hooks.codex.example.json"), encoding="utf-8") as f:
			hooks = json.load(f)["hooks"]
		def matched(event, tool, command):
			return any(re.search(g.get("matcher", ""), tool) and any(command in h["command"] for h in g["hooks"]) for g in hooks[event])
		for name in ("collaborationspawn_agent", "spawn_agent"):
			self.assertTrue(matched("PreToolUse", name, "agent-brief"), name)
			self.assertTrue(matched("PostToolUse", name, "agent-hook"), name)
		self.assertTrue(matched("PreToolUse", "view_image", 'hook.sh" hook'))

	def test_brief_check_passes_an_encrypted_message_and_reads_a_plain_one(self):
		with tempfile.TemporaryDirectory() as tmp:
			kit = os.path.join(tmp, "session-master-kit")
			copy_kit(kit)
			env = clean_env(SESSION_MASTER_DIR=os.path.join(tmp, "state"))
			def run(message):
				payload = dict(self.RECORDED, hook_event_name="PreToolUse", session_id="s", turn_id="t", cwd=tmp, model="gpt-x",
				               tool_input=dict(self.RECORDED["tool_input"], message=message))
				return subprocess.run([sys.executable, "-I", os.path.join(kit, "agent-brief-hook.py")], input=json.dumps(payload),
				                      capture_output=True, text=True, env=env, cwd=tmp, timeout=150)
			sealed = run(self.RECORDED["tool_input"]["message"])
			plain = run("do something")
		self.assertNotIn("Blocked", sealed.stdout + sealed.stderr)
		self.assertIn("Blocked", plain.stdout + plain.stderr)


class NewProject(unittest.TestCase):
	"""A first install switches the plugin on; an upgrade of an existing project changes nothing."""

	def setUp(self):
		self.project = tkit.temp_project()
		self.project.env.pop("MASTER_NO_PLUGINS", None)
		self.plugin = os.path.join(self.project.proj, "session-master-kit", "plugins", "master_orchestrate.py")
		self.master = os.path.join(self.project.proj, "session-master-kit", "master.py")

	def install(self):
		rc, out, err = self.project.run(os.path.join(ROOT, "session-master-kit", "master.py"), "install", self.project.proj, "--no-self-test")	# it has a time limit
		self.assertEqual(0, rc, out + err)

	def hook(self, **extra):
		payload = dict({"tool_name": "Edit", "tool_input": CODE_WRITE, "cwd": self.project.proj, "session_id": "sid-master"}, **extra)
		return "".join(self.project.run(self.master, "hook", stdin=json.dumps(payload))[1:])

	def test_shipped_file_is_the_example(self):
		with open(PLUGIN, "rb") as a, open(os.path.join(ROOT, "session-master-kit", "tools", "plugins", "master_orchestrate.py"), "rb") as b:
			self.assertEqual(a.read(), b.read())

	def test_new_project(self):
		self.install()
		self.assertTrue(os.path.isfile(self.plugin))
		self.project.env["CLAUDE_CODE_SESSION_ID"] = "sid-master"
		rc, out, err = self.project.run(self.master, "claim", "lead")
		self.assertEqual(0, rc, out + err)
		said = self.hook()
		self.assertIn("does not write code", said)
		self.assertIn("master-allow", said)
		for extra in ({"agent_id": "a1"}, {"session_id": "sid-other"}):
			self.assertNotIn("does not write code", self.hook(**extra), extra)

	def test_upgrade_changes_nothing(self):
		self.install()
		os.remove(self.plugin)
		self.install()
		self.assertFalse(os.path.exists(self.plugin))

	def test_used_project_without_a_kit(self):
		os.makedirs(os.path.join(self.project.proj, "docs"))
		with open(os.path.join(self.project.proj, "docs", "open-tasks.md"), "w", encoding="utf-8") as f:
			f.write("# Tasks\n")
		self.install()
		self.assertFalse(os.path.exists(self.plugin))


if __name__ == "__main__":
	unittest.main()
