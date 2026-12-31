#!/usr/bin/env python3
"""Search index of a working copy (SESSION_MASTER_SEARCH_COPY): seeded from the project's index, only changed files re-read,
prefix copies keep the project's filters, the project's index is never written."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.join(os.path.dirname(__file__), "..", ".."))
KIT = os.path.join(ROOT, "session-master-kit")
ENV_DROP = ("SESSION_MASTER_PROJECT_DIR", "CLAUDE_PROJECT_DIR", "GEMINI_PROJECT_DIR", "CODEX_PROJECT_DIR", "SESSION_MASTER_DIR",
	"CLAUDE_MASTER_DIR", "GEMINI_MASTER_DIR", "CODEX_MASTER_DIR", "CLAUDE_RAG_DIR", "SESSION_MASTER_RAG_DIR", "SESSION_MASTER_PROJECT_ID",
	"CODE_SEARCH_DB", "SESSION_MASTER_SEARCH_COPY", "SESSION_MASTER_SEARCH_PREFIX")


class SearchCopy(unittest.TestCase):
	"""Both search tools against a temp project, its index and two copies."""

	def setUp(self):
		"""Create a project with code in two folders and two docs, and index it."""
		self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="kitsearchcopy-"))
		self.proj = os.path.join(self.tmp, "proj")
		files = {"src/a.py": "def first_function():\n    return 1\n", "src/b.py": "def second_function():\n    return 2\n",
		         "mod/sub/c.py": "def module_function():\n    return 3\n", "mod/skip/z.py": "def skipped_function():\n    return 4\n",
		         "docs/x.md": "# Xray\n\nxylophone notes\n", "docs/y.md": "# Yankee\n\nyodel notes\n"}
		for rel, text in files.items():
			self.write(self.proj, rel, text)
		self.write(self.proj, ".claude/session-master-config.json", json.dumps(
			{"code_search": {"roots": ["src", "mod"], "exclude_patterns": ["^mod/skip/"]}}))
		self.env = {k: v for k, v in os.environ.items() if k not in ENV_DROP}
		self.env.update(CLAUDE_PROJECT_DIR=self.proj, CLAUDE_MASTER_DIR=os.path.join(self.tmp, "state"), CLAUDE_RAG_DIR=os.path.join(self.tmp, "rag"))
		self.run_tool("code-search.py", "index")
		self.run_tool("doc-search.py", "index")
		self.main = self.snapshot()

	def tearDown(self):
		"""Remove the temp folders."""
		shutil.rmtree(self.tmp, ignore_errors=True)

	def write(self, top, rel, text):
		"""Write TEXT to REL under TOP."""
		p = os.path.join(top, rel)
		os.makedirs(os.path.dirname(p), exist_ok=True)
		with open(p, "w", encoding="utf-8") as f:
			f.write(text)

	def copy(self, rel, name):
		"""Copy the project folder REL to a new folder NAME (new timestamps, as `cp -R` makes them)."""
		dest = os.path.join(self.tmp, name)
		shutil.copytree(os.path.join(self.proj, rel), dest, copy_function=shutil.copy, ignore=shutil.ignore_patterns(".claude"))
		return dest

	def run_tool(self, script, *args, copy=None, prefix=None, code=(0, 1)):
		"""Run a search tool from the project folder; return (stdout, stderr)."""
		env = dict(self.env)
		if copy:
			env["SESSION_MASTER_SEARCH_COPY"] = copy
		if prefix:
			env["SESSION_MASTER_SEARCH_PREFIX"] = prefix
		r = subprocess.run([sys.executable, "-I", os.path.join(KIT, script)] + list(args), cwd=self.proj, env=env,
		                   capture_output=True, text=True, timeout=300)
		self.assertIn(r.returncode, code, r.stdout + r.stderr)	# 1 = nothing found
		return r.stdout, r.stderr

	def snapshot(self):
		"""Size and timestamp of the project's index files (a read-only reader of a WAL database may leave empty -wal/-shm files)."""
		rag = os.path.join(self.tmp, "rag")
		return {n: (os.stat(os.path.join(rag, n)).st_size, os.stat(os.path.join(rag, n)).st_mtime_ns) for n in sorted(os.listdir(rag))
		        if n.endswith(".sqlite")}

	def rows(self, copy, kind, sql):
		"""Rows of SQL in the copy index of KIND."""
		c = sqlite3.connect(os.path.join(copy, ".state", "search", kind + ".sqlite"))
		try:
			return c.execute(sql).fetchall()
		finally:
			c.close()

	def test_whole_tree_copy(self):
		"""A copy of the whole tree reuses unchanged files, re-reads only edited and new ones, and drops deleted ones."""
		copy = self.copy(".", "copy")
		self.write(copy, "src/b.py", "def second_function():\n    return 2\n\ndef copy_only_function():\n    return 5\n")
		self.write(copy, "src/new.py", "def brand_new_function():\n    return 6\n")
		os.remove(os.path.join(copy, "docs", "y.md"))
		out, err = self.run_tool("code-search.py", "def", "copy_only_function", copy=copy)
		self.assertIn("src/b.py:4", out)
		self.assertIn("3 files from the project index, 2 read", err)
		out, _ = self.run_tool("code-search.py", "def", "brand_new_function", copy=copy)
		self.assertIn("src/new.py:1", out)
		out, _ = self.run_tool("code-search.py", "def", "first_function", copy=copy)
		self.assertIn("src/a.py:1", out)
		self.assertEqual(self.rows(copy, "code", "select v from meta where k='root'"), [(copy,)])
		out, err = self.run_tool("doc-search.py", "q", "xylophone", copy=copy)
		self.assertIn("docs/x.md", out)
		self.assertIn("1 files from the project index, 0 read", err)
		out, _ = self.run_tool("doc-search.py", "q", "yodel", copy=copy)
		self.assertNotIn("docs/y.md", out)
		self.assertEqual(self.snapshot(), self.main, "the project's index is not written")
		out, _ = self.run_tool("code-search.py", "def", "copy_only_function", "--no-index")
		self.assertNotIn("src/b.py", out, "the project's index does not see the copy")

	def test_prefix_copy(self):
		"""A copy of one project folder keeps the project's filters on P/<path> and its module names."""
		copy = self.copy("mod", "modcopy")
		out, err = self.run_tool("code-search.py", "def", "module_function", copy=copy, prefix="mod")
		self.assertIn("sub/c.py:1", out)
		self.assertIn("1 files from the project index, 0 read", err)
		out, _ = self.run_tool("code-search.py", "def", "skipped_function", copy=copy)
		self.assertNotIn("skip/z.py", out, "exclude_patterns apply to mod/<path>")
		self.write(copy, "sub/d.py", "def later_function():\n    return 7\n")
		self.run_tool("code-search.py", "index", copy=copy)
		self.assertEqual(sorted(self.rows(copy, "code", "select path, module from sym")), [("sub/c.py", "mod"), ("sub/d.py", "mod")])
		self.assertEqual(self.snapshot(), self.main)

	def test_prefix_copy_of_relative_imports(self):
		"""The rows taken over name modules from the top of the copy, as reading the copy's own files does."""
		start = "from .helper import only_here\nimport mod.sub.helper as h\ndef user():\n    only_here()\n    h.only_here()\n"
		self.write(self.proj, "mod/sub/helper.py", "def only_here(): pass\n")
		self.write(self.proj, "mod/sub/user.py", start)
		self.write(self.proj, "mod/skip/helper.py", "def only_here(): pass\n")
		self.write(self.proj, "mod/other/helper.py", "def only_here(): pass\n")
		self.run_tool("code-search.py", "index")
		copy = self.copy("mod", "modcopy")
		out, err = self.run_tool("code-search.py", "callers", "helper.only_here", "--module", "sub/", copy=copy, prefix="mod")
		self.assertIn("4 files from the project index, 0 read", err)
		taken = self.rows(copy, "code", "select name, line, sites from ref where sites is not null order by name, line")
		tree, _ = self.run_tool("code-search.py", "tree", "user", "--down", copy=copy)
		self.assertIn("  only_here  sub/helper.py:1  from line 4", tree)
		self.write(copy, "sub/user.py", start + "# read again\n")
		self.run_tool("code-search.py", "index", copy=copy)
		self.assertEqual(self.rows(copy, "code", "select name, line, sites from ref where sites is not null order by name, line"), taken)
		self.assertEqual(self.run_tool("code-search.py", "callers", "helper.only_here", "--module", "sub/", copy=copy)[0], out)

	def test_prefix_change_starts_again(self):
		"""A prefix that does not fit the copy is refused; another one that fits drops the old copy index."""
		copy = self.copy("mod", "modcopy")
		self.run_tool("code-search.py", "def", "module_function", copy=copy, prefix="mod")
		_, err = self.run_tool("code-search.py", "def", "module_function", copy=copy, prefix="src", code=(2,))
		self.assertIn("cannot tell which project", err)
		self.write(self.proj, "src/sub/c.py", "def module_function():\n    return 3\n")
		_, err = self.run_tool("code-search.py", "def", "module_function", copy=copy, prefix="src")
		self.assertIn("0 files from the project index", err)
		with open(os.path.join(copy, ".state", "search", "copy.json"), encoding="utf-8") as f:
			self.assertEqual(json.load(f), {"main": self.proj, "prefix": "src"})


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-")])
