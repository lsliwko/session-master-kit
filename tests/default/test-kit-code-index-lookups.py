#!/usr/bin/env python3
"""code-search.py lookups: method references, short refs, several names, field uses, library classes, annotation lines,
working copies of the right project, and the grep hint of the after-tool hook."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.join(os.path.dirname(__file__), "..", ".."))
KIT = os.path.join(ROOT, "session-master-kit")
DROP = ("MASTER", "PROJECT_DIR", "RAG_DIR", "CODE_SEARCH", "SESSION_ID", "SMK_", "SEARCH_")

A_JAVA = """public class Alpha extends LibraryBase {
    public static final int LIMIT_SIZE = 3;
    @Override
    public void render() {
        items.forEach(this::handleItem);
        items.map(Widget::new);
        items.map(java.util.Objects::requireNonNull);
        int x = LIMIT_SIZE;   // LIMIT_SIZE in a comment
    }
    void handleItem(int a) {
    }
    enum Colour { RED_ONE, BLUE_ONE }
    Colour pick() { return Colour.RED_ONE; }
}
"""


def write(top, rel, text):
	"""Write TEXT to REL under TOP."""
	path = os.path.join(top, rel)
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "w", encoding="utf-8") as f:
		f.write(text)


class Fixture(unittest.TestCase):
	"""A home project with a kit of its own, one added project `extra`, both indexed once."""

	@classmethod
	def setUpClass(cls):
		tmp = tempfile.TemporaryDirectory(prefix="kitlookups-")
		cls.addClassCleanup(tmp.cleanup)
		cls.tmp = os.path.realpath(tmp.name)
		cls.home, cls.extra = os.path.join(cls.tmp, "home"), os.path.join(cls.tmp, "extra")
		cls.kit = os.path.join(cls.home, "session-master-kit")
		shutil.copytree(KIT, cls.kit, ignore=shutil.ignore_patterns("plugins", "briefs", "__pycache__", "session-master*.json"))
		write(cls.kit, "session-master-config.json", json.dumps({"projects": {"extra": {"folder": cls.extra}},
		                                                       "code_search": {"roots": ["src"]}}))
		write(cls.home, "src/homeonly.py", "def home_function():\n    return 1\n")
		write(cls.extra, "src/Alpha.java", A_JAVA)
		write(cls.extra, "src/gone.py", "def doomed_function():\n    return 2\n")
		for i in range(6):
			write(cls.extra, f"src/more{i}.py", f"def more_{i}():\n    return {i}\n")
		cls.env = {k: v for k, v in os.environ.items() if not any(part in k for part in DROP)}
		cls.env.update(HOME=cls.tmp, USERPROFILE=cls.tmp, SESSION_MASTER_DIR=os.path.join(cls.tmp, "state"), MASTER_NO_PLUGINS="1",
		               SESSION_MASTER_SERVER="off", MASTER_NO_STATS="1", MASTER_NO_CAFFEINE="1")
		cls.search("index", "--project", "extra")
		cls.search("index", "--project", "home")

	@classmethod
	def search(cls, *args, copy=None, cwd=None, code=(0, 1), **extra):
		"""Run code-search.py; return stdout followed by stderr."""
		env = dict(cls.env, **extra)
		if copy:
			env["SESSION_MASTER_SEARCH_COPY"] = copy
		r = subprocess.run([sys.executable, "-I", os.path.join(cls.kit, "code-search.py"), *args], cwd=cwd or cls.home, env=env,
		                   capture_output=True, text=True, timeout=300)
		if r.returncode not in code:
			raise AssertionError(f"{args}: exit {r.returncode}\n{r.stdout}{r.stderr}")
		return r.stdout + r.stderr

	def extra_search(self, *args):
		return self.search(*args, "--project", "extra")

	def copy_of_extra(self, name):
		dest = os.path.join(self.tmp, name)
		shutil.copytree(self.extra, dest, ignore=shutil.ignore_patterns(".smk", ".state"))
		self.addCleanup(shutil.rmtree, dest, True)
		return dest


class Lookups(Fixture):
	def test_method_references_are_callers(self):
		out = self.extra_search("callers", "handleItem", "Widget", "requireNonNull")
		self.assertIn("== handleItem ==\n", out)
		self.assertIn("src/Alpha.java:5  in Alpha.render  (::)", out)
		self.assertIn("src/Alpha.java:6  in Alpha.render  (new)", out)
		self.assertIn("src/Alpha.java:7  in Alpha.render  (::)", out)

	def test_several_names(self):
		out = self.extra_search("def", "render", "handleItem")
		self.assertLess(out.index("== render =="), out.index("== handleItem =="))
		self.assertIn("Alpha.render", out)
		self.assertIn("Alpha.handleItem", out)
		self.assertNotIn("==", self.extra_search("def", "render"), "one name has no group line")

	def test_definition_line_is_not_the_annotation(self):
		self.assertIn("src/Alpha.java:4  m Alpha.render", self.extra_search("def", "render"))

	def test_refs_are_short(self):
		out = self.extra_search("refs", "handleItem")
		self.assertIn("src/Alpha.java:5  Alpha.render\n", out)
		self.assertNotIn("forEach", out)
		self.assertIn("src/Alpha.java:5  Alpha.render  | items.forEach(this::handleItem);", self.extra_search("refs", "handleItem", "--source"))

	def test_uses_of_a_field_and_a_constant(self):
		out = self.extra_search("uses", "LIMIT_SIZE")
		self.assertIn("1 uses of the field LIMIT_SIZE", out)
		self.assertIn("src/Alpha.java:8  Alpha.render", out)
		self.assertIn("1 uses of the field Alpha.LIMIT_SIZE", self.extra_search("uses", "Alpha.LIMIT_SIZE"))
		out = self.extra_search("uses", "RED_ONE")
		self.assertIn("src/Alpha.java:13  Alpha.pick", out)

	def test_library_class_hierarchy(self):
		out = self.extra_search("hier", "LibraryBase")
		self.assertIn("external", out)
		self.assertIn("Alpha  src/Alpha.java", out)
		self.assertIn("no such class", self.extra_search("hier", "NothingAtAll"))


class Copies(Fixture):
	def test_copy_of_another_project_is_recognised(self):
		"""Run from the home folder with no project named: the copy's files say which project it is."""
		copy = self.copy_of_extra("c1")
		write(copy, "src/more0.py", "\n\ndef more_0():\n    return 0\n")
		os.remove(os.path.join(copy, "src/gone.py"))
		out = self.search("def", "more_0", copy=copy)
		self.assertIn("src/more0.py:3", out)
		self.assertIn("7 files from the project index, 1 read", out)
		self.assertIn("no definition", self.search("def", "doomed_function", copy=copy))
		self.assertIn("src/gone.py:1", self.extra_search("def", "doomed_function"), "the project's index is not written")
		with open(os.path.join(copy, ".state", "search", "copy.json"), encoding="utf-8") as f:
			self.assertEqual(json.load(f)["project"], "extra")

	def test_project_option_and_job_project(self):
		self.assertIn("src/more1.py:1", self.search("def", "more_1", "--project", "extra", copy=self.copy_of_extra("c2")))
		self.assertIn("src/more1.py:1", self.search("def", "more_1", copy=self.copy_of_extra("c3"), SESSION_MASTER_PROJECT_ID="home"))

	def test_unknown_copy_is_refused(self):
		"""No silent zero and no lines of a real project."""
		copy = os.path.join(self.tmp, "stranger")
		write(copy, "lib/thing.py", "def more_1():\n    return 0\n")
		out = self.search("callers", "more_1", copy=copy, code=(2,))
		self.assertIn("cannot tell which project", out)
		self.assertIn("SESSION_MASTER_SEARCH_PREFIX", out)
		self.assertIn("--project", out)
		self.assertNotIn("call sites", out)
		self.assertIn("cannot tell which project", self.search("def", "home_function", "--project", "home",
		                                                      copy=self.copy_of_extra("c4"), code=(2,)))

	def test_first_call_while_a_writer_works(self):
		index = next(os.path.join(top, "code.sqlite") for top, _, files in os.walk(self.tmp)
		             if "code.sqlite" in files and "extra" in top)
		writer = sqlite3.connect(index, isolation_level=None)
		self.addCleanup(writer.close)
		writer.execute("begin immediate")
		writer.execute("delete from sym")
		try:
			out = self.search("def", "more_2", copy=self.copy_of_extra("c5"))
		finally:
			writer.execute("rollback")
		self.assertIn("src/more2.py:1", out)
		self.assertIn("8 files from the project index, 0 read", out)


	def test_taken_over_index_is_unbuilt_until_scanned(self):
		"""A first call that stops before its scan leaves an index that the next call makes again."""
		copy, out = self.copy_of_extra("c6"), os.path.join(self.tmp, "c6.sqlite")
		index = next(os.path.join(top, "code.sqlite") for top, _, files in os.walk(self.tmp) if "code.sqlite" in files and "extra" in top)
		code = ("import sys; sys.path.insert(0, sys.argv[1]); from smk.search import copy_index as c; "
		        "n = c.seed(c.Copy(sys.argv[2], '', ''), 'code', sys.argv[3], sys.argv[4], lambda meta: True); print(n, c.built(sys.argv[4]))")
		r = subprocess.run([sys.executable, "-I", "-c", code, self.kit, copy, index, out], capture_output=True, text=True, timeout=300)
		self.assertEqual(r.stdout.split(), ["8", "False"], r.stderr)


class GrepHint(Fixture):
	def hook(self, command, sid, tool="Bash"):
		payload = {"session_id": sid, "hook_event_name": "PostToolUse", "tool_name": tool, "cwd": self.extra,
		           "tool_input": {"command": command} if tool == "Bash" else command, "tool_response": "x"}
		r = subprocess.run([sys.executable, "-I", os.path.join(self.kit, "master.py"), "post-hook"], input=json.dumps(payload),
		                   cwd=self.extra, env=self.env, capture_output=True, text=True, timeout=300)
		self.assertEqual(r.returncode, 0, r.stderr)
		return r.stdout

	def test_hint_once_per_name_and_three_per_session(self):
		self.assertIn("handleItem is a method", self.hook("grep -rn 'handleItem(' src", "s1"))
		self.assertNotIn("HINT", self.hook("grep -rn handleItem src", "s1"))
		self.assertIn("Alpha is a class", self.hook('rg "class Alpha\\b"', "s1"))
		self.assertIn("render is a method", self.hook({"pattern": "\\brender\\b", "path": "src"}, "s1", "Grep"))
		self.assertNotIn("HINT", self.hook("grep -rn 'pick\\|home' src", "s1"), "a fourth name in the session")

	def test_no_hint_for_text_logs_docs_and_single_files(self):
		for number, command in enumerate(("grep -rn 'handle item failed' src", "grep -rn handleItem docs", "grep -rn handleItem logs",
		                                  "grep -rn handleItem run.log", "grep -rn --include=*.md handleItem .", "grep -n handleItem src/Alpha.java",
		                                  "grep -rn NoSuchName src", "grep -rn 'handleItem|two words' src", "ls src")):
			with self.subTest(command=command):
				self.assertNotIn("HINT", self.hook(command, f"n{number}"))


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-")])
