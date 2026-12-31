#!/usr/bin/env python3
"""Automatic index refresh before queries in doc-search.py and code-search.py (60 s freshness, --no-index, unbuilt db, custom globs)."""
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
	"CODE_SEARCH_DB")


class Refresh(unittest.TestCase):
	"""Both search tools against a temp project with its own rag folder."""

	def setUp(self):
		"""Create a project with one doc and one Python file, and an empty rag folder."""
		self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="kitsearchref-"))
		self.proj = os.path.join(self.tmp, "proj")
		os.makedirs(os.path.join(self.proj, "docs"))
		os.makedirs(os.path.join(self.proj, ".claude"))
		self.write("docs/a.md", "# Alpha\n\nalpha original text\n")
		self.write("docs/b.md", "# Beta\n\nbeta original text\n")
		self.write("src.py", "def first_function():\n    return 1\n")
		self.env = {k: v for k, v in os.environ.items() if k not in ENV_DROP}
		self.env.update(CLAUDE_PROJECT_DIR=self.proj, CLAUDE_MASTER_DIR=os.path.join(self.tmp, "state"), CLAUDE_RAG_DIR=os.path.join(self.tmp, "rag"))

	def tearDown(self):
		"""Remove the temp project."""
		shutil.rmtree(self.tmp, ignore_errors=True)

	def write(self, rel, text):
		"""Write TEXT to REL under the project and bump its mtime so an edit within the same second is seen."""
		p = os.path.join(self.proj, rel)
		old = os.path.getmtime(p) if os.path.exists(p) else 0
		with open(p, "w", encoding="utf-8") as f:
			f.write(text)
		os.utime(p, (old + 5 if old else 1000000, old + 5 if old else 1000000))

	def run_tool(self, script, *args, now=None):
		"""Run a kit script in the project; return (stdout, stderr)."""
		cmd = [sys.executable, "-I"]
		if now is not None:
			cmd += ["-c", "import runpy,sys,time; sys.argv.pop(0); time.time=lambda: %r; runpy.run_path(sys.argv[0], run_name='__main__')" % now]
		r = subprocess.run(cmd + [os.path.join(KIT, script)] + list(args), cwd=self.proj, env=self.env, capture_output=True, text=True, timeout=300)
		self.assertIn(r.returncode, (0, 1), r.stdout + r.stderr)  # 1 = nothing found
		return r.stdout, r.stderr

	def set_meta(self, db, key, value):
		"""Set a meta row of the index DB (used to age last_index)."""
		c = sqlite3.connect(os.path.join(self.tmp, "rag", db))
		c.execute("insert or replace into meta values(?, ?)", (key, value))
		c.commit()
		c.close()

	def get_meta(self, db, key):
		"""Read a meta row of the index DB."""
		c = sqlite3.connect(os.path.join(self.tmp, "rag", db))
		r = c.execute("select v from meta where k=?", (key,)).fetchone()
		c.close()
		return r[0] if r else None

	def test_doc_refresh(self):
		"""doc-search: edits show after last_index is older than the refresh interval; fresh index is not redone; --no-index keeps the old text."""
		self.run_tool("doc-search.py", "index")
		self.assertTrue(self.get_meta("docs.sqlite", "last_index"))
		self.write("docs/a.md", "# Alpha\n\nzebrafish brand new text\n")
		fresh = float(self.get_meta("docs.sqlite", "last_index")) + 1
		out, _ = self.run_tool("doc-search.py", "q", "zebrafish", now=fresh)
		self.assertIn("no match", out, "one second after indexing, no re-index")
		self.set_meta("docs.sqlite", "last_index", "1")
		out, _ = self.run_tool("doc-search.py", "q", "zebrafish", "--no-index")
		self.assertIn("no match", out, "--no-index sees the old index")
		out, err = self.run_tool("doc-search.py", "q", "zebrafish")
		self.assertIn("zebrafish brand", out)
		self.assertNotIn("indexed", out + err, "refresh is quiet")
		self.assertGreater(float(self.get_meta("docs.sqlite", "last_index")), 1000)
		self.write("docs/a.md", "# Alpha\n\nquokka text\n")
		self.set_meta("docs.sqlite", "last_index", "1")
		out, _ = self.run_tool("doc-search.py", "toc", "a.md")
		self.assertIn("Alpha", out)
		out, _ = self.run_tool("doc-search.py", "section", "a.md", "Alpha")
		self.assertIn("quokka", out)

	def test_doc_unbuilt_and_globs(self):
		"""doc-search: an unbuilt db is not built by a query; a custom --glob set survives the automatic refresh."""
		out, _ = self.run_tool("doc-search.py", "q", "alpha")
		self.assertIn("no match", out)
		self.assertEqual(self.run_tool("doc-search.py", "stats")[0].count(" 0 files"), 1)
		self.run_tool("doc-search.py", "index", "--glob", "docs/a.md")
		self.assertEqual(json.loads(self.get_meta("docs.sqlite", "globs")), ["docs/a.md"])
		self.write("docs/b.md", "# Beta\n\nbeta changed text\n")
		self.write("docs/a.md", "# Alpha\n\nalpha changed text\n")
		self.set_meta("docs.sqlite", "last_index", "1")
		out, _ = self.run_tool("doc-search.py", "q", "changed")
		self.assertIn("alpha changed", out)
		self.assertNotIn("beta changed", out, "docs/b.md stays outside the remembered globs")

	def test_code_refresh(self):
		"""code-search: new symbols show after last_index is older than the refresh interval; fresh index is not redone; --no-index; unbuilt db untouched."""
		out, _ = self.run_tool("code-search.py", "def", "first_function")
		self.assertIn("no definition", out)
		self.assertFalse(os.path.exists(os.path.join(self.tmp, "rag", "code.sqlite")) and self.get_meta("code.sqlite", "last_index"), "unbuilt db stays unbuilt")
		self.run_tool("code-search.py", "index")
		self.write("src.py", "def first_function():\n    return 1\n\n\ndef second_function():\n    return 2\n")
		fresh = float(self.get_meta("code.sqlite", "last_index")) + 1
		out, _ = self.run_tool("code-search.py", "def", "second_function", now=fresh)
		self.assertIn("no definition", out, "one second after indexing, no re-index")
		self.set_meta("code.sqlite", "last_index", "1")
		out, _ = self.run_tool("code-search.py", "def", "second_function", "--no-index")
		self.assertIn("no definition", out, "--no-index sees the old index")
		out, err = self.run_tool("code-search.py", "def", "second_function")
		self.assertIn("second_function", out)
		self.assertNotIn("indexed", out + err, "refresh is quiet")

	def test_code_config_change_not_rebuilt(self):
		"""code-search: a configuration change since the last `index` is not applied by the automatic refresh (full rebuild stays explicit)."""
		self.run_tool("code-search.py", "index")
		with open(os.path.join(self.proj, ".claude", "session-master-config.json"), "w") as f:
			json.dump({"code_search": {"extensions": [".js"]}}, f)
		self.set_meta("code.sqlite", "last_index", "1")
		out, _ = self.run_tool("code-search.py", "def", "first_function")
		self.assertIn("first_function", out)
		self.assertEqual(self.get_meta("code.sqlite", "last_index"), "1")


if __name__ == "__main__":
	sys.argv = [sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-")]
	unittest.main(verbosity=2)
