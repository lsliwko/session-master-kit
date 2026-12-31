"""Gaps of the guards: read-only git forms, programs that write or start commands, ids of processes passed through a file, folders under
another spelling, a configuration of projects that is not valid, repeated hook calls, and ways to start a protected command."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)
projects = tkit.load_path("project_guard_fixture", os.path.join(HERE, "test-kit-project-guard.py"))
from smk.agents import status_files  # noqa: E402
from smk.hooks import after_tool, before_tool, end_by_name  # noqa: E402
from smk.session import file_locks, home, shell_commands, write_places  # noqa: E402

FOLDED = projects.FOLDED


def named(text):
	"""TEXT with the names of the programs that end or find processes; they are not spelled out in this file."""
	return text.replace("@E", "p" "kill").replace("@K", "ki" "ll").replace("@G", "p" "grep")


class Git(unittest.TestCase):
	"""The git guard allows only forms of git commands that change nothing."""
	def test_read_only_forms(self):
		"""Listing remotes and checking patches pass, and forms that write are refused."""
		guard = tkit.load_path("git_guard_gaps", tkit.kit_path("git_guard.py"))
		for words in ("remote -v", "remote --verbose", "apply --check a.patch", "apply --check -p1 -R -v -q --reverse --verbose --quiet -C3 a",
		              "apply --stat --numstat --summary --check --recount a", "apply --check --ignore-whitespace --ignore-space-change -- a",
		              "apply --check --directory=d --include=i --exclude=e --whitespace=fix a", "-C ../two apply --check a"):
			self.assertTrue(guard.allowed(words.split()), words)
		for words in ("remote", "remote add a b", "remote -v add a b", "remote -v update", "apply a.patch", "apply --stat a.patch",
		              "apply --check --apply a", "apply --check --reject a", "apply --check --3way a", "apply --check --build-fake-ancestor=f a",
		              "apply --check --index a", "apply --check --unsafe-paths a", "apply a -- --check", "apply -- a --check",
		              "apply -p --check a", "apply -C --check a", "apply --directory --check a"):
			self.assertFalse(guard.allowed(words.split()), words)


class Programs(unittest.TestCase):
	"""Shell commands are read for the files they write and the programs they end."""
	def setUp(self):
		"""Make a temporary project root with one folder."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = os.path.realpath(tmp.name)
		os.makedirs(os.path.join(self.root, "d"))

	def read(self, command):
		"""Read a command into its parts, relative to the root."""
		return shell_commands.read(named(command), self.root)

	def writes(self, command):
		"""The paths that COMMAND writes, relative to the folder; a part that is not known is `?`, a whole tree ends with `/`."""
		found = write_places.shell_writes(self.read(command))
		return sorted({os.path.relpath(w.path, self.root).replace(shell_commands.UNKNOWN, "?") + "/" * w.whole for w in found})

	def test_output_options(self):
		"""The output options of sort and curl are found as written files, and look-alikes are not."""
		for command, paths in {
			"sort -o n a": ["n"], "sort -on a": ["n"], "sort --output=n a": ["n"], "sort --output n a": ["n"], "sort -ro n a": ["n"],
			"sort -k1 -t o a": [], "sort -ko n a": [], "sort -to n a": [], "sort -So n a": [], "sort -To n a": [], "sort a": [],
			"curl -o n u": ["n"], "curl -sSo n u": ["n"], "curl --output n u -o m v": ["m", "n"], "curl --output=n u": ["n"],
			"curl --output-dir d -o n u": ["d/n"], "curl --output-dir e --output-dir=d --output n u": ["d/n"],
			"curl -o - u": [], "curl -H -o u": [], "curl -s u": [], "curl -o '' u": [], "sort --output= a": [],
			**{"curl -%so n u" % c: [] for c in "AbcCdDeEFhHKmPQrtTuUwxXyYz"}}.items():
			self.assertEqual(self.writes(command), paths, command)
			found = sorted(os.path.relpath(p, self.root) for p in write_places.shell_targets(command, self.root))
			self.assertEqual(found, paths, command)

	def test_ids_through_a_file(self):
		"""Process ids passed through a file to an ending command are caught, and ids from other sources are not."""
		for command in ("@G x > f; @K $(cat f)", "@G x > f\n@K $(<f)", "ps ax | grep y > f; cat f | xargs @K", "pidof x >> f; xargs @K < f",
		                "lsof -ti :1 | tee f; @K `head -1 f`", "@G x > f; read p < f; @K $p", "@G x > f; while read p; do @K $p; done < f",
		                "{ @G x; } > f; @K $(cat f)", "@G x > f; echo >> f; @K $(cat f)", "@G x > a; cat a > b; @K $(cat b)",
		                "@G x > f; echo &>> f; @K $(cat f)", "@G x > f; echo | tee -a f; @K $(cat f)", "@G x > f; echo | tee --append f; @K $(cat f)",
		                "@G x > f; echo | sudo tee -ai f; @K $(cat f)", "@G x > f; tee g < f; @K $(cat g)"):
			self.assertTrue(end_by_name.in_commands(self.read(command)), command)
		for command in ("echo $! > f; @K $(cat f)", "@G x > other; @K $(cat f)", "@G x > f; cat f; @K 12", "@G x > f; @K -0 $(cat f)",
		                "@G x > f; echo $! > f; @K $(cat f)", "@G x > f; echo $! | tee f; @K $(cat f)",
		                "@G x > f; echo $! | tee -i f; @K $(cat f)", "@G x > f; echo $! | sudo tee f; @K $(cat f)",
		                "@G x > f; grep -a y z > f; @K $(cat f)", "@G x > a; echo $! | tee a; @K $(cat a)"):
			self.assertFalse(end_by_name.in_commands(self.read(command)), command)


class Spellings(unittest.TestCase):
	"""Registered folders under another spelling than the configured one."""
	setUp, patch, file, job, use, answer, check = (getattr(projects.Guard, n) for n in ("setUp", "patch", "file", "job", "use", "answer", "check"))

	def test_status_file_through_a_link(self):
		"""A status file path through a link or another letter case resolves to the real project file."""
		(self.root / "link").symlink_to(self.root / "one")
		wanted = str(self.root / "one" / projects.STATUS / "t9.md")
		for path in (self.root / "link" / projects.STATUS / "t9.md", self.root / "one" / projects.STATUS / "t9.md"):
			self.assertEqual(status_files.validate_status_path(str(path), "one"), wanted)
		outside = self.root / "link" / "notes" / "t9.md"	# below the project, not in its status folder
		self.assertEqual(status_files.validate_status_path(str(outside), "one"), str(self.root / "one" / "notes" / "t9.md"))
		if FOLDED:
			self.assertEqual(status_files.validate_status_path(str(self.root / "ONE" / "Docs/Agent-Status/t9.md"), "one"), wanted)
		with self.assertRaises(Exception):
			status_files.validate_status_path(str(self.root / "link" / ".." / "two" / projects.STATUS / "t9.md"), "one")

	def test_lock_of_a_home_that_is_configured_through_a_link(self):
		"""A lock path under a home configured through a link is made relative to the project."""
		(self.root / "link").symlink_to(self.root / "local")
		self.patch(home, "REPO", str(self.root / "link"))
		self.assertEqual(file_locks.norm_lock_path(str(self.root / "local" / "src" / "x.py")), "src/x.py")

	@unittest.skipUnless(FOLDED, "needs a disk that does not count letter case")
	def test_one_lock_per_file(self):
		"""Two spellings of one file give the same lock name."""
		for folder, key in (("one", "one"), ("local", "home")):
			spelled = file_locks.norm_lock_path(str(self.root / folder.upper() / "src" / "x.py"))
			self.assertEqual(spelled, file_locks.norm_lock_path(str(self.root / folder / "src" / "x.py")), key)
		self.assertEqual(file_locks.norm_lock_path(str(self.root / "LOCAL" / "src" / "x.py")), "src/x.py")

	@unittest.skipUnless(FOLDED, "needs a disk that does not count letter case")
	def test_project_given_to_plugins(self):
		"""Plugins get the same project id whatever way the project folder is spelled."""
		seen = []
		self.patch(before_tool.loader, "plugin_hook_checks", lambda data: seen.append(data["project_id"]) or ([], []))
		for cwd, tool, inputs in (("ONE", "Bash", {"command": "ls"}), ("local", "Write", {"file_path": str(self.root / "ONE" / "n"), "content": ""})):
			data = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": inputs, "cwd": str(self.root / cwd), "session_id": "s"}
			with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(data))), contextlib.redirect_stdout(io.StringIO()):
				before_tool.hook()
		self.assertEqual(seen, ["one", "one"])

	@unittest.skipUnless(FOLDED, "needs a disk that does not count letter case")
	def test_reindex_of_the_project(self):
		"""An edit starts the reindex of the project that holds the file."""
		started = []
		self.patch(after_tool.subprocess, "Popen", lambda argv, **kw: started.append(argv))
		with mock.patch.dict(home.CONFIG, {"auto_reindex": True}), mock.patch.object(after_tool.os.path, "isfile", lambda p: True):
			after_tool._maybe_auto_reindex("Edit", {"file_path": str(self.root / "ONE" / "src" / "x.py")})
		self.assertEqual([a[-2:] for a in started], [["--project", "one"]])

	@unittest.skipUnless(FOLDED, "needs a disk that does not count letter case")
	def test_overlapping_folders(self):
		"""Project folders that contain one another are refused."""
		for one, two in (("../one", "../LOCAL/src"), ("../one", "../ONE/src"), ("../one/src", "../ONE")):
			config = {"projects": {"one": {"folder": one}, "two": {"folder": two}}}
			with self.assertRaisesRegex(ValueError, "overlapping"):
				projects.Project(str(self.root / "local"), str(self.root / "local" / "session-master-kit"), config, str(self.root / "state")).registry


class Home(unittest.TestCase):
	"""A home with a kit of its own, for hooks that run as processes."""

	def setUp(self):
		"""Copy the kit into a temporary home with a second project and a clean environment."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = Path(os.path.realpath(tmp.name))
		self.kit = self.root / "local" / "session-master-kit"
		shutil.copytree(os.path.dirname(tkit.kit_path("master")), self.kit, ignore=shutil.ignore_patterns("__pycache__", ".state", "session-master.json", "plugins"))
		for name in ("one", "state", "user"):
			(self.root / name).mkdir()
		self.env = {k: v for k, v in os.environ.items() if not k.startswith(("SESSION_MASTER", "SMK_", "CLAUDE", "CODEX", "MASTER_"))}
		self.env.update(HOME=str(self.root / "user"), SESSION_MASTER_DIR=str(self.root / "state"), MASTER_NO_PLUGINS="1", SESSION_MASTER_SERVER="off")

	def config(self, **values):
		"""Write the config file of the copied kit."""
		(self.kit / "session-master.json").write_text(json.dumps(values))

	def hook(self, script, args, **data):
		"""Run a hook script of the copied kit with the given input fields."""
		data = dict({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "ls"}, "session_id": "s",
		             "cwd": str(self.root / "local")}, **data)
		return subprocess.run([sys.executable, "-I", str(self.kit / script), *args], input=json.dumps(data), env=self.env, capture_output=True,
		                      text=True, timeout=300)

	def test_sub_agent_while_projects_are_not_valid(self):
		"""With an unusable configuration a sub-agent call is blocked and the master's is not."""
		for text, reason in ((json.dumps({"projects": {"one": {"folder": "src"}}}), "overlapping"),	# inside the home
		                     ('{"projects": {', "configuration file cannot be read: ")):
			(self.kit / "session-master.json").write_text(text)
			for ident in ({"agent_id": "a"}, {"agentId": "a"}):
				done = self.hook("master.py", ["hook"], **ident)
				self.assertEqual((done.returncode, "the configured projects cannot be used" in done.stderr, reason in done.stderr),
				                 (2, True, True), done.stderr)
			self.assertNotEqual(self.hook("master.py", ["hook"]).returncode, 2, text)
			self.assertNotEqual(self.hook("master.py", ["post-hook"], agent_id="a").returncode, 2, text)
		# a call whose input cannot be read names no sub-agent
		(self.kit / "session-master.json").write_text(json.dumps({"projects": {"one": {"folder": "src"}}}))
		done = subprocess.run([sys.executable, "-I", str(self.kit / "master.py"), "hook"], input="no json", env=self.env,
		                      capture_output=True, text=True, timeout=300)
		self.assertNotEqual(done.returncode, 2, done.stderr)

	def test_input_stays_for_the_hook_of_the_master(self):
		"""The file lock still blocks the master's write when the configuration cannot be read."""
		subprocess.run([sys.executable, "-I", str(self.kit / "master.py"), "lock-files", "j", "src/x.py", "--session", "other"],
		               env=dict(self.env, SESSION_MASTER_PID=str(os.getpid())), capture_output=True, timeout=300, check=True)
		(self.kit / "session-master.json").write_text('{"projects": {')
		done = self.hook("master.py", ["hook"], tool_name="Write", tool_input={"file_path": str(self.root / "local" / "src" / "x.py")})
		self.assertIn("BLOCKED (file lock)", done.stdout + done.stderr)

	@unittest.skipUnless(FOLDED, "needs a disk that does not count letter case")
	def test_project_of_a_refusal_of_the_install_gate(self):
		"""A refusal of the install gate is recorded with the project of the file."""
		flag = self.root / "state" / "gate.on"
		flag.write_text("")
		self.config(projects={"one": {"folder": "../one"}}, gate_dirs=["gated/"], gate_flag=str(flag))
		done = self.hook("write-gate-hook.py", [], tool_name="Write", tool_input={"file_path": str(self.root / "ONE" / "gated" / "f")})
		self.assertIn("install gate", done.stdout + done.stderr)
		records = "".join(p.read_text(errors="replace") for p in (self.root / "state").rglob("*.json*"))
		self.assertRegex(records, r'"project_id": ?"one"')


class Repeated(unittest.TestCase):
	"""A hook call repeated from the waiting folder is not run twice."""
	def test_a_call_that_ran_is_not_run_again_from_the_waiting_folder(self):
		"""The same request id and input run once, and another input runs again."""
		from smk.dashboard import hook_api
		ran = []
		stdin, env = b'{"a": 1}', {"SESSION_MASTER_PROJECT_ID": "home"}
		body = hook_api.hook_calls.join_body(stdin, env)
		headers = {hook_api.hook_calls.NAME_HEADER: "agent-hook", "X-SMK-Id": "request-0001", "Content-Length": str(len(body))}
		handler = types.SimpleNamespace(headers=headers, rfile=io.BytesIO(body), wfile=io.BytesIO(), send_response=lambda c: None,
		                                send_header=lambda *a: None, end_headers=lambda: None, _send_json=lambda *a: self.fail(a))
		one = lambda req: ran.append(req["stdin"]) or (0, b"", b"")
		with mock.patch.object(hook_api.shared, "M", types.SimpleNamespace(PROJECT=".", STATE="."), create=True), \
		     mock.patch.object(hook_api, "_forked", one), mock.patch.object(hook_api, "_spawned", one), mock.patch.dict(hook_api._RESULTS, clear=True):
			hook_api.handle(handler, "POST", "/api/v3/hook")
			waiting = {"id": "request-0001", "hook": "agent-hook", "stdin": stdin.decode(), "env": env}
			self.assertEqual(hook_api.run_waiting(waiting)[1]["rc"], 0)
			self.assertEqual(len(ran), 1)
			hook_api.run_waiting(dict(waiting, stdin='{"a": 2}'))	# the same id with another input is another call
			self.assertEqual(len(ran), 2)


class MasterOnly(unittest.TestCase):
	"""Command patterns that only the master may run."""
	def test_patterns_with_the_same_group_name(self):
		"""Patterns that use the same group name both work, and an empty list matches nothing."""
		with mock.patch.dict(home.CONFIG, {"master_only_commands": ["(?P<n>alpha)", "(?P<n>beta)"]}):
			guarded = tkit.load_path("guarded_gaps", tkit.kit_path("smk/session/guarded.py"))
		for text, found in (("run alpha", "alpha"), ("run beta", "beta"), ("run gamma", None)):
			match = guarded.MAIN_CACHE_TOOLS.search(text)
			self.assertEqual(match and match[0], found)
		with mock.patch.dict(home.CONFIG, {"master_only_commands": []}):
			self.assertIsNone(tkit.load_path("guarded_none", tkit.kit_path("smk/session/guarded.py")).MAIN_CACHE_TOOLS)


class Permit(unittest.TestCase):
	"""Commands that would grant themselves a write permit are recognized."""
	CALL = "python3 -I k/master.py write-" + "allow x y"

	def test_ways_to_start_it(self):
		"""Every indirect way of starting the permit command is detected."""
		c = self.CALL
		for command in ("bash <<< '%s'" % c, "sudo sh <<< '%s'" % c, "python3 - <<'E'\nimport os\nos.system('%s')\nE" % c,
		                "python3 <<< \"import os; os.system('%s')\"" % c,
		                "python3 -c \"import subprocess; subprocess.run(['python3', 'k/master.py', 'write-" "allow', 'x'])\"",
		                "GIT_EXTERNAL_DIFF='%s' git diff" % c, 'GIT_EXTERNAL_DIFF="%s" git diff' % c,
		                "GIT_EXTERNAL_DIFF=%s git diff" % c.replace(" ", "\\ "), "GIT_EXTERNAL_DIFF=$'%s' git diff" % c,
		                "export GIT_EXTERNAL_DIFF='%s'; git diff" % c, "env GIT_EXTERNAL_DIFF='%s' git diff" % c,
		                "if GIT_EXTERNAL_DIFF='%s' git diff; then :; fi" % c, "rg --pre '%s' x" % c, "rg --pre='%s' x" % c,
		                "GIT_EXTERNAL_DIFF='%s --hours=1' git diff" % c):
			self.assertTrue(write_places.permits_itself(command), command)

	def test_value_as_git_gets_it(self):
		"""The value of an environment setting is read without its quotes, as git receives it."""
		command, = shell_commands.read("GIT_EXTERNAL_DIFF='a *{}' git diff", os.sep)
		self.assertEqual(command.external, ["a *{}"])

	def test_text_that_starts_nothing(self):
		"""Text that only mentions the command is not taken as starting it."""
		c = self.CALL
		for command in ("python3 -I k/master.py post m <<< 'do not run %s'" % c, "python3 o.py <<< 'do not run %s'" % c,
		                "OTHER_DIFF='do not run %s' git diff" % c, "NOTE='GIT_EXTERNAL_DIFF=%s' python3 o.py" % c,
		                "GIT_EXTERNAL_DIFF_NOTE='%s' python3 o.py" % c, "MY_GIT_EXTERNAL_DIFF='%s' python3 o.py" % c,
		                "git_external_diff='%s' python3 o.py" % c, "publish <<< 'do not run %s'" % c, "rg --pre-glob '%s' x" % c):
			self.assertEqual(write_places.permits_itself(command), False, command)


if __name__ == "__main__":
	unittest.main()
