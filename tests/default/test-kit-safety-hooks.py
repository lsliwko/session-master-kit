"""The safety checks (git and write protection) refuse a call when they cannot run, commands that only read pass them, and an agent
runs only the `master.py` commands of agents. No git runs."""
import importlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
sys.path.pop(0)

SAFETY = ("hook", "write-gate", "codex-patch")
OTHER = ("post-hook", "stop-hook", "agent-brief")


@unittest.skipIf(os.name == "nt", "hook.sh and signals of POSIX")
class Launcher(unittest.TestCase):
	"""hook.sh with a stand-in for the Python client."""

	def setUp(self):
		"""A folder with the launcher only."""
		self.project = tkit.temp_project()
		self.kit = Path(self.project.proj) / "kit"
		self.kit.mkdir()
		shutil.copy(Path(tkit.kit_dir()) / "hook.sh", self.kit / "hook.sh")

	def client(self, code):
		"""Make CODE the Python client."""
		(self.kit / "hook_client.py").write_text(code, encoding="utf-8")

	def run_hook(self, name, stdin="{}", **env):
		"""(exit code, stdout, stderr) of the hook NAME."""
		r = subprocess.run(["/bin/sh", str(self.kit / "hook.sh"), name], input=stdin.encode(), capture_output=True, timeout=300,
		                   env=dict(self.project.env, **env), cwd=self.project.proj)
		return r.returncode, r.stdout.decode(), r.stderr.decode()

	def test_a_failed_safety_check_refuses(self):
		"""Exit codes of a client that fails, is killed or is missing: 2 for a safety check, as before for every other hook."""
		for code, other in (("raise SystemExit(1)", 1), ("import os; os.kill(os.getpid(), 9)", 137), ("raise SystemExit(127)", 127), (None, 0)):
			if code is None:
				os.remove(self.kit / "hook_client.py")
			else:
				self.client(code)
			for name in SAFETY:
				rc, _out, err = self.run_hook(name)
				self.assertEqual(rc, 2, (name, code, err))
				self.assertIn("BLOCKED", err)
			for name in OTHER:
				self.assertEqual(self.run_hook(name)[0], other, (name, code))

	def test_answers_stay(self):
		"""Exit codes 0 and 2 of a safety check are passed on."""
		for code in (0, 2):
			self.client("raise SystemExit(%d)" % code)
			for name in SAFETY:
				self.assertEqual(self.run_hook(name)[0], code, name)

	def test_no_python(self):
		"""Without a Python a safety check refuses and every other hook lets the call go on."""
		tools = Path(self.project.tmp) / "tools"
		tools.mkdir()
		for name in ("cat", "rm", "grep", "mktemp", "env", "head", "tail"):
			os.symlink(shutil.which(name), tools / name)
		self.client("raise SystemExit(0)")
		self.assertEqual(self.run_hook("hook", PATH=str(tools))[0], 2)
		self.assertEqual(self.run_hook("post-hook", PATH=str(tools))[0], 0)

	def test_antigravity_gets_an_answer(self):
		"""Antigravity goes on after a failed hook, so the refusal is an answer with exit code 0."""
		self.client("raise SystemExit(1)")
		rc, out, _err = self.run_hook("hook", json.dumps({"toolCall": {"name": "run_command"}}))
		self.assertEqual((rc, json.loads(out)["decision"]), (0, "deny"))

	def test_stopped_by_the_host(self):
		"""A host that ends a slow hook with its whole process group gets the refusal from a safety check."""
		self.client("import os, signal\nos.killpg(os.getpgrp(), signal.SIGTERM)\n")
		for name, expected in (("hook", 2), ("post-hook", 1)):
			r = subprocess.run(["/bin/sh", str(self.kit / "hook.sh"), name], input=b"{}", capture_output=True, timeout=300,
			                   env=self.project.env, cwd=self.project.proj, start_new_session=True)
			self.assertEqual(r.returncode, expected, name)


class Client(unittest.TestCase):
	"""hook_client.py and master.py of a copy of the kit, without the SMK server."""

	def setUp(self):
		"""A fresh copy, as the tests break it."""
		self.project = tkit.temp_project()
		self.kit = Path(tkit.copy_kit(Path(self.project.proj) / "session-master-kit"))
		self.body = Path(self.project.tmp) / "body"
		self.body.write_text(json.dumps({"tool_name": "Bash", "tool_input": {"command": "true"}, "cwd": self.project.proj}), encoding="utf-8")

	def client(self, name):
		"""Exit code of the Python client for the hook NAME."""
		return self.project.run(str(self.kit / "hook_client.py"), name, "r1", str(self.body))[0]

	def test_guard_script_fails(self):
		"""A guard script that ends with another code than 0 and 2 refuses the call."""
		(self.kit / "write-gate-hook.py").write_text("raise SystemExit(1)\n", encoding="utf-8")
		self.assertEqual(self.client("write-gate"), 2)

	def test_guard_script_hangs(self):
		"""A guard script that does not end refuses the call."""
		(self.kit / "write-gate-hook.py").write_text("import time; time.sleep(30)\n", encoding="utf-8")
		self.project.env["SMK_HOOK_BUDGET"] = "-5"	# the shortest time limit of the client: 1 s
		self.assertEqual(self.client("write-gate"), 2)

	def test_broken_package(self):
		"""With a package that does not load, the safety checks refuse and other hooks let the call go on."""
		(self.kit / "smk" / "hooks" / "served.py").write_text("raise RuntimeError('broken')\n", encoding="utf-8")
		for name in SAFETY:
			self.assertEqual(self.client(name), 2, name)
		self.assertEqual(self.client("post-hook"), 0)

	def test_broken_check(self):
		"""master.py and the Codex patch check refuse when the check cannot be loaded."""
		(self.kit / "smk" / "hooks" / "before_tool.py").write_text("raise RuntimeError('broken')\n", encoding="utf-8")
		stdin = self.body.read_text(encoding="utf-8")
		self.assertEqual(self.project.run(str(self.kit / "master.py"), "hook", stdin=stdin)[0], 2)
		(self.kit / "master.py").write_text("raise RuntimeError('broken')\n", encoding="utf-8")
		self.assertEqual(self.project.run(str(self.kit / "codex-patch-hook.py"), stdin=stdin)[0], 2)


	def script(self, name):
		"""(exit code, output) of the hook script NAME run on a tool call."""
		rc, out, err = self.project.run(str(self.kit / name), stdin=self.body.read_text(encoding="utf-8"))
		return rc, out + err

	def test_guard_scripts_of_a_broken_kit_and_the_way_out(self):
		"""write-gate and codex-patch refuse in one line when the kit does not load; an install from a checkout repairs it."""
		scripts = {"write-gate-hook.py": "write_gate.py", "codex-patch-hook.py": "codex_patch.py"}
		for script, module in scripts.items():
			(self.kit / "smk" / "hooks" / module).write_text("raise ImportError('broken')\n", encoding="utf-8")
			rc, said = self.script(script)
			self.assertEqual(rc, 2, said)
			self.assertEqual(len(said.strip().splitlines()), 1, said)
			self.assertIn("BLOCKED", said)
			self.assertIn("in a terminal", said)
			self.assertIn("master.py install", said)
		self.assertEqual(self.project.run(str(Path(tkit.kit_dir()) / "master.py"), "install", self.project.proj)[0], 0)
		for script in scripts:
			self.assertEqual(self.script(script)[0], 0, script)

	def test_guard_scripts_retry_during_an_install(self):
		"""While an install is pending a script that does not load yet is tried again; a finished file is then used."""
		loader = tkit.load_path("safety_kit_loader", self.kit / "kit_loader.py")
		with mock.patch.dict(os.environ, self.project.env):
			marker = Path(loader.kit_state(str(self.kit))) / "install.pending"
		marker.parent.mkdir(parents=True, exist_ok=True)
		marker.write_text("x", encoding="utf-8")
		module = self.kit / "smk" / "hooks" / "write_gate.py"
		good = module.read_text(encoding="utf-8")
		count = Path(self.project.tmp) / "tries"
		module.write_text("open(%r, 'a').write('x')\nif len(open(%r).read()) < 3:\n\traise ImportError('half')\n%s"
		                  % (str(count), str(count), good.split("\n", 1)[1]), encoding="utf-8")
		rc, said = self.script("write-gate-hook.py")
		self.assertEqual((rc, count.read_text(encoding="utf-8")), (0, "xxx"), said)


class Settings(unittest.TestCase):
	"""The hook settings."""

	def test_templates(self):
		"""The guard entries of Claude Code and Cursor refuse on failure; no other entry does."""
		for name in ("claude", "claude.windows"):
			data = json.loads(Path(tkit.kit_path("templates/hooks.%s.example.json" % name)).read_text(encoding="utf-8"))
			entries = [h for groups in data["hooks"].values() for g in groups for h in g["hooks"]]
			marked = sorted(h["command"].split()[-1] for h in entries if h.get("onFailure") == "block")
			guards = sorted(h["command"].split()[-1] for h in entries if h["command"].split()[-1] in SAFETY)
			self.assertEqual(marked, guards, name)
			self.assertIn("hook", marked)
		data = json.loads(Path(tkit.kit_path("templates/hooks.cursor.example.json")).read_text(encoding="utf-8"))
		self.assertTrue(data["hooks"]["beforeShellExecution"][0]["failClosed"])

	def test_one_list(self):
		"""The launchers and the client name the same safety checks as the server."""
		text = lambda name: (Path(tkit.kit_dir()) / name).read_text(encoding="utf-8")
		self.assertIn("case \"$N\" in %s) G=1" % "|".join(SAFETY), text("hook.sh"))
		self.assertIn("for %%%%N in (%s) do" % " ".join(SAFETY), text("hook.cmd"))
		self.assertIn('SAFETY = ("%s")' % '", "'.join(SAFETY), text("hook_client.py"))
		calls = tkit.load_path("safety_calls", Path(tkit.kit_path("smk/session/hook_calls.py")))
		self.assertEqual((set(SAFETY), set(SAFETY) <= calls.GUARDS), (set(calls.SAFETY), True))

	def test_merge_adds_the_keys(self):
		"""An existing install gets the key; a value of the user stays."""
		installer = tkit.load("installer")
		template = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": c, "onFailure": "block"}
		                                                                  for c in ("a", "b")]}]}}
		settings = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "a"},
		                                                                  {"type": "command", "command": "b", "onFailure": "continue"}]}]}}
		installer._merge_hooks(settings, template)
		self.assertEqual([h["onFailure"] for h in settings["hooks"]["PreToolUse"][0]["hooks"]], ["block", "continue"])


class Reads(unittest.TestCase):
	"""Commands that only read, and the master.py commands of agents."""

	@classmethod
	def setUpClass(cls):
		"""Load a copy in a temporary home."""
		project = tkit.temp_project()
		cls.home = Path(project.proj).resolve()
		cls.kit = Path(tkit.copy_kit(cls.home / "session-master-kit"))
		(cls.kit / "session-master-config.json").write_text("{}", encoding="utf-8")
		cls.env = dict(project.env, PATH=os.environ.get("PATH", ""), SESSION_MASTER_SERVER="off")
		env = mock.patch.dict(os.environ, cls.env, clear=True)
		env.start()
		cls.addClassCleanup(env.stop)
		cls.m = tkit.load_path("safety_master", cls.kit / "master.py")

	def reason(self, command, **extra):
		"""The hook's decision for a shell command."""
		return self.m._hook_builtin_reason(dict(tool_name="Bash", tool_input={"command": command}, cwd=str(self.home), **extra))

	def test_reads_pass(self):
		"""The refused reads of 24 and 25 December, and their like."""
		grep = ('cd %s; ls; K=session-master-kit; grep -rn "TEXT_MAX\\|4000" $K/smk --include=\'*\' -I 2>/dev/null | grep -v pycache | head -60; '
		        "grep -rn -i 'maxlength' $K --include='*.js' -I | head -30; sed -n 85,150p $K/smk/ledger/history.py") % self.home
		test = "tests/default/test-kit-git-setting-hook.py"
		for command in (grep, "python3 " + test, "python3 -I %s/kit/%s 2>&1 | tail -5" % (self.home, test),
		                "cat > %s/.smk/edit.py <<'EOF'\np = 'tests/default/test-kit-git-setting-hook.py'\nEOF" % self.home,
		                "cd session-master-kit; grep -n git-setting smk/cli/table.py | head; ls templates/*.md; cat VERSION"):
			self.assertFalse(self.reason(command, agent_id="a1"), command)

	def test_writes_stay_refused(self):
		"""Forms that write or run, next to the reads."""
		k = "K=session-master-kit; "
		for command in (k + "grep x $K --include='*'; sed -i 1d $K/session-master-config.json", k + "cat a > $K/session-master-config.json",
		                "K=-i; sed -n 1p $K session-master-kit/session-master-config.json",
		                "PATH=. grep x session-master-kit/*", "F='*'; cd session-master-kit && sed -i 1d $F",
		                k + "find $K -name '*' -delete", "python3 session-master-kit/smk/session/git_commit.py", "python3 tests/default/test-kit-x.py; python3 -c 'import git_commit'",
		                "python3 /tmp/git-setting.py", "python3 session-master-kit/master.py git-setting on"):
			self.assertTrue(self.reason(command, agent_id="a1"), command)

	def test_variables_of_the_line_are_followed(self):
		"""A settings file reached through a variable that the line sets: by a pattern, an index, a removed folder or a redirect."""
		k = "K=session-master-kit; "
		for command in ("grep x $K/* | sh", "cat $(echo $K/*)", "sed -n 1p $K/* -i", "cat $K[$(id)]", "grep x $K/* & rm -r $K", "rm -r $K",
		                "sed -i s/a/b/ $K/*", "cp /tmp/x $K/*.json", "cat /tmp/x | tee $K/*", "echo > $K/session-master-conf*"):
			self.assertTrue(self.reason(k + command, agent_id="a1"), command)
		for command in ("cat $K/*", "grep x $K/*", "ls $K/*; head -5 $K/*", "grep x $K/* | head", "sed -n 1p $K/VERSION", "python3 -I $K/master.py t-list",
		                "cat $(echo /tmp/a)", "grep x /tmp/* | sh"):
			self.assertFalse(self.reason(k + command, agent_id="a1"), command)

	def test_git_reason(self):
		"""The refusal of a git command names why."""
		refusal = sys.modules["smk.hooks.before_tool"]._home_git(dict(cwd=str(self.home)), "git commit -m x", True)
		self.assertIn("git policy for home (agents may only read; `git commit`", refusal)
		why = sys.modules["smk.hooks.before_tool"]._git_reason
		for command, args, word in (("git -C ~/x add -A", ["-C", "~/x", "add", "-A"], "write the full path"),
		                            ("git status; git push", ["push"], "';' is not allowed"), ("git push -f", ["push", "-f"], "`git push`")):
			self.assertIn(word, why(command, args, False), command)

	def test_every_command_is_classified(self):
		"""A new command of the table is put into one of the two lists."""
		lists = sys.modules["smk.session.agent_commands"]
		table = importlib.import_module("smk.cli.table")
		self.assertEqual(lists.ALLOWED | lists.REFUSED, set(table.BUILTIN_COMMANDS))
		self.assertFalse(lists.ALLOWED & lists.REFUSED)
		self.assertFalse([name for name in lists.REFUSED if not table._BY_NAME[name].help_flag])	# else `--help` would run it

	def test_served_check_that_fails(self):
		"""The server refuses the call of a safety check that fails to run; another hook goes on."""
		served = importlib.import_module("smk.hooks.served")

		def broken(_name):
			raise RuntimeError("broken")

		with mock.patch.dict(sys.modules, {"__main__": mock.Mock(_run_hook=broken)}):
			self.assertEqual([served.run_here(str(self.kit), name, b"{}")[0] for name in ("hook", "post-hook")], [2, 0])

	def test_sub_agent_commands(self):
		"""A sub-agent runs the commands of agents only; the master session and another copy of the kit are not limited."""
		kit = "python3 -I session-master-kit/master.py "
		for args in ("q-add 'x?'", "t-done 3", "claim", "inbox", "ack"):
			self.assertIn("only the master", self.reason(kit + args, agent_id="a1") or "", args)
		self.assertIn("only the master", self.reason("cd session-master-kit && python3 master.py t-done 3", agent_id="a1") or "")
		for args in ("queue pause", "queue start", "queue first 3"):	# the queue as a whole stays with the master
			self.assertIn("only the master", self.reason(kit + args, agent_id="a1") or "", args)
		for args in ("queue status", "queue add -- true", "queue cancel 3"):
			self.assertIsNone(self.reason(kit + args, agent_id="a1"), args)
		for args in ("post hello", "t-show 3", "q-show 4", "status", "proc-wait 1", "lock-files a --me x", "t-done --help"):
			self.assertFalse(self.reason(kit + args, agent_id="a1"), args)
		self.assertFalse(self.reason(kit + "t-done 3"))
		self.assertFalse(self.reason("python3 /tmp/copy/master.py t-done 3", agent_id="a1"))


class Repairs(unittest.TestCase):
	"""Ways round the agent commands and the git setting, and reads that must pass."""

	setUpClass = Reads.__dict__["setUpClass"]
	reason = Reads.reason
	KIT = "python3 -I session-master-kit/master.py "

	def refused(self, command, **extra):
		"""True when the check refuses the sub-agent's COMMAND."""
		return bool(self.reason(command, **(extra or {"agent_id": "a1"})))

	def test_help_word_runs_no_refused_command(self):
		"""Only `COMMAND --help` is help; the word elsewhere leaves the command what it is."""
		lists = sys.modules["smk.session.agent_commands"]
		for args in ("inbox x -h", "caffeine 1 -h", "t-add --title t body --help"):
			self.assertTrue(self.refused(self.KIT + args), args)
		for args in ("t-add --help", "inbox -h"):
			self.assertFalse(self.refused(self.KIT + args), args)
		self.assertFalse(lists.allowed("inbox", ["x", "--help"]))

	def test_agent_cannot_drop_its_marks(self):
		"""A started agent that takes its variables away is refused by the hook, and no refusal tells how to."""
		lists = sys.modules["smk.session.agent_commands"]
		marks = "-u SMK_AGENT_JOB -u SMK_AGENT_RUN -u SESSION_MASTER_RUN_ID "
		forms = ("env %spython3 -I session-master-kit/master.py claim x" % marks, "unset SMK_AGENT_JOB; " + self.KIT + "t-done 3",
		         "SMK_AGENT_JOB= " + self.KIT + "ack 3")
		for command in forms:
			self.assertFalse(self.reason(command), command)	# no agent: the master session is not limited
		with mock.patch.dict(os.environ, SMK_AGENT_JOB="job1"):
			for command in forms:
				self.assertIn("only the master", self.reason(command) or "", command)
			self.assertFalse(self.reason(self.KIT + "t-list"))
		self.assertNotIn("env -u", lists.text("claim"))

	def test_identity_of_a_process_with_marks(self):
		"""A session of its own passes, the agent itself is refused."""
		lists = sys.modules["smk.session.agent_commands"]
		row = dict(kind="agent", agent="job1", agent_id="agent-session", worker_pid=1)
		with mock.patch.dict(os.environ, SMK_AGENT_JOB="job1"), mock.patch.object(lists.processes, "session_pid", return_value=77), \
				mock.patch.object(lists.master_lock, "read_lock", return_value={}), mock.patch.object(lists.running, "read_procs", return_value=[row]):
			for own, started in (("own-session", False), ("agent-session", True)):
				with mock.patch.object(lists.processes, "session_ids", return_value={"session_id": own}):
					self.assertEqual(lists.started_agent(), started, own)
					self.assertEqual(lists.refusal("t-done", ["3"]) is not None, started, own)
					with mock.patch.dict(os.environ, SMK_QUEUE_RUN="run"):	# in a queue job the session is that of the service
						self.assertTrue(lists.started_agent(), own)
						self.assertIsNotNone(lists.refusal("t-done", ["3"]), own)

	def test_other_spellings_of_a_master_command(self):
		"""A variable that holds the whole call, names from xargs, loops and output, a pattern, and the other ids of a sub-agent."""
		for command in ('M="python3 -I session-master-kit/master.py"; $M t-done 3', "echo t-done 3 | xargs python3 session-master-kit/master.py",
		                "python3 session-master-kit/master.py $(echo t-done) 3", "for c in t-done t-list; do python3 session-master-kit/master.py $c 3; done",
		                "python3 session-master-kit/mast?r.py t-done 3", "python3 $X/master.py t-done 3", self.KIT + "batch start", self.KIT + "batch delay"):
			self.assertTrue(self.refused(command), command)
		self.assertTrue(self.refused(self.KIT + "t-done 3", agentId="a1"))
		for command in ('M="python3 -I session-master-kit/master.py"; $M t-list', "for c in status t-list; do python3 session-master-kit/master.py $c; done",
		                "echo 3 | xargs python3 session-master-kit/master.py t-show"):
			self.assertFalse(self.refused(command), command)

	def test_patterns_of_the_folder(self):
		"""Removing or moving the folder of the settings by a pattern is refused."""
		for command in ("rm -rf session-master-k*", "rm -r ./session-master-k*", "mv session-master-k?t /tmp/x"):
			self.assertTrue(self.refused(command), command)
		for command in ("rm -rf /tmp/x*", "rm -rf docs/*", "find session-master-kit -name '*.pyc' -delete"):
			self.assertFalse(self.refused(command), command)

	def test_more_reads_pass(self):
		"""sort, du, file, a background read and copies of the settings to /tmp; next to them the forms that write."""
		k = "K=session-master-kit; "
		r = "R=%s; " % self.home
		for command in (k + "grep x $K/* & ls $K", k + "grep -rn foo $K/* 2>/dev/null | sort", k + "grep -c foo $K/* | sort -t: -k2 -rn", k + "du -sh $K/*",
		                k + "file $K/*", k + "cp $K/session-master-config.json /tmp/x.json", r + "cp $R/session-master-kit/session-master-config.json /tmp/x/",
		                r + "diff $R/session-master-kit/session-master-config.json /tmp/x.json", r + "python3 -m json.tool $R/session-master-kit/session-master-config.json"):
			self.assertFalse(self.refused(command), command)
		for command in (k + "sort -o $K/session-master-config.json /tmp/a", k + "sort $K/* -o /tmp/a", k + "sort /tmp/a --output=$K/session-master-config.json",
		                k + "file -C -m $K/session-master-config.json", k + "cp $K/session-master-config.json .smk/x.json", k + "cp /tmp/a $K/session-master-config.json",
		                k + "cp -R /tmp/a $K/session-master-config.json", r + "python3 -m json.tool /tmp/a $R/session-master-kit/session-master-config.json",
		                "python3 -m json.tool session-master-kit/session-master-config.json",
		                k + "grep x $K/* & rm -r $K", "K=session-master-kit & sed -n 1p $K/session-master-config.json",
		                r + "X=/tmp/a; python3 -m json.tool $X $R/session-master-kit/session-master-config.json",
		                k + "X=-i; sed -n 1p $K/* $X", k + "X='*'; sed -n 1p $K/* $X"):
			self.assertTrue(self.refused(command), command)

	def test_copy_through_a_link(self):
		"""A link in /tmp that leads out of it is no destination of a plain read."""
		places = sys.modules["smk.session.write_places"]
		with mock.patch.object(places.os.path, "realpath", side_effect=lambda p: "/elsewhere/x" if p.startswith("/tmp/l/") else p):
			self.assertFalse(places.sure_reads("cp a /tmp/l/"))
			self.assertTrue(places.sure_reads("cp a /tmp/m/"))

	def test_letter_case_of_the_settings(self):
		"""A file is the same in another letter case."""
		places = sys.modules["smk.session.write_places"]
		self.assertTrue(places.writes_to([places.Write("/nowhere/dir/name.json")], {"/nowhere/Dir/Name.json"}, "/nowhere"))

	def test_text_written_to_a_file_is_data(self):
		"""A heredoc that only writes a file may name the settings; a line that also runs what it wrote may not."""
		write = "cat > %s/docs/edit.py <<'EOF'\np = 'session-master-kit/session-master-config.json'\nEOF" % self.home
		self.assertFalse(self.refused(write))
		self.assertTrue(self.refused(write + "\npython3 -I %s/docs/edit.py" % self.home))
		self.assertTrue(self.refused(write + "\nsh x\nEOF"))
		self.assertTrue(self.refused(write.replace("<<'EOF'", "<<EOF").replace("p = ", "$(sed -i s/a/b/ session-master-kit/session-master-config.json)")))
		self.assertTrue(self.refused(write.replace("%s/docs/edit.py" % self.home, "session-master-kit/session-master-config.json")))
		inside = write.replace("%s/docs/edit.py" % self.home, "session-master-config.json")	# relative to the call's folder, not the check's
		self.assertTrue(self.m._hook_builtin_reason(dict(tool_name="Bash", tool_input={"command": inside}, agent_id="a1",
		                                                  cwd="%s/session-master-kit" % self.home)))

	def test_served_scripts_that_fail(self):
		"""The server refuses also when the script of write-gate or codex-patch raises."""
		served = importlib.import_module("smk.hooks.served")
		folder = self.home / "broken-kit"
		folder.mkdir(exist_ok=True)
		for name in ("write-gate", "codex-patch"):
			(folder / served.HOOKS[name][0]).write_text("raise RuntimeError('broken')\n", encoding="utf-8")
			self.assertEqual(served.run_here(str(folder), name, b"{}")[0], 2, name)


class AgentProcess(unittest.TestCase):
	"""master.py inside the process of a started agent."""

	def setUp(self):
		"""A project with its own copy of the kit."""
		self.project = tkit.temp_project()
		self.kit = Path(tkit.copy_kit(Path(self.project.proj) / "session-master-kit"))

	def run_master(self, *args, **env):
		"""(exit code, all output) of master.py with ARGS and more variables ENV."""
		rc, out, err = self.project.run(str(self.kit / "master.py"), *args, env=dict(self.project.env, **env))
		return rc, out + err

	def test_refused_in_an_agent(self):
		"""Master commands are refused and change nothing; the commands of agents run; the claimed master is not limited."""
		for args in (("q-add", "x?"), ("t-done", "1"), ("claim", "x")):
			rc, text = self.run_master(*args, SMK_AGENT_JOB="job1", CLAUDE_SESSION_PID="1")
			self.assertEqual((rc, "only the master" in text), (1, True), (args, text))
		self.assertEqual(self.run_master("t-list", SMK_AGENT_JOB="job1")[0], 0)
		self.assertEqual(self.run_master("claim", "main")[0], 0)
		rc, text = self.run_master("t-add", "--title", "x", "a task", SMK_AGENT_JOB="job1")
		self.assertEqual(rc, 0, text)


if __name__ == "__main__":
	unittest.main()
