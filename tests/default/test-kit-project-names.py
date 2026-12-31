#!/usr/bin/env python3
"""Stored project names: one list (project_name, project_aliases, `projects` entries) normalized for writers and readers, unknown names
refused, old ledger lines read with the listed name and never rewritten, `projects add`, dashboard data. Usage: python3 test-kit-project-names.py"""
import contextlib
import hashlib
import json
import os
import pathlib
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
import fixture_cli
sys.path.pop(0)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
KIT = os.path.join(ROOT, "session-master-kit")
TESTS = os.path.join(ROOT, "tests")

tkit.kit_loader(os.path.join(KIT, "kit_loader.py")).install()
from smk.base.errors import KitError  # noqa: E402
from smk.project import names  # noqa: E402

LIST = {"project_name": "Alpha App", "project_aliases": ["AA", "AA-2026"],
        "projects": {"tools": {"name": "Tool Box"}, "beta": {"name": "Beta-Site", "aliases": ["beta site AI"], "folder": "../beta"}}}


class NameList(unittest.TestCase):
	"""The list and its normalizer, without a project."""

	def test_normalizing(self):
		"""Case, spaces, hyphens and underscores do not count; aliases and keys give the listed name."""
		listed = names.of(LIST, "/x/home")
		for label in ("Alpha App", "alpha-app", "ALPHA_APP", "aa", "Aa 2026", "home"):
			self.assertEqual(listed.require(label), "Alpha App", label)
		for label in ("Beta Site", "betasite", "Beta-Site-AI", "beta"):
			self.assertEqual(listed.require(label), "Beta-Site", label)
		self.assertEqual(listed.known(), ["Alpha App", "Tool Box", "Beta-Site"])
		self.assertEqual(listed.read("Elsewhere"), "Elsewhere")
		self.assertEqual([listed.key(x) for x in ("aa", "tool box", "beta site", "nothing")], ["home", "home", "beta", "home"])
		with self.assertRaisesRegex(ValueError, "known: Alpha App, Tool Box, Beta-Site"):
			listed.require("Gamma")

	def test_no_list(self):
		"""Without aliases and `projects` there is no list."""
		self.assertIsNone(names.of({"project_name": "Alpha App"}, "/x/home"))
		self.assertIsNone(names.of({"project_name": "Alpha App", "projects": {}}, "/x/home"))
		self.assertEqual(names.of({"project_aliases": []}, "/x/home").known(), ["home"])

	def test_a_label_of_two_projects_is_never_guessed(self):
		"""A key, name, alias or folder name claimed twice is reported and left out; the exact keys still select."""
		listed = names.of({"project_name": "Alpha", "projects": {"a": {"name": "Same"}, "b": {"name": "same", "folder": "../beta"}}}, "/x/home")
		self.assertIn("'same' is claimed by projects.a and projects.b", listed.problems)
		with self.assertRaisesRegex(ValueError, "unclear project: 'same' is claimed by"):
			listed.require("SAME")
		self.assertEqual([listed.require("a"), listed.require("b")], ["a", "b"])	# the name would not say which one
		listed = names.of({"project_name": "Kit Home", "projects": {"kit-home": {"name": "Kit Home", "folder": "../beta"}}}, "/x/home")
		with self.assertRaisesRegex(ValueError, "project_name .* and projects.kit-home"):
			listed.require("Kit Home")
		self.assertEqual([listed.require("kit-home"), listed.require("home")], ["kit-home", "home"])
		self.assertEqual(listed.read("Kit Home", "home"), "home")	# a stored label of two projects: the stored ID decides
		self.assertEqual(listed.read("kit home", "kit-home"), "kit-home")
		listed = names.of({"project_name": "other", "projects": {"other": {"folder": "../o"}}}, "/x/home")
		self.assertEqual(listed.find("other")["key"], "other")	# an exact key always selects its project
		listed = names.of({"project_name": "Alpha", "project_aliases": ["al-pha", "beta"],
		                   "projects": {"b": {"name": "B", "folder": "../beta"}}}, "/x/home")
		self.assertEqual((listed.problems, listed.require("beta")), ([], "Alpha"))	# an alias beats a folder name

	def test_folder_names_and_fallbacks(self):
		"""A folder name stands for its project; the home without a name is called like its folder."""
		listed = names.of({"projects": {"a": {"name": "A", "folder": "../deep/a-folder"}}}, "/x/home-dir")
		self.assertEqual(listed.known(), ["home-dir", "A"])
		self.assertEqual(listed.require("A Folder"), "A")
		self.assertEqual(names.of(LIST, "/x/home-dir").require("Home-Dir"), "Alpha App")

	def test_a_shared_folder_name_is_no_label(self):
		"""Two folders of one name are fine: that name stands for neither, and a stored one reads by the stored ID."""
		listed = names.of({"project_name": "Alpha", "projects": {"a": {"name": "A", "folder": "../one/repo"},
		                                                        "b": {"name": "B", "folder": "../two/repo"}}}, "/x/home")
		self.assertEqual((listed.problems, listed.find("repo"), listed.read("repo", "b")), ([], None, "B"))
		with self.assertRaisesRegex(ValueError, "unknown project"):
			listed.require("repo")

	def test_a_folder_name_never_disables_a_configured_name(self):
		"""Keys, names and aliases win over folder names."""
		listed = names.of({"project_name": "Alpha", "projects": {"tools": {"name": "Tools"}, "c": {"name": "C", "folder": "../x/tools"}}}, "/x/home")
		self.assertEqual((listed.problems, listed.require("Tools"), listed.key("tools")), ([], "Tools", "home"))
		home = names.of({"projects": {"h": {"name": "home-dir"}}}, "/x/home-dir")
		self.assertEqual((home.require("home-dir"), home.known()), ("home-dir", ["home", "home-dir"]))

	def test_reserved_and_bad_values(self):
		"""Reserved words and bad fields are reported and ignored, never an exception."""
		listed = names.of({"project_name": "Alpha", "project_aliases": ["all", "(Master Decides)"]}, "/x/h")
		self.assertIsNone(listed.find("all"))
		self.assertIsNone(listed.find("(master decides)"))
		self.assertEqual(len(listed.problems), 2)
		listed = names.of({"project_name": "Alpha", "project_aliases": "ALP"}, "/x/h")
		self.assertIsNone(listed.find("A"))
		self.assertEqual(listed.problems, ["project_aliases must be a list of one-line texts"])
		listed = names.of({"projects": {"b": "text", "c": {"name": "x" * 121, "aliases": ["ok"]}}}, "/x/h")
		self.assertEqual(listed.known(), ["h", "c"])
		self.assertEqual(len(listed.problems), 2)
		self.assertTrue(names.valid("x" * 120))
		self.assertFalse(names.valid("x" * 121))
		self.assertTrue(names.name_only({"name": "N", "aliases": []}))
		self.assertFalse(names.name_only({"name": "N", "hard_rules": "r.md"}))

	def test_home_project_may_be_called_home(self):
		"""The home project's own name can be the word of its key; no other project may take it."""
		listed = names.of({"project_name": "Home", "projects": {"b": {"name": "B"}}}, "/x/h")
		self.assertEqual((listed.problems, listed.require("HOME")), ([], "Home"))
		listed = names.of({"projects": {"b": {"name": "Home"}}}, "/x/h")
		self.assertEqual(len(listed.problems), 1)

	def test_check_of_single_entries(self):
		"""Undecided entries are no names; an entry without a label must still carry a registered folder."""
		listed = names.of(LIST, "/x/h")
		self.assertEqual(names.mismatches(listed, {("t", 1): ("(master decides)", "home")}, "(master decides)"), [])
		self.assertEqual(names.mismatches(listed, {("t", 2): (None, "gone")}, "(master decides)"),
		                 ["T2: stored project_id gone, folder gone is not registered"])

	def test_settings_edit_keeps_the_rest(self):
		"""Only the edited value changes: comments, other fields and CRLF stay."""
		text = '{\r\n\t// keep me\r\n\t"a": [1],\r\n\t"project_aliases": ["x"],\r\n\t"z": "}" // end\r\n}\r\n'
		out = names._set_field(text, "project_aliases", ["x", "y"])
		self.assertIn('// keep me\r\n\t"a": [1],', out)
		self.assertIn('"z": "}" // end\r\n}\r\n', out)
		self.assertNotIn("\n", out.replace("\r\n", ""))
		self.assertEqual(json.loads(out.replace("// keep me", "").replace("// end", ""))["project_aliases"], ["x", "y"])
		self.assertIn('"new": {', names._set_field(text, "new", {"k": 1}))
		out = names._set_field('\ufeff{\n\t"projects": {}\n}\n', "projects", {"k": {"name": "n"}})
		self.assertEqual(out, '\ufeff{\n\t"projects": {\n\t\t"k": {\n\t\t\t"name": "n"\n\t\t}\n\t}\n}\n')


_SEED = {}	# file name -> content after the writes of old_items()


class Base(unittest.TestCase):
	"""A temporary project with its own kit copy and state folder; the master session is the parent of this process, which runs the commands itself."""

	def setUp(self):
		"""Copy the kit into `home`, next to a second folder `beta`, without a name list."""
		self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="kit-names-"))
		self.addCleanup(shutil.rmtree, self.tmp, True)
		self.proj = os.path.join(self.tmp, "home-dir")
		os.makedirs(os.path.join(self.proj, "docs", "agent-status"))
		os.makedirs(os.path.join(self.tmp, "beta"))
		tkit.copy_kit(os.path.join(self.proj, "session-master-kit"), KIT, skip=(".git", "__pycache__", ".DS_Store", "plugins", "briefs", ".state", "session-master-config.json"))
		self.settings = os.path.join(self.proj, "session-master-kit", "session-master-config.json")
		self.configure({"project_name": "Alpha App"})
		state = os.path.join(self.tmp, "state")
		os.makedirs(state)
		self.ledger = os.path.join(self.proj, "docs", "ledger.jsonl")
		self.env = tkit.fixture_env(self.tmp, SESSION_MASTER_DIR=state, CLAUDE_MASTER_DIR=state, SESSION_MASTER_PID=str(os.getppid()),
		                            CLAUDE_SESSION_PID=str(os.getppid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1",
		                            MASTER_NO_BUILD_CHECK="1", AGY_BIN="none", PYTHONIOENCODING="utf-8")
		self.ok("claim", "names-master")

	def configure(self, config):
		"""Replace the settings file."""
		with open(self.settings, "w", encoding="utf-8") as f:
			json.dump(config, f)

	def run_k(self, *args, env=None):
		"""Run master.py and return (exit code, output)."""
		r = fixture_cli.run([sys.executable, "-I", os.path.join(self.proj, "session-master-kit", "master.py"), *args], cwd=self.proj,
		                   env=dict(self.env, **(env or {})), capture_output=True, text=True, timeout=600)
		return r.returncode, r.stdout + r.stderr

	def ok(self, *args, **kw):
		"""Run master.py and expect success."""
		code, out = self.run_k(*args, **kw)
		self.assertEqual(code, 0, "%s -> %s" % (" ".join(args), out))
		return out

	def refused(self, *args, **kw):
		"""Run master.py and expect a refusal that lists the known names; the ledger stays as it is."""
		before = tkit.read(self.ledger) if os.path.exists(self.ledger) else ""
		code, out = self.run_k(*args, **kw)
		self.assertNotEqual(code, 0, out)
		self.assertIn("known: Alpha App, Tool Box, Beta-Site", out)
		self.assertEqual(tkit.read(self.ledger) if os.path.exists(self.ledger) else "", before)
		return out

	def view(self, kind="tasks"):
		"""Text of a generated view."""
		return tkit.read(os.path.join(self.proj, "docs", "open-%s.md" % kind))

	def old_items(self):
		"""Items stored under old spellings while there is no list; return the ledger text. The first test of the process writes them with
		the commands, the later ones start from a copy of the files that gave."""
		docs = os.path.join(self.proj, "docs")
		seeded = ("ledger.jsonl", "open-tasks.md", "open-questions.md")
		if not _SEED:
			self.ok("t-add", "--title", "old one", "--project", "AA", "first")
			self.ok("t-add", "--title", "old two", "--project", "tool-box", "second")
			self.ok("t-add", "--title", "old three", "--project", "Beta Site AI", "third")
			self.ok("q-add", "--title", "old question", "--project", "aa-2026", "what?")
			for name in seeded:
				with open(os.path.join(docs, name), "rb") as f:
					_SEED[name] = f.read()
		else:
			for name, data in _SEED.items():
				with open(os.path.join(docs, name), "wb") as f:
					f.write(data)
		return tkit.read(self.ledger)

	def dash(self, path):
		"""Data of one dashboard request."""
		r = subprocess.run([sys.executable, "-I", os.path.join(TESTS, "dash_request.py"), os.path.join(self.proj, "session-master-kit"), path, "{}"],
		                   cwd=self.proj, env=self.env, capture_output=True, timeout=600)
		head, _, body = r.stdout.partition(b"\n")
		self.assertEqual(json.loads(head)[0], 200, body + r.stderr)
		return json.loads(body)["data"]


class Commands(Base):
	"""Writers and readers of the command line."""

	def test_no_list_keeps_any_label(self):
		"""Without a list every label is stored as typed."""
		self.ok("t-add", "--title", "free", "--project", "what ever", "x")
		self.assertIn("- Project: what ever", self.view())

	def test_writers_store_the_listed_name(self):
		"""New entries carry the listed name, unknown names are refused."""
		self.configure(LIST)
		self.ok("t-add", "--title", "one", "--project", "aa", "x")
		self.ok("q-add", "--title", "two", "--project", "TOOLBOX", "y?")
		self.ok("t-add", "--title", "three", "--project", "beta site ai", "z")
		self.ok("t-add", "--title", "plain", "no option")
		rows = [json.loads(x) for x in tkit.read(self.ledger).splitlines()]
		stored = [v["project"] for row in rows for k, v in row.get("put", {}).items() if k in ("T1", "Q1", "T2", "T3") and "project" in v]
		self.assertEqual(sorted(set(stored)), ["Alpha App", "Beta-Site", "Tool Box"])
		self.assertNotIn('"aa"', tkit.read(self.ledger))
		self.ok("t-project", "1", "tool box")
		self.assertIn("### T1 | one\n- Project ID: home\n- Project: Tool Box\n", self.view())
		self.assertIn("- Project ID: beta\n- Project: Beta-Site", self.view())
		self.refused("t-add", "--title", "bad", "--project", "Gamma", "x")
		self.refused("q-add", "--title", "bad", "--project", "Gamma", "x?")
		self.refused("t-project", "1", "Gamma")
		self.refused("t-list", "--project", "Gamma")
		self.refused("t-add", "--title", "bad", "x", env={"MASTER_TASK_PROJECT": "Gamma"})

	def test_old_lines_are_read_not_rewritten(self):
		"""Old spellings read as the listed name; the stored lines stay byte for byte."""
		before = self.old_items()
		self.configure(LIST)
		out = self.ok("t-list", "--full")
		for name in ("Alpha App", "Tool Box", "Beta-Site"):
			self.assertIn("- Project: " + name, out)
		for old in ("- Project: AA", "- Project: tool-box", "- Project: Beta Site AI"):
			self.assertNotIn(old, out)
		for name, number in (("alpha app", "T1"), ("tool box", "T2"), ("beta", "T3")):
			listed = self.ok("t-list", "--project", name)
			for other in ("T1", "T2", "T3"):
				self.assertEqual(other + " " in listed, other == number, (name, listed))
		self.assertIn("Q1 ", self.ok("q-list", "--project", "AA"))
		self.assertNotIn("Q1 ", self.ok("q-list", "--project", "Tool Box"))
		self.assertEqual(tkit.read(self.ledger), before)
		self.ok("t-add", "--title", "four", "x")
		self.assertTrue(tkit.read(self.ledger).startswith(before))

	def test_pause_and_release_by_name(self):
		"""`t-pause`, `t-resume` and `t-release` take any listed spelling; a name without a folder stays its own project."""
		self.configure(LIST)
		self.ok("t-add", "--title", "one", "--project", "Alpha App", "x")
		self.ok("t-add", "--title", "two", "--project", "Tool Box", "y")
		self.assertIn("paused 1 task(s) of project Tool Box: T2", self.ok("t-pause", "--project", "tool-box"))
		self.assertIn("resumed 1 task(s) of project Tool Box: T2", self.ok("t-resume", "--project", "toolbox"))
		self.ok("t-prerelease", "1")
		self.ok("t-prerelease", "2")
		out = self.ok("t-release", "--dry-run")
		self.assertIn("T1", out)
		self.assertNotIn("T2", out)
		out = self.ok("t-release", "--project", "tool box", "--dry-run")
		self.assertIn("T2", out)
		self.assertNotIn("T1", out)

	def block(self, kind, title):
		"""The entry TITLE of a generated view."""
		return next(b for b in self.view(kind).split("### ")[1:] if title in b)

	def chat(self, text, project):
		"""Start an author conversation, as the dashboard does; q-reply answers it."""
		code = ("import sys; sys.path.insert(0, %r); import master as m\n"
		        "m._submod('ledger').chat_write('ask', text=%r, project=%r)") % (os.path.join(self.proj, "session-master-kit"), text, project)
		r = subprocess.run([sys.executable, "-I", "-c", code], cwd=self.proj, env=self.env, capture_output=True, text=True, timeout=600)
		self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

	def test_display_name_gives_the_folder_id(self):
		"""A name, alias or key in any case stores the right project and folder ID (t-add, q-add, q-reply, t-set)."""
		self.configure(LIST)
		for n, label in enumerate(("Beta-Site", "BETA site", "beta site ai", "BETA")):
			self.ok("t-add", "--title", "task%d" % n, "--project", label, "x")
			self.assertIn("- Project ID: beta\n- Project: Beta-Site\n", self.block("tasks", "task%d" % n), label)
		self.ok("q-add", "--title", "asked", "--project", "beta-site", "what?")
		self.assertIn("- Project ID: beta\n", self.block("questions", "asked"))
		self.chat("Which plan?", "(master decides)")
		self.ok("q-reply", "2", "--project", "Beta Site", "moved there")
		self.assertIn("- Project ID: beta\n- Project: Beta-Site\n", self.view("questions").split("### Q2 ")[1])
		self.ok("t-set", "1", "--project", "tool box")
		self.assertIn("- Project ID: home\n- Project: Tool Box\n", self.block("tasks", "task0"))
		self.ok("t-add", "--title", "env", "y", env={"SESSION_MASTER_PROJECT_ID": "beta site AI"})
		self.assertIn("- Project ID: beta\n- Project: Beta-Site\n", self.block("tasks", "env"))

	def test_unknown_name_writes_nothing(self):
		"""Every command that takes --project refuses an unknown name with the known ones."""
		self.configure(LIST)
		self.ok("t-add", "--title", "one", "x")
		self.ok("q-add", "--title", "two", "what?")
		for args in (("t-add", "--title", "no", "--project", "Gamma", "x"), ("q-add", "--title", "no", "--project", "Gamma", "x"),
		             ("q-reply", "1", "--project", "Gamma", "x"), ("q-edit", "1", "--project", "Gamma"), ("t-set", "1", "--project", "Gamma"),
		             ("t-list", "--project", "Gamma"), ("q-list", "--project", "Gamma"), ("t-pause", "--project", "Gamma"),
		             ("t-release", "--project", "Gamma"), ("post", "--from", "x", "--project", "Gamma", "no")):
			self.refused(*args)

	def test_search_selector(self):
		"""The search tools take a name too and list the known names for any other."""
		self.configure(LIST)
		script = os.path.join(self.proj, "session-master-kit", "doc-search.py")
		for label, good in (("Beta Site AI", True), ("Gamma", False)):
			r = subprocess.run([sys.executable, "-I", script, "q", "anything", "--project", label], cwd=self.proj, env=self.env,
			                   capture_output=True, text=True, timeout=600)
			if good:
				self.assertIn("[beta]", r.stdout + r.stderr)
			else:
				self.assertIn("known: Alpha App, Tool Box, Beta-Site", r.stdout + r.stderr)

	def test_check_lists_disagreeing_entries(self):
		"""`projects check` lists entries whose name stands for another folder than the stored ID and changes nothing."""
		before = self.old_items()
		self.configure(LIST)
		code, out = self.run_k("projects", "check")
		self.assertEqual(code, 1, out)
		self.assertIn("T3: stored project_id home, name 'Beta-Site' belongs to folder beta", out)
		self.assertIn("1 of 4 tasks and questions disagree", out)
		self.assertEqual(tkit.read(self.ledger), before)
		self.ok("t-set", "3", "--project", "Tool Box")
		self.assertIn("0 of 4 tasks and questions disagree", self.ok("projects", "check"))
		self.configure({"project_name": "Alpha App", "project_aliases": []})
		code, out = self.run_k("projects", "check")
		self.assertEqual(code, 1, out)
		self.assertIn("name 'Tool Box' is not listed", out)

	def test_folder_selector(self):
		"""The global `--project` of post and rules takes a name or alias."""
		self.configure(LIST)
		self.ok("post", "--from", "x", "--project", "beta-site-ai", "hello")
		self.ok("post", "--from", "x", "--project", "tool box", "hi")
		code, out = self.run_k("post", "--from", "x", "--project", "Gamma", "no")
		self.assertNotEqual(code, 0)
		self.assertIn("known: Alpha App", out)
		self.configure({"project_name": "Alpha App", "projects": {"tools": {"name": "Tool Box"}}})
		self.ok("post", "--from", "x", "--project", "tool box", "no registry")

	def test_names_without_folders_do_not_start_a_registry(self):
		"""A list of names only keeps one folder: no Project ID lines."""
		self.configure({"project_name": "Alpha App", "projects": {"tools": {"name": "Tool Box"}}})
		self.ok("t-add", "--title", "one", "--project", "toolbox", "x")
		self.assertIn("- Project: Tool Box", self.view())
		self.assertNotIn("Project ID", self.view())

	def test_projects_add(self):
		"""`projects add` stores a name, aliases and a folder, refuses a taken alias and keeps the other settings."""
		self.configure({"project_name": "Alpha App", "keep": {"a": 1}})
		self.ok("projects", "add", "Tool Box", "--alias", "tb")
		self.ok("projects", "add", "alpha app", "--alias", "AA")
		self.ok("projects", "add", "Tool Box", "--alias", "tools", "--alias", "T-B")
		self.ok("projects", "add", "Beta-Site", "--folder", "../beta")
		config = json.loads(tkit.read(self.settings))
		self.assertEqual(config["keep"], {"a": 1})
		self.assertEqual(config["project_aliases"], ["AA"])
		self.assertEqual(config["projects"]["tool-box"], {"name": "Tool Box", "aliases": ["tb", "tools"]})
		self.assertEqual(config["projects"]["beta-site"], {"name": "Beta-Site", "folder": "../beta"})
		out = self.ok("projects")
		self.assertEqual(json.loads(out)["tool-box"]["name"], "Tool Box")
		self.ok("t-add", "--title", "one", "--project", "TB", "x")
		self.assertIn("- Project: Tool Box", self.view())
		before = tkit.read(self.settings)
		for args in (("Gamma", "--alias", "tools"), ("Gamma", "--folder", "no-such/../../home-dir"), ("Alpha App", "--folder", "../beta")):
			code, out = self.run_k("projects", "add", *args)
			self.assertNotEqual(code, 0, out)
		code, out = self.run_k("projects", "add", "Alpha App", "--alias", "tools")
		self.assertNotEqual(code, 0, out)
		self.assertEqual(tkit.read(self.settings), before)

	def test_preset_label_outside_the_list(self):
		"""A recurring preset with its own label still adds its task, under the home project."""
		self.configure(dict(LIST, task_loop={"recurring": [{"preset": "kit-enhancements"}]}))
		self.ok("recurring", "run", "kit-enhancements")
		self.assertIn("- Project: Alpha App", self.view())


	def python(self, code):
		"""Run CODE with the fixture kit loaded as `m` (master) in its own process; return what it prints."""
		head = "import sys; sys.path.insert(0, %r); import master as m; L = m._submod('ledger')\n" % os.path.join(self.proj, "session-master-kit")
		r = subprocess.run([sys.executable, "-I", "-c", head + code], cwd=self.proj, env=self.env, capture_output=True, text=True, timeout=600)
		self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
		return r.stdout

	def saved(self):
		"""The settings file as data."""
		return json.loads(tkit.read(self.settings))

	def test_add_refuses_clashes_reserved_words_and_repointing(self):
		"""`projects add` never makes a second owner of a label, never takes a reserved word, never moves a folder."""
		os.makedirs(os.path.join(self.tmp, "gamma"))
		self.configure(LIST)
		before = tkit.read(self.settings)
		for args in (("(master decides)",), ("all",), ("Home",), ("Delta", "--alias", "all"), ("Delta", "--alias", "tool box"),
		             ("Delta", "--alias", "beta"), ("Beta-Site", "--folder", "../gamma"), ("Alpha App", "--folder", "../beta"),
		             ("Delta", "--folder", "../beta")):
			code, out = self.run_k("projects", "add", *args)
			self.assertNotEqual(code, 0, "%s -> %s" % (args, out))
			self.assertNotIn("Traceback", out)
			self.assertEqual(tkit.read(self.settings), before, args)
		self.assertIn("edit projects.beta.folder in session-master.json", self.run_k("projects", "add", "Beta-Site", "--folder", "../gamma")[1])
		self.ok("projects", "add", "Beta-Site", "--folder", "../beta")
		self.ok("projects", "add", "home-dir")	# the home folder's name is the home project
		self.ok("projects", "add", "beta")
		self.assertEqual(sorted(self.saved()["projects"]), ["beta", "tools"])

	def test_add_does_not_take_a_folder_name_for_a_listed_project(self):
		"""`projects add NAME` stores NAME when it is only another project's folder name."""
		self.configure({"project_name": "Alpha", "projects": {"g": {"name": "Game"}, "c": {"name": "C", "folder": "../x/tools"}}})
		self.assertIn("Stored project 'Tools'", self.ok("projects", "add", "Tools"))
		self.assertEqual(self.saved()["projects"]["tools"], {"name": "Tools"})
		self.assertEqual(self.saved()["projects"]["c"], {"name": "C", "folder": "../x/tools"})

	def test_add_never_overwrites_and_keeps_mode_and_aliases(self):
		"""A generated key that is taken or reserved gets a number; aliases are stored once; the file keeps its permissions."""
		self.configure({"project_name": "Alpha App", "projects": {"a-b": {"name": "First"}}})
		if os.name != "nt":
			os.chmod(self.settings, 0o640)
		self.ok("projects", "add", "a.b")
		self.ok("projects", "add", "All!", "--alias", "g1", "--alias", "g1")
		entries = self.saved()["projects"]
		self.assertEqual(entries["a-b"], {"name": "First"})
		self.assertEqual(sorted(e["name"] for e in entries.values()), ["All!", "First", "a.b"])
		self.assertNotIn("all", entries)
		self.assertEqual([e["aliases"] for e in entries.values() if e["name"] == "All!"], [["g1"]])
		if os.name != "nt":
			self.assertEqual(os.stat(self.settings).st_mode & 0o777, 0o640)

	def test_bad_list_is_one_line_and_the_rest_works(self):
		"""A bad list is named with file and entries, without a traceback; the unclear label is refused before anything is written."""
		self.ok("t-add", "--title", "one", "x")
		for config, part in (({"project_name": "Alpha App", "project_aliases": "ALP"}, "project_aliases must be a list"),
		                     ({"project_name": "Alpha App", "project_aliases": ["Tool Box"], "projects": {"tools": {"name": "Tool Box"}}},
		                      "claimed by project_name (the home project) and projects.tools")):
			self.configure(config)
			for command in (("t-list",), ("projects",), ("t-add", "--title", "two", "y")):
				out = self.ok(*command)
				self.assertNotIn("Traceback", out)
				self.assertEqual(out.count("session-master.json: project list: "), 1, out)
				self.assertIn(part, out)
		before = tkit.read(self.ledger)
		code, out = self.run_k("t-add", "--title", "three", "--project", "Tool  Box", "z")
		self.assertNotEqual(code, 0, out)
		self.assertIn("unclear project", out)
		self.assertNotIn("Traceback", out)
		self.assertEqual(tkit.read(self.ledger), before)

	def test_every_list_reads_old_labels(self):
		"""Each question and task list filters old spellings by the listed name."""
		self.old_items()
		self.chat("Old talk?", "aa")	# Q2
		self.ok("q-add", "--title", "answered one", "--project", "aa", "why?")	# Q3
		self.ok("q-add", "--title", "always open", "--project", "aa-2026", "when?")	# Q4
		self.ok("q-answer", "3", "yes")
		self.ok("t-done", "1", "ok")
		self.configure(LIST)
		out = self.ok("q-list", "--all", "--project", "Alpha App")
		for n in ("Q1", "Q2", "Q3", "Q4"):
			self.assertIn(n, out)
		self.assertIn("Q3 ANSWERED", out)
		self.assertIn("Alpha App", self.ok("q-list", "--master", "--project", "Alpha App") + out)
		out = self.ok("q-list", "--project", "Alpha App")
		self.assertIn("Q1", out)
		self.assertIn("Q2", self.ok("q-list", "--master", "--project", "Alpha App"))	# the author wrote: it waits for the master
		self.assertIn("NOT HANDLED: Q3", out)
		self.assertIn("T1", self.ok("t-list", "--all", "--project", "Alpha App"))

	def test_picture_release_scope_and_brief_task_use_the_folder_of_the_name(self):
		"""Pictures are checked against the named folder; entries without a label stay in scope; a brief task belongs to one project."""
		self.configure(LIST)
		import base64
		png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhWmMIQAAAABJRU5ErkJggg==")
		with open(os.path.join(self.tmp, "beta", "shot.png"), "wb") as f:
			f.write(png)
		self.ok("q-add", "--title", "look", "--project", "Beta-Site", "--picture", os.path.join(self.tmp, "beta", "shot.png"), "ok?")
		blocks = "['### T1 | t\\n- Source: brief\\n- Project ID: home\\n- Project: Alpha App\\n']"
		out = self.python("from smk.ledger import append as a\nB = %s\nprint(a._brief_task_number(B, 't', 'Alpha App'), a._brief_task_number(B, 't', 'Tool Box'))" % blocks)
		self.assertEqual(out.split(), ["1", "None"])
		self.configure({"project_name": "Alpha App", "project_aliases": ["AA"]})
		out = self.python("from smk.ledger import append as a\nprint(a.scope_label('### T1 | t\\n- Source: x\\n'))")
		self.assertEqual(out.strip(), "Alpha App")

	def rebuild_database(self):
		"""Delete the ledger database and let the next write build it again, from the ledger file as it is now."""
		folder = os.path.join(self.proj, ".smk", "db")
		db = os.path.join(folder, hashlib.sha256(os.fsencode(self.ledger)).hexdigest()[:16] + ".sqlite")
		self.assertTrue(os.path.isfile(db), db)
		self.assertFalse(os.path.exists(os.path.join(self.tmp, "state", "ledger-store")))	# no older database to copy
		shutil.rmtree(folder)
		self.ok("t-add", "--title", "rebuild", "--project", "home", "x")
		with contextlib.closing(sqlite3.connect(db)) as con:
			stored = b"".join(bytes(r[0]) for r in con.execute("SELECT raw FROM events ORDER BY n"))
		self.assertEqual(stored, pathlib.Path(self.ledger).read_bytes())

	def test_a_question_takes_pictures_of_its_own_project_only(self):
		"""A named file is looked up in the question's project; a folder name takes nothing from any project."""
		self.configure(LIST)
		for place, name in ((self.proj, "own.png"), (os.path.join(self.tmp, "beta"), "other.png")):
			os.makedirs(os.path.join(place, "shots"))
			for path in (name, os.path.join("shots", "in-folder.png")):
				with open(os.path.join(place, path), "wb") as f:
					f.write(b"\x89PNG\r\n\x1a\n0000")
		self.ok("q-add", "--title", "home", "--project", "Alpha App", "See shots/ own.png and other.png")
		self.ok("q-add", "--title", "beta", "--project", "Beta-Site", "See shots/ own.png and other.png")
		snaps = {e["id"]: [r["p"] for r in e["snap"]] for e in map(json.loads, tkit.read(self.ledger).splitlines()) if e.get("snap") is not None}
		shown = [re.findall("Pictures: (.*)", self.ok("q-show", n)) for n in ("1", "2")]
		self.assertEqual(shown, [["own.png"], ["other.png"]])

	def test_a_picture_recorded_from_a_folder_stays_with_its_question(self):
		"""The recorded state of an existing question keeps its folder picture through later writes and archiving; the folder adds nothing."""
		os.makedirs(os.path.join(self.proj, "shots"))
		for name in ("old.png", "new.png"):
			with open(os.path.join(self.proj, "shots", name), "wb") as f:
				f.write(b"\x89PNG\r\n\x1a\n0000")
		self.ok("q-add", "--title", "old", "Review the folder shots/")
		text = tkit.read(self.ledger)
		self.assertIn('"snap":[]', text)
		with open(self.ledger, "w", encoding="utf-8", newline="") as f:	# the state an earlier version recorded
			f.write(text.replace('"snap":[]', '"snap":[{"p":"shots/old.png","s":12,"h":"0"}]'))
		self.rebuild_database()

		def shown():
			"""Return the picture lines of the first question."""
			return re.findall("Pictures: (.*)", self.ok("q-show", "1"))
		self.assertEqual(shown(), ["old.png"])
		self.ok("q-edit", "1", "--text", "Look at shots/ again")
		self.assertEqual(shown(), ["old.png"])
		self.ok("q-answer", "1", "yes")
		self.ok("q-handled", "1")
		self.ok("q-done", "1", "finished")
		self.ok("archive-state", "--older-than", "0", "--only", "ledger")
		self.assertIn("archive/Q1", tkit.read(self.ledger))
		self.assertEqual(shown(), ["old.png"])

	def test_a_question_lists_only_its_own_recorded_pictures(self):
		"""Two questions of two projects, each with a recorded folder picture, list only their own, although both files exist in both."""
		self.configure(LIST)
		for place in (self.proj, os.path.join(self.tmp, "beta")):
			os.makedirs(os.path.join(place, "shots"))
			for name in ("old.png", "other.png"):
				with open(os.path.join(place, "shots", name), "wb") as f:
					f.write(b"\x89PNG\r\n\x1a\n0000")
		self.ok("q-add", "--title", "home", "--project", "Alpha App", "Review the folder shots/")
		self.ok("q-add", "--title", "beta", "--project", "Beta-Site", "Review the folder shots/")
		parts = tkit.read(self.ledger).split('"snap":[]')
		self.assertEqual(len(parts), 3)
		snap = '"snap":[{"p":"shots/%s","s":12,"h":"0"}]'
		with open(self.ledger, "w", encoding="utf-8", newline="") as f:	# the state an earlier version recorded
			f.write(parts[0] + snap % "old.png" + parts[1] + snap % "other.png" + parts[2])
		self.rebuild_database()
		shown = [re.findall("Pictures: (.*)", self.ok("q-show", n)) for n in ("1", "2")]
		self.assertEqual(shown, [["old.png"], ["other.png"]])

	def test_check_keeps_the_label_of_earlier_facts_and_recurring_keeps_typos(self):
		"""`projects check` still sees the label after later events; only a preset's own label may fall back to the home project."""
		self.ok("t-add", "--title", "one", "--project", "Elsewhere", "x")
		self.ok("t-done", "1", "ok")
		self.configure(LIST)
		code, out = self.run_k("projects", "check")
		self.assertEqual(code, 1, out)
		self.assertIn("T1: stored project_id home, name 'Elsewhere' is not listed", out)
		out = self.python("from smk.upkeep import recurring_nudges as r\n"
		                  "e = r.settings({'task_loop': {'recurring': [{'preset': 'kit-enhancements', 'project': 'Gamma'}]}})[0][0]\n"
		                  "print(e.get('project'), bool(e.get('preset_project')))")
		self.assertEqual(out.split(), ["Gamma", "False"])

	def test_brief_check_takes_name_alias_and_key(self):
		"""The brief check reads `rules --project VALUE` with any spelling, quoted too."""
		self.configure(LIST)
		kit = os.path.join(self.proj, "session-master-kit")
		code = ("import os, sys\n"
		        "K = %r\n"
		        "sys.path.insert(0, K)\n"
		        "import kit_loader as KL\n"
		        "sys.modules['smk_kit_loader'] = KL\n"
		        "KL.install()\n"
		        "H = KL.load('brief', os.path.join(K, 'smk', 'hooks', 'agent_brief.py'), attrs={'KIT_DIR': K})\n"
		        "for v in ('\"Beta Site AI\"', \"'beta-site'\", 'beta', 'Beta-Site', '\"Tool Box\"'):\n"
		        "	p = 'run master.py rules --project %%s --kind docs' %% v\n"
		        "	print(H.names_rules(p), H.needs_stop_after(p), H._asks_rules_of('beta', p))\n") % kit
		r = subprocess.run([sys.executable, "-I", "-c", code], cwd=self.proj, env=self.env, capture_output=True, text=True, timeout=600)
		self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
		self.assertEqual(r.stdout.split("\n")[:-1], ["True False True"] * 4 + ["True False False"])


class Dashboard(Base):
	"""Data the page filters on."""

	def test_meta_and_rows(self):
		"""The page gets the listed names with their folder keys, and every row carries a listed name."""
		self.old_items()
		self.configure(LIST)
		meta = self.dash("/api/v2/meta")
		self.assertEqual([(p["name"], p["key"], p["folder"]) for p in meta["project_names"]],
		                 [("Alpha App", "home", True), ("Tool Box", "home", False), ("Beta-Site", "beta", True)])
		self.assertEqual(meta["project_names"][2]["aliases"], ["beta site AI"])
		tasks = self.dash("/api/v2/tasks")
		self.assertEqual({t["project"] for t in tasks["open"]}, {"Alpha App", "Tool Box", "Beta-Site"})
		self.assertEqual({t["times"]["project"] for t in tasks["open"]}, {"Alpha App", "Tool Box", "Beta-Site"})

	def test_requests_take_names(self):
		"""`?project=` takes a name or alias as it takes the folder ID."""
		self.configure(LIST)
		self.ok("t-add", "--title", "one", "--project", "beta", "x")
		self.ok("t-add", "--title", "two", "y")
		self.ok("post", "--from", "x", "--project", "beta", "hello beta")
		for path in ("/api/v2/tasks", "/api/v2/inbox", "/api/v2/questions/search?q=one"):
			sep = "&" if "?" in path else "?"
			self.assertEqual(self.dash(path + sep + "project=beta+site+ai"), self.dash(path + sep + "project=beta"), path)
		self.assertEqual([t["title"] for t in self.dash("/api/v2/tasks?project=Beta-Site")["open"]], ["one"])
		for path in ("/api/v2/tasks?project=Gamma", "/api/v2/inbox?project=Gamma", "/api/v2/questions/search?q=one&project=Gamma"):
			r = subprocess.run([sys.executable, "-I", os.path.join(TESTS, "dash_request.py"), os.path.join(self.proj, "session-master-kit"), path, "{}"],
			                   cwd=self.proj, env=self.env, capture_output=True, timeout=600)
			head, _, body = r.stdout.partition(b"\n")
			self.assertEqual(json.loads(head)[0], 400, path)
			self.assertIn(b"known: Alpha App, Tool Box, Beta-Site", body, path)

	def test_a_clashed_name_filters_by_the_shown_label(self):
		"""Rows of a project whose name another one claims are stored under its key; the page's filter finds them."""
		self.configure({"project_name": "Alpha", "projects": {"a": {"name": "Same", "folder": "../beta"}, "b": {"name": "same"}}})
		self.ok("t-add", "--title", "mine", "--project", "a", "x")
		self.ok("q-add", "--title", "word here", "--project", "a", "x?")
		self.assertEqual([t["title"] for t in self.dash("/api/v2/tasks?project=a")["open"]], ["mine"])
		self.assertEqual([q["title"] for q in self.dash("/api/v2/questions/search?q=word&project=a")["items"]], ["word here"])

	def test_no_list_sends_no_names(self):
		"""Without a list the page works on the labels as before."""
		self.assertNotIn("project_names", self.dash("/api/v2/meta"))

	def status(self, path):
		"""Status and body of one dashboard request."""
		r = subprocess.run([sys.executable, "-I", os.path.join(TESTS, "dash_request.py"), os.path.join(self.proj, "session-master-kit"), path, "{}"],
		                   cwd=self.proj, env=self.env, capture_output=True, timeout=600)
		head, _, body = r.stdout.partition(b"\n")
		return json.loads(head)[0], body

	def titles(self, path, field="open"):
		"""Sorted titles of the rows of one request."""
		data = self.dash(path)
		return sorted(x["title"] for x in data[field])

	def test_old_entries_stay_under_their_name(self):
		"""The label decides, not the folder ID an entry was stored with: server and command line show the same rows."""
		self.configure({"project_name": "Age"})
		self.ok("t-add", "--title", "old", "--project", "Age", "x")
		self.ok("q-add", "--title", "old word", "--project", "Age", "x?")
		self.configure({"project_name": "Kit", "projects": {"age": {"name": "Age", "folder": "../beta"}}})
		self.ok("t-add", "--title", "new", "--project", "Age", "y")
		for value in ("age", "Age"):
			self.assertEqual(self.titles("/api/v2/tasks?project=" + value), ["new", "old"])
			self.assertEqual(self.titles("/api/v2/questions/search?q=word&project=" + value, "items"), ["old word"])
		self.assertEqual(self.titles("/api/v2/tasks?project=Kit"), [])
		self.assertEqual(self.titles("/api/v2/questions/search?q=word&project=Kit", "items"), [])
		self.assertEqual({t["project"] for t in self.dash("/api/v2/tasks")["open"]}, {"Age"})
		out = self.ok("t-list", "--project", "Age")
		self.assertIn("old", out)
		self.assertIn("new", out)

	def test_name_without_folder_filters_rows_and_nothing_else(self):
		"""Rows with a label are filtered by the name; views that only know folders refuse it."""
		self.configure(LIST)
		self.ok("t-add", "--title", "alpha task", "x")
		self.ok("t-add", "--title", "tool task", "--project", "Tool Box", "x")
		self.ok("q-add", "--title", "alpha word", "w?")
		self.ok("q-add", "--title", "tool word", "--project", "Tool Box", "w?")
		self.ok("t-add", "--title", "undecided task", "--project", "(master decides)", "x")
		self.assertEqual(self.titles("/api/v2/tasks?project=Tool+Box"), ["tool task"])
		self.assertEqual(self.titles("/api/v2/questions/search?q=word&project=Tool+Box", "items"), ["tool word"])
		self.assertEqual(self.status("/api/v2/panels?ids=tasks,questions&project=Tool+Box")[0], 200)
		for path in ("/api/v2/inbox?project=Tool+Box", "/api/v2/panels?ids=sqlite&project=Tool+Box",
		             "/api/v2/sqlite/consolidations?project=Tool+Box", "/api/v2/panels?ids=usage&project=Tool+Box"):
			code, body = self.status(path)
			self.assertEqual(code, 400, path)
			self.assertIn(b"Tool Box has no folder of its own", body, path)
		cards = {t["title"]: t for t in self.dash("/api/v2/tasks")["open"]}
		self.assertEqual(cards["undecided task"]["times"]["project"], "Alpha App")	# as in 15.0.0: the card names the home

	def node(self, body):
		"""Run BODY (JavaScript) against the page component of app.js; `page(meta, opts)` makes one. Return the printed JSON."""
		node = shutil.which("node")
		if not node:
			self.skipTest("node is not installed")
		script = os.path.join(self.tmp, "page.js")
		with open(script, "w", encoding="utf-8") as f:
			f.write(PAGE_HARNESS + body)
		r = subprocess.run([node, script, os.path.join(self.proj, "session-master-kit", "assets", "v2", "app.js")], capture_output=True, text=True, timeout=600)
		self.assertEqual(r.returncode, 0, r.stderr)
		return json.loads(r.stdout)

	def test_page_names(self):
		"""The page's project functions: choices, request parameters, tags, rows, dialog names and topic keys."""
		out = self.node("""
const p = page(META, {tasks: {project: 'Tool Box'}, sqlite: {project: 'Tool Box'}, questions: {project: 'Beta-Site'}, context: {project: 'Beta-Site'}});
print({
  choice: ['tasks', 'sqlite', 'questions', 'context'].map(id => p.projectChoice(id)),
  param: ['tasks', 'sqlite', 'questions', 'context'].map(id => p.projectParam(id)),
  server: ['tasks', 'sqlite', 'questions', 'context'].map(id => p.projectParam(id, false, true)),
  options: [p.projectOptions('tasks').map(x => x.id), p.projectOptions('sqlite').map(x => x.id), p.projectOptions().length],
  keys: [p.folderKey('Beta-Site'), p.folderKey('Tool Box'), p.folderKey('nothing')],
  display: [p.displayProject('home'), p.displayProject('beta'), p.displayProject('other')],
  tag: [p.projectTag({project_id: 'beta'}), p.projectTag({project: 'Tool Box', project_id: 'home'})],
  of: [p.projectOf({project: 'beta site ai'}), p.projectOf({project_id: 'beta'}), p.projectOf({project: 'Else'})],
  dialog: [p.projectNames('Alpha App'), p.projectNames('Alpha App', true)],
  topic: [p.questionTopicKey({topic: 't', project: 'beta site AI', project_id: 'home'}), p.questionTopicKey({topic: 't', project: 'Beta-Site'})],
  rows: [p.inProject({project: 'Tool Box', project_id: 'home'}), p.inProject({project: 'Alpha App', project_id: 'home'})],
  note: [p.saveNote('tasks', 'tool-box'), p.saveNote('tasks', 'AA')],
});
""")
		self.assertEqual(out["choice"], ["Tool Box", "", "Beta-Site", "Beta-Site"])
		self.assertEqual(out["param"], ["", "", "", "&project=beta"])	# the lists are read for all projects
		self.assertEqual(out["server"], ["&project=Tool%20Box", "", "&project=Beta-Site", "&project=beta"])
		self.assertEqual(out["options"], [["Alpha App", "Tool Box", "Beta-Site"], ["Alpha App", "Beta-Site"], 3])
		self.assertEqual(out["keys"], ["beta", "home", "home"])
		self.assertEqual(out["display"], ["Alpha App", "Beta-Site", "other"])
		self.assertEqual(out["tag"], ["[Beta-Site] ", "[Tool Box] "])
		self.assertEqual(out["of"], ["Beta-Site", "Beta-Site", "Else"])
		self.assertEqual([sorted(x) for x in out["dialog"]], [["(master decides)", "Alpha App", "Beta-Site", "Tool Box"]] * 2)
		self.assertEqual(out["topic"][0], out["topic"][1])
		self.assertEqual(out["rows"], [True, False])
		self.assertEqual(out["note"], ["", "Viewing Tool Box · Saving to Alpha App"])

	def test_page_keeps_saved_filters_and_saves_the_folder(self):
		"""A filter saved by 15.0.0 (folder key, plain or as a digest) names the same project; a changed project takes its folder ID."""
		out = self.node("""
const saved = page(META, {tasks: {project: 'beta'}, questions: {project: 'home'}, sqlite: {project: 'beta'}});
const all = page(META, {});
const digest = page(META, {tasks: {project: {sha256: 'hash:beta'}}});
const named = page(META, {});
PROJECT_PANELS.forEach(id => { named.layout.opts[id] = {project: 'Tool Box'}; });
(async () => {
  await digest.restoreViewFilters();
  const set = async name => {
    const p = page(META, {}), q = {id: 1, project: 'Alpha App', project_id: 'home', revision: 1};
    p.modal = {question: q}; p.act = async () => false; p.refreshQuestion = async () => {};
    p.act = async () => ({}); await p.changeQuestionProject({value: name});
    return q.project_id;
  };
  print({saved: ['tasks', 'questions', 'sqlite'].map(id => saved.projectChoice(id)), digest: digest.layout.opts.tasks.project,
    global: [all.globalProject(), named.globalProject()], keys: [await set('Beta-Site'), await set('Tool Box')]});
})();
""")
		self.assertEqual(out["saved"], ["Beta-Site", "Alpha App", "Beta-Site"])
		self.assertEqual(out["digest"], "Beta-Site")
		self.assertEqual(out["global"], ["", "Tool Box"])
		self.assertEqual(out["keys"], ["beta", "home"])


PAGE_HARNESS = """
const vm = require('vm'), fs = require('fs');
let factory;
const hooks = {};
const win = {addEventListener() {}, matchMedia: () => ({matches: false, addEventListener() {}}), location: {hash: '', search: '', pathname: '/'},
  crypto: {subtle: {digest: async (_, data) => new TextEncoder().encode('hash:' + new TextDecoder().decode(data)).buffer}, getRandomValues: bytes => bytes}};
const stub = {window: win, performance: globalThis.performance, MutationObserver: class { observe() {} }, console, TextEncoder, TextDecoder, location: win.location, crypto: win.crypto, localStorage: {getItem: () => null, setItem() {}},
  setTimeout, clearTimeout, setInterval() {}, document: {querySelector: () => null, addEventListener(n, f) { hooks[n] = f; }, documentElement: {dataset: {}, setAttribute() {}}},
  Alpine: {data(n, f) { if (n === 'dash') factory = f; }, store() {}, directive() {}, magic() {}, raw: x => x}};
vm.createContext(stub);
let source = fs.readFileSync(process.argv[2], 'utf8');
vm.runInContext(source, stub);
hooks['alpine:init']();
const PROJECT_PANELS = vm.runInContext('PROJECT_PANELS', stub);
// The stored digest is a hex text in the browser; the fixture's digest is the readable 'hash:VALUE'.
vm.runInContext("viewDigest = async value => 'hash:' + value", stub);
const META = {project: 'home-dir', project_name: 'Alpha App', projects: {home: 'x', beta: 'Beta-Site'}, project_names: [
  {name: 'Alpha App', key: 'home', folder: true, aliases: ['AA']}, {name: 'Tool Box', key: 'home', folder: false, aliases: []},
  {name: 'Beta-Site', key: 'beta', folder: true, aliases: ['beta site AI']}]};
function page(meta, opts) {
  const p = factory();
  p.meta = meta; p.layout.opts = JSON.parse(JSON.stringify(opts)); p.saveLayout = () => {}; p.refresh = () => {};
  return p;
}
const print = x => process.stdout.write(JSON.stringify(x));
"""


if __name__ == "__main__":
	unittest.main(failfast=True)
