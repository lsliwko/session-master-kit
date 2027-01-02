"""Hooks in the SMK server use the environment of their caller: the guard between registered projects, two callers at the same time,
every variable that the hook code reads while it is imported, and the environment as the launchers send it. A project folder that is a
link can be changed while the server runs. The hook processes are real, only the web server around them is missing."""
import codecs
import concurrent.futures
import io
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

FORK = unittest.skipIf(os.name == "nt", "Windows runs every hook as a process of its own")


class Served(unittest.TestCase):
	"""One home with the kit and two added projects, a third one when links are possible: its folder is a link."""

	@classmethod
	def setUpClass(cls):
		"""Load the kit copy of a private home as the server does, with no project selected."""
		tmp = tempfile.TemporaryDirectory()
		cls.addClassCleanup(tmp.cleanup)
		root = Path(tmp.name).resolve()
		cls.home, cls.state = root / "local", root / "state"
		cls.folders = {"home": cls.home, "one": root / "code one", "two": root / "code two"}
		for folder in (*cls.folders.values(), cls.state, cls.home / "own"):
			folder.mkdir()
			(folder / "x.py").touch()	# only a new entry in a project's root is refused to an agent
		cls.root, cls.releases = root, [root / "release 1", root / "release 2"]
		for folder in cls.releases:
			folder.mkdir()
		try:
			cls.lead(cls.releases[0])
			cls.folders["linked"] = root / "current"
		except OSError:
			pass
		kit = cls.home / "session-master-kit"
		tkit.copy_kit(str(kit))
		projects = {k: {"folder": str(folder)} for k, folder in cls.folders.items() if k != "home"}
		projects["two"]["master_only_commands"] = ["deploy"]
		(kit / "session-master-config.json").write_text(json.dumps({"projects": projects, "tooling": {"project_history": True}}))
		env = {k: v for k, v in os.environ.items() if not any(part in k for part in ("MASTER", "PROJECT_DIR", "RAG_DIR", "SMK_"))}
		env.update(SESSION_MASTER_DIR=str(cls.state), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1")
		patch = mock.patch.dict(os.environ, env, clear=True)
		patch.start()
		cls.addClassCleanup(patch.stop)
		dash = tkit.load_path("served_dashboard", kit / "dashboard.py")
		cls.master = dash.M
		from smk.dashboard import hook_api
		cls.api, cls.env, cls.calls = hook_api, env, 0
		# The tests ask who may write, not how fast: a call that starts a hook process took 3.3 s on two idle cores and more than the server's
		# 4.5 s on loaded ones, where the real client runs the hook itself. Tests of the limits set their own.
		cls.shipped_limit = hook_api.CALL_TIMEOUT
		limit = mock.patch.object(hook_api, "CALL_TIMEOUT", 60)
		limit.start()
		cls.addClassCleanup(limit.stop)
		cls.addClassCleanup(hook_api.stop)

	@classmethod
	def lead(cls, folder):
		"""Let the link "current" lead to FOLDER."""
		link = cls.root / "current"
		if link.is_symlink():
			link.unlink()
		link.symlink_to(folder, target_is_directory=True)

	def test_shipped_time_limit(self):
		"""The limit that the kit ships: long enough for a hook, and over before the client's 5 s are."""
		self.assertTrue(4 <= self.shipped_limit < 5, self.shipped_limit)

	def spellings(self, folder):
		"""FOLDER and its other names that exist on this system: the second mount point of the macOS data volume, and capital letters."""
		names = [str(folder), "/System/Volumes/Data" + str(folder), str(folder).upper(), "/System/Volumes/Data" + str(folder).upper()]
		return [name for name in names if os.path.exists(name)]

	def direct(self, project, path, lead=False, **env):
		"""(exit code, stderr) of the same call as hook() without the server; LEAD: the master's call, which names no sub-agent."""
		env = dict(self.env, **env, **({"SESSION_MASTER_PROJECT_ID": project} if project else {}))
		folder = str(self.folders[project or "home"])
		master = self.home / "session-master-kit" / "master.py"
		call = self.tool_call(path, folder).decode()
		if lead:
			call = call.replace(', "agent_id": "a"', "")
		rc, _, err = tkit.run_script(master, "hook", env=env, cwd=folder, stdin=call)
		return rc, err

	def hook(self, project, path, folder=None, **env):
		"""(exit code, stderr) of the PreToolUse hook for a write to PATH by an agent of PROJECT (None: no project is selected)."""
		type(self).calls += 1
		folder = folder or str(self.folders[project or "home"])
		env = dict(self.env, **env)
		if project:
			env["SESSION_MASTER_PROJECT_ID"] = project
		res = self.run_hook(self.tool_call(path, folder), env, folder, "request-%d" % self.calls)
		return res["rc"], res["err"].decode()

	def configure(self, text):
		"""Replace the configuration file by TEXT (None: no file) until the end of the test."""
		path = self.home / "session-master-kit" / "session-master-config.json"
		if path.exists():
			self.addCleanup(path.write_text, path.read_text())
		if text is None:
			path.unlink()
		else:
			path.write_text(text)

	def shell(self, command, project="one"):
		"""Reason why a command in the folder of PROJECT is refused, or None; the only protected file of each project is docs/own.txt."""
		from smk.hooks import before_tool
		with mock.patch.object(before_tool.guarded, "PROTECTED_FILES", ("docs/own.txt",)), \
		     mock.patch.object(before_tool.guarded, "DEFAULT_PROTECTED", ("docs/own.txt",)):	# that of an added project without the setting
			return self.project_shell(json.loads(self.tool_call([command], str(self.folders[project]))), command)[1]

	def project_shell(self, data, command):
		"""The guard between projects on COMMAND of the hook input DATA."""
		from smk.hooks import before_tool
		from smk.session import shell_commands, write_places
		commands = shell_commands.read(command, data["cwd"], os.environ)
		return before_tool._project_shell(before_tool._Caller(data), command, commands, write_places.shell_writes(commands))

	def tool_call(self, path, folder):
		"""The hook input (bytes) of an agent in FOLDER that writes PATH, or runs a shell command: a text with "> ", or a list with the text."""
		command = path[0] if isinstance(path, list) else path if "> " in str(path) else None
		tool = ("Bash", {"command": command}) if command else ("Write", {"file_path": str(path), "content": ""})
		return json.dumps({"hook_event_name": "PreToolUse", "tool_name": tool[0], "tool_input": tool[1], "cwd": folder, "session_id": "s",
		                   "agent_id": "a"}).encode()

	def run_hook(self, data, env, folder, request):
		"""The server's result of the hook call REQUEST."""
		for attempt in range(3):	# as the launcher: the system can drop a new child's socket, and then the hook did not run
			try:
				return self.api.run("hook", data, env, folder, os.getpid(), request)
			except (BrokenPipeError, ConnectionResetError):
				if attempt == 2:
					raise

	def post(self, body, **headers):
		"""(HTTP code, arguments of the hook run or None) of a POST /api/v3/hook with BODY; HEADERS change the usual ones."""
		answers, given = [], {"X_SMK_Hook_Name": "hook", "X_SMK_Id": "request-post", "Content_Length": str(len(body)), **headers}
		handler = SimpleNamespace(headers={k.replace("_", "-"): v for k, v in given.items() if v is not None}, rfile=io.BytesIO(body),
		                          wfile=io.BytesIO(), send_response=answers.append, send_header=lambda *_: None, end_headers=lambda: None,
		                          _send_json=lambda code, obj: answers.append(code))
		with mock.patch.object(self.api, "run", return_value={"rc": 0, "out": b"", "err": b"", "ms": 0, "repeated": False}) as run:
			self.api.handle(handler, "POST", "/api/v3/hook")
		return answers[0], run.call_args and run.call_args.args

	def refused(self, project, owner):
		"""An agent of PROJECT cannot write into the folder of OWNER."""
		rc, err = self.hook(project, self.folders[owner] / "x.py")
		self.assertEqual(rc, 2, (project, owner, err))
		self.assertIn("agent of project %s cannot write" % project, err)

	def allowed(self, project, owner):
		"""An agent of PROJECT may write into the folder of OWNER."""
		self.assertEqual(self.hook(project, self.folders[owner] / "x.py"), (0, ""), (project, owner))

	def test_guard_between_projects(self):
		"""Every project writes into its own folder only, in any order of the callers; no selection stays as it was."""
		self.allowed(None, "home")
		for project, others in (("one", ("home", "two")), ("two", ("home", "one")), ("home", ("one", "two"))):
			for owner in others:
				self.refused(project, owner)
			self.allowed(project, project)
		self.allowed(None, "home")
		for records in ("docs/agent-status", "session-master-kit/briefs"):	# only a job's registered status file is its own there
			self.assertEqual(self.hook("one", self.home / records / "x.md")[0], 2, records)

	def test_registered_status_file(self):
		"""In another project the caller's job writes its registered status file only; the lists and the history copy are nobody's."""
		jobs = [{"kind": "agent", "agent": name, "project_id": project, "status": "docs/agent-status/%s.md" % name} for name, project in (("t1", "one"), ("t2", "home"))]
		(self.state / "procs.json").write_text(json.dumps(jobs))
		self.addCleanup((self.state / "procs.json").unlink)
		moved, at_home = self.folders["one"] / "docs" / "agent-status" / "t2.md", self.home / "docs" / "agent-status"
		for file in (moved, at_home / "t1.md"):
			file.parent.mkdir(parents=True, exist_ok=True)
			file.touch()
		for project, job, path, code in (
				("one", "t1", at_home / "t1.md", 0), ("one", "t1", at_home / "t2.md", 2), ("one", "t2", at_home / "t1.md", 2), ("one", None, at_home / "t1.md", 2), ("one", "t1", at_home / "briefs" / "t1.md", 2),
				("home", "t2", moved, 0), (None, "t2", moved, 0), (None, "t2", moved.with_name("t3.md"), 2), ("home", "t1", moved, 2), ("two", "t2", moved, 0)):
			env = {"SMK_AGENT_JOB": job} if job else {}
			for target in (path, 'echo a >> "%s"' % path):
				rc, err = self.hook(project, target, folder=str(self.home), **env)
				self.assertEqual(rc, code, (project, job, target, err))
				self.assertEqual("cannot write" in err, bool(code), err)
		history = self.folders["one"] / "docs" / "tasks" / "history"
		for project in ("one", None):
			for target in (history / "history-0001.jsonl", history.parent / "open-tasks.md", 'cp x.py "%s/history-0002.jsonl" 2> /dev/null' % history):
				rc, err = self.hook(project, target, folder=str(self.folders["one"]))
				self.assertEqual(rc, 2, (project, target))
				self.assertIn("only by the master session", err, (project, target))

	def test_other_spelling_of_a_folder(self):
		"""Another letter case of a folder on a case-insensitive disk, and a link, change nothing: file tools and shell commands."""
		other = self.home.parent / "link two"
		try:
			other.symlink_to(self.folders["two"], target_is_directory=True)
		except OSError:
			self.skipTest("no links")
		self.addCleanup(other.unlink)
		foreign, own = [other, *self.spellings(self.folders["two"])], self.spellings(self.folders["one"])
		if (self.home.parent / "CODE TWO").exists():
			foreign += [self.home.parent / "CODE TWO", self.home.parent / "LINK TWO", self.home.parent / "LOCAL", str(self.folders["two"]).upper()]
			own += [self.home.parent / "CODE ONE", str(self.folders["one"]).upper()]
		for folder in foreign:
			for path in ("%s/x.py" % folder, 'echo a > "%s/x.py"' % folder):
				rc, err = self.hook("one", path)
				self.assertEqual(rc, 2, (path, err))
				self.assertIn("agent of project one cannot write", err)
		for folder in own:
			self.assertEqual(self.hook("one", "%s/x.py" % folder), (0, ""), folder)

	def test_protected_file_of_a_folder_under_another_name(self):
		"""The ledger of a project and its history are written by the master only, however the project's folder is spelled; before the first
		one exists too. The other files are free."""
		docs = self.folders["one"] / "docs"
		self.addCleanup(shutil.rmtree, docs, True)
		for exists in (False, True):
			if exists:
				(docs / "ledger.jsonl.history").mkdir(parents=True)
				(docs / "ledger.jsonl").write_text("")
			for folder in self.spellings(self.folders["one"]):
				for name in ("ledger.jsonl", "ledger.jsonl.history/0001.jsonl"):
					rc, err = self.hook("one", "%s/docs/%s" % (folder, name))
					self.assertEqual(rc, 2, (folder, err))
					self.assertIn("only by the master session", err)
					rc, err = self.hook(None, 'echo a > "%s/docs/%s"' % (folder, name))
					self.assertEqual(rc, 2, (folder, err))
				for name in ("ledger.jsonl.bak", "ledger.jsonl.history2/x"):
					self.assertEqual(self.hook("one", "%s/docs/%s" % (folder, name)), (0, ""), folder)

	def test_second_mount_point(self):
		"""The same through a folder that is mounted a second time: protected files, the handover for agents, folders of other projects."""
		from smk.hooks import before_tool
		from smk.project import registry
		from smk.session import shell_commands, write_places
		mount, stat = str(self.root / "mount"), os.stat

		def refusal(path):
			"""Why an agent in the home folder cannot do this, or ""."""
			return before_tool._tool_restriction(before_tool.P.normalize_hook_payload(json.loads(self.tool_call(path, str(self.home))))[1], "a") or ""

		def mounted(path, owner, **kw):
			"""os.stat() with the folder of OWNER mounted at MOUNT, however this system compares the path (Windows: case and slashes)."""
			return stat(os.path.normcase(str(path)).replace(os.path.normcase(mount), str(self.folders[owner])), **kw)

		for owner in ("one", "home"):
			with mock.patch.object(registry.os, "stat", side_effect=lambda path, **kw: mounted(path, owner, **kw)):
				for name in ("ledger.jsonl", "ledger.jsonl.history/1.jsonl", "handover.md"):
					path = os.path.join(mount, "docs", name)
					self.assertIn("BLOCKED", refusal(path), name)
					self.assertIn("BLOCKED", refusal(["touch '%s'" % path]), name)
				with mock.patch.object(before_tool.guarded, "PROTECTED_FILES", ()):	# a configuration without the handover: agents still cannot write it
					self.assertEqual("edit the handover" in refusal(os.path.join(mount, "docs", "handover.md")), owner == "home")
				write = write_places.Write(shell_commands.literal(os.path.join(mount, "x.py")))
				for key in ("two", owner):
					caller = before_tool._Caller({})
					caller.__dict__["key"] = key
					if key == owner:
						self.assertIsNone(caller.refuses(write))
					else:
						self.assertIn("belongs to project %s" % owner, caller.refuses(write)[1])

	def test_commands_on_a_protected_file(self):
		"""Only a command that writes the file is refused, not one that reads it."""
		from smk.hooks import before_tool
		name = "docs/ledger.jsonl"
		for command, expected in (("echo a > %s", 1), ("> %s", 1), ("echo a >> %s", 1), ("cp a %s", 1), ("mv a %s", 1), ("mv %s a", 1), ("rm a %s", 1),
		                          ("unlink %s", 1), ("touch %s", 1), ("truncate -s 0 %s", 1), ("chmod 600 %s", 1), ("sed -i s/a/b/ %s", 1), ("cat a | tee %s", 1),
		                          ("cat a; cp a %s.history/1", 1), ("cat %s", 0), ("cp %s a", 0),
		                          ("cat %s > a", 0), ("cat a > b %s", 0), ("grep a %s 2>/dev/null", 0)):
			command = command.replace("%s", name)
			reason = self.project_shell(json.loads(self.tool_call([command], str(self.folders["one"]))), command)
			self.assertEqual(reason[1] is not None, bool(expected), (command, reason))

	def test_words_around_a_protected_file(self):
		"""The file is not the last word, the command is not the first one, or the name stands in a script text."""
		script = "import os; open('%s', 'w')" % (self.folders["two"] / "docs" / "own.txt")
		for command in ("echo a > docs/own.txt 2>&1", "sudo cp a docs/own.txt", "env X=1 cp a docs/own.txt", 'python3 -c "%s"' % script):
			self.assertIsNotNone(self.shell(command), command)
		for command in ("echo a > docs/other.txt 2>&1", "sudo cp docs/own.txt a", 'python3 -c "%s"' % script.replace("own.txt", "other.txt")):
			self.assertIsNone(self.shell(command), command)
		# Writes that only the words show: cp behind a program the reader does not know (mytool), and a path that no plain argument of the call names.
		for command in ("mytool cp a docs/own.txt", "python3 - <<E\nopen(*['%s'], 'w')\nE" % (self.folders["two"] / "docs" / "own.txt")):
			self.assertIsNotNone(self.shell(command), command)

	def test_words_that_are_no_paths(self):
		"""A word that the disk refuses (a name that is too long, a path below a file) or with thousands of slashes does not end the check
		of the other words, served or not."""
		(self.folders["one"] / "file").write_text("")
		self.addCleanup((self.folders["one"] / "file").unlink)
		for word in ("a" * 400, "file/x", "a/" * 5000 + "x", "a/" * 20000 + "x"):
			call = ["echo '%s'; touch '%s/x.py'" % (word, self.folders["two"])]
			served, direct = self.hook("one", call), self.direct("one", call)
			self.assertEqual((served[0], served), (2, direct), word[:9])
			self.assertIn("agent of project one cannot write", served[1])

	def test_long_words_are_cut(self):
		"""No path function gets a word that is longer than any path: with very many slashes the check would take longer than the host waits.
		For commands, `cd`, and each file of a patch."""
		from smk.hooks import before_tool, common
		word, foreign, realpath, seen = "docs/" + "a/" * 20000 + "x", self.folders["two"] / "x.py", os.path.realpath, []
		patch = "*** Begin Patch\n*** Add File: %s\n*** Add File: %s\n*** End Patch" % (word, foreign)
		with mock.patch.object(os.path, "realpath", side_effect=lambda path, **kw: seen.append(len(path)) or realpath(path, **kw)), \
		     mock.patch.object(before_tool.home.PROJECTS, "selected", "one"):
			for command in ("echo '%s'" % word, "rm %s" % word, "cd %s" % word, "echo a > %s" % word):
				self.assertIn("agent of project one cannot write", self.shell("%s; touch '%s'" % (command, foreign)), command[:9])
			data = dict(json.loads(self.tool_call(foreign, str(self.folders["one"]))), tool_name="apply_patch", tool_input={"input": patch})
			self.assertEqual(common._edit_paths(data)[1:], [str(foreign)])
			self.assertIn("agent of project one cannot write", before_tool._tool_restriction(data, None))
		self.assertGreater(max(seen), 30000)
		self.assertLess(max(seen), 32768)

	def test_command_of_absolute_paths_only(self):
		"""The working folder counts too: a command that only the master of project "two" may run is refused there, not in "one"."""
		rc, err = self.hook("two", ["/usr/local/bin/deploy"])
		self.assertEqual(rc, 2, err)
		self.assertEqual(self.direct("two", ["/usr/local/bin/deploy"]), (rc, err))
		self.assertEqual(self.hook("one", ["/usr/local/bin/deploy"]), (0, ""))

	def test_text_that_is_not_valid(self):
		"""Half a character in a path or command is replaced by the host, so the check would see another path: such a call is blocked."""
		own = self.folders["one"]	# nothing else refuses a path there
		for call in ("%s/\ud800/../x.py" % self.folders["two"], ["touch \ud800 '%s/x.py'" % self.folders["two"]], "%s/\ud800/../x.py" % own,
		             "%s/x\udc80.py" % own, ["touch '%s/x\udc80.py'" % own]):
			for answer in (self.hook("one", call), self.direct("one", call)):
				self.assertEqual(answer[0], 2, answer)
				self.assertIn("not valid", answer[1])

	def test_text_that_is_not_valid_without_projects(self):
		"""In a home without added projects such a path of a file tool or command of an agent is blocked too."""
		self.configure("{}")
		for call, expected in ((str(self.home / "x\ud800.py"), 2), (["touch \ud800"], 2)):
			for answer in (self.hook(None, call), self.direct(None, call)):
				self.assertEqual(answer[0], expected, answer)

	def test_projects_that_cannot_be_read(self):
		"""An agent of a project writes nowhere, served or not, while the configured projects cannot be read or no project is registered.
		The master is not blocked, so that it can correct the file."""
		one, two = ({"folder": str(self.folders[key])} for key in ("one", "two"))
		path = self.home / "x.py"
		for pattern in ("(", "a{99999999999999999999}"):	# two kinds of exceptions
			# a wrong pattern of "master_only_commands" costs one line: the projects stay usable
			self.configure(json.dumps({"projects": {"one": one, "two": dict(two, master_only_commands=[pattern])}}))
			self.assertNotIn("cannot be used", self.direct("one", path)[1])
		for field in ("allowed_commands",):
			for pattern in ("(", "a{99999999999999999999}"):
				self.configure(json.dumps({"projects": {"one": one, "two": dict(two, **{field: [pattern]})}}))
				for project in ("one", "home"):
					served, direct = self.hook(project, path), self.direct(project, path)
					self.assertEqual((served[0], served), (2, direct), (field, pattern))
					self.assertRegex(served[1], "^BLOCKED: .* .the configured projects cannot be used.%s$" % os.linesep)	# stderr is text
				self.assertNotEqual(self.direct(None, path, lead=True)[0], 2)
				self.assertEqual(self.direct(None, path)[0], 2)	# a native sub-agent
		for text, reason in (('{"projects": {', "configuration file cannot be read: "), ("", "configuration file cannot be read: "), (None, "unknown project: one"),
		                     ("{}", "unknown project: one"), ('{"projects": {}}', "unknown project: one"), ('{"projects": null}', "unknown project: one"),
		                     ("[]", "unknown project: one")):
			self.configure(text)
			served, direct = self.hook("one", path), self.direct("one", path)
			self.assertEqual((served[0], direct[0]), (2, 2), text)
			self.assertTrue(served[1].startswith("BLOCKED: " + reason), served)
			self.assertEqual(direct[1].splitlines()[-1:], served[1].splitlines(), text)	# the direct hook also names the error in the file
			self.assertTrue(self.direct("one", path, lead=True)[1].splitlines()[-1].startswith("BLOCKED: " + reason), text)
			for project in (None, "home"):
				held = 2 if reason.startswith("configuration") else 0	# a sub-agent waits while the file cannot be read
				self.assertEqual((self.hook(project, path)[0], self.direct(project, path)[0]), (held, held), (project, text))
				self.assertEqual(self.direct(project, path, lead=True)[0], 0, (project, text))

	def test_folder_below_the_home_folder(self):
		"""A project folder written with `~`: its own agent may write there, another one may not."""
		self.configure(json.dumps({"projects": {"one": {"folder": "~/code one"}, "two": {"folder": str(self.folders["two"])}}}))
		home = {"HOME": str(self.root), "USERPROFILE": str(self.root)}
		for project, expected in (("one", 0), ("two", 2)):
			path = self.folders["one"] / "tools" / "x.py"
			self.assertEqual((self.hook(project, path, **home)[0], self.direct(project, path, **home)[0]), (expected, expected), project)
			call = ["cd ~/'code one' && touch tools/x.py"]
			self.assertEqual((self.hook(project, call, **home)[0], self.direct(project, call, **home)[0]), (expected, expected), project)

	def test_handover_by_a_relative_path(self):
		"""An agent cannot write the handover by a path relative to the home folder, whatever folder the hook runs in."""
		from smk.hooks import before_tool
		data = json.loads(self.tool_call("docs/handover.md", str(self.home)))
		before = os.getcwd()
		self.addCleanup(os.chdir, before)
		os.chdir(self.folders["two"])
		with mock.patch.object(before_tool.guarded, "PROTECTED_FILES", ()):
			self.assertIn("only the master session can refresh or edit the handover", before_tool._tool_restriction(data, "a") or "")

	def test_other_errors_of_the_hook(self):
		"""Only text that is not valid blocks; any other error of the hook lets the call go on, another ValueError too."""
		from smk.hooks import before_tool
		for error, expected in ((UnicodeEncodeError("utf-8", "\ud800", 0, 1, "half"), 2), (ValueError("embedded null byte"), "open"), (KeyError("x"), "open")):
			with mock.patch.object(before_tool, "hook", side_effect=error), mock.patch.object(sys, "stdin", io.StringIO("{}")), \
			     mock.patch.object(sys, "stderr", io.StringIO()), mock.patch.object(before_tool.entry, "fail_open", return_value="open"):
				self.assertEqual(before_tool.pre_tool_hook(), expected, error)

	def linked(self):
		"""Skip without links; the link leads to its first folder again after the test."""
		if "linked" not in self.folders:
			self.skipTest("no links")
		self.addCleanup(self.lead, self.releases[0])

	def test_link_of_a_project_is_changed(self):
		"""A project folder that is a link counts as the folder it leads to at the time of the call, with and without the server."""
		self.linked()
		new = self.folders["linked"] / "tools" / "x.py"
		for now, before in ((0, 1), (1, 0), (0, 1)):
			self.lead(self.releases[now])
			for project, path, expected in (("one", new, 2), ("one", self.releases[now] / "tools" / "x.py", 2), ("linked", new, 0),
			                                ("linked", self.folders["one"] / "tools" / "x.py", 2), ("one", self.releases[before] / "tools" / "x.py", 0)):
				served, direct = self.hook(project, path), self.direct(project, path)
				self.assertEqual((served[0], served), (expected, direct), (now, project, path))

	@FORK
	def test_hook_process_of_a_changed_link_ends(self):
		"""Exactly one new hook process takes over."""
		self.linked()
		self.refused("one", "linked")
		old = self.api._Z[-1]["proc"]
		self.lead(self.releases[1])
		self.refused("one", "linked")
		new = self.api._Z[-1]["proc"]
		self.assertIsNot(new, old)
		self.assertEqual(old.poll(), 0)
		self.refused("one", "linked")
		self.assertIs(self.api._Z[-1]["proc"], new)

	@FORK
	def test_link_is_changed_while_a_hook_process_starts(self):
		"""The hook process resolved the old folder just before: another one is started; when that repeats, the call fails and the launcher
		checks it itself."""
		self.linked()
		receive, messages = self.api.hook_calls.recv_msg, []

		def changing(times):
			"""recv_msg that changes the link after each of the first TIMES messages of a new child."""
			def after(conn):
				"""As recv_msg."""
				message = receive(conn)
				if message and "folders" in message:
					messages.append(message)
					if len(messages) <= times:
						self.lead(self.releases[len(messages) % 2])
				return message
			return after

		self.api.stop()
		with mock.patch.object(self.api.hook_calls, "recv_msg", side_effect=changing(1)):
			self.refused("one", "linked")
		self.assertGreater(len(messages), 1)	# more when the system drops a new child's socket
		self.api.stop()
		messages.clear()
		self.lead(self.releases[0])
		with mock.patch.object(self.api.hook_calls, "recv_msg", side_effect=changing(9)), self.assertRaisesRegex(OSError, "folder is being changed"):
			self.refused("one", "linked")
		self.assertIn(len(messages), range(2, 7))

	def test_link_is_changed_during_the_check(self):
		"""The hook resolved the folder just before: the path leads to a folder that it does not know, and the call is blocked."""
		self.linked()
		self.api.stop()	# a hook process that started with folders that were not valid resolves them at each call
		for path in (self.folders["linked"] / "x.py", ["touch '%s/x.py'" % self.folders["linked"]]):
			self.lead(self.releases[0])
			code = ("import os, runpy, sys\nkit, link, new = sys.argv[1:]\nsys.path.insert(0, kit)\nfrom smk.project import registry\n"
			        "class Changing(registry.Registry):\n\tdef __init__(self, *args):\n\t\tsuper().__init__(*args)\n"
			        "\t\tos.unlink(link)\n\t\tos.symlink(new, link, True)\n"
			        "registry.Registry = Changing\nsys.argv = [os.path.join(kit, 'master.py'), 'hook']\nrunpy.run_path(sys.argv[0], run_name='__main__')\n")
			folder = str(self.folders["one"])
			direct = subprocess.run([sys.executable, "-I", "-c", code, str(self.home / "session-master-kit"), str(self.root / "current"), str(self.releases[1])],
			                        input=self.tool_call(path, folder), env=dict(self.env, SESSION_MASTER_PROJECT_ID="one"), cwd=folder, capture_output=True)
			self.assertEqual((direct.returncode, os.readlink(self.root / "current")), (2, str(self.releases[1])), direct.stderr)
			self.assertIn(b"BLOCKED: a project folder was changed during this check", direct.stderr)
			if os.name == "nt":
				continue
			self.lead(self.releases[0])
			send = self.api.hook_calls.send_msg

			def late(sock, message):
				"""Change the link after the server's own check, then send. Changed again when the system dropped the child's socket."""
				self.lead(self.releases[os.readlink(self.root / "current") == str(self.releases[0])])
				send(sock, message)

			with mock.patch.object(self.api.hook_calls, "send_msg", side_effect=late):
				self.assertEqual(self.hook("one", path), (2, direct.stderr.decode()))

	def test_link_is_changed_before_a_permit(self):
		"""Only tools that write are blocked by a changed link, and a one-shot Git permit is not spent on a blocked call."""
		self.linked()
		from smk.hooks import before_tool
		self.lead(self.releases[1])	# the registry of this process knows the first folder
		call = json.loads(self.tool_call(["git commit -m a"], str(self.home)))
		with mock.patch.object(before_tool.git_gate, "enabled", return_value=True), mock.patch.object(before_tool.git_gate, "consume") as consume:
			self.assertIn("folder was changed", before_tool._hook_builtin_reason(dict(call, agent_id=None)))
			consume.assert_not_called()
			self.lead(self.releases[0])
			self.assertIsNone(before_tool._hook_builtin_reason(dict(call, agent_id=None)))
			consume.assert_called_once()
		self.lead(self.releases[1])
		for tool, blocked in (("Write", True), ("apply_patch", True), ("Read", False)):
			data = dict(call, tool_name=tool, tool_input={"file_path": str(self.root / "x.py")})
			self.assertEqual(bool(before_tool._hook_builtin_reason(data)), blocked, tool)

	def test_link_into_another_project(self):
		"""Folders that cannot be told apart: agents of a project write nowhere, with and without the server, until the link is changed back."""
		self.linked()
		self.lead(self.folders["two"])
		for path in (self.folders["two"] / "x.py", self.home / "x.py", self.folders["one"] / "x.py"):
			served, direct = self.hook("one", path), self.direct("one", path)
			self.assertEqual(served[0], 2, served)
			self.assertIn("BLOCKED: overlapping project folders: linked", served[1])
			self.assertEqual(served, direct)
		self.assertNotEqual(self.direct(None, self.home / "x.py", lead=True)[0], 2)	# the master must be able to correct it
		self.assertEqual(self.hook(None, self.home / "x.py")[0], 2)	# a native sub-agent
		self.lead(self.releases[0])
		self.refused("one", "two")
		self.allowed("one", "one")

	def test_unknown_project(self):
		"""An agent of a project that is not registered writes nowhere, served or not."""
		for owner in ("home", "one"):
			rc, err = self.hook("nosuch", self.folders[owner] / "x.py", folder=str(self.home))
			self.assertEqual((rc, err.strip()), (2, "BLOCKED: unknown project: nosuch (SESSION_MASTER_PROJECT_ID)"))
		master = self.home / "session-master-kit" / "master.py"
		rc, _, err = tkit.run_script(master, "hook", env=dict(self.env, SESSION_MASTER_PROJECT_ID="nosuch"), stdin="{}")
		self.assertEqual(rc, 2, err)
		rc, _, err = tkit.run_script(master, "stop-hook", env=dict(self.env, SESSION_MASTER_PROJECT_ID="nosuch"), stdin="{}")
		self.assertNotEqual(rc, 2, err)	# it guards nothing: it must not keep the host from stopping
		self.allowed("one", "one")

	def test_two_callers_at_once(self):
		"""Calls of two projects at the same time each get the answer of their own project."""
		self.api.stop()	# also while the hook processes start
		jobs = [(p, o) for _ in range(4) for p in ("one", "two") for o in ("one", "two")]
		with concurrent.futures.ThreadPoolExecutor(4) as pool:
			got = list(pool.map(lambda job: self.hook(job[0], self.folders[job[1]] / "x.py")[0], jobs))
		self.assertEqual(got, [0 if p == o else 2 for p, o in jobs])

	def test_other_import_time_values(self):
		"""A protected file named by the caller's environment, not the server's; nothing stays for the next caller."""
		ledger = self.home / "own" / "ledger.jsonl"
		rc, err = self.hook(None, ledger, MASTER_LEDGER_FILE=str(ledger))
		self.assertEqual(rc, 2, err)
		self.assertEqual(self.hook(None, ledger)[0], 0)

	@FORK
	def test_processes_are_reused(self):
		"""Callers with the same values share a hook process; the number of processes is limited."""
		self.allowed("one", "one")
		pids = {z["proc"].pid for z in self.api._Z}
		self.allowed("one", "one")
		self.assertEqual({z["proc"].pid for z in self.api._Z}, pids)
		first = self.api._Z[-1]
		self.assertEqual(first["read"]["SESSION_MASTER_PROJECT_ID"], "one")
		with mock.patch.object(self.api, "_MAX_PROCESSES", 2):
			self.api.stop()
			for project in ("one", "two", "one", "home"):	# "two" is the one unused for longest
				self.allowed(project, project)
				self.assertLessEqual(len(self.api._Z), 2)
			self.assertEqual([z["read"]["SESSION_MASTER_PROJECT_ID"] for z in self.api._Z], ["one", "home"])
		self.assertEqual(first["proc"].poll(), 0, "an ended hook process stops by itself")

	@FORK
	def test_configuration_change(self):
		"""Hook processes that read an older configuration end, whichever project they serve."""
		self.allowed("one", "one")
		self.allowed("two", "two")
		old = [z["proc"] for z in self.api._Z]
		with mock.patch.object(self.api, "_config_sig", return_value="changed"):
			self.allowed("one", "one")
			self.assertTrue(all(p.poll() is not None for p in old))

	@FORK
	def test_no_fitting_process(self):
		"""A child whose values are not the caller's never runs the hook: the call fails, and the launcher checks it itself."""
		with mock.patch.object(self.api, "_fits", return_value=False), self.assertRaises(OSError):
			self.hook("one", self.folders["one"] / "x.py")

	@FORK
	def test_some_variables_are_known(self):
		"""The server knows one variable that the hook code reads, and the caller differs in another one: a second process takes the call."""
		self.api.stop()
		with mock.patch.object(self.api, "_NAMES", {"SESSION_MASTER_PROJECT_ID"}):
			self.assertEqual(self.hook("one", self.folders["one"] / "x.py", MASTER_LEDGER_FILE=str(self.home / "own" / "x.jsonl")), (0, ""))

	def test_empty_value_is_not_a_missing_one(self):
		"""The hook code can treat them differently, so such callers do not share a process."""
		for read, env, expected in (({"X": None}, {"X": ""}, False), ({"X": ""}, {}, False), ({"X": ""}, {"X": ""}, True), ({"X": None}, {}, True)):
			self.assertEqual(self.api._fits(read, env), expected, (read, env))

	@FORK
	def test_every_variable_is_recorded(self):
		"""The hook process names what it read before a call, set or not."""
		self.allowed("one", "one")
		read = self.api._Z[-1]["read"]
		self.assertLessEqual({"SESSION_MASTER_PROJECT_ID", "SESSION_MASTER_RAG_DIR", "SESSION_MASTER_DIR", "MASTER_LEDGER_FILE",
		                      "MASTER_QUESTIONS_FILE", "WRITE_GATE_FLAG", "MAIN_CONTEXT_HARD", "REREAD_GUARD_THRESHOLD"}, set(read))
		self.assertIsNone(read["WRITE_GATE_FLAG"])
		self.assertNotIn("PATH", read)	# a variable of the whole environment would give nearly every caller a process of its own
		# every variable read at import, by name: one that differs between callers gives each of them a hook process of its own
		self.assertLessEqual(set(read), {"AFTER_DEMO_BUSY", "CLAUDE_RAG_DIR", "CODEX_HOME", "HOME", "MAIN_CONTEXT_HARD", "MASTER_LEDGER_FILE",
		                                 "MASTER_QUESTIONS_FILE", "REREAD_GUARD_LARGE_LINES", "REREAD_GUARD_THRESHOLD", "SESSION_MASTER_DIR",
		                                 "SESSION_MASTER_LOCK_WAIT",	# set by the dashboard for its commands only
		                                 "SESSION_MASTER_PROJECT_ID", "SESSION_MASTER_RAG_DIR", "SESSION_MASTER_STATE_ROOT", "WRITE_GATE_FLAG",
		                                 "KIT_TEST_SANDBOX"})	# the mark of the tests' guard (kit_loader): only tests set it

	@FORK
	def test_variable_of_the_server_only(self):
		"""A variable that only the server has does not reach the caller's hook process."""
		self.allowed("one", "one")	# the server knows the variables
		self.api.stop()
		with mock.patch.dict(os.environ, WRITE_GATE_FLAG=str(self.home / "flag")):
			self.allowed("one", "one")
		self.assertIsNone(self.api._Z[-1]["read"]["WRITE_GATE_FLAG"])

	@FORK
	def test_child_takes_only_the_callers_environment(self):
		"""The hook sees the caller's environment and nothing else; a child without a request ends without a hook and without an error."""
		from smk.hooks import served
		req = {"name": "hook", "stdin": "", "env": {"CALLER_ONLY": "1"}, "cwd": None}
		for request, expected in ((req, [req["env"]]), (None, [])):
			seen, errors = [], io.StringIO()
			with mock.patch.dict(os.environ, SERVER_ONLY="1"), mock.patch.object(served, "send_msg"), \
			     mock.patch.object(served, "recv_msg", return_value=request), mock.patch.object(served.os, "_exit") as end, \
			     mock.patch.object(sys, "__stderr__", errors), \
			     mock.patch.object(served, "run_here", side_effect=lambda *_: seen.append(dict(os.environ)) or (0, b"", b"")):
				served._child(None, "")
			self.assertEqual((seen, errors.getvalue()), (expected, ""))
			end.assert_called_once_with(0)

	@FORK
	def test_recording_ends_with_the_preload(self):
		"""Only variables read during the import are recorded; the class of os.environ is the usual one again."""
		import socket
		from smk.hooks import served
		usual = type(os.environ)
		mine, theirs = socket.socketpair()
		mine.close()	# the main loop ends at once
		with mock.patch.object(served, "_PRELOAD", ()), mock.patch.object(served.signal, "signal"), mock.patch.dict(served._READ, clear=True):
			try:
				self.assertEqual(served.zygote("", theirs.detach()), 0)
				self.assertIs(type(os.environ), usual)
			finally:
				os.environ.__class__ = usual

	@FORK
	def test_dead_process_is_replaced(self):
		"""After a hook process was killed the next call gets a new one."""
		self.allowed("one", "one")
		dead = self.api._Z[-1]["proc"]
		dead.kill()
		dead.wait(50)
		self.refused("one", "two")
		self.assertNotIn(dead, [z["proc"] for z in self.api._Z])

	@FORK
	def test_process_cannot_end_before_the_send(self):
		"""Another thread that ends the hook processes between the choice and the send waits, and the call is still answered."""
		self.allowed("one", "one")
		send, others, held = self.api.socket.send_fds, [], []

		def slow_send(*args):
			"""End every hook process from another thread, then send."""
			held.append(self.api._LOCK.locked())
			others.append(threading.Thread(target=self.api.stop))
			others[-1].start()
			others[-1].join(0.3)	# it finishes only when the lock is free
			return send(*args)

		with mock.patch.object(self.api.socket, "send_fds", side_effect=slow_send):
			self.refused("one", "two")
		for thread in others:
			thread.join()
		self.assertEqual(set(held), {True})	# also when the other thread comes too late on a busy machine

	@FORK
	def test_processes_end_under_the_lock(self):
		"""stop() holds the lock while it ends each process."""
		self.allowed("one", "one")
		self.allowed("two", "two")
		end, held = self.api._end, []
		with mock.patch.object(self.api, "_end", side_effect=lambda z: (held.append(self.api._LOCK.locked()), end(z))):
			self.api.stop()
		self.assertGreater(len(held), 1)
		self.assertEqual(set(held), {True})

	def played(self, *messages):
		"""(result of one hook call, hook processes asked) when the children of the hook process send MESSAGES (None: the child is gone).
		No real child, because the system can drop the socket of one."""
		req = {"name": "hook", "stdin": "", "env": {"X": "1"}, "cwd": None}
		process = {"ctrl": None, "names": set(), "proc": None}
		with mock.patch.object(self.api, "_zygote", return_value=process) as asked, mock.patch.object(self.api, "_NAMES", set()), \
		     mock.patch.object(self.api, "_hand_over") as over, \
		     mock.patch.object(self.api.socket, "send_fds"), mock.patch.object(self.api.hook_calls, "send_msg"), \
		     mock.patch.object(self.api.hook_calls, "recv_msg", side_effect=messages):
			try:
				result = self.api._forked(req)
			except OSError as ex:
				result = type(ex).__name__, str(ex)
		self.assertEqual(len({call.args[3] for call in over.call_args_list}), 1)	# one end of the time, for every new try
		return result, asked.call_count

	@FORK
	def test_child_that_is_gone(self):
		"""When a child ends before its first message, one new child takes the call; when that ends too, the call fails. A first process that
		does not fit, because the variables were not known, does not use up the new try: for a lost child, and for a changed link."""
		fits = {"pid": 0, "read": {"X": "1"}, "folders": {}}
		other, moved = dict(fits, read={"X": "2"}), dict(fits, folders={str(self.home): "elsewhere"})
		answer = {"rc": 2, "out": "", "err": "no"}
		done, lost = (2, b"", b"no"), ("ConnectionResetError", "no hook child")
		for messages, expected in (((fits, answer), (done, 1)), ((None, fits, answer), (done, 2)), ((None, None), (lost, 2)),
		                           ((other, None, fits, answer), (done, 3)), ((other, None, None, None), (lost, 4)), ((other, moved, fits, answer), (done, 3)),
		                           ((other, moved, moved), (("OSError", "a project folder is being changed"), 3))):
			self.assertEqual(self.played(*messages), expected, messages)

	@FORK
	def test_choice_is_changed_under_the_lock_only(self):
		"""What the choice of a hook process depends on is written by one call at a time."""
		api, seen = self.api, []

		class Names(set):
			"""Notes whether the lock is held at a change."""

			def update(self, *others):
				"""As set.update."""
				seen.append(("names", api._LOCK.locked()))
				super().update(*others)

		class Process(dict):
			"""Notes whether the lock is held at a change."""

			def __setitem__(self, key, value):
				"""As dict.__setitem__."""
				seen.append((key, api._LOCK.locked()))
				super().__setitem__(key, value)

		self.allowed("one", "one")
		with mock.patch.object(api, "_NAMES", Names(api._NAMES)), mock.patch.object(api, "_Z", [Process(z) for z in api._Z]) as kept:
			self.allowed("one", "one")
		api._Z[:] = kept
		self.assertEqual(set(seen), {("names", True), ("read", True), ("folders", True)})

	@FORK
	def test_process_that_does_not_end_is_killed(self):
		"""A hook process that ignores the end of its socket does not stay."""
		self.allowed("one", "one")
		proc = self.api._Z[-1]["proc"]
		os.kill(proc.pid, signal.SIGSTOP)
		self.addCleanup(lambda: proc.poll() is None and proc.kill())
		with mock.patch.object(proc, "wait", side_effect=subprocess.TimeoutExpired("hook-server", 2)):
			self.api.stop()
		self.assertEqual(proc.wait(50), -signal.SIGKILL)

	def test_repeated_call(self):
		"""The answer of an earlier try is used for the same project only."""
		data, folder, got = self.tool_call(self.folders["one"] / "x.py", str(self.home)), str(self.home), []
		for project in ("one", "one", "two", "one", None, "home", None):	# None: the session itself
			env = dict(self.env, **({"SESSION_MASTER_PROJECT_ID": project} if project else {}))
			res = self.run_hook(data, env, folder, "request-repeated")
			got.append((res["rc"], res["repeated"]))
		self.assertEqual(got, [(0, False), (0, True), (2, False), (0, True), (0, False), (2, False), (0, True)])

	def test_first_call_does_not_finish(self):
		"""A repeat waits for the first call; the message names the request only."""
		key = ("request-stuck", "one")
		with mock.patch.dict(self.api._RESULTS, {key: threading.Event()}), mock.patch.object(self.api, "CALL_TIMEOUT", -0.5), \
		     self.assertRaisesRegex(TimeoutError, "^the first call of request request-stuck did not finish$"):
			self.api.run("hook", b"{}", {"SESSION_MASTER_PROJECT_ID": "one"}, "", 0, key[0])

	def test_waiting_call_without_environment(self):
		"""A hook call of the waiting folder without the caller's environment does not run with the server's."""
		for env in ({}, None):
			with mock.patch.object(self.api, "run") as run:
				code, res = self.api.run_waiting({"hook": "stop-hook", "stdin": "{}", "env": env, "id": "request-waiting"})
			self.assertEqual((code, res["rc"]), (200, 2))
			self.assertIn("no environment", res["err"])
			run.assert_not_called()

	def test_waiting_call_keeps_what_it_brought(self):
		"""A hook call of the waiting folder runs with its own name, input, environment and folder."""
		env, answer = {"SESSION_MASTER_PROJECT_ID": "one"}, {"rc": 0, "out": b"", "err": b"", "ms": 0, "repeated": False}
		with mock.patch.object(self.api, "run", return_value=answer) as run:
			code, res = self.api.run_waiting({"hook": "stop-hook", "stdin": '{"a": "\xe9"}', "env": env, "id": "request-waiting", "cwd": "/x", "caller": 7})
		self.assertEqual((code, res["rc"]), (200, 0))
		run.assert_called_once_with("stop-hook", b'{"a": "\xe9"}', env, "/x", 7, self.api._call_id("request-waiting", b'{"a": "\xe9"}'))

	def test_environment_arrives_unchanged(self):
		"""No value becomes another variable, and the last one has no added line end."""
		from smk.session import hook_calls
		for env in ({"A": "1", "SESSION_MASTER_PROJECT_ID": "one"},
		            {"SESSION_MASTER_PROJECT_ID": "one", "TEXT": "a\nSESSION_MASTER_PROJECT_ID=home\n"},
		            {"TEXT": "a\nSESSION_MASTER_PROJECT_ID=home", "SESSION_MASTER_PROJECT_ID": "one"},
		            {"EMPTY": "", "BASH_FUNC_x%%": "() {  echo a=b\n}", "BYTES": "\udcff\x1e", "SESSION_MASTER_PROJECT_ID": "one"}):
			body = hook_calls.join_body(b"{}", env)
			self.assertEqual(hook_calls.split_body(body), (b"{}", env))
			code, args = self.post(body)
			self.assertEqual((code, args[:3]), (200, ("hook", b"{}", env)))
		self.assertEqual(hook_calls.split_body(b"{}\x1eA=1\0A=2\0noise\0=C:=C\0")[1], {"A": "1"})

	def test_client_sends_the_whole_environment(self):
		"""hook_client.py sends its input and every variable as it is, a value of several lines too."""
		from smk.session import hook_calls, server_client
		client = tkit.load_path("served_client", self.home / "session-master-kit" / "hook_client.py")
		server_client.ensure_key(str(self.state))
		(self.state / "input").write_bytes(b"{}")
		with mock.patch.dict(os.environ, SESSION_MASTER_PROJECT_ID="one", TEXT="a\nSESSION_MASTER_PROJECT_ID=home\n"), \
		     mock.patch.object(client, "_wait_for_server", return_value={"port": 1}), \
		     mock.patch.object(client, "_send", return_value=(200, 0, b"", b"")) as send:
			self.assertEqual(client.main(["hook", "request-client", str(self.state / "input")]), 0)
			self.assertEqual(hook_calls.split_body(send.call_args.args[4]), (b"{}", dict(os.environ)))
			places = dict(USERPROFILE=r"C:\Users\worker", HOMEDRIVE="C:", HOMEPATH=r"\Users\worker", SESSION_MASTER_STATE_ROOT=str(self.state))
			with mock.patch.dict(os.environ, places), mock.patch.object(self.api.PC, "is_windows", return_value=True), mock.patch.object(server_client, "queue") as queue:
				send.return_value = (400, None, b"", b"")
				client.main(["post-hook", "request-queued", str(self.state / "input")])
				saved = queue.call_args.args[1]["env"]
				self.assertEqual(saved["SESSION_MASTER_PROJECT_ID"], "one")
				self.assertEqual({k: saved[k] for k in places}, places)
				self.assertNotIn("TEXT", saved)

	def test_environment_of_the_other_launcher(self):
		"""Older launchers sent the output of `set` when no line could be the rest of a value."""
		good = b"ProgramFiles(x86)=C:\\Program Files (x86)\r\nEMPTY=\r\nTEXT= a=b \r\nSESSION_MASTER_PROJECT_ID=one\r\n"
		code, args = self.post(b"{}&" + good, X_SMK_Env_Bytes=str(len(good)))
		self.assertEqual((code, args and args[:3]), (200, ("hook", b"{}", {"ProgramFiles(x86)": "C:\\Program Files (x86)", "EMPTY": "", "TEXT": " a=b ",
		                                                              "SESSION_MASTER_PROJECT_ID": "one"})))
		none = self.post(b"&" + good, X_SMK_Env_Bytes=str(len(good)))	# no hook input
		self.assertEqual((none[0], none[1] and none[1][:3]), (200, ("hook", b"", args[2])))
		for extra in (b"session_master_project_id=home\r\n", b"name=1\r\nNAME=2\r\n", b"name=1\r\nname=2\r\n", b"TEXT2=a\nX=home\r\n", b"rest\r\n",
		              b"=home\r\n", b"\r\n", b"CUT=a", b"CUT=a\n"):
			self.assertEqual(self.post(b"{}&" + good + extra, X_SMK_Env_Bytes=str(len(good + extra))), (400, None), extra)
		if os.name != "nt":	# the code page of cmd exists on Windows only
			self.assertEqual(self.post(b"{}&A=\xff\r\n", X_SMK_Env_Bytes="5"), (400, None))

			def search(name):
				"""A stand-in for that code page."""
				return codecs.lookup("cp850") if name == "oem" else None

			codecs.register(search)
			self.addCleanup(codecs.unregister, search)
		code, args = self.post(b"{}&A=\x81\r\n", X_SMK_Env_Bytes="5")	# not UTF-8: a letter of the code page
		self.assertEqual((code, args and args[2]), (200, {"A": b"\x81".decode("oem")}))

	def test_call_without_environment(self):
		"""A request without the caller's environment is refused; the hook does not run with the server's."""
		for body in (b"{}", b"{}\x1e", b"{}\x1eA=1", b"{}\x1eA=1\0B=cut", b"{}\x1e\0"):
			self.assertEqual(self.post(body), (400, None), body)

	def test_other_kit_version(self):
		"""A launcher of the older body format (lines, header X-SMK-Hook) is refused; it checks the call itself."""
		from smk.session import hook_calls
		lines = b"{}\x1eSESSION_MASTER_PROJECT_ID=one\n"
		self.assertEqual(self.post(lines, X_SMK_Hook_Name=None, X_SMK_Hook="hook"), (400, None))
		self.assertEqual(self.post(lines), (400, None))
		self.assertEqual(self.post(hook_calls.join_body(b"{}", {"A": "1"}), X_SMK_Hook_Name=None, X_SMK_Hook="hook"), (400, None))
		kit = self.home / "session-master-kit"
		self.assertIn('"%s: ' % hook_calls.NAME_HEADER, (kit / "hook.sh").read_text(encoding="utf-8"))
		self.assertIn("served.NAME_HEADER: name", (kit / "smk/hooks/hook_client.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
	unittest.main()
