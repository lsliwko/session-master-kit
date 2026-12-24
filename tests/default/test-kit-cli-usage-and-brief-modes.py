#!/usr/bin/env python3
"""Tests for compact test-kit.sh failure output and --summary, master.py brief --register-only/--write, clearer CLI errors."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

KIT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]) else os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]):
	del sys.argv[1]
MASTER = tkit.kit_path("master", root=KIT)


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

	def run_master(self, *args, script=MASTER):
		"""Return the CompletedProcess of master.py (SCRIPT) with the given arguments."""
		return subprocess.run([sys.executable, "-I", script] + list(args), env=self.env, capture_output=True, text=True, cwd=self.proj)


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


class MergePatches(Iso):
	"""Unified patches are validated as one ordered batch before the target changes."""

	def put(self, folder, name, data):
		path = os.path.join(folder, name)
		with open(path, "wb") as f:
			f.write(data)
		return path

	def patch(self, name, data):
		return self.put(self.tmp.name, name + ".patch", data)

	def contents(self, name):
		with open(os.path.join(self.proj, name), "rb") as f:
			return f.read()

	def test_ordered_patches_with_shifted_hunks(self):
		self.put(self.proj, "unit.py", b"FIRST = 1\r\nSECOND = 2\r\nTHIRD = 3\r\n")
		self.put(self.proj, "old.txt", b"old")
		first = self.patch("first", b"diff --git a/unit.py b/unit.py\n--- a/unit.py\n+++ b/unit.py\n"
		                   b"@@ -1 +1,2 @@\n FIRST = 1\r\n+EXTRA = 0\r\n"
		                   b"diff --git a/nested/added.py b/nested/added.py\nnew file mode 100644\n"
		                   b"--- /dev/null\n+++ b/nested/added.py\n@@ -0,0 +1 @@\n+NAME = 'axb'\n")
		second = self.patch("second", b"--- a/unit.py\n+++ b/unit.py\n@@ -3 +3 @@\n-THIRD = 3\r\n+THIRD = 4\r\n"
		                    b"--- a/old.txt\n+++ /dev/null\n@@ -1 +0,0 @@\n-old\n\\ No newline at end of file\n"
		                    b"diff --git a/empty.txt b/empty.txt\nnew file mode 100644\nindex 0000000..e69de29\n")
		r = self.run_master("merge-patches", self.proj, first, second, "--forbid", "a.b", "--forbid", "missing")
		self.assertEqual(r.returncode, 0, r.stderr)
		self.assertIn("2 patch(es), 4 changed file(s)", r.stdout)
		self.assertEqual(self.contents("unit.py"), b"FIRST = 1\r\nEXTRA = 0\r\nSECOND = 2\r\nTHIRD = 4\r\n")
		self.assertEqual(self.contents("nested/added.py"), b"NAME = 'axb'\n")
		self.assertEqual(self.contents("empty.txt"), b"")
		self.assertFalse(os.path.exists(os.path.join(self.proj, "old.txt")))
		self.assertEqual(os.listdir(os.path.join(self.proj, "nested")), ["added.py"])

	def test_conflict_names_patch_and_keeps_all_files(self):
		self.put(self.proj, "one.txt", b"old\n")
		self.put(self.proj, "two.txt", b"before\n")
		first = self.patch("first", b"--- a/one.txt\n+++ b/one.txt\n@@ -1 +1 @@\n-old\n+new\n")
		second = self.patch("conflict", b"--- a/two.txt\n+++ b/two.txt\n@@ -1 +1 @@\n-before\n+after\n"
		                    b"--- a/one.txt\n+++ b/one.txt\n@@ -1 +1 @@\n-old\n+different\n")
		r = self.run_master("merge-patches", self.proj, first, second)
		self.assertNotEqual(r.returncode, 0)
		self.assertIn(second, r.stderr)
		self.assertIn("one.txt: conflict", r.stderr)
		self.assertEqual((self.contents("one.txt"), self.contents("two.txt")), (b"old\n", b"before\n"))

	def test_compile_and_literal_term_rejection(self):
		self.put(self.proj, "unit.py", b"VALUE = 0\n")
		before = set(os.listdir(self.proj))
		for name, line, terms, error in (("syntax", b"VALUE = (", [], "py_compile failed for unit.py"),
		                                  ("term", b"VALUE = 'ExClUde[1]'", ["--forbid", "exclude[1]"], "forbidden term 'exclude[1]'")):
			with self.subTest(name=name):
				patch = self.patch(name, b"--- a/unit.py\n+++ b/unit.py\n@@ -1 +1 @@\n-VALUE = 0\n+" + line + b"\n")
				r = self.run_master("merge-patches", self.proj, patch, *terms)
				self.assertNotEqual(r.returncode, 0)
				self.assertIn(error, r.stderr)
				self.assertEqual(self.contents("unit.py"), b"VALUE = 0\n")
				self.assertEqual(set(os.listdir(self.proj)) - {".smk"}, before)
				self.assertEqual(os.listdir(os.path.join(self.proj, ".smk", "tmp")), [])

	def test_malformed_patch_preserves_target(self):
		"""Invalid paths and missing interior newlines leave the target unchanged."""
		for name, data in (
			("blank", b"--- x\n+++ \n@@ -1 +1 @@\n-a\n+b\n"),
			("prefix", b"--- a/x\n+++ b/\n@@ -1 +1 @@\n-a\n+b\n"),
			("interior", b"--- x\n+++ x\n@@ -1 +1 @@\n-a\n+b\n\\ No newline at end of file\n"),
		):
			with self.subTest(name=name):
				self.put(self.proj, "x", b"a\nkeep\n")
				r = self.run_master("merge-patches", self.proj, self.patch(name, data))
				self.assertNotEqual(r.returncode, 0)
				self.assertEqual(self.contents("x"), b"a\nkeep\n")

	def test_unterminated_last_line(self):
		"""A patch can remove the final newline without changing the replacement text."""
		self.put(self.proj, "x", b"a\n")
		patch = self.patch("final", b"--- x\n+++ x\n@@ -1 +1 @@\n-a\n+b\n\\ No newline at end of file\n")
		r = self.run_master("merge-patches", self.proj, patch)
		self.assertEqual(r.returncode, 0, r.stderr)
		self.assertEqual(self.contents("x"), b"b")

	def test_unsafe_patch_path(self):
		patch = self.patch("unsafe", b"--- /dev/null\n+++ b/../outside.txt\n@@ -0,0 +1 @@\n+text\n")
		r = self.run_master("merge-patches", self.proj, patch)
		self.assertNotEqual(r.returncode, 0)
		self.assertIn(patch, r.stderr)
		self.assertIn("unsafe path", r.stderr)
		self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "outside.txt")))


	def recursive(self, name, rel, old, new, body):
		"""A patch as `diff -ruN base kit` writes it; OLD/NEW False = the file does not exist on that side (epoch date)."""
		date = lambda exists: "2026-05-01 10:00:00" if exists else "1970-01-01 01:00:00"
		head = "diff -ruN -x __pycache__ base/%s kit/%s\n--- base/%s\t%s\n+++ kit/%s\t%s\n" % (rel, rel, rel, date(old), rel, date(new))
		return self.patch(name, head.encode() + body)

	def test_recursive_diff_patches(self):
		"""Recursive diffs are merged, with added, removed and empty files."""
		self.put(self.proj, "unit.py", b"A = 1\n")
		self.put(self.proj, "old.txt", b"old\n")
		self.put(self.proj, "empty.txt", b"")
		patches = [self.recursive("change", "unit.py", True, True, b"@@ -1 +1 @@\n-A = 1\n+A = 2\n"),
		           self.recursive("add", "new.txt", False, True, b"@@ -0,0 +1 @@\n+new\n"),
		           self.recursive("drop", "old.txt", True, False, b"@@ -1 +0,0 @@\n-old\n"),
		           self.recursive("fill", "empty.txt", True, True, b"@@ -0,0 +1 @@\n+full\n"),
		           self.patch("zero", b"--- a/zero.txt\n+++ b/zero.txt\n@@ -0,0 +1 @@\n+zero\n")]
		r = self.run_master("merge-patches", self.proj, *patches, "--dry-run")
		self.assertEqual(r.returncode, 0, r.stderr)
		self.assertIn("would merge 5 patch(es), 5 changed file(s)", r.stdout)
		self.assertEqual((self.contents("unit.py"), self.contents("old.txt")), (b"A = 1\n", b"old\n"))
		self.assertFalse(os.path.exists(os.path.join(self.proj, "new.txt")))
		r = self.run_master("merge-patches", self.proj, *patches)
		self.assertEqual(r.returncode, 0, r.stderr)
		self.assertEqual([self.contents(n) for n in ("unit.py", "new.txt", "empty.txt", "zero.txt")], [b"A = 2\n", b"new\n", b"full\n", b"zero\n"])
		self.assertFalse(os.path.exists(os.path.join(self.proj, "old.txt")))
		bad = self.recursive("bad", "unit.py", True, True, b"@@ -1 +1 @@\n-A = 2\n+A = (\n")
		r = self.run_master("merge-patches", self.proj, bad, "--dry-run")
		self.assertIn("py_compile failed for unit.py", r.stderr)

	def test_keep_both_files_merge(self):
		"""Files that both sides extend keep both additions."""
		log = b"# Log\n\n## 2\n\n- base\n\n## 1\n\n- first\n"
		for name in ("CHANGELOG.md", "notes.txt"):
			self.put(self.proj, name, log)
		def entry(name, rel, line):
			"""Build one change that adds a line under the same heading."""
			return self.recursive(name, rel, True, True, b"@@ -3,4 +3,5 @@\n ## 2\n \n - base\n+" + line + b"\n \n")
		r = self.run_master("merge-patches", self.proj, entry("one", "CHANGELOG.md", b"- one"), entry("two", "CHANGELOG.md", b"- two"))
		self.assertEqual(r.returncode, 0, r.stderr)
		self.assertEqual(self.contents("CHANGELOG.md"), log.replace(b"- base\n", b"- base\n- one\n- two\n"))
		# a file that is not in copies.keep_both still stops
		r = self.run_master("merge-patches", self.proj, entry("three", "notes.txt", b"- one"), entry("four", "notes.txt", b"- two"))
		self.assertIn("notes.txt: conflict", r.stderr)
		self.assertEqual(self.contents("notes.txt"), log)
		# two different texts for one line of a keep_both file are a conflict, not a merge
		def text(name, line):
			"""Build one change that replaces a changelog line."""
			return self.recursive(name, "CHANGELOG.md", True, True, b"@@ -5 +5 @@\n-- base\n+" + line + b"\n")
		before = self.contents("CHANGELOG.md")
		r = self.run_master("merge-patches", self.proj, text("five", b"- five"), text("six", b"- six"))
		self.assertIn("CHANGELOG.md", r.stderr)
		self.assertNotEqual(r.returncode, 0)
		self.assertEqual(self.contents("CHANGELOG.md"), before)
		# the epoch date says the file is new: an existing one is refused, its text is not put in front
		r = self.run_master("merge-patches", self.proj, self.recursive("again", "CHANGELOG.md", False, True, b"@@ -0,0 +1 @@\n+new\n"))
		self.assertIn("expected a new file", r.stderr)
		self.assertEqual(self.contents("CHANGELOG.md"), before)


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

	def test_out_file(self):
		"""--out is a compact explicit write even when a brief already exists."""
		target = os.path.join(self.tmp.name, "out.md")
		r = self.run_master("brief", "jobout", "--no-register", "--out", target)
		self.assertEqual(r.returncode, 0, r.stderr)
		self.assertLessEqual(len(r.stdout.strip().splitlines()), 2)
		self.assertIn(target, r.stdout)
		self.assertIn("STATUS: DONE", self.read(target))
		original = self.read(target)
		self.assertNotEqual(self.run_master("brief", "jobout", "--out", target).returncode, 0)
		self.assertEqual(self.read(target), original)
		self.assertNotEqual(self.run_master("brief", "jobout", "--register-only", "--out", target + "2").returncode, 0)

	def test_default_unchanged(self):
		"""Without the new options the skeleton is written or printed as before."""
		kit = tkit.copy_kit(os.path.join(self.proj, "session-master-kit"), os.path.dirname(MASTER))	# the brief goes to the kit's own briefs/ folder
		r = self.run_master("brief", "jobd", script=os.path.join(kit, "master.py"))
		self.assertEqual(r.returncode, 0, r.stderr)
		self.assertTrue("skeleton written to" in r.stdout or "STATUS: DONE" in r.stdout)


class LedgerBatch(Iso):
	"""Exercise atomic task completion through the CLI."""
	def test_close_tasks(self):
		"""A batch validates all IDs before recording the completions in one revision."""
		path = self.env["MASTER_TASKS_FILE"]
		with open(path, "w") as f:
			f.write("# Open tasks\n\n## Open\n\n## Done\n\n")
		ledger = self.env["MASTER_LEDGER_FILE"]
		r = self.run_master("ledger-import")
		self.assertEqual(r.returncode, 0, r.stderr)
		self.assertEqual(self.read(ledger), "")
		for title in ("one", "two"):
			r = self.run_master("t-add", "--title", title, "task")
			self.assertEqual(r.returncode, 0, r.stderr)
		before, history = self.read(path), self.read(ledger)
		self.assertNotEqual(self.run_master("t-done", "1,99", "result").returncode, 0)
		self.assertEqual(self.read(path), before)
		self.assertEqual(self.read(ledger), history)
		r = self.run_master("t-done", "1,2", "result")
		self.assertEqual(r.returncode, 0, r.stderr)
		opened, _, closed = self.read(path).partition("## Done")
		self.assertNotIn("### T", opened)
		self.assertEqual(closed.count("- Result: result"), 2)
		revisions = self.read(ledger).splitlines()
		self.assertEqual(len(revisions), 3)
		self.assertEqual(revisions[:-1], history.splitlines())


class TodoOpenMissingFile(unittest.TestCase):
	"""T113: todo-open.py without a TODO file."""

	def setUp(self):
		"""Install the kit modules into <tmp>/proj/session-master-kit/ (the project root is the folder above)."""
		self.tmp = tempfile.TemporaryDirectory()
		self.proj = os.path.join(self.tmp.name, "proj")
		kit = os.path.join(self.proj, "session-master-kit")
		tkit.copy_kit(kit, os.path.join(KIT, "session-master-kit"))	# the whole kit tree (a new module or providers/<name>.py needs no test edit)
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
