"""The guard lets harmless text and plain reads of a sub-agent pass: a here-document that is only stored, reads that are chained with other
statements, operators of Python code, and the command behind `queue add --` is checked like any other. Next to every case the forms that
stay refused. Nothing is run."""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
sys.path.pop(0)

SETTINGS = "session-master-kit/session-master-config.json"
BUILD = "tools/build-all.sh"


class Harmless(unittest.TestCase):
	"""A home with a copy of the kit, a master-only script and a work folder outside the home."""

	@classmethod
	def setUpClass(cls):
		"""Load the copy in a temporary home."""
		project = tkit.temp_project()
		cls.home = Path(project.proj).resolve()
		work = tempfile.TemporaryDirectory()
		cls.addClassCleanup(work.cleanup)
		cls.work = str(Path(work.name).resolve())
		kit = Path(tkit.copy_kit(cls.home / "session-master-kit"))
		(kit / "session-master-config.json").write_text(json.dumps({"master_only_commands": ["build-all\\.sh"]}), encoding="utf-8")
		env = mock.patch.dict(os.environ, dict(project.env, PATH=os.environ.get("PATH", ""), SESSION_MASTER_SERVER="off"), clear=True)
		env.start()
		cls.addClassCleanup(env.stop)
		cls.m = tkit.load_path("guard_harmless_master", kit / "master.py")

	def reason(self, command, cwd=None):
		"""The hook's decision for a sub-agent's shell command while another session is the master."""
		lock = sys.modules[self.m.master_blocks.__module__]
		with mock.patch.object(lock, "master_blocks", return_value="lead"):
			return self.m._hook_builtin_reason(dict(tool_name="Bash", tool_input={"command": command}, cwd=cwd or str(self.home), agent_id="a1"))

	def passes(self, *commands):
		"""Every one of COMMANDS is allowed."""
		for command in commands:
			with self.subTest(command=command):
				self.assertIsNone(self.reason(command))

	def refused(self, *commands):
		"""Every one of COMMANDS is refused."""
		for command in commands:
			with self.subTest(command=command):
				self.assertIn("BLOCKED", self.reason(command) or "")

	def document(self, target, text, before="", after="", end="'E'"):
		"""A line that stores TEXT in TARGET by a here-document."""
		return "%scat > %s <<%s\n%s\nE%s" % (before, target, end, text, after)

	def test_stored_text_is_no_command(self):
		"""Git arguments, settings names and master-only scripts in a text that is only written into a file."""
		cd = "cd %s && " % self.work
		for text in ("run(['master.py', 'git-commit']); import git_commit", "if arg == '--settings': open('%s', 'w')" % SETTINGS,
		             "grep -n x %s" % BUILD, "master.py write-allow x", "master.py git-setting git_commit projects_panel"):
			self.passes(self.document("edit.py", text, cd), self.document("edit.py", text, cd, "\nwc -l edit.py"),
			            self.document("edit.py", text, "mkdir -p %s/logs; cd %s/logs\n" % (self.work, self.work), "\ngrep -c x edit.py; ls"),
			            "cd %s; " % self.work + self.document("../%s/e.py" % os.path.basename(self.work), text).replace("cat >", "cat >>"))
		self.passes(self.document("%s/report.md" % self.work, "see %s" % BUILD, after="\nprintf '%%s\\n' \"$(date '+%%H:%%M') done\" >> %s/status.md" % self.work))

	def test_text_that_is_run_or_stored_in_a_guarded_file(self):
		"""The same text stays refused when the line runs it, or the file is a settings, rules or hook file."""
		text = "python3 -I session-master-kit/master.py git-commit; open('%s', 'w'); %s" % (SETTINGS, BUILD)
		cd = "cd %s && " % self.work
		for after in ("\npython3 -I edit.py", "\nsh edit.py", "\n./edit.py", "\n. edit.py", "\nbash < edit.py", "\ncat edit.py | sh",
		              "\nenv sh edit.py", "\npython3 -I session-master-kit/master.py queue add -- sh edit.py", "\nfind . -name edit.py -exec sh {} ;",
		              "\nxargs -a edit.py rm", "\nsh $_", "\nsed -i s/a/b/ x"):
			self.refused(self.document("edit.py", text, cd, after))
		for target in (str(self.home / SETTINGS), "session-master-kit/plugins/x.py", "session-master-kit/hook.sh", ".claude/settings.json",
		               ".git/hooks/pre-commit", "docs/rules/code.md", "AGENTS.md", "docs/hard-rules.md", "$F", "~/.zshenv", "x*"):
			self.refused(self.document(target, text))
		self.refused(self.document("edit.py", "$(sed -i s/a/b/ %s)" % SETTINGS, end="E"),
		             self.document("edit.py", text, cd).replace("cat >", "tee >(sh) >"),
		             self.document("edit.py", text, cd).replace("<<'E'", "<<'E' | sh"),
		             self.document("edit.py", text, "X=edit.py; "), self.document("edit.py", text, "cd $D && "),
		             "echo \"<<'E'\"\nrm %s\nE" % SETTINGS, "python3 - <<'E'\nopen('%s', 'w')\nE" % SETTINGS)

	def test_reads_chained_with_other_statements(self):
		"""A read next to a statement that is no read, the master-only script or settings file only in the read."""
		cd = "cd %s; " % self.work
		for read in ("grep -n x %s | head" % BUILD, "cat %s 2>&1 | cut -c1-9" % BUILD, "grep -n \"h2\\|libs\\.x\" %s" % BUILD, "ls -l %s 2>/dev/null" % BUILD):
			self.passes(cd + "unzip -l a.jar | grep b; %s" % read, "javap x; %s && ls" % read)
		self.passes("cd session-master-kit; grep -n \"^A\\b\\|^B *=\" smk/session/home.py; ssh host 'cat ~/x/*; ls ~/x'")

	def test_reads_that_hand_on_stay_refused(self):
		"""A read that writes, pipes into a program, or whose words a later statement takes."""
		for command in ("cat %s | sh" % BUILD, "head %s > c; sh c" % BUILD, "head x; %s" % BUILD, "grep -o %s x | sh" % BUILD,
		                "head %s |\n sh" % BUILD, "ls %s; sh $_" % BUILD, "ls %s; sh ${_}" % BUILD, "A=1 head %s; javap x" % BUILD,
		                "grep \"$(%s)\" x; javap" % BUILD, "ls %s | xargs sh; javap" % BUILD, "sed -i s/a/b/ %s; javap" % BUILD,
		                "sed -n 1e %s; javap" % BUILD, "rg --pre=%s x; javap" % BUILD, "bash <<E\ngrep x y\n%s\nE" % BUILD):
			self.refused(command)
		kit = "cd session-master-kit; "
		for command in (kit + "grep -l g session-master-config.json | xargs sed -i s/a/b/", kit + "ls session-master-config.json; sed -i s/a/b/ \"$_\"",
		                kit + "grep x y; sed -i s/a/b/ *", kit + "F=$(ls session-master-config.json); sed -i s/a/b/ $F",
		                kit + "cat session-master-config.json > /tmp/a; cp /tmp/a session-master-config.json; javap"):
			self.refused(command)

	def test_python_operators_are_no_patterns(self):
		"""`*` as an operator or in `count(*)` in the code of a here-document names no file."""
		cd = "cd session-master-kit; "
		for code in ("a = [1, 2]\nprint(*a, 2 * 3, {**{}})", "q = 'select count(*) from t'\nsub = '''union(*(x for x in y))'''"):
			self.passes(cd + "python3 -I - <<'E'\n%s\nE\nls" % code)
		for code in ("import glob\nfor f in glob.glob('*'): open(f, 'w')", "import os\nos.system('rm *')", "f = '*'",
		             "import os\nos.system('sed -i s/a/b/ *')", "print(2 *"):
			self.refused(cd + "python3 -I - <<'E'\n%s\nE" % code)

	def test_a_redirect_without_a_program(self):
		"""`>/dev/null` alone in a list is read like any other statement: what follows stays checked, and nothing raises."""
		kit = "cd session-master-kit; "
		self.passes("true; >/dev/null", "true; >/dev/null; ls", ">/dev/null; grep -n x %s" % BUILD)
		self.refused(kit + "true; >/dev/null; sed -i s/a/b/ session-master-config.json", "true; >/dev/null; %s" % BUILD,
		             kit + ">/dev/null\nrm session-master-config.json", kit + "ls && >/dev/null && python3 x.py session-master-config.json")

	def test_a_check_that_fails_refuses_an_agent(self):
		"""An error inside the checks of a sub-agent's call refuses it; the master session is not locked out."""
		kit = sys.modules[self.m._hook_builtin_reason.__module__]
		with mock.patch.object(kit.write_places, "unread", side_effect=IndexError("x")):
			self.assertIn("BLOCKED", self.reason("ls") or "")
			with self.assertRaises(IndexError):
				self.m._hook_builtin_reason(dict(tool_name="Bash", tool_input={"command": "ls"}, cwd=str(self.home)))

	def test_a_failure_at_any_stage_refuses_an_agent(self):
		"""No stage of the hook lets an agent's call pass when it raises; the master session and a pending install fail open as before."""
		guard = sys.modules[self.m._hook_builtin_reason.__module__]
		lock = sys.modules[self.m.master_blocks.__module__]
		def run(target, name, command="ls", agent=True):
			payload = dict(tool_name="Bash", tool_input={"command": command}, cwd=str(self.home))
			if agent:
				payload["agent_id"] = "a1"
			err = io.StringIO()
			with mock.patch.object(lock, "master_blocks", return_value="lead"), mock.patch.object(target, name, side_effect=ValueError("x")), \
			     mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), mock.patch.object(sys, "stderr", err), \
			     mock.patch.object(sys, "stdout", io.StringIO()), mock.patch.object(guard.entry, "fail_open", return_value=0) as opened:
				return guard.pre_tool_hook(), opened.call_count, err.getvalue()
		stages = [(guard, "_master_command", "ls"), (guard, "_changes_buttons", "ls"), (guard, "_disk_space", "ls"),
		          (guard, "_tool_restriction", "ls"), (guard.P, "normalize_hook_payload", "ls"), (guard.P, "emit_pre_tool_result", "ls"),
		          (guard.common, "_record_refusal", BUILD), (guard.P, "hook_agent_id", "ls"), (guard.write_places, "is_agent", "ls")]
		for target, name, command in stages:
			with self.subTest(stage=name):
				code, opened, said = run(target, name, command)
				self.assertEqual((code, opened), (2, 0), said)
				self.assertIn("BLOCKED", said)
		with mock.patch.dict(os.environ, {"SMK_AGENT_JOB": "j1"}):	# a started agent: known by its variables only
			self.assertEqual(run(guard.agent_commands, "started_agent", agent=False)[:2], (2, 0))
		self.assertEqual(run(guard, "_disk_space", agent=False)[:2], (0, 1))
		with mock.patch.object(guard.home, "install_pending", return_value=True), mock.patch.object(guard.time, "sleep"):
			self.assertEqual(run(guard, "_disk_space")[:2], (0, 1))

	def test_a_native_child_is_refused_when_it_cannot_be_identified(self):
		"""Antigravity's own sub-agent, seen only in the raw payload, is refused; the root conversation is not locked out."""
		guard = sys.modules[self.m._hook_builtin_reason.__module__]
		for name in ("normalize_hook_payload", "hook_agent_id"):
			for root, want in (("parent", (2, 0)), ("child", (0, 1))):
				payload = dict(conversationId="child", rootConversationId=root, workspacePaths=[str(self.home)], cwd=str(self.home),
				               hookEventName="PreInvocation", toolCall=dict(name="run_command", args=dict(CommandLine="ls")))
				with self.subTest(stage=name, root=root), mock.patch.object(guard.P, name, side_effect=RuntimeError("x")), \
				     mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), mock.patch.object(sys, "stderr", io.StringIO()), \
				     mock.patch.object(sys, "stdout", io.StringIO()), mock.patch.object(guard.entry, "fail_open", return_value=0) as opened:
					self.assertEqual((guard.pre_tool_hook(), opened.call_count), want)

	def test_behind_queue_add(self):
		"""`queue add -- COMMAND` is read like a line behind nice."""
		kit = "python3 -I session-master-kit/master.py "
		for behind in (kit + "t-done 3", "session-master-kit/master.py t-done 3", "rm " + SETTINGS, "sed -i s/a/b/ " + SETTINGS,
		               "sh -c 'rm %s'" % SETTINGS):
			self.refused(kit + "queue add -- " + behind, kit + "queue add --title x --cpus 2 -- " + behind)
		self.passes(kit + "queue add -- true", kit + "queue add --title t -- python3 -I x.py", kit + "queue status", kit + "queue log 3",
		            kit + "queue wait 3", kit + "queue show 3", kit + "queue cancel 3")
		shell = sys.modules["smk.session.shell_commands"]
		self.assertIn("pkill", [c.name for c in shell.read("python3 -I master.py queue add --title x -- pkill -f java", "/")])


if __name__ == "__main__":
	unittest.main()
