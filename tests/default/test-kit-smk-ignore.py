#!/usr/bin/env python3
"""`.smk-ignore`: what it names is found by no search of the kit, and `rg` is handed the same file.

The search modules run in this process over tiny projects. The checks which run `rg` are skipped where it is not installed.
Usage: test-kit-smk-ignore.py [KIT_ROOT] (default: the repository root above this file).
"""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SOURCE = Path(os.path.abspath(sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-")
                              else os.path.join(os.path.dirname(__file__), "..", "..")))
DROP = ("SESSION_MASTER_PROJECT_ID", "SESSION_MASTER_SEARCH_COPY", "CODE_SEARCH_DB", "SESSION_MASTER_RAG_DIR", "CLAUDE_RAG_DIR")
RG = shutil.which("rg")
FILES = {"app.py": "def kept_one():\n\tneedle = 1\n", "old/copy.py": "def skipped_one():\n\tneedle = 1\n",
         "src/old/deep.py": "def skipped_deep():\n\tneedle = 1\n", "docs/note.md": "# Kept note\n\nneedle\n",
         "docs/old/note.md": "# Skipped note\n\nneedle\n", "old/docs.md": "# Skipped tool\n\nneedle\n"}


def module(name):
	"""A module of the kit's package."""
	sys.path.insert(0, str(tkit.kit_dir(SOURCE)))
	try:
		return __import__("smk.search." + name, fromlist=[name])
	finally:
		sys.path.pop(0)


def project(tmp, name, files, ignore=None):
	"""A project folder below TMP with FILES and, when given, its .smk-ignore."""
	root = Path(tmp) / name
	for rel, text in files.items():
		(root / rel).parent.mkdir(parents=True, exist_ok=True)
		(root / rel).write_text(text, encoding="utf-8")
	if ignore is not None:
		(root / ".smk-ignore").write_bytes(ignore.encode())
	return root


def plain_env():
	"""The environment without a configuration of rg."""
	return {k: v for k, v in os.environ.items() if k != "RIPGREP_CONFIG_PATH"}


class Temp(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.tmp = Path(os.path.realpath(tmp.name))


class Patterns(Temp):
	def found(self, text):
		(self.tmp / ".smk-ignore").write_bytes(text.encode())
		return module("ignored").excludes(str(self.tmp))

	def check(self, text, skipped, kept):
		self.found(text)
		skips = module("ignored").skipper(str(self.tmp))
		self.assertEqual([p for p in skipped if not skips(p)], [], "not skipped with %r" % text)
		self.assertEqual([p for p in kept if skips(p)], [], "skipped with %r" % text)

	def test_as_gitignore(self):
		self.check("old/\n", ["old/a", "x/old/a", "old/"], ["old", "older/a", "a/old"])
		self.check("/old\n", ["old", "old/a"], ["x/old"])
		self.check("a/b/\n", ["a/b/c"], ["x/a/b/c", "a/b"])
		self.check("*.zip\n!keep.zip\n", ["a.zip", "x/a.zip"], ["keep.zip", "a.zip.txt"])
		self.check("a/**/z\n**/tmp\n", ["a/z", "a/b/c/z", "tmp", "q/tmp/f"], ["b/z"])
		self.check("logs/**\n", ["logs/a", "logs/a/b"], ["logs", "x/logs/a"])
		self.check("v?.[ch]\nw[!0-9]\n", ["v1.c", "wa"], ["v12.c", "v1.d", "w1", "w/"])
		self.check("# note\n\n\\#x\nsp  \n", ["#x", "sp"], ["note", "# note"])
		self.check("old/\n!old/a\n", ["old/a"], [])	# a skipped folder is not opened again
		self.check("dist/*\n!dist/keep\n", ["dist/a"], ["dist/keep"])

	def test_character_classes(self):
		self.check("t[[:digit:]].py\n", ["t5.py"], ["ta.py", "t:.py"])
		self.check("t[![:alnum:]].py\nu[]a].py\n", ["t_.py", "u].py", "ua.py"], ["t5.py", "ta.py", "ub.py"])
		self.check("v[a\\-z].py\n", ["va.py", "vb.py", "vz.py"], ["v-.py"])	# as rg: a backslash, then a range
		self.check("w[.py\n", ["w[.py"], ["w.py"])

	def test_bytes_and_tabs(self):
		self.check("t?.py\n", ["ta.py"], ["t\u00fc.py"])
		self.check("t??.py\n", ["t\u00fc.py"], ["ta.py"])
		self.check("foo/\t\n", ["foo/\t"], ["foo/bar"])

	def test_many_wildcards_end(self):
		(self.tmp / ".smk-ignore").write_text("*a" * 15 + "b.py\n" + "**/a/" * 12 + "b\n")
		code = ("import sys; sys.path.insert(0, sys.argv[1]); from smk.search import ignored; s = ignored.skipper(sys.argv[2]);"
		        "assert not s('a' * 70 + '.py') and not s('a/' * 60 + 'c') and s('a' * 15 + 'b.py')")
		subprocess.run([sys.executable, "-I", "-c", code, str(tkit.kit_dir(SOURCE)), str(self.tmp)], check=True, timeout=150)

	@unittest.skipUnless(RG, "rg is not installed")
	def test_the_same_as_rg(self):
		files = ["t5.py", "ta.py", "t_.py", "a.py", "a-.py", "!.py", "b.py", "t\u00fc.py", "x1.py", "foo/x5", "a/old/y", "foo/bar/c", "old/x.py", "note.bak"]
		top = project(self.tmp, "rg", {name: "x" for name in files})

		def listed(line):
			(top / ".smk-ignore").write_text(line + "\n")
			out = subprocess.run([RG, "--no-ignore-parent", "--files", "--ignore-file", str(top / ".smk-ignore")], cwd=top, env=plain_env(),
			                     capture_output=True, encoding="utf-8", timeout=150, stdin=subprocess.DEVNULL)
			return set(out.stdout.replace(os.sep, "/").splitlines())

		for line in ("old/", "[[:digit:]].py", "t[[:alnum:]].py", "t?.py", "[!a-z].py", "a/**/y", "foo/**", "**/foo/**/c", "x[1-5].py",
		             "[\\!].py", "*.py\n!a*.py", "foo/\t", "*\n!*/\n!*.bak"):
			kept = listed(line)
			if ("[[:" in line or "\t" in line) and "t5.py" in listed("t[[:digit:]].py"):
				continue	# an rg without named classes also reads a last tab in its own way
			(top / ".smk-ignore").write_text(line + "\n")	# the probe wrote another line
			skips = module("ignored").skipper(str(top))
			self.assertEqual({p for p in files if not skips(p)}, kept, repr(line))

	def test_broken_lines_are_skipped(self):
		self.check("broken[\nx\\\n/\n!\n[z-a]\nold/\n", ["old/a"], ["broken", "x", "app.py"])

	def test_windows_file(self):
		self.check("\ufeffold/\r\n*.bak\r\n", ["old/a", "x/y.bak"], ["app.py"])

	def test_nothing_to_skip(self):
		ignored = module("ignored")
		self.assertEqual(ignored.excludes(str(self.tmp)), [])
		self.assertEqual(self.found("# only a note\n"), [])

	def test_copy_of_a_subfolder(self):
		self.found("sub/old/\n")
		skips = module("ignored").skipper(str(self.tmp / "copy"), SimpleNamespace(main=str(self.tmp), lead="sub/"))
		self.assertTrue(skips("old/a"))
		self.assertFalse(skips("sub/a"))


class Indexes(Temp):
	"""An installed kit in a project with a .smk-ignore."""

	def load(self, home, state):
		cfg = {"code_search": {"roots": ["."], "include_patterns": ["[.]py$"], "queries": {"sources": ["**/*.py"]}},
		       "doc_search": {"globs": ["docs/**/*.md", "old/*.md"], "catalog": True}}
		(home / "session-master-kit").mkdir()
		(home / "session-master-kit" / "session-master.json").write_text(json.dumps(cfg))
		env = patch.dict(os.environ, SESSION_MASTER_PROJECT_DIR=str(home), SESSION_MASTER_DIR=str(state))
		env.start()
		self.addCleanup(env.stop)
		for name in DROP:
			os.environ.pop(name, None)
		return [tkit.load_path("ignore_%s_%s" % (home.name, name[:3]), tkit.kit_path(name, root=SOURCE))
		        for name in ("code-search", "doc-search")]

	def run_index(self, search, root, glob=None):
		args = SimpleNamespace(root=str(root), config=None, default_globs=False, glob=glob, quick=False, force_root=False)
		with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
			search.cmd_index(args, quiet=True)

	def rows(self, search, sql="select path from files"):
		db = sqlite3.connect(search.db_path())
		try:
			return {path for (path,) in db.execute(sql)}
		finally:
			db.close()

	def indexed(self, search, root):
		self.run_index(search, root)
		return self.rows(search)

	def test_no_index_holds_a_skipped_file(self):
		home = project(self.tmp, "one", FILES)
		cs, ds = self.load(home, self.tmp / "state")
		self.assertIn("old/copy.py", self.indexed(cs, home))
		self.assertIn("docs/old/note.md", self.indexed(ds, home))
		(home / ".smk-ignore").write_text("old/\nbroken[\n")	# written later: the next index drops the rows
		os.chdir(home / "src")	# a call from a subfolder
		self.addCleanup(os.chdir, SOURCE)
		code, docs = self.indexed(cs, home), self.indexed(ds, home)
		self.assertEqual({p for p in code if p.endswith(".py") and "session-master-kit" not in p}, {"app.py"})
		self.assertEqual(docs, {"docs/note.md"})

	def test_the_catalog(self):
		home = project(self.tmp, "one", dict(FILES, **{"tools/old/x.py": '"""Old tool."""\n', "tools/y.py": '"""A tool."""\n'}))
		_, ds = self.load(home, self.tmp / "state")
		query = "select path from catalog_files where path like 'tools/%'"
		self.run_index(ds, home)
		self.assertIn("tools/old/x.py", self.rows(ds, query))
		(home / ".smk-ignore").write_text("old/\n")
		self.run_index(ds, home)
		self.assertEqual(self.rows(ds, query), {"tools/y.py"})

	def test_a_saved_glob(self):
		home = project(self.tmp, "one", FILES)
		_, ds = self.load(home, self.tmp / "state")
		self.run_index(ds, home, ["docs/**/*.md"])
		(home / ".smk-ignore").write_text("old/\n")
		self.run_index(ds, home)	# the saved glob counts
		self.assertEqual(self.rows(ds), {"docs/note.md"})
		self.assertEqual(self.rows(ds, "select path from chunks"), {"docs/note.md"})

	def test_a_copy_of_a_subfolder(self):
		files = {"old/file.py": "def hide():\n\tpass\n", "tools/x.py": '"""Hidden tool."""\n', "yes.py": "def show():\n\tpass\n",
		         "docs/old/note.md": "# Hidden note\n", "docs/kept.md": "# Kept note\n"}
		main = project(self.tmp, "main", {"sub/" + name: text for name, text in files.items()}, "/sub/old/\n/sub/tools/\n/sub/docs/old/\n")
		copy = project(self.tmp, "copy", files)
		cs, ds = self.load(main, self.tmp / "state")
		other = module("copy_index").Copy(str(copy), "sub", str(main))
		for search in (cs, ds):
			patcher = patch.dict(search.cmd_index.__globals__, COPY=other)
			patcher.start()
			self.addCleanup(patcher.stop)
		self.assertEqual({p for p in self.indexed(cs, copy) if p.endswith(".py")}, {"yes.py"})
		self.assertEqual(self.rows(cs, "select path from catalog_files where role='local:sources'"), {"yes.py"})
		self.run_index(ds, copy, ["sub/docs/**/*.md"])
		self.assertEqual(self.rows(ds), {"docs/kept.md"})
		self.assertEqual(self.rows(ds, "select path from catalog_files where path not like 'docs/%'"), set())

	def test_the_documents_of_the_dashboard(self):
		home = project(self.tmp, "one", {"docs/guide/manual.md": "# Hidden\n\nsecretword\n", "docs/kept.md": "# Kept\n\nkeptword\n"}, "guide/\n")
		path = str(tkit.kit_dir(SOURCE))
		sys.path.insert(0, path)
		self.addCleanup(sys.path.remove, path)
		from smk.dashboard import embedding_sources as sources
		with patch.object(sources.shared, "M", SimpleNamespace(PROJECT=str(home), CONFIG={}), create=True):
			texts = " ".join(sources.doc_texts())
		self.assertIn("keptword", texts)
		self.assertNotIn("secretword", texts)

	def test_the_session_hook(self):
		home = project(self.tmp, "one", FILES, "old/\n")
		tkit.copy_kit(home / "session-master-kit", tkit.kit_dir(SOURCE), skip=(".state", "plugins", "session-master*.json", "__pycache__"))
		env_file = self.tmp / "env.sh"
		env = dict(os.environ, SESSION_MASTER_PROJECT_DIR=str(home), SESSION_MASTER_DIR=str(self.tmp / "state"), MASTER_NO_PLUGINS="1",
		           SESSION_MASTER_SERVER="off", CLAUDE_ENV_FILE=str(env_file))
		for name in (*DROP, "DEVIN_PROJECT_DIR"):
			env.pop(name, None)
		subprocess.run([sys.executable, "-I", str(home / "session-master-kit" / "master.py"), "session-hook"], cwd=home, env=env, check=True,
		               timeout=150, input=json.dumps({"session_id": "s1", "source": "startup", "hook_event_name": "SessionStart"}),
		               capture_output=True, text=True)
		self.assertIn("function rg {", env_file.read_text())

	def test_two_projects(self):
		one = project(self.tmp, "one", FILES, "old/\n")
		two = project(self.tmp, "two", FILES, "docs/\n")
		cs, ds = self.load(one, self.tmp / "state-one")
		self.assertNotIn("old/copy.py", self.indexed(cs, one))
		self.assertIn("docs/note.md", self.indexed(ds, one))
		cs, ds = self.load(two, self.tmp / "state-two")
		self.assertIn("old/copy.py", self.indexed(cs, two))
		self.assertEqual(self.indexed(ds, two), {"old/docs.md"})


class Ripgrep(Temp):
	def setUp(self):
		super().setUp()
		self.one = project(self.tmp, "one", FILES, "old/\n/docs/note.md\n")
		self.two = project(self.tmp, "two", FILES, "src/\n")
		self.work = self.tmp / "work"
		self.work.mkdir()

	def rg(self, folder, env, *args):
		out = subprocess.run([RG, "-l", "needle", *args], cwd=folder, env=env, capture_output=True, text=True, timeout=150, stdin=subprocess.DEVNULL)
		return {line.replace(os.sep, "/") for line in out.stdout.split()}

	def env(self, top, **extra):
		"""The environment of an agent of TOP which runs in the temporary folder."""
		env = dict(plain_env(), **extra)
		module("rg_ignore").agent_env(env, str(top), str(self.work), str(self.tmp))
		return env

	def config(self, env):
		return [line for line in Path(env["RIPGREP_CONFIG_PATH"]).read_text().splitlines() if not line.startswith("#")]

	def test_agent_configuration(self):
		self.assertEqual(self.config(self.env(self.one)), ["--ignore-file=" + str(self.one / ".smk-ignore")])

	def test_a_project_without_the_file(self):
		bare = project(self.tmp, "bare", FILES)
		self.assertNotIn("RIPGREP_CONFIG_PATH", self.env(bare))
		self.assertEqual(self.env(bare, RIPGREP_CONFIG_PATH="/nowhere")["RIPGREP_CONFIG_PATH"], "/nowhere")
		started = self.env(self.one)["RIPGREP_CONFIG_PATH"]	# an agent of another project starts this one
		self.assertNotIn("RIPGREP_CONFIG_PATH", self.env(bare, RIPGREP_CONFIG_PATH=started))

	def test_own_configuration_stays(self):
		(self.tmp / "own.rc").write_text("--hidden\n")
		self.assertEqual(self.config(self.env(self.one, RIPGREP_CONFIG_PATH=str(self.tmp / "own.rc")))[0], "--hidden")

	def test_own_ignore_file_of_the_same_name_stays(self):
		line = "--ignore-file=" + str(self.tmp / ".smk-ignore")
		(self.tmp / "own.rc").write_text(line + "\n")
		bare = project(self.tmp, "bare", FILES)
		env = self.env(bare, RIPGREP_CONFIG_PATH=str(self.tmp / "own.rc"))
		self.assertEqual(env.get("RIPGREP_CONFIG_PATH"), str(self.tmp / "own.rc"))
		self.assertEqual(self.config(self.env(self.one, RIPGREP_CONFIG_PATH=str(self.tmp / "own.rc"))),
		                 [line, "--ignore-file=" + str(self.one / ".smk-ignore")])

	def test_a_relative_path_of_the_user(self):
		(self.tmp / "own.rc").write_text("--hidden\n")	# relative to the agent's folder, not to ours
		self.assertEqual(self.config(self.env(self.one, RIPGREP_CONFIG_PATH="own.rc"))[0], "--hidden")

	def test_a_new_file_each_run(self):
		(self.tmp / "input").write_text("SENTINEL")
		if os.name == "posix":
			(self.work / "ripgreprc").symlink_to(self.tmp / "input")
		first, second = self.env(self.one)["RIPGREP_CONFIG_PATH"], self.env(self.two)["RIPGREP_CONFIG_PATH"]
		self.assertNotEqual(first, second)
		self.assertEqual((self.tmp / "input").read_text(), "SENTINEL")

	@unittest.skipUnless(RG, "rg is not installed")
	def test_rg_of_an_agent(self):
		own = self.tmp / "own.rc"
		own.write_text("--no-ignore-parent\n")	# the temporary folder may lie in a folder an outer .gitignore names
		env = self.env(self.one, RIPGREP_CONFIG_PATH=str(own))
		self.assertEqual(self.rg(self.one, env), {"app.py"})
		self.assertEqual(self.rg(self.one, env, "old"), {"old/copy.py", "old/docs.md"})	# a named path is searched

	def test_session_shell_is_added_once(self):
		env_file = self.tmp / "env.sh"
		env_file.write_text("export A=1\n")
		for _ in range(2):
			module("rg_ignore").session_shell({"CLAUDE_ENV_FILE": str(env_file)})
		text = env_file.read_text()
		self.assertTrue(text.startswith("export A=1\n"))
		self.assertEqual(text.count("function rg {"), 1)
		module("rg_ignore").session_shell({})

	def test_an_unterminated_last_line(self):
		env_file = self.tmp / "env.sh"
		env_file.write_text("export A=1")
		module("rg_ignore").session_shell({"CLAUDE_ENV_FILE": str(env_file)})
		self.assertTrue(env_file.read_text().startswith("export A=1\n"))

	def session_file(self):
		env_file = self.tmp / "env.sh"
		module("rg_ignore").session_shell({"CLAUDE_ENV_FILE": str(env_file)})
		return env_file

	@unittest.skipUnless(RG and os.name == "posix" and shutil.which("bash"), "needs rg and bash")
	def test_rg_of_a_session(self):
		env_file = self.session_file()

		def run(shell, folder):
			out = subprocess.run([shell, "-c", '. "$1"; rg --no-ignore-parent -l needle', "-", str(env_file)], cwd=folder, env=plain_env(),
			                     stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=150)
			return set(out.stdout.split())
		for shell in filter(shutil.which, ("bash", "zsh")):
			self.assertEqual(run(shell, self.one), {"app.py"}, shell)
			self.assertEqual(run(shell, self.one / "src"), set(), shell)	# src/old: skipped from a subfolder too
			self.assertEqual(run(shell, self.two), {"app.py", "old/copy.py", "old/docs.md", "docs/note.md", "docs/old/note.md"}, shell)

	@unittest.skipUnless(RG and os.name == "posix" and shutil.which("bash"), "needs rg and bash")
	def test_an_alias_or_a_function_of_the_user(self):
		env_file = self.session_file()
		(self.one / ".hid.py").write_text("needle")
		own = {"alias": 'alias rg="rg --no-ignore-parent --hidden"', "function": 'rg() { command rg --no-ignore-parent --hidden "$@"; }'}
		for shell in filter(shutil.which, ("bash", "zsh")):
			start = "shopt -s expand_aliases\n" if shell == "bash" else ""
			for kind, line in own.items():
				script = start + line + '\nset -e\n. "$1"\n. "$1"\neval "rg -l needle"\n'	# sourced twice: no call of itself
				out = subprocess.run([shell, *(["-f"] if shell == "zsh" else []), "-c", script, "-", str(env_file)], cwd=self.one, env=plain_env(),
				                     stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=150)
				self.assertEqual((out.returncode, set(out.stdout.split())), (0, {"app.py", ".hid.py"}), "%s %s %s" % (shell, kind, out.stderr))


if __name__ == "__main__":
	unittest.main(argv=sys.argv[:1])
