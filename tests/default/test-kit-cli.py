#!/usr/bin/env python3
"""Tests for compact test-kit.sh failure output and --summary, master.py brief --register-only/--write, clearer CLI errors."""
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

KIT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]) else os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]):
	del sys.argv[1]
MASTER = os.path.join(KIT, "session-master-kit", "master.py")


class Iso(unittest.TestCase):
	"""Run master.py in a temp project with its own state, tasks and questions files."""

	def setUp(self):
		"""Create the temp project and the isolated environment."""
		self.tmp = tempfile.TemporaryDirectory()
		t = self.tmp.name
		self.proj = os.path.join(t, "proj")
		os.makedirs(os.path.join(self.proj, "docs", "agent-status"))
		self.env = dict(os.environ, CLAUDE_PROJECT_DIR=self.proj, CLAUDE_MASTER_DIR=os.path.join(t, "state"), MASTER_NO_CAFFEINE="1",
		                MASTER_QUESTIONS_FILE=os.path.join(t, "q.md"), MASTER_TASKS_FILE=os.path.join(t, "t.md"),
		                SESSION_MASTER_KIT_LEDGER_OK="1", SESSION_MASTER_DIR=os.path.join(t, "state"),
		                MASTER_LEDGER_FILE=os.path.join(t, "ledger.jsonl"))

	def tearDown(self):
		"""Remove the temp project."""
		self.tmp.cleanup()

	@staticmethod
	def read(path):
		"""Return the text of a file."""
		with open(path) as handle:
			return handle.read()

	def run_master(self, *args):
		"""Return the CompletedProcess of master.py with the given arguments."""
		return subprocess.run([sys.executable, "-I", MASTER] + list(args), env=self.env, capture_output=True, text=True, cwd=self.proj)


class CliErrors(Iso):
	"""T101: errors name what is missing."""

	def test_t_add_names_missing_title(self):
		"""t-add without --title says --title is missing and nothing was added."""
		r = self.run_master("t-add", "some text")
		self.assertNotEqual(r.returncode, 0)
		self.assertIn("missing: --title", r.stderr)

	def test_t_add_names_missing_text(self):
		"""t-add with --title but no text says the task text is missing."""
		r = self.run_master("t-add", "--title", "x")
		self.assertNotEqual(r.returncode, 0)
		self.assertIn("missing: task text", r.stderr)

	def test_q_add_names_missing_title(self):
		"""q-add without --title names it."""
		r = self.run_master("q-add", "is it ok?")
		self.assertIn("missing: --title", r.stderr)

	def test_t_show_without_number(self):
		"""t-show without N prints a usage line that names N."""
		r = self.run_master("t-show")
		self.assertEqual(r.returncode, 2)
		self.assertIn("usage: master.py t-show N", r.stderr)
		self.assertIn("missing or wrong: N", r.stderr)

	def test_t_show_still_works(self):
		"""t-show N is not rejected by the new usage check."""
		self.run_master("t-add", "--title", "a", "text")
		r = self.run_master("t-show", "1")
		self.assertEqual(r.returncode, 0, r.stderr)
		self.assertIn("T1", r.stdout)


class BriefModes(Iso):
	"""T96: --register-only and --write."""

	def test_register_only(self):
		"""--register-only registers the agent, prints one line and writes no brief."""
		r = self.run_master("brief", "jobr", "--register-only")
		self.assertEqual(r.returncode, 0, r.stderr)
		self.assertLessEqual(len(r.stdout.strip().splitlines()), 1)
		self.assertNotIn("STATUS: DONE", r.stdout)
		self.assertFalse(os.path.exists(os.path.join(self.proj, "session-master-kit", "briefs", "t1-jobr.md")))
		self.assertIn("t1-jobr", self.run_master("procs").stdout)

	def test_write_file(self):
		"""--write FILE writes the filled template there, prints one line, and refuses to overwrite."""
		target = os.path.join(self.tmp.name, "out", "b.md")
		r = self.run_master("brief", "jobw", "--write", target)
		self.assertEqual(r.returncode, 0, r.stderr)
		self.assertNotIn("STATUS: DONE", r.stdout)
		text = self.read(target)
		self.assertIn("STATUS: DONE", text)
		self.assertIn("jobw", text)
		again = self.run_master("brief", "jobw2", "--write", target)
		self.assertNotEqual(again.returncode, 0)
		self.assertIn("not overwritten", again.stderr)
		self.assertEqual(self.read(target), text)

	def test_modes_exclude_each_other(self):
		"""--register-only together with --write is refused."""
		r = self.run_master("brief", "jobx", "--register-only", "--write", os.path.join(self.tmp.name, "x.md"))
		self.assertNotEqual(r.returncode, 0)

	def test_default_unchanged(self):
		"""Without the new options the skeleton is written or printed as before."""
		leaked = os.path.join(os.path.dirname(MASTER), "briefs", "t1-jobd.md")	# the brief goes to the kit's own briefs/ folder
		existed = os.path.exists(leaked)
		try:
			r = self.run_master("brief", "jobd")
			self.assertEqual(r.returncode, 0, r.stderr)
			self.assertTrue("skeleton written to" in r.stdout or "STATUS: DONE" in r.stdout)
		finally:
			if not existed and os.path.exists(leaked):
				os.remove(leaked)


class TodoOpenMissingFile(unittest.TestCase):
	"""T113: todo-open.py without a TODO file."""

	def setUp(self):
		"""Install the kit modules into <tmp>/proj/session-master-kit/ (the project root is the folder above)."""
		self.tmp = tempfile.TemporaryDirectory()
		self.proj = os.path.join(self.tmp.name, "proj")
		kit = os.path.join(self.proj, "session-master-kit")
		spec = importlib.util.spec_from_file_location("kitcopy", os.path.join(KIT, "tests", "kitcopy.py"))
		kitcopy = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(kitcopy)
		kitcopy.copy_kit(kit, os.path.join(KIT, "session-master-kit"))	# the whole kit tree (a new module or providers/<name>.py needs no test edit)
		self.script = os.path.join(kit, "todo-open.py")

	def tearDown(self):
		"""Remove the temp project."""
		self.tmp.cleanup()

	def run_todo(self, *args):
		"""Return the CompletedProcess of todo-open.py with the given arguments."""
		return subprocess.run([sys.executable, "-I", self.script] + list(args), capture_output=True, text=True, cwd=self.proj)

	def test_default_file_missing(self):
		"""No TODO.md and no configuration: one line, exit 0, no traceback."""
		r = self.run_todo()
		self.assertEqual(r.returncode, 0, r.stderr)
		self.assertEqual(r.stdout.strip(), "no TODO.md (0 open items)")
		self.assertNotIn("Traceback", r.stderr)

	def test_explicit_file_missing(self):
		"""--file naming a missing file exits 2 with a message naming the path."""
		r = self.run_todo("--file", "NOPE.md")
		self.assertEqual(r.returncode, 2)
		self.assertIn("NOPE.md", r.stderr)
		self.assertNotIn("Traceback", r.stderr)

	def test_configured_file_missing(self):
		"""A configured todo_file that does not exist exits 2."""
		with open(os.path.join(self.proj, "session-master-kit", "session-master-config.json"), "w") as f:
			f.write('{"todo_file": "docs/MISSING.md"}')
		r = self.run_todo()
		self.assertEqual(r.returncode, 2)
		self.assertIn("MISSING.md", r.stderr)

	def test_existing_file_still_printed(self):
		"""An existing TODO.md is printed as before."""
		with open(os.path.join(self.proj, "TODO.md"), "w") as f:
			f.write("- open item\n")
		r = self.run_todo()
		self.assertEqual(r.returncode, 0, r.stderr)
		self.assertIn("open item", r.stdout)


class TestKitSh(unittest.TestCase):
	"""T95: compact failure output and --summary (script text checks plus the helper functions run in bash)."""

	def script(self):
		"""Return the text of tests/default/test-kit.sh."""
		with open(os.path.join(KIT, "tests", "default", "test-kit.sh")) as handle:
			return handle.read()

	def test_summary_flag_documented(self):
		"""The script documents and implements --summary."""
		s = self.script()
		self.assertIn("--summary", s)
		self.assertIn("TEST_KIT_INNER", s)

	def test_output_is_complete(self):
		"""hits() and show() print every line in full length, indented; no test file output is cut with tail or head."""
		s = self.script()
		start = s.index("show() {")
		defs = s[start:s.index("\n", s.index("hits() {")) + 1]
		f = os.path.join(self.tmp, "big.txt")
		rows = ["PASS a", "FAIL b " + "y" * 5000] + ["L%d" % i for i in range(50)]
		with open(f, "w") as h:
			h.write("\n".join(rows) + "\n")
		for call in ('hits "$1"', 'cat "$1" | show'):
			out = subprocess.run(["bash", "-c", defs + "\n" + call, "bash", f], capture_output=True, text=True).stdout
			self.assertEqual(out.splitlines(), ["  " + r for r in rows])
		cut = [l for l in s.splitlines() if l.startswith("python3") and "/tests/" in l and re.search(r"\| (tail|head) ", l)]
		self.assertEqual(cut, [])

	def test_summary_filter(self):
		"""The awk summary filter keeps FAIL lines with their detail, hides PASS lines and ends with the counts."""
		s = self.script()
		a = s.index("awk '") + 5
		b = s.index("}'", a)
		prog = s[a:b + 1].replace("\\\\", "\\")
		feed = "PASS one (test-kit-a.py)\nFAIL two (test-kit-a.py)\n  detail line\nPASS three\nALL PASS\n"
		out = subprocess.run(["awk", prog], input=feed, capture_output=True, text=True).stdout
		self.assertIn("FAIL two", out)
		self.assertIn("detail line", out)
		self.assertNotIn("PASS one", out)
		self.assertIn("file test-kit-a.py: 1 PASS, 1 FAIL", out)
		self.assertIn("2 PASS, 1 FAIL", out)
		long = "y" * 500
		feed = "  PASS inner\n  FAIL the check " + long + "\n" + "  PASS later\n" * 40 + "FAIL file (test-kit-b.py)\nSOME FAILED\n"
		out = subprocess.run(["awk", prog], input=feed, capture_output=True, text=True).stdout
		self.assertIn("  FAIL the check " + long, out)	# named although 40 lines follow
		self.assertNotIn("PASS inner", out)
		self.assertIn("0 PASS, 1 FAIL", out)	# the indented lines of a test file are not counted

	@classmethod
	def setUpClass(cls):
		"""Create a scratch folder."""
		cls.tmpdir = tempfile.TemporaryDirectory()
		cls.tmp = cls.tmpdir.name

	@classmethod
	def tearDownClass(cls):
		"""Remove the scratch folder."""
		cls.tmpdir.cleanup()


if __name__ == "__main__":
	unittest.main()
