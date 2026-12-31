#!/usr/bin/env python3
"""Split hard rules (`hard_rules_areas`): the core and the area files of a job in `rules`, `brief --kind`, the launcher line, the
brief hook, the starter files; one file works as before. Usage: python3 test-kit-rules-areas.py [KIT_PROJECT_ROOT]"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
	sys.argv = [sys.argv[0]] + sys.argv[2:]
KIT = os.path.join(ROOT, "session-master-kit")

FILES = {
	"docs/hard-rules.md": "# Core\n1. Core rule.\n",
	"docs/rules/dashboard.md": "# Dashboard [for: ui] [files: dashboard*, *.css]\n43. Dashboard rule.\n",
	"docs/rules/tests.md": "# Tests [for: test, code] [files: test-*]\n10d. Test rule.\n",
	"docs/rules/master.md": "# Master [for: master]\n21. Master rule.\n",
}


class Areas(unittest.TestCase):
	"""A temp project with a copy of the kit and split rules."""
	def setUp(self):
		"""Create the project folder."""
		self.T = os.path.realpath(tempfile.mkdtemp(prefix="kitareas-"))
		self.addCleanup(shutil.rmtree, self.T, True)
		self.P = os.path.join(self.T, "proj")
		os.makedirs(os.path.join(self.P, "docs", "agent-status"))
		os.makedirs(os.path.join(self.P, "docs", "rules"))
		tkit.copy_kit(os.path.join(self.P, "session-master-kit"), KIT, skip=(".git", "__pycache__", ".DS_Store", "briefs", "plugins", ".state", "session-master-config.json", ))
		state = os.path.join(self.T, "state")
		self.env = dict(os.environ, CLAUDE_PROJECT_DIR=self.P, SESSION_MASTER_PROJECT_DIR=self.P, CLAUDE_MASTER_DIR=state, CLAUDE_RAG_DIR=state,
		                CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", PYTHONIOENCODING="utf-8")
		for k in ("MASTER_NO_PLUGINS", "SESSION_MASTER_DIR", "SESSION_MASTER_PROVIDER", "SESSION_MASTER_PROJECT_ID", "MASTER_LEDGER_FILE", "MASTER_TASKS_FILE", "MASTER_QUESTIONS_FILE", "MASTER_PROJECT_ONLY"):
			self.env.pop(k, None)
		for name, text in FILES.items():
			with open(os.path.join(self.P, name), "w", encoding="utf-8") as f:
				f.write(text)
		self.config(hard_rules_areas="docs/rules")

	def config(self, **conf):
		"""Write the project config."""
		with open(os.path.join(self.P, "session-master-kit", "session-master.json"), "w", encoding="utf-8") as f:
			json.dump(conf, f)

	def master(self, *args, ok=True):
		"""Run master.py ARGS; return the finished process."""
		r = subprocess.run([sys.executable, "-I", os.path.join(self.P, "session-master-kit", "master.py")] + list(args), cwd=self.P, env=self.env,
		                   capture_output=True, text=True, encoding="utf-8", timeout=300)
		if ok:
			self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
		return r

	def line(self, brief, explicit=None, extra=""):
		"""The launcher's line for BRIEF."""
		code = ("import json,sys; sys.path.insert(0, sys.argv[1]); import master as M;"
		        "a=json.loads(sys.argv[2]); print(M._submod('hard_rules').launch_line(a[0], 'home', a[1], a[2]), end='')")
		r = subprocess.run([sys.executable, "-I", "-c", code, os.path.join(self.P, "session-master-kit"), json.dumps([brief, explicit, extra])],
		                   cwd=self.P, env=self.env, capture_output=True, text=True, encoding="utf-8", timeout=300)
		self.assertEqual(r.returncode, 0, r.stderr)
		return r.stdout

	def got(self, text):
		"""Which rules TEXT holds."""
		return [w for w in ("Core", "Dashboard", "Test", "Master") if w + " rule." in text]

	def test_areas_without_an_own_rules_file_are_not_scaffolded(self):
		"""A project with `hard_rules_areas` and no `hard_rules` gets the home's areas at run time, so scaffold makes none of its own."""
		other = os.path.join(self.T, "other")
		os.makedirs(other)
		code = ("import sys; sys.path.insert(0, sys.argv[1]); import master as M; S=__import__('smk.install.scaffold', fromlist=['x']); "
		        "H=__import__('smk.session.home', fromlist=['x']); "
		        "print('docs/rules/master.md' in [n for n, _ in S.places(H.PROJECT_RECORD, 'other')[3]])")
		for extra, want in (({}, "False"), ({"hard_rules": "docs/hard-rules.md"}, "True")):
			self.config(projects={"other": dict({"folder": other, "hard_rules_areas": "custom"}, **extra)})
			r = subprocess.run([sys.executable, "-I", "-c", code, os.path.join(self.P, "session-master-kit")], cwd=self.P, env=self.env,
			                   capture_output=True, text=True, encoding="utf-8", timeout=300)
			self.assertEqual(r.stdout.strip(), want, r.stdout + r.stderr)

	def test_rules_command(self):
		self.assertEqual(self.got(self.master("rules", "--kind", "ui").stdout), ["Core", "Dashboard"])
		self.assertEqual(self.got(self.master("rules", "--kind", "docs").stdout), ["Core"])
		self.assertEqual(self.got(self.master("rules", "--kind", "tests").stdout), ["Core", "Test"])
		self.assertEqual(self.got(self.master("rules", "--kind", "master").stdout), ["Core", "Master"])
		self.assertEqual(self.got(self.master("rules", "--kind", "nonsense").stdout), ["Core", "Dashboard", "Test", "Master"])
		self.assertEqual(self.got(self.master("rules").stdout), ["Core", "Dashboard", "Test", "Master"])
		self.assertEqual(self.got(self.master("rules", "--area", "tests").stdout), ["Test"])
		self.assertEqual(self.master("rules", "--area", "nonsense", ok=False).returncode, 2)
		listed = self.master("rules", "--list").stdout
		self.assertRegex(listed, r"dashboard\s+ui\s+43")

	def test_one_file_as_before(self):
		self.config()
		self.assertEqual(self.got(self.master("rules").stdout), ["Core"])
		self.assertEqual(self.master("rules", "--kind", "nonsense", ok=False).returncode, 2)
		self.assertEqual(self.master("rules", "--area", "tests", ok=False).returncode, 2)
		self.assertEqual(self.line("Change dashboard.py"), "")

	def test_launcher_line(self):
		line = self.line("Read docs/hard-rules.md first. Change session-master-kit/dashboard.py. Status file: docs/agent-status/test-x.md")
		self.assertIn("docs/hard-rules.md, docs/rules/dashboard.md first", line)
		self.assertNotIn("tests.md", line)
		self.assertNotIn("master.md", line)
		self.assertIn("docs/rules/tests.md", self.line("Fix it", extra="T5 test-kit.sh fails"))
		every = self.line("Fix it")
		self.assertTrue("dashboard.md" in every and "tests.md" in every and "master.md" not in every)
		self.assertIn("docs/rules/tests.md", self.line("Change dashboard.py", explicit="test"))
		self.assertNotIn("dashboard.md", self.line("Change dashboard.py", explicit="test"))
		self.assertEqual(self.line("Read docs/hard-rules.md, docs/rules/tests.md first. dashboard.py"), "")
		self.assertEqual(self.line("Run `python3 -I x/master.py rules --kind ui` first. test-a.py"), "")

	def test_a_file_without_a_tag_is_for_every_job(self):
		with open(os.path.join(self.P, "docs", "rules", "common.md"), "w", encoding="utf-8") as f:
			f.write("# Common\n7. Common rule.\n")
		for brief, explicit in (("Change dashboard.py", None), ("x", "dashboard"), ("x", "ui")):
			with self.subTest(brief=brief, explicit=explicit):
				line = self.line(brief, explicit=explicit)
				self.assertIn("rules/common.md", line)
				self.assertIn("rules/dashboard.md", line)
				self.assertNotIn("rules/tests.md", line)
		self.assertIn("Common rule.", self.master("rules", "--kind", "dashboard").stdout)
		self.assertNotIn("Common rule.", self.master("rules", "--area", "dashboard").stdout)
		self.assertNotIn("Common rule.", self.master("rules", "--kind", "master").stdout)

	def test_area_names_ignore_case(self):
		self.assertIn("rules/dashboard.md", self.line("x", explicit="dashboard"))
		self.assertEqual(self.line("x", explicit="DASHBOARD"), self.line("x", explicit="dashboard"))
		os.rename(os.path.join(self.P, "docs", "rules", "dashboard.md"), os.path.join(self.P, "docs", "rules", "Dashboard.md"))
		self.assertIn("Dashboard rule.", self.master("rules", "--area", "dashboard").stdout)
		self.assertIn("rules/Dashboard.md", self.line("x", explicit="dashboard"))

	def test_two_files_of_one_name_are_refused(self):
		with open(os.path.join(self.P, "docs", "rules", "Dashboard.md"), "w", encoding="utf-8") as f:
			f.write("# Other\n9. Other rule.\n")
		if len([n for n in os.listdir(os.path.join(self.P, "docs", "rules")) if n.lower() == "dashboard.md"]) < 2:
			self.skipTest("this file system does not tell the cases apart")
		r = self.master("rules", ok=False)
		self.assertNotEqual(r.returncode, 0, r.stdout)
		self.assertIn("Dashboard.md", r.stderr)
		self.assertIn("dashboard.md", r.stderr)

	def test_brief_names_core_and_areas(self):
		self.env["CLAUDE_SESSION_PID"] = str(os.getpid())
		self.master("t-add", "--title", "check the panel", "check the panel")
		out = self.master("brief", "t1-panel", "--task", "1", "--kind", "ui", "--no-register", "--no-work-dir", "--no-copy",
		                  "--write", os.path.join(self.T, "brief.md"))
		with open(os.path.join(self.T, "brief.md"), encoding="utf-8") as f:
			text = f.read()
		self.assertIn("Read docs/hard-rules.md, docs/rules/dashboard.md first (whole): the hard rules for this job (kinds: ui)", text, out.stderr)
		self.assertNotIn("rules/tests.md", text)

	def test_hook_stop_after_by_kinds(self):
		payload = lambda kinds: json.dumps(dict(tool_name="Agent", hook_event_name="PreToolUse", tool_input=dict(
			prompt="Read docs/hard-rules.md first (whole): the hard rules for this job (kinds: %s)." % kinds, model="sonnet", description="x")))
		for kinds, blocked in (("docs", False), ("code", True)):
			r = subprocess.run([sys.executable, "-I", os.path.join(self.P, "session-master-kit", "agent-brief-hook.py")], input=payload(kinds),
			                   cwd=self.P, env=self.env, capture_output=True, text=True, timeout=300)
			self.assertEqual("STOP AFTER" in r.stdout + r.stderr, blocked, kinds + r.stdout + r.stderr)

	def test_scaffold_makes_master_area(self):
		shutil.rmtree(os.path.join(self.P, "docs", "rules"))
		self.master("scaffold")
		self.assertTrue(os.path.isfile(os.path.join(self.P, "docs", "rules", "master.md")))

	def code(self, body):
		"""Run BODY with the kit's master module as M in the temp project; return its output."""
		r = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); import master as M\n" + body,
		                    os.path.join(self.P, "session-master-kit")], cwd=self.P, env=self.env, capture_output=True, text=True, encoding="utf-8", timeout=300)
		self.assertEqual(r.returncode, 0, r.stderr)
		return r.stdout.strip()

	def test_added_project_with_areas(self):
		other = os.path.join(self.T, "other")
		os.makedirs(os.path.join(other, "docs", "rules"))
		for name, text in (("docs/hard-rules.md", "# Core\n1. Core rule.\n"), ("docs/rules/x.md", "# X [for: ui] [files: screen*]\n2. Screen rule.\n")):
			with open(os.path.join(other, name), "w", encoding="utf-8") as f:
				f.write(text)
		self.config(hard_rules_areas="docs/rules", projects={"other": {"folder": other, "hard_rules": "docs/hard-rules.md", "hard_rules_areas": "docs/rules"}})
		out = self.master("rules", "--project", "other", "--kind", "ui").stdout
		self.assertIn("Screen rule.", out)
		self.assertNotIn("Dashboard rule.", out)
		line = self.code("print(M._submod('hard_rules').launch_line('change screen.py', 'other'))")
		self.assertIn(os.path.join(other, "docs", "rules", "x.md"), line)
		self.assertIn("rules --project other --area NAME", line)

	def test_master_reads_core_and_own_area_at_start(self):
		paths = self.code("from smk.session import handover; print(*handover.start_load_paths(), sep='\\n')") if False else self.master("start-load").stdout
		self.assertIn("docs/rules/master.md", paths)
		self.assertNotIn("docs/rules/dashboard.md", paths)

	def test_missing_area_folder_is_named(self):
		shutil.rmtree(os.path.join(self.P, "docs", "rules"))
		self.assertIn("rules", self.master("rules", ok=False).stderr)
		out = self.code("from smk.install import scaffold; from smk import project; import os; "
		                "print(*scaffold.missing_lines(project.build(os.path.join(sys.argv[1]))), sep='\\n')")
		self.assertIn("docs/rules/", out)

	def test_area_files_are_no_guides(self):
		self.assertEqual(self.code("from smk.search import doc_consolidate as d; print(d._guide('docs/rules/dashboard.md'), d._guide('docs/guides/a.md'))"), "False True")

	def test_copy_brief_may_name_area_files(self):
		copy = os.path.join(self.T, "copy")
		os.makedirs(copy)
		body = ("from smk.agents import launch; import os; P = M.PROJECT; "
		        "launch.check_copy('Read %s first, then %s.' % (os.path.join(P, 'docs/hard-rules.md'), os.path.join(P, 'docs/rules/tests.md')), "
		        "P, " + repr(copy) + ", " + repr(copy + "-work") + ", " + repr(copy + "-index") + ", None, 'job'); print('ok')")
		self.assertEqual(self.code(body), "ok")

	def test_launch_input_of_a_brief_names_areas(self):
		self.master("t-add", "--title", "check the panel", "change dashboard.py")
		brief = os.path.join(self.T, "brief.md")
		with open(brief, "w", encoding="utf-8") as f:
			f.write("Read docs/hard-rules.md first (whole).\nSTOP AFTER: report.\nMODEL: mid\nStatus file: docs/agent-status/t1-x.md\n")
		out = self.master("brief-launch", "t1-x", "--file", brief, ok=False)
		self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
		self.assertIn("docs/rules/dashboard.md", json.loads(out.stdout)["tool_input"]["prompt"])

	def test_only_md_files_are_areas(self):
		with open(os.path.join(self.P, "docs", "rules", "notes.txt"), "w", encoding="utf-8") as f:
			f.write("# Notes\n9. Note rule.\n")
		self.assertNotIn("Note rule.", self.master("rules").stdout)
		self.assertNotIn("notes", self.master("rules", "--list").stdout)

	def test_list_marks_what_the_kinds_load(self):
		listed = self.master("rules", "--list", "--kind", "ui").stdout
		for mark, name in (("+", "core"), ("+", "dashboard"), ("-", "tests")):
			self.assertRegex(listed, r"(?m)^%s %s\b" % ("\\" + mark, name))

	def test_home_command_is_relative(self):
		self.assertIn("`python3 -I session-master-kit/master.py rules --area NAME`", self.line("Change dashboard.py"))

	def test_unreadable_tasks_give_no_text(self):
		self.assertEqual(self.code("h = M._submod('hard_rules')\ndef bad(name):\n\traise OSError('gone')\n"
		                           "h.M._submod = bad\nprint(repr(h.task_texts([1])))"), "''")

	def test_help_of_rules(self):
		self.assertIn("--area NAME", self.master("help", "rules").stdout)

	def test_configured_start_files_are_counted(self):
		with open(os.path.join(self.P, "docs", "big.md"), "w", encoding="utf-8") as f:
			f.write("word " * 3000)
		self.config(hard_rules_areas="docs/rules", start_load={"files": ["docs/big.md"]})
		self.assertIn("large file: docs/big.md", self.master("start-load").stdout)
		self.assertIn("big.md", self.code("from smk.session import handover; print(*handover.start_load_paths())"))

	def test_copy_brief_may_name_the_core_among_other_files(self):
		copy = os.path.join(self.T, "copy")
		os.makedirs(copy)
		body = ("from smk.agents import launch; import os; P = M.PROJECT; "
		        "launch.check_copy('Rules of this job: %s, %s.' % (os.path.join(P, 'docs/hard-rules.md'), os.path.join(P, 'docs/rules/tests.md')), "
		        "P, " + repr(copy) + ", " + repr(copy + "-work") + ", " + repr(copy + "-index") + ", None, 'job'); print('ok')")
		self.assertEqual(self.code(body), "ok")

	def test_brief_launch_takes_the_rules_of_the_jobs_project(self):
		other = os.path.join(self.T, "other")
		os.makedirs(os.path.join(other, "docs", "rules"))
		for name, text in (("docs/hard-rules.md", "# Core\n1. Core rule.\n"), ("docs/rules/x.md", "# X [for: ui] [files: screen*]\n2. Screen rule.\n")):
			with open(os.path.join(other, name), "w", encoding="utf-8") as f:
				f.write(text)
		self.config(hard_rules_areas="docs/rules", projects={"other": {"folder": other, "hard_rules": "docs/hard-rules.md", "hard_rules_areas": "docs/rules"}})
		self.master("t-add", "--project", "other", "--title", "check the screen", "change screen.py")
		self.master("brief", "t1-screen", "--task", "1", "--no-work-dir", "--no-copy", "--write", os.path.join(self.T, "made.md"))
		brief = os.path.join(self.T, "brief.md")
		with open(brief, "w", encoding="utf-8") as f:
			f.write("Read %s first (whole).\nSTOP AFTER: report.\nMODEL: mid\nStatus file: docs/agent-status/t1-screen.md\n"
			        % os.path.join(other, "docs", "hard-rules.md"))
		out = self.master("brief-launch", "t1-screen", "--file", brief, ok=False)
		self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
		self.assertIn(os.path.join(other, "docs", "rules", "x.md"), json.loads(out.stdout)["tool_input"]["prompt"])


if __name__ == "__main__":
	unittest.main()
