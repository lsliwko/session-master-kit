"""Every project uses its own busy, build, board, guard and brief settings; the values of the home count for the home only.

One home and two added projects (alpha with settings of its own, beta without) in stub folders. No live providers."""
import contextlib
import importlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

KIT = Path(__file__).resolve().parents[2] / "session-master-kit"
TOKEN = "demo-" + os.urandom(6).hex()	# argument of the demo programs, another one in every run: tests side by side do not see each other's
RUN = "run " + TOKEN
TOO_LARGE = "a{99999999999}"	# re.compile() raises OverflowError
SKIP = shutil.ignore_patterns("plugins", "briefs", "__pycache__", "session-master*.json", ".state")
BRIEF = ("# %s\n\n```\n%s TEMPLATE <%s part>\n0. RULES: Read docs/hard-rules.md first (whole) and write `Hard rules read: docs/hard-rules.md` at the top.\n"
         "   Status file: docs/agent-status/<job>-<yyyymmdd>.md.\n1. MODEL: <mid | light | top | deep>\n   STOP AFTER: report.\n"
         "5. INSTALL: %s default.\n7. REPORT: six lines.\n```\n")
CHECK = "import os; print('%s stale in', os.path.basename(os.getcwd()), 'for', os.environ.get('SESSION_MASTER_PROJECT_ID')); raise SystemExit(1)"


def write(path, text):
	"""Write TEXT to PATH, creating its folders."""
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(text, encoding="utf-8")


def config(alpha, beta):
	"""Settings of the home and of alpha; beta has a folder only."""
	return {"project_name": "Home", "private_marker": "HOME_OUT=", "master_only_commands": ["home-build", "cd out && make"],
	        "protected_files": ["docs/plan.md"], "messages": {"blocked_master_only": "HOME ONLY MASTER", "brief_fill": "HOME FILL"},
	        "reread_guard": {"search_dir": "home/search", "threshold": 2},
	        "code_search": {"roots": ["homesrc"], "exclude_patterns": ["x"]}, "doc_search": {"globs": ["homedocs/*.md"], "exclude": ["guide/"]},
	        "tooling": {"busy": [{"exe": ".*", "regex": TOKEN, "game": True}], "build_check": [sys.executable, "-c", CHECK % "HOME"],
	                    "build_cmd": "home-make", "install_board_line": "5. INSTALL: HOME {board} {job}", "code_exts": [".homesrc"],
	                    "skip_dirs": ["backup"], "template": "tools/home-brief.md", "brief_write": False},
	        "projects": {
		        "alpha": {"folder": str(alpha), "private_marker": "ALPHA_OUT=", "master_only_commands": ["alpha-build"], "brief_template": "tools/brief.md",
		                  "hard_rules": "docs/alpha-rules.md",
		                  "messages": {"blocked_master_only": "ALPHA ONLY {marker}", "brief_fill": "ALPHA FILL"},
		                  "reread_guard": {"search_dir": "alpha/search"}, "code_search": {"roots": ["src"]}, "doc_search": {"globs": ["guide/*.md"]},
		                  "tooling": {"busy": [{"exe": ".*", "regex": TOKEN, "game": True}, {"exe": ".*", "regex": "alpha-script"}],
		                              "build_check": [sys.executable, "-c", CHECK % "ALPHA"], "build_cmd": "alpha-make",
		                              "install_board_line": "5. INSTALL: ALPHA {board} {job}", "code_exts": [".alphasrc"], "skip_dirs": ["old"],
		                              "brief_write": True}},
		        "beta": {"folder": str(beta)}}}


class Base(unittest.TestCase):
	"""A private home with the kit and two added projects; the modules are loaded once, as in the hook process of the server."""
	projects = True

	@classmethod
	def setUpClass(cls):
		"""Build the folders, the settings and an isolated environment; load the kit."""
		tmp = tempfile.TemporaryDirectory()
		unittest.addModuleCleanup(tmp.cleanup)	# later classes still import packages of the first kit copy
		cls.root = root = Path(tmp.name).resolve()
		cls.home, cls.alpha, cls.beta, cls.state, user = (root / n for n in ("home", "alpha", "beta", "state", "user"))
		for folder in (cls.home, cls.alpha, cls.beta, cls.state, user):
			folder.mkdir()
		cls.kit = cls.home / "session-master-kit"
		shutil.copytree(KIT, cls.kit, ignore=SKIP)
		write(cls.home / "docs" / "hard-rules.md", "# Rules\n\n1. RULE.\n")
		write(cls.home / "tools" / "home-brief.md", BRIEF % (("HOME",) * 4))
		write(cls.alpha / "tools" / "brief.md", BRIEF % (("ALPHA",) * 4))
		write(cls.alpha / "docs" / "alpha-rules.md", "# Rules\n\n1. RULE.\n")
		cls.config = config(cls.alpha, cls.beta)
		if not cls.projects:
			del cls.config["projects"]
		write(cls.kit / "session-master-config.json", json.dumps(cls.config))
		cls.env = {k: v for k, v in os.environ.items() if not any(
			part in k for part in ("MASTER", "PROJECT_DIR", "RAG_DIR", "CODE_SEARCH", "SESSION_ID", "SMK_", "CLAUDE", "AFTER_DEMO", "REREAD"))}
		cls.env.update(HOME=str(user), USERPROFILE=str(user), SESSION_MASTER_DIR=str(cls.state), SESSION_MASTER_PID=str(os.getpid()),
		               SESSION_MASTER_SERVER="off", MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1")
		patch = mock.patch.dict(os.environ, cls.env, clear=True)
		patch.start()
		cls.addClassCleanup(patch.stop)
		cls.addClassCleanup(os.chdir, os.getcwd())
		os.chdir(cls.home)
		cls.m = tkit.load_path("fixture_project_settings_" + cls.__name__, cls.kit / "master.py")
		cls.briefs, cls.demos, cls.hints, cls.status_files, cls.workdirs, cls.before_tool, cls.settings, cls.h, cls.processes, cls.running, \
			cls.results, cls.claim = (
			importlib.import_module("smk." + name) for name in ("agents.briefs", "agents.demos", "agents.hints", "agents.status_files", "agents.workdirs",
			                                        "hooks.before_tool", "project.settings", "session.home", "session.processes", "session.running", "agents.results", "cli.claim"))

	def setUp(self):
		"""Each test sees its warnings anew."""
		self.settings._WARNED.clear()

	def run_kit(self, script, *args, cwd=None, key=None, stdin=None):
		"""Run a kit script in CWD (default: the home); KEY sets the project variable. Returns (code, stdout, stderr)."""
		full = dict(self.env, **({"SESSION_MASTER_PROJECT_ID": key} if key else {}))
		r = subprocess.run([sys.executable, "-I", str(self.kit / script), *map(str, args)], cwd=str(cwd or self.home), env=full, input=stdin,
		                   capture_output=True, text=True, timeout=600)
		return r.returncode, r.stdout, r.stderr

	def text_of(self, function, *args, **kwargs):
		"""What FUNCTION prints on stdout."""
		with contextlib.redirect_stdout(io.StringIO()) as out:
			function(*args, **kwargs)
		return out.getvalue()

	def warned(self, function):
		"""(result, warning lines) of FUNCTION."""
		with contextlib.redirect_stderr(io.StringIO()) as err:
			result = function()
		return result, err.getvalue().splitlines()

	@contextlib.contextmanager
	def table(self, *rows):
		"""Process table of the test: ROWS = (pid, command line, working folder or None = cannot be read)."""
		table = [{"pid": pid, "ppid": 1, "start": "x", "cmd": cmd} for pid, cmd, _ in rows]
		folders = {pid: [str(cwd)] if cwd else [] for pid, _, cwd in rows}
		with mock.patch.object(self.processes, "proc_rows", return_value=table), \
		     mock.patch.object(self.demos.PC, "process_cwds", side_effect=lambda pids: folders[pids[0]]):
			yield table

	def open_pids(self, **kwargs):
		"""Process ids that busy_matches() reports. The rows of table() have made-up ids: none counts as the test's own process, which in a
		container has such a low id."""
		with mock.patch.object(self.demos.os, "getpid", return_value=0):
			return [pid for pid, _ in self.demos.busy_matches(**kwargs)]


class Values(Base):
	"""The one reader of all settings: defaults, wrong values, names that a project does not have."""

	def test_neutral_defaults(self):
		"""A project without settings gets no value of the home, only the way the master writes briefs."""
		neutral = {"tooling.busy": (), "tooling.build_check": None, "tooling.build_cmd": None, "tooling.install_board_line": None, "tooling.code_exts": None,
		           "tooling.skip_dirs": (), "tooling.brief_write": None, "private_marker": "", "messages.blocked_master_only": None,
		           "messages.blocked_protected": None, "messages.brief_fill": None, "reread_guard.search_dir": None, "master_only_commands": None,
		           "protected_files": None, "disk_stop_gb": None, "pitfalls": None, "code_search": None, "doc_search": None, "copies.test": None, "copies.ignore": None,
		           "copies.keep_both": None, "copies.next": True, "copies.merge_export": False, "copies.hardlink_readonly": None, "agent_env": None, "batch.quiet_minutes": 10, "batch.max_minutes": 60,
		           "batch.max_lines": 2000, "batch.review": False, "batch.review_every_minutes": 60, "batch.review_group": 4, "batch.review_max_kb": 300, "batch.review_max_files": 100, "batch.auto_check": True, "batch.check_test": None, "batch.check_minutes": 10}
		values, lines = self.warned(lambda: {name: self.h.own(name, "beta") for name in self.settings.SETTINGS})
		self.assertEqual((values, lines), (neutral, []))
		self.assertEqual(self.h.own("private_marker", "not-registered"), "")
		self.assertIs(self.h.tooling("brief_write", "beta"), False)
		self.assertIs(self.h.tooling("brief_write", "alpha"), True)
		with mock.patch.dict(self.h.TOOLING, brief_write=True), mock.patch.dict(self.h.PROJECTS.rows["alpha"], tooling={"brief_write": False}):
			self.assertIs(self.h.tooling("brief_write", "alpha"), False)
		self.assertEqual([self.h.tooling("build_cmd", k) for k in ("home", "alpha", "beta")], ["home-make", "alpha-make", None])
		self.assertEqual(self.h.tooling("build_cmd"), "home-make")

	def test_wrong_values(self):
		"""One line per wrong value names the setting; the default applies and good busy rules stay."""
		good = {"regex": "x"}
		wrong = (("tooling.busy", "x", ()), ("tooling.busy", [good, 3], [good]), ("tooling.busy", [{"regex": "x", "arg": 1.0}], []),
		         ("tooling.busy", [good, {"regex": TOO_LARGE}, {"regex": "x", "exe": TOO_LARGE}], [good]), ("tooling.build_check", [" "], None),
		         ("tooling.install_board_line", "{board.name}", None), ("tooling.install_board_line", "{name}", None), ("tooling.install_board_line", "{board[name]}", None), ("tooling.code_exts", [" ", ".a"], [".a"]),
		         ("protected_files", [" "], None), ("master_only_commands", [" ", "make", TOO_LARGE], ["make"]), ("tooling.brief_write", 2, None),
		         ("tooling.brief_write", 0.5, None), ("tooling.brief_write", 1.0, None), ("copies.test", 3, None), ("copies.test", [""], None), ("copies.test", " ", None),
		         ("copies.ignore", 3, None), ("copies.keep_both", {}, None), ("copies.hardlink_readonly", ["a", 3], ["a"]), ("tooling.busy", {"regex": "x"}, ()), ("tooling.busy", [good, "x"], [good]), ("tooling.busy", [good, {"exe": "java"}], [good]),
		         ("tooling.busy", [{"regex": "("}, good], [good]), ("tooling.busy", [{"regex": "x", "exe": None}], []), ("tooling.busy", [{"regex": 3}], []),
		         ("tooling.busy", [{"regex": "x", "arg": "1"}], []), ("tooling.busy", [{"regex": "x", "arg": True}], []),
		         ("tooling.build_check", "make -q", None), ("tooling.build_check", [""], None), ("tooling.build_check", ["make", 3], None),
		         ("tooling.build_cmd", ["make"], None), ("tooling.build_cmd", " ", None), ("tooling.install_board_line", "{boards}", None),
		         ("tooling.install_board_line", "{}", None), ("tooling.install_board_line", "{", None), ("tooling.install_board_line", 3, None),
		         ("tooling.code_exts", ".java", None), ("tooling.code_exts", [""], None), ("tooling.skip_dirs", "old", ()), ("tooling.skip_dirs", [1], ()),
		         ("tooling.brief_write", "no", None), ("private_marker", 1, ""), ("private_marker", " ", ""), ("messages.brief_fill", {}, None),
		         ("reread_guard.search_dir", [], None), ("tooling.code_exts", [".a", 3, ""], [".a"]), ("pitfalls", "one", None), ("pitfalls", [""], None),
		         ("pitfalls", ["(", 3], ["("]), ("protected_files", {"a": 1}, None), ("protected_files", ["a.md", None], ["a.md"]), ("master_only_commands", "make", None),
		         ("master_only_commands", ["(", "make", 3], ["make"]), ("code_search", "src", None), ("doc_search", ["docs"], None))
		for name, value, default in wrong:
			with self.subTest(name=name, value=value):
				self.settings._WARNED.clear()
				block, _, field = name.rpartition(".")
				entry = {block: {field: value}} if block else {field: value}
				result, lines = self.warned(lambda: self.settings.own(name, "alpha", entry))
				self.assertEqual(result, default)
				self.assertEqual(len(lines), 1, lines)
				self.assertTrue(lines[0].startswith("session-master: projects.alpha.%s: " % name), lines)
				self.assertEqual(self.warned(lambda: self.settings.own("private_marker", "alpha", entry))[1], [], "named twice")

	def test_wrong_rules_are_numbered(self):
		"""Busy rules are named by their place in the list, from 1."""
		_, lines = self.warned(lambda: self.settings.own("tooling.busy", "alpha", {"tooling": {"busy": ["x", {"regex": "x"}, {"regex": "("}]}}))
		self.assertEqual(lines, ['session-master: projects.alpha.tooling.busy: rule 1 has no "regex"; rule 3 has an "regex" that is not a regular expression; skipped'])

	def test_accepted_values(self):
		"""Empty and null values mean "not set" and cost no line."""
		for name, value, result in (("tooling.busy", [], []), ("tooling.busy", [{"regex": "x", "exe": "a", "arg": None}], [{"regex": "x", "exe": "a", "arg": None}]),
		                            ("tooling.busy", [{"regex": "x", "arg": 1}], [{"regex": "x", "arg": 1}]), ("tooling.busy", None, ()),
		                            ("tooling.build_check", [], []), ("tooling.build_check", ["a", ""], ["a", ""]), ("tooling.build_cmd", "", None),
		                            ("tooling.install_board_line", "{board} {job} {{x}}", "{board} {job} {{x}}"), ("tooling.brief_write", False, False),
		                            ("tooling.brief_write", 0, 0), ("tooling.brief_write", 1, 1), ("copies.test", "make -q", "make -q"), ("copies.test", ["make"], ["make"]),
		                            ("copies.ignore", "*.o", ["*.o"]), ("copies.keep_both", [], []),
		                            ("private_marker", "", ""), ("protected_files", [], []), ("master_only_commands", ["^a|b$"], ["^a|b$"]), ("code_search", {}, {})):
			block, _, field = name.rpartition(".")
			entry = {block: {field: value}} if block else {field: value}
			self.assertEqual(self.warned(lambda: self.settings.own(name, "alpha", entry)), (result, []), (name, value))

	def test_names_of_other_places(self):
		"""A machine-wide, unknown or older name in a project's entry is named once, a group that is no group too."""
		entry = {"tooling": {"max_load": 3, "pitfalls": ["x"], "template": "x"}, "messages": "x", "reread_guard": {"threshold": 1},
		         "copies": {"source": "x", "test": "make"}}
		values, lines = self.warned(lambda: self.settings.check("alpha", entry))
		self.assertEqual(set(values), set(self.settings.SETTINGS))
		self.assertEqual([line.removeprefix("session-master: projects.alpha.").split(":")[0] for line in lines],
		                 ["tooling.max_load", "tooling.pitfalls", "tooling.template", "messages", "reread_guard.threshold", "copies.source"])
		self.assertTrue(lines[1].endswith("projects.alpha.pitfalls"), lines)
		self.assertTrue(lines[2].endswith("projects.alpha.brief_template"), lines)
		self.assertIsNone(self.settings.own("tooling.build_cmd", "alpha", {"build_cmd": "outside its group"}))
		self.assertEqual(self.warned(lambda: self.settings.check("alpha", {"tooling": []}))[1], ["session-master: projects.alpha.tooling: expected a group of settings { }; ignored"])

	def test_settings_of_the_home_only(self):
		"""Every setting that exists once is named in a project's entry; the project's own fields are not."""
		single = self.settings.HOME_ONLY
		_, lines = self.warned(lambda: self.settings.check("alpha", dict.fromkeys(single, None)))
		self.assertEqual(lines, ["session-master: projects.alpha.%s: ignored; an added project does not have this setting" % name for name in single])
		self.assertLessEqual({"machine", "gate_dirs", "max_load"}, set(single))
		own = {"folder": "x", "name": "x", "git": "deny", "rules": [], "folders": {}, "write_folders": [], "task_outcomes": True, "docs": "docs", "tools": "tools",
		       "handover": "x", "hard_rules": "x", "hard_rules_areas": "x", "brief_template": "x", "allowed_commands": []}
		self.assertEqual(self.warned(lambda: self.settings.check("alpha", own))[1], [])
		self.settings._WARNED.clear()	# a line is written once per process: the names above are all remembered
		self.assertEqual(self.warned(lambda: self.settings.check("alpha", own))[1], [], "a field the registry reads")
		shipped = set(self.m.P.json5_load(str(KIT.parent / "session-master-config.json")))
		self.assertEqual(shipped - set(single) - {"handover"}, {name.split(".")[0] for name in self.settings.SETTINGS} & shipped, "a setting of the shipped file with no decision")

	def test_wrong_switch_of_the_home(self):
		"""A wrong `brief_write` of the home means its default (true), also for a project that inherits it."""
		for wrong in ("no", 2):
			self.settings._WARNED.clear()
			with mock.patch.dict(self.h.TOOLING, brief_write=wrong):
				self.assertEqual(self.warned(lambda: [self.h.tooling("brief_write", k) for k in ("home", "beta")]),
				                 ([True, True], ["session-master: tooling.brief_write: expected true or false; the default applies"]))
		with mock.patch.dict(self.h.TOOLING, brief_write=None):
			self.assertEqual(self.warned(lambda: self.h.tooling("brief_write")), (None, []), "null: off, as before")

	def test_changed_configuration(self):
		"""Other settings in the file are a change; the same settings, a file that cannot be read and no file are none."""
		path = self.kit / "session-master-config.json"
		old = path.read_text(encoding="utf-8")
		self.addCleanup(path.write_text, old, encoding="utf-8")
		stamp = self.h.config_stamp()
		for text, changed in ((old, False), (old + "\n", False), (json.dumps(dict(self.config, private_marker="X=")), True), ("{", False), ("[1]", False)):
			path.write_text(text, encoding="utf-8")
			self.assertEqual(self.h.config_changed(), changed, text[-30:])
		self.assertNotEqual(self.h.config_stamp(), stamp)
		path.unlink()
		self.assertFalse(self.h.config_changed())
		self.assertEqual(len(self.h.config_stamp()), len(stamp))

	def test_owner_of_a_path(self):
		"""A path in a registered working copy belongs to the project of the copy's source, wherever the copy lies."""
		reg, table = self.h.PROJECTS, self.state / "copies.json"
		self.addCleanup(table.unlink, missing_ok=True)
		self.assertEqual([reg.owner(str(p)) for p in (self.alpha / "x", self.home, self.state)], ["alpha", "home", None])
		rows = {"a": {"path": str(self.state / "a"), "source": str(self.alpha / "src")}, "b": {"path": str(self.home / "copies" / "b"), "source": str(self.beta)},
		        "c": {"path": str(self.state / "c"), "source": None}, "d": {"path": None, "source": str(self.beta)}, "e": "x", "f": {"path": str(self.state / "f"), "source": str(self.root)},
		        "h": {"path": str(self.state / "h"), "source": str(self.home)}}
		write(table, json.dumps(rows))
		places = (self.state / "a" / "x", self.home / "copies" / "b" / "x", self.state / "c", self.state / "f", self.state / "h", self.state / "ab", self.alpha)
		self.assertEqual([reg.owner(str(p)) for p in places], ["alpha", "beta", None, None, "home", None, "alpha"])
		for text in ("{", "[]"):
			write(table, text)
			self.assertEqual(reg.owner(str(self.alpha)), "alpha")

	def test_home_value_checked(self):
		"""A wrong value of the home costs one line too, never an error."""
		with mock.patch.dict(self.h.TOOLING, build_cmd=3, skip_dirs=None), mock.patch.object(self.demos, "BUSY_RULES", [{"exe": "x"}]):
			result, lines = self.warned(lambda: (self.h.tooling("build_cmd"), self.h.tooling("skip_dirs"), self.demos._busy_rules("home")))
		self.assertEqual(result, (None, (), []))
		self.assertEqual([line.split(": ")[1] for line in lines], ["tooling.build_cmd", "tooling.busy"])

	def test_messages(self):
		"""A text of the home is never used for an added project."""
		self.assertEqual([self.h.msg("brief_fill", k) for k in ("home", "alpha", "beta")], ["HOME FILL", "ALPHA FILL", self.h.MESSAGES["brief_fill"]])
		with mock.patch.dict(self.h.CONFIG, messages="x"):
			self.assertEqual(self.h.msg("brief_fill"), self.h.MESSAGES["brief_fill"])

	def test_lists_of_a_registry_row(self):
		"""A wrong entry of a list goes, the good ones stay; without a usable one the row has no such field and its default applies."""
		reg = self.h.PROJECTS
		entry = {"folder": str(self.root / "extra"), "pitfalls": "one", "protected_files": [3], "master_only_commands": ["(", "make"], "tooling": {"build_cmd": "x"}}
		made, lines = self.warned(lambda: type(reg)(str(self.home), str(self.state), {"projects": {"extra": entry}}).rows["extra"])
		self.assertEqual(made, {"folder": importlib.import_module("smk.project.registry").canonical(entry["folder"]), "name": "extra",
		                        "master_only_commands": ["make"], "tooling": {"build_cmd": "x"}})
		self.assertEqual([line.split(": ", 2)[1:] for line in lines], [
			["projects.extra.master_only_commands", "1 of 2 entries skipped: no regular expression"],
			["projects.extra.protected_files", "1 of 1 entries skipped: no text"], ["projects.extra.pitfalls", "expected a list of texts; the default applies"]])
		self.assertEqual(entry["pitfalls"], "one", "the configuration itself stays")
		for field, value in (("rules", "x"), ("allowed_commands", [3]), ("allowed_commands", ["("])):
			with self.subTest(field=field), self.assertRaises((ValueError, re.error)):
				type(reg)(str(self.home), str(self.state), {"projects": {"extra": {"folder": entry["folder"], field: value}}})

	def test_search_settings(self):
		"""The home's folder lists never limit the index of another project; the other settings are shared."""
		reg = self.h.PROJECTS
		configs = {key: reg.search_config(key) for key in ("home", "alpha", "beta")}
		self.assertEqual({k: (c["code_search"], c["doc_search"]) for k, c in configs.items()}, {
			"home": (self.config["code_search"], self.config["doc_search"]), "alpha": ({"roots": ["src"]}, {"globs": ["guide/*.md"]}), "beta": ({}, {})})
		self.assertEqual({c["private_marker"] for c in configs.values()}, {"HOME_OUT="})
		with mock.patch.dict(reg.rows["beta"], code_search="src"):
			result, lines = self.warned(lambda: reg.search_config("beta"))
		self.assertEqual((result["code_search"], [line.split(": ")[1] for line in lines]), ({}, ["projects.beta.code_search"]))
		for folder in (self.alpha, self.beta):
			for rel, text in (("lib/part.py", "def library_part():\n\treturn 1\n"), ("src/main.py", "def source_part():\n\treturn 1\n"), ("guide/a.md", "# Zebra\n\nzebra\n"),
			                  ("docs/b.md", "# Yak\n\nyak\n")):
				write(folder / rel, text)
		for key, code, words in (("alpha", {"source_part": 0, "library_part": 1}, {"zebra": 0, "yak": 1}), ("beta", {"source_part": 0, "library_part": 0}, {"yak": 0})):
			for script, command, names in (("code-search.py", "def", code), ("doc-search.py", "q", words)):
				self.assertEqual(self.run_kit(script, "index", "--project", key)[0], 0)
				for name, expected in names.items():
					status, out, err = self.run_kit(script, command, name, "--project", key)
					self.assertEqual(status, expected, (key, name, out, err))
		copy = self.state / "copies" / "s" / "repo"	# without a selected project the source of the copy decides
		shutil.copytree(self.alpha / "src", copy / "src")
		shutil.copytree(self.alpha / "guide", copy / "guide")
		write(copy / "homesrc" / "h.py", "def home_part():\n\treturn 1\n")
		write(self.state / "copies.json", json.dumps({"s": {"path": str(copy), "source": str(self.alpha)}}))
		self.addCleanup((self.state / "copies.json").unlink)
		with mock.patch.dict(self.env, SESSION_MASTER_SEARCH_COPY=str(copy)):
			for script, command, word, found in (("code-search.py", "def", "source_part", True), ("doc-search.py", "q", "zebra", True), ("code-search.py", "def", "home_part", False)):
				status, out, err = self.run_kit(script, command, word)
				self.assertEqual(status, 0 if found else 1, (word, out, err))
		from smk.search import copy_index
		for selected, value, expected in (("beta", str(copy), "beta"), (None, "", None), (None, str(copy), "alpha")):
			with mock.patch.object(reg, "selected", selected), mock.patch.dict(os.environ, SESSION_MASTER_SEARCH_COPY=value):
				copy_index.select_project(reg)
				self.assertEqual(reg.selected, expected)
				copy_index.select_project(None)

	def test_copies(self):
		"""Working copies use the test, ignore list and merge lists of the project they are made from, not those of the home."""
		copies = self.m._submod("copies")
		home = {"test": "home-test", "ignore": ["gen"], "keep_both": ["*.home"], "hardlink_readonly": ["h"], "dir": "x"}
		own = {"test": ["alpha-test"], "ignore": ["old"], "keep_both": "*.alpha", "hardlink_readonly": ["a"], "dir": "y"}
		for name in ("gen/g.txt", "old/o.txt", "keep.txt"):
			for folder in (self.home / "part", self.alpha / "part", self.beta / "part"):
				write(folder / name, "x")
		with mock.patch.dict(self.h.CONFIG, copies=home), mock.patch.dict(self.h.PROJECTS.rows["alpha"], copies=own), contextlib.redirect_stderr(io.StringIO()):
			expected = {"home": (home, ["keep.txt", "old/o.txt"], ["h"]), "alpha": (dict(own, keep_both=["*.alpha"]), ["gen/g.txt", "keep.txt"], ["a"]), "beta": ({}, ["gen/g.txt", "keep.txt", "old/o.txt"], [])}
			for key, (block, files, linked) in expected.items():
				folder = str(getattr(self, key) / "part")
				block = block if key == "home" else dict({k: v for k, v in block.items() if k != "dir"}, next=True, merge_export=False)
				self.assertEqual(copies._cfg(folder), block, key)
				self.assertEqual(sorted(rel for rel, _ in copies._walk(folder)), files, key)
				self.assertEqual(sorted(rel for rel, _ in copies._walk(str(self.beta / "part"), (), folder)), files, "a copy has the ignore list of its source")
				self.assertEqual(copies._readonly_paths(folder), linked)
				self.assertEqual([bool(copies._keep_both_style(n, folder)) for n in ("a.home", "a.alpha", "CHANGELOG.md")], [key == "home", key == "alpha", key == "beta"], key)
			self.assertEqual((copies._cfg(), copies._cfg(str(self.root))), (home, home))
			for key, command in (("alpha", ["alpha-test"]), ("home", ["home-test"]), ("beta", None)):
				job, ran = "m-" + key, []
				self.text_of(copies.make_copy, job, str(getattr(self, key) / "part"))
				copy = Path(copies.copy_info(job)["path"])
				self.assertEqual(copy, self.home / "x" / job, "the folder of the copies is one setting of the home")
				write(copy / "gen" / "g.txt", "changed")
				write(copy / "old" / "o.txt", "changed")
				write(copy / "keep.txt", "changed")
				names = [c["path"] for c in copies.scan_changes(copies.copy_info(job))]
				self.assertEqual(names, {"alpha": ["gen/g.txt", "keep.txt"], "home": ["keep.txt", "old/o.txt"], "beta": ["gen/g.txt", "keep.txt", "old/o.txt"]}[key])
				with mock.patch.object(self.m, "master_blocks", return_value=None), \
				     mock.patch.object(copies, "_report_tests", side_effect=lambda job, target, argv, *a, **k: ran.append(argv) or (True, "")):
					self.text_of(copies.merge_copies, [job])
				self.assertEqual(ran, [command], key)
			source, seen = self.alpha / "part", []
			with mock.patch.object(copies, "_probe_clone", return_value=False), mock.patch.object(copies, "_readonly_paths", side_effect=lambda folder: seen.append(folder) or []):
				write(source / "log.alpha", "a\n")
				write(self.beta / "part" / "log.alpha", "a\n")
				self.text_of(copies.make_copy, "n-alpha", str(source))
				self.text_of(copies.make_copy, "n-beta", str(self.beta / "part"))
			self.assertEqual(seen, [str(source), str(self.beta / "part")])
			for key, code in (("alpha", 0), ("beta", 1)):
				target, copy = getattr(self, key) / "part", Path(copies.copy_info("n-" + key)["path"])
				write(target / "log.alpha", "a\nours\n")
				write(copy / "log.alpha", "a\ntheirs\n")
				with mock.patch.object(self.m, "master_blocks", return_value=None):
					out = []
					self.assertEqual(copies.merge_copies(["n-" + key], no_test=True, out=out.append), code, out)
			self.assertEqual((source / "log.alpha").read_text(encoding="utf-8"), "a\nours\ntheirs\n")
			(Path(copies.copy_info("n-alpha")["path"]) / "keep.txt").unlink()
			for ignore, deleted in (([], ["keep.txt"]), (["keep.txt"], [])):
				with mock.patch.dict(self.h.PROJECTS.rows["alpha"], copies={"ignore": ignore}):
					self.assertEqual([c["path"] for c in copies.scan_changes(copies.copy_info("n-alpha")) if c["kind"] == "D"], deleted, "a file left out since the copy was made")
			with mock.patch.dict(self.h.PROJECTS.rows["alpha"], copies={"keep_both": []}):
				self.assertEqual(copies._cfg(str(source))["keep_both"], [], "an empty list is a value")

	def test_commands_name_wrong_settings(self):
		"""`projects` keeps its JSON and names every wrong setting; a command that reads one goes on."""
		path = self.kit / "session-master-config.json"
		old = path.read_text(encoding="utf-8")
		self.addCleanup(path.write_text, old, encoding="utf-8")
		bad = json.loads(old)
		bad["projects"]["beta"].update(tooling={"busy": [{"regex": TOO_LARGE}], "max_load": 2}, master_only_commands=[TOO_LARGE])
		path.write_text(json.dumps(bad), encoding="utf-8")
		code, out, err = self.run_kit("master.py", "projects")
		self.assertEqual((code, sorted(json.loads(out))), (0, ["alpha", "beta", "home"]))
		self.assertEqual([line.split(": ")[1] for line in err.splitlines()], ["projects.beta.master_only_commands", "projects.beta.tooling.max_load", "projects.beta.tooling.busy"])
		code, out, err = self.run_kit("master.py", "demo-open", cwd=self.beta)
		self.assertEqual((code, out), (1, "none open\n"))
		self.assertEqual(len(err.splitlines()), 3, err)


class Demos(Base):
	"""Which open programs count as a demo of which project."""

	def test_own_processes_only(self):
		"""The same rule in two projects: each counts the programs of its own folder."""
		a, h, b = (1, RUN, self.alpha), (2, RUN, self.home), (3, RUN, self.beta)
		with self.table(a, h, b):
			self.assertEqual(self.open_pids(key="alpha"), [1])
			self.assertEqual(self.open_pids(key="home"), [2])
			self.assertEqual(self.open_pids(key="beta"), [], "beta has no rule")
			self.assertEqual(self.open_pids(), [1, 2])
		with self.table((4, "run alpha-script", self.alpha), (5, "run alpha-script", self.home)):
			self.assertEqual(self.open_pids(), [4], "a rule of alpha for a program of the home")
			self.assertEqual(self.open_pids(games_only=True), [])

	def test_shared_places(self):
		"""The command line names a project before the working folder does; a program of no project counts where a rule matches."""
		with self.table((1, RUN, self.state), (2, "run %s/x %s" % (self.beta, TOKEN), self.state), (3, RUN, None),
		                (4, RUN, self.root), (5, "run %s/x %s" % (self.alpha, TOKEN), self.state)):
			self.assertEqual(self.open_pids(key="alpha"), [1, 3, 5])
			self.assertEqual(self.open_pids(key="home"), [1, 3])
		with self.table((6, "run %s/x %s/y %s" % (self.beta, self.alpha, TOKEN), self.state)):
			self.assertEqual([self.open_pids(key=k) for k in ("alpha", "home")], [[6], []], "a program that names two projects belongs to both")

	def test_row_with_the_pid_of_the_test(self):
		"""A row of the table counts, whatever process id the test run has."""
		with self.table((os.getpid(), RUN, self.home)):
			self.assertEqual(self.open_pids(), [os.getpid()])

	def test_working_copies(self):
		"""A program in a working copy belongs to the project of the copy's source."""
		copies = {"a": {"path": str(self.state / "copies" / "a"), "source": str(self.alpha)}, "b": {"path": str(self.state / "copies" / "b"), "source": str(self.beta)},
		          "c": {"path": None, "source": str(self.alpha)}, "d": "x", "e": {"path": str(self.state / "copies" / "e"), "source": None},
		          "f": {"path": str(self.state / "copies" / "f"), "source": str(self.alpha / "src")}, "h": {"path": str(self.state / "copies" / "h"), "source": str(self.home)}}
		with mock.patch.object(self.m._submod("copies"), "read_registry", return_value=copies), \
		     self.table((1, RUN, self.state / "copies" / "a"), (2, RUN, self.state / "copies" / "b"), (3, RUN, self.state / "copies" / "h")):
			self.assertEqual((self.open_pids(key="alpha"), self.open_pids(key="home")), ([1], [3]))
			self.assertEqual(self.workdirs.project_folders("alpha"), [self.h.PROJECTS.folder("alpha"), copies["a"]["path"], copies["f"]["path"]])
			self.assertEqual(self.workdirs.project_folders("home"), [self.h.PROJECTS.folder("home"), copies["h"]["path"]])
		with mock.patch.object(self.m._submod("copies"), "read_registry", side_effect=PermissionError("x")):
			self.assertEqual(self.workdirs.project_folders("alpha"), [self.h.PROJECTS.folder("alpha")])

	def test_machine_scope_and_argument(self):
		"""A machine rule counts every program; an argument number outside the command line matches nothing."""
		rules = [{"regex": TOKEN, "scope": "machine"}, {"regex": "^$", "exe": "short", "arg": 9}, {"regex": "^x", "exe": "far", "arg": -9},
		         {"regex": "^last$", "exe": "neg", "arg": -1}, {"regex": "^first$", "exe": "first", "arg": -2}, {"regex": "^$", "exe": "past", "arg": 2}]
		with mock.patch.dict(self.h.PROJECTS.rows["beta"], tooling={"busy": rules}), \
		     self.table((1, RUN, self.alpha), (2, "short x", self.beta), (3, "neg a last", self.beta), (4, "far x", self.beta),
		                (5, "first x", self.beta), (6, "past x", self.beta)):
			self.assertEqual(self.open_pids(key="beta"), [1, 2, 3, 5, 6], "outside the command line the text is empty")
		with mock.patch.dict(self.h.PROJECTS.rows["beta"], tooling={"busy": [{"regex": TOKEN, "scope": "project"}]}), self.table((1, RUN, self.alpha), (2, RUN, self.beta)):
			self.assertEqual(self.open_pids(key="beta"), [2], "only the scope machine counts the programs of others")
		with mock.patch.dict(self.h.PROJECTS.rows["beta"], tooling={"busy": [{"regex": "^short"}, {"regex": "x$", "game": False}]}), self.table((1, "short y", self.beta), (2, "run x", self.beta)):
			self.assertEqual((self.open_pids(key="beta"), self.open_pids(key="beta", games_only=True)), ([2], []), "the text is that of the arguments; false is no game")

	def test_project_of_the_command(self):
		"""The variable decides, then the working folder or working copy; at the home and outside every project all count."""
		reg, table = self.h.PROJECTS, self.state / "copies.json"
		self.addCleanup(table.unlink)
		write(table, json.dumps({"a": {"path": str(self.state / "a"), "source": str(self.alpha)}, "h": {"path": str(self.state / "h"), "source": str(self.home)}}))
		for selected, cwd, expected in ((None, self.state / "a", "alpha"), (None, self.state / "h", None), ("beta", self.state / "a", "beta"), (None, self.home, None), (None, self.state, None), (None, self.alpha, "alpha"), ("beta", self.alpha, "beta"), ("home", self.home, "home")):
			with mock.patch.object(reg, "selected", selected), mock.patch.object(os, "getcwd", return_value=str(cwd)):
				self.assertEqual(self.demos.demo_project(), expected, (selected, cwd))

	def test_demo_open_command(self):
		"""`demo-open` with a real program that runs in alpha."""
		child = subprocess.Popen([sys.executable, "-c", "import time; print('up', flush=True); time.sleep(60)", TOKEN], cwd=str(self.alpha), stdout=subprocess.PIPE)
		self.addCleanup(lambda: (child.kill(), child.wait(), child.stdout.close()))
		child.stdout.readline()
		unreadable = not self.demos.PC.process_cwds([child.pid])	# no working folder of other programs here (Windows): it counts everywhere
		copy = self.state / "copies" / "o" / "repo"
		copy.mkdir(parents=True)
		write(self.state / "copies.json", json.dumps({"o": {"path": str(copy), "source": str(self.beta)}}))
		self.addCleanup((self.state / "copies.json").unlink)
		for cwd, key, found in ((self.alpha, None, True), (self.beta, None, False), (copy, None, False), (self.home, "home", unreadable), (self.home, None, True), (self.root, None, True)):
			code, out, _ = self.run_kit("master.py", "demo-open", cwd=cwd, key=key)
			self.assertEqual((code, out.startswith("open: ")), (0, True) if found else (1, False), (cwd, key, out))

	def queue(self):
		"""The after-demo queue as stored."""
		return json.loads(Path(self.demos.AFTER_Q).read_text(encoding="utf-8"))

	def add(self, cmd, cwd, selected=None, **kwargs):
		"""Queue CMD from CWD with the project SELECTED and a running watcher; return what is printed."""
		with mock.patch.object(self.demos, "_watcher_running", return_value=True), mock.patch.object(self.h.PROJECTS, "selected", selected), \
		     mock.patch.object(os, "getcwd", return_value=str(cwd)):
			return self.text_of(self.demos.after_demo_add, cmd, **kwargs)

	def test_queue(self):
		"""A queued command waits for the demos of its project only, one from the home for all, one of the selected home for its own."""
		d, ran, polls = self.demos, [], []
		self.addCleanup(Path(d.AFTER_Q).unlink, missing_ok=True)
		with self.table((1, RUN, self.alpha)):
			texts = [self.add("cmd-%s-%s" % (selected, cwd.name), cwd, selected) for selected, cwd in (
				(None, self.beta), (None, self.home), ("alpha", self.home), ("home", self.home))]
			for number, (text, now) in enumerate(zip(texts, ("none open now: starts at once)", "a demo is open now)", "a demo is open now)", "none open now)"))):
				self.assertIn("runs when no demo is open (" + now + (" and the %d command(s) before it are done" % number if number else "") + ";", text)
			self.assertEqual([e.get("project_id") for e in self.queue()], ["beta", None, "alpha", "home"])
			listed = self.text_of(d.after_demo_list)
			for line in ("; demo open now: YES", "waits for no demo open in beta: cmd-None-beta", "waits for no demo open: cmd-None-home", "waits for no demo open in alpha: cmd-alpha-home"):
				self.assertIn(line, listed)
			for key, line in (("beta", "; demo open now in beta: no\n"), ("alpha", "; demo open now in alpha: YES [(1, ")):
				with mock.patch.object(self.h.PROJECTS, "selected", key):
					self.assertIn(line, self.text_of(d.after_demo_list))

		def table():
			"""Alpha's demo is open for the first five polls before each command."""
			polls.append(len(ran))
			return [{"pid": 1, "ppid": 1, "start": "x", "cmd": "run %s/%s" % (self.alpha, TOKEN)}] if polls.count(len(ran)) <= 5 else []
		wfd = open(d.AFTER_WATCH_LOCK, "a+")
		self.addCleanup(wfd.close)
		with mock.patch.object(d.processes, "proc_rows", side_effect=table), mock.patch.dict(os.environ, SESSION_MASTER_PROJECT_ID="alpha"), \
		     mock.patch.object(d.processes, "run_shell", side_effect=lambda cmd, *a, env, **k: ran.append((cmd, env.get("SESSION_MASTER_PROJECT_ID"), env["HOME"])) or 0):
			self.assertIsNone(d._watch_queue(wfd, lambda: None, 0, 5))
		user = self.env["HOME"]
		self.assertEqual(ran, [("cmd-None-beta", "beta", user), ("cmd-None-home", None, user), ("cmd-alpha-home", "alpha", user), ("cmd-home-home", "home", user)])
		self.assertEqual([polls.count(n) for n in range(4)], [2, 7, 7, 2], "polls before each command")
		self.assertEqual(self.queue(), [])

	def test_queued_command_runs_without_secrets(self):
		"""A queued command gets no secrets but those its project lists."""
		d, ran = self.demos, []
		self.addCleanup(Path(d.AFTER_Q).unlink, missing_ok=True)
		self.add("cmd", self.alpha)
		with open(d.AFTER_WATCH_LOCK, "a+") as wfd, self.table(), mock.patch.dict(os.environ, ZZ_CI_TOKEN="v", ZZ_NEEDED_KEY="v"), \
		     mock.patch.dict(self.h.PROJECTS.rows["alpha"], agent_env=["ZZ_NEEDED_KEY"]), \
		     mock.patch.object(d.processes, "run_shell", side_effect=lambda cmd, *a, env, **k: ran.append(sorted(n for n in env if n.startswith("ZZ_"))) or 0):
			d._watch_queue(wfd, lambda: None, 0, 5)
		self.assertEqual(ran, [["ZZ_NEEDED_KEY"]])

	def test_command_with_a_process(self):
		"""A command that waits for a process id names that, also when it was queued in a project."""
		self.addCleanup(Path(self.demos.AFTER_Q).unlink, missing_ok=True)
		with self.table():
			self.assertIn("runs when pid %d ends;" % os.getpid(), self.add("x", self.alpha, pid=os.getpid()))
			self.assertIn("runs when pid %d ends and the 1 command(s) before it are done;" % os.getpid(), self.add("y", self.alpha, pid=os.getpid()))
			self.assertIn("waits for pid %d: x" % os.getpid(), self.text_of(self.demos.after_demo_list))

	def test_unknown_project(self):
		"""A command of a project that is not registered waits, whatever is open, and the list and the log say why."""
		d, sleeps = self.demos, []

		def sleep(_):
			"""End the watcher after a few polls."""
			sleeps.append(1)
			if len(sleeps) == 5:
				d.locking.write_json(d.AFTER_Q, [])
		for entry in ({"pid": None}, {"pid": 1, "lstart": "gone"}):
			sleeps.clear()
			Path(d.AFTER_LOG).unlink(missing_ok=True)
			write(Path(d.AFTER_Q), json.dumps([dict(entry, id=7, cmd="c", cwd="x", added="t", project_id="gone", **{"from": "m"})]))
			with self.table(), open(d.AFTER_WATCH_LOCK, "a+") as wfd, mock.patch.object(d.time, "sleep", side_effect=sleep), mock.patch.object(d.processes, "run_shell") as run:
				self.assertIn("#7 (added t, from m) waits for project gone, which is not registered: c", self.text_of(d.after_demo_list))
				d._watch_queue(wfd, lambda: None, 0, 5)
			run.assert_not_called()
			self.assertEqual(len(sleeps), 5)
			self.assertEqual(Path(d.AFTER_LOG).read_text(encoding="utf-8").count("#7 waits: project gone is not registered"), 1)

	def test_watcher_reads_changed_settings(self):
		"""When the configuration changed, the watcher starts nothing itself: it gives up its lock and a new watcher without the project variable goes on."""
		d, path = self.demos, self.kit / "session-master-config.json"
		old = path.read_text(encoding="utf-8")
		self.addCleanup(path.write_text, old, encoding="utf-8")
		self.addCleanup(Path(d.AFTER_Q).unlink, missing_ok=True)
		entry = {"id": 1, "cmd": "c", "cwd": "x", "pid": None, "added": "t", "from": "me", "project_id": "beta"}
		write(Path(d.AFTER_Q), json.dumps([entry]))
		polls, spawned = [], []

		def table():
			"""Nothing is open for the rules that the watcher knows; the settings change after its first poll."""
			polls.append(1)
			path.write_text(json.dumps(dict(self.config, private_marker="NEW=")), encoding="utf-8")
			return []

		def spawn(argv, log, env):
			"""Note the start of the new watcher and whether the lock was free."""
			spawned.append((argv[-1], env.get("SESSION_MASTER_PROJECT_ID"), env["HOME"], d._watcher_running()))
			return 0
		with mock.patch.object(d.processes, "proc_rows", side_effect=table), mock.patch.object(d.processes, "spawn_detached", side_effect=spawn), \
		     mock.patch.object(d.PC, "pid_alive", return_value=False), mock.patch.object(d.processes, "run_shell") as run, \
		     mock.patch.dict(os.environ, SESSION_MASTER_PROJECT_ID="alpha", AFTER_DEMO_POLL="0"):
			d.after_demo_watch()
			run.assert_not_called()
			self.assertEqual((len(polls), spawned, self.queue()), (1, [("after-demo-watch", None, self.env["HOME"], False)], [entry]))
			self.assertIn("configuration changed, a new watcher goes on", Path(d.AFTER_LOG).read_text(encoding="utf-8"))
			spawned.clear()
			write(Path(d.AFTER_Q), "[]")
			d.after_demo_watch()
			self.assertEqual(spawned, [], "nothing is queued")

	def test_environment_reaches_the_programs(self):
		"""The start functions hand the environment on; without one the caller's applies."""
		script = "import os, sys; sys.stdout.write(str(os.environ.get('SMK_PROBE')))"
		with mock.patch.dict(os.environ, SMK_PROBE="old"):
			for env, seen in ((None, "old"), (dict(os.environ, SMK_PROBE="new"), "new")):
				for limit in (None, 30):
					with open(self.state / "env.txt", "w+") as out:
						self.demos.PC.run_shell('"%s" -c "%s"' % (Path(sys.executable).as_posix(), script), str(self.root), out, timeout=limit, env=env)
						out.seek(0)
						self.assertEqual(out.read(), seen)
				with mock.patch.object(self.demos.PC.subprocess, "run", return_value=types.SimpleNamespace(stdout=b"5\n")) as run:
					self.assertEqual(self.demos.PC.spawn_detached(["x"], str(self.state / "env.log"), env), 5)
				self.assertTrue(run.call_args.kwargs["env"] == env, "another environment")

	def test_test_variable(self):
		"""The rules of the test variable replace those of every project; each project counts its own programs."""
		with mock.patch.dict(os.environ, AFTER_DEMO_BUSY="[]"), mock.patch.object(self.demos, "BUSY_RULES", []), self.table((1, RUN, self.alpha)):
			self.assertEqual(self.open_pids(), [])
		with mock.patch.dict(os.environ, AFTER_DEMO_BUSY="[x]"), mock.patch.object(self.demos, "BUSY_RULES", [{"regex": "test-rule"}]), \
		     self.table((1, "run test-rule", self.alpha), (2, "run test-rule", self.beta), (3, "run test-rule", self.home), (4, RUN, self.alpha)):
			self.assertEqual([self.open_pids(key=k) for k in (None, "alpha", "beta", "home")], [[1, 2, 3], [1], [2], [3]])


SECRETS = "import os; print(sorted(n for n in os.environ if n.startswith('ZZ_'))); raise SystemExit(1)"


class Builds(Base):
	"""Build hints, code agents and recently changed files."""

	def agent(self, name, key, text):
		"""A running agent of project KEY whose status file holds TEXT."""
		status = "docs/agent-status/%s.md" % name
		write(self.home / status, text + "\n")
		self.addCleanup((self.home / status).unlink, missing_ok=True)
		return {"kind": "agent", "agent": name, "status": status, **({"project_id": key} if key else {})}

	@contextlib.contextmanager
	def agents(self, *rows):
		"""Registry of the test; every agent of it is running. Their status files go at the end."""
		with mock.patch.object(self.running, "read_procs", return_value=list(rows)), mock.patch.object(self.hints.registry, "agent_state", return_value="RUNNING"):
			yield
		for row in rows:
			(self.home / row["status"]).unlink()

	def test_check_of_the_project(self):
		"""The check runs in the folder and with the variable of its project; the hint names that project's build command."""
		home = "BUILD STALE and no code agent RUNNING -> compile the main build now (home-make) | HOME stale in home for home\n"
		alpha = "[alpha] BUILD STALE and no code agent RUNNING -> compile the main build now (alpha-make) | ALPHA stale in alpha for alpha\n"
		with self.agents():
			for key, text in (("home", home), ("alpha", alpha), ("beta", ""), ("gone", ""), (None, home + alpha)):
				self.assertEqual(self.text_of(self.hints.build_hint, key), text, key)
			with mock.patch.dict(os.environ, SESSION_MASTER_PROJECT_ID="beta"):
				self.assertEqual(self.text_of(self.hints.build_hint, "alpha"), alpha)
			with mock.patch.dict(self.h.PROJECTS.rows["alpha"], tooling={"build_check": ["no-such-program-here"]}):
				self.assertIn("[alpha] build: check failed to run", self.text_of(self.hints.build_hint, "alpha"))
			with mock.patch.dict(self.h.PROJECTS.rows["alpha"], tooling={"build_check": [], "build_cmd": "x"}):
				self.assertEqual(self.text_of(self.hints.build_hint, "alpha"), "", "an empty list switches the check off")
			with mock.patch.dict(self.h.PROJECTS.rows["alpha"], tooling={"build_check": self.config["projects"]["alpha"]["tooling"]["build_check"]}):
				self.assertIn("build now (your build) | ALPHA", self.text_of(self.hints.build_hint, "alpha"))
			with mock.patch.dict(os.environ, MASTER_NO_BUILD_CHECK="1"):
				self.assertEqual(self.text_of(self.hints.build_hint), "")

	def test_check_runs_without_secrets(self):
		"""The build check of a project gets no secrets but those the project lists."""
		with mock.patch.dict(os.environ, ZZ_CI_TOKEN="v", ZZ_NEEDED_KEY="v"), \
		     mock.patch.dict(self.h.PROJECTS.rows["alpha"], tooling={"build_check": [sys.executable, "-c", SECRETS]}, agent_env=["ZZ_NEEDED_KEY"]):
			self.assertIn("['ZZ_NEEDED_KEY']", self.text_of(self.hints.build_hint, "alpha"))

	def test_code_agents(self):
		"""An agent is a code agent by the source types of its own project."""
		rows = (self.agent("a-code", "alpha", "x.alphasrc y.homesrc"), self.agent("a-docs", "alpha", "x.homesrc y.py"), self.agent("b-code", "beta", "x.py y.homesrc"),
		        self.agent("h-code", None, "x.homesrc y.alphasrc"), self.agent("h-docs", "home", "x.py"))
		with self.agents(*rows):
			self.assertEqual(self.hints.code_agents(), [("a-code", "code", ["x.alphasrc"]), ("b-code", "code", ["x.py"]), ("h-code", "code", ["x.homesrc"])])
			self.assertEqual([a for a, _, _ in self.hints.code_agents(key="home")], ["h-code"])
			self.assertEqual(self.hints.code_agents(["src/x.py"], "beta"), [("b-code", "touch", ["x.py"])])
			self.assertEqual(self.hints.code_agents(["src/x.py"], "alpha"), [("a-code", "code", ["x.alphasrc"])])

	def test_running_agent_of_another_project(self):
		"""Only a code agent of the same project holds the check back."""
		with self.agents(self.agent("b-code", "beta", "x.py"), self.agent("h-code", "home", "x.homesrc")):
			self.assertIn("[alpha] BUILD STALE", self.text_of(self.hints.build_hint, "alpha"))
			self.assertIn("build: not checked, code agent(s) still RUNNING: h-code", self.text_of(self.hints.build_hint, "home"))
		with self.agents(self.agent("a-code", "alpha", "x.alphasrc")):
			self.assertIn("[alpha] build: not checked, code agent(s) still RUNNING: a-code", self.text_of(self.hints.build_hint, "alpha"))
			self.assertIn("BUILD STALE", self.text_of(self.hints.build_hint, "home"))

	def test_unregistered_files(self):
		"""An unregistered status file at the home can be of any project, one in an added project only of that one."""
		for path, held in ((self.home / "docs/agent-status/u1.md", ["home", "alpha"]), (self.beta / "docs/u2.md", []), (self.root / "elsewhere/u4.md", ["home", "alpha"]), (self.alpha / "docs/u3.md", ["alpha"])):
			with self.agents(), mock.patch.object(self.hints.status_files, "unregistered_status_files", return_value=[(str(path), 0, False, "UNREGISTERED")]):
				texts = {k: self.text_of(self.hints.build_hint, k) for k in ("home", "alpha")}
				self.assertEqual([k for k in texts if "UNREGISTERED" in texts[k]], held, path)
		with self.agents(), mock.patch.object(self.hints.status_files, "unregistered_status_files", return_value=[(str(self.home / "docs/agent-status/u1.md"), 0, True, "UNREGISTERED")]):
			self.assertIn("BUILD STALE", self.text_of(self.hints.build_hint, "home"), "an old file holds nothing back")
		self.assertTrue(texts["alpha"].startswith("[alpha] build: not checked, UNREGISTERED agent status file(s) updated in the last hour: u3 "), texts)

	def test_finished_agent_and_claim(self):
		"""The end of an agent runs the check of its project only, `claim` those of all."""
		for key, starts in (("alpha", ["[alpha] BUILD STALE"]), ("beta", []), ("home", ["BUILD STALE"]), (None, ["BUILD STALE"])):
			row = self.agent("done-%s" % key, key, "notes only")
			with self.agents(row):
				text = self.text_of(self.results._done_finish, types.SimpleNamespace(handoff=True, name=row["agent"], reg=[row], stats=False))
			lines = [line for line in text.splitlines() if "BUILD STALE" in line]
			self.assertEqual([line.split(" and no")[0] for line in lines], starts, (key, text))
		with self.agents():
			self.assertIn(self.text_of(self.hints.build_hint), self.text_of(self.claim.lessons_claim_lines))
			for selected, cwd, starts in ((None, self.home, ["BUILD STALE"]), (None, self.root, ["BUILD STALE"]), (None, self.alpha, ["[alpha] BUILD STALE"]), (None, self.beta, []),
			                              ("alpha", self.home, ["[alpha] BUILD STALE"]), ("home", self.alpha, ["BUILD STALE"])):
				with mock.patch.object(self.h.PROJECTS, "selected", selected), mock.patch.object(os, "getcwd", return_value=str(cwd)):
					text = self.text_of(self.results._done_finish, types.SimpleNamespace(handoff=True, name="unknown", reg=[], stats=False))
				self.assertEqual([line.split(" and no")[0] for line in text.splitlines() if "BUILD STALE" in line], starts, (selected, cwd))

	def test_build_stale_script(self):
		"""The names of newer files are matched with agents of the project the script runs in."""
		for repo in (self.alpha, self.beta):
			name = "in-" + repo.name
			write(repo / "src" / "Engine.java", "x")
			write(repo / "out" / ".build-stamp", "")
			os.utime(repo / "out" / ".build-stamp", (1, 1))
			status = "docs/agent-status/%s.md" % name
			for folder in (self.home, repo):	# the status folder of the home or of the project
				write(folder / status, "editing Engine.java\n")
				self.addCleanup((folder / status).unlink)
			code, out, err = self.run_kit("master.py", "agent-add", "--project", repo.name, "--from", "x", name, "work", "--status", status)
			self.assertEqual(code, 0, out + err)
		_, out, _ = self.run_kit("build-stale.py", "--src", "src", "--out", "out", cwd=self.alpha)
		self.assertIn("agent in-alpha", out)
		self.assertNotIn("in-beta", out)
		(self.state / "procs.json").unlink()

	def test_recent_files(self):
		"""Files of an agent are looked up in the folder of its project, whose own left-out names apply; those of the home stay out of it."""
		self.assertEqual(self.status_files.handover.skip_dirs(), ("backup",))
		text = "backup/one.txt old/two.txt src/three.txt"
		for folder in (self.home, self.alpha, self.beta):
			for rel in text.split() + ["src/only-%s.txt" % folder.name, "tools/files-job/%s.py" % folder.name]:
				write(folder / rel, "x")
		text += " src/only-home.txt src/only-alpha.txt src/only-beta.txt"
		for key, folder, named in ((None, self.home, ["old/two.txt"]), ("home", self.home, ["old/two.txt"]), ("gone", self.home, ["old/two.txt"]),
		                           ("alpha", self.alpha, ["backup/one.txt"]), ("beta", self.beta, ["backup/one.txt", "old/two.txt"])):
			files = {folder / rel for rel in named + ["src/three.txt", "src/only-%s.txt" % folder.name, "tools/files-job/%s.py" % folder.name]}
			entry = self.agent("files-job", key, text)
			self.assertEqual({Path(os.path.normpath(self.home / p)) for _, p in self.status_files.recent_files(entry, 20)}, files, key)


class Hooks(Base):
	"""The guard, the brief hook and the read nudges."""

	def guard(self, command, cwd, key=None):
		"""The built-in refusal of a shell command, or None."""
		_, data = self.m.P.normalize_hook_payload({"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": str(cwd), "agent_id": "a", "tool_input": {"command": command}})
		with mock.patch.object(self.h.PROJECTS, "selected", key):
			return self.before_tool._hook_builtin_reason(data)

	def test_master_only(self):
		"""Each project has its own commands, its own marker and its own text."""
		h, a, b = self.home, self.alpha, self.beta
		for command, cwd, expected in (
			("alpha-build", a, "ALPHA ONLY ALPHA_OUT="), ("ALPHA_OUT=x alpha-build", a, None), ("HOME_OUT=x alpha-build", a, "ALPHA ONLY"),
			("export ALPHA_OUT=x; alpha-build", a, None), ("cd %s && alpha-build" % a, h, "ALPHA ONLY"), ("%s/alpha-build" % a, h, "ALPHA ONLY"),
			("alpha-build", h, None), ("alpha-build", b, None),
			("home-build", h, "HOME ONLY MASTER"), ("HOME_OUT=x home-build", h, None), ("ALPHA_OUT=x home-build", h, "HOME ONLY"),
			("home-build", a, None), ("home-build", b, None), ("home-build", self.root, "HOME ONLY"), ("%s/home-build" % h, a, "HOME ONLY"),
			("cd %s && home-build" % a, h, None), ("cd %s && home-build" % h, a, "HOME ONLY"), ("ls; cd %s; home-build" % b, h, None),
			("home-build; cd %s; ls" % b, h, "HOME ONLY"), ("ls %s/ho;ls;me-build %s/x" % (h, h), a, None), ("cd out && make", h, "HOME ONLY")):
			reason = self.guard(command, cwd)
			self.assertEqual(expected is None, reason is None, (command, cwd, reason))
			self.assertIn(expected or "", reason or "", (command, cwd))
		for folder, command, text in ((h, "home-build", "HOME ONLY MASTER"), (a, "alpha-build", "ALPHA ONLY ALPHA_OUT=")):
			self.assertEqual(self.guard(command, folder), "BLOCKED (agent): " + text, "an own text has no added hint")
		self.assertIsNone(self.guard("alpha-build", h, key="alpha"), "the folder decides before the project of the agent")
		for command, denied in (("echo x > docs/guides/a.txt; home-build", False), ("echo x > docs/guides/a.txt; alpha-build", True), ("rm docs/guides/a.txt && home-build", False)):
			self.assertEqual(bool(self.guard(command, a, key="alpha")), denied, command)
		for command, key, expected in (("alpha-build", "alpha", "ALPHA ONLY"), ("ALPHA_OUT=x alpha-build", "alpha", ""), ("home-build", "alpha", ""), ("alpha-build", "beta", ""),
		                               ("home-build", "home", "HOME ONLY"), ("alpha-build", None, ""), ("git commit -m x", "alpha", "")):
			reason = self.guard(command, self.root, key=key) or ""	# a working copy or work folder: the agent's project decides
			self.assertEqual((expected in reason, bool(reason)), (True, bool(expected)), (command, key, reason))

	def test_master_only_of_two_projects(self):
		"""Each statement counts for the projects that it concerns; separators, the first refusal and its text stay."""
		h, a, b = self.home, self.alpha, self.beta
		with mock.patch.dict(self.h.PROJECTS.rows["beta"], master_only_commands=["beta-build"]):
			for command, cwd, expected in (
				("cd %s\nhome-build" % a, h, None), ("home-build | cat %s/x" % h, a, None), ("cd %s && alpha-build; cat %s/x" % (b, a), a, None),
				("ls; cd %s; alpha-build" % b, a, None), ("beta-build %s/x" % b, a, "master-only"), ("home-build %s/x" % b, a, None),
				("cd %s; export HOME_OUT=x; cd %s; home-build" % (a, h), h, None),
				("alpha-build; home-build %s/x" % h, a, "ALPHA ONLY"), ("alpha-build; home-build", a, "ALPHA ONLY"),
				("echo x > docs/open-tasks.md; home-build %s/x" % h, a, "protected files"), ("ls; home-build %s/x" % h, a, "HOME ONLY")):
				reason = self.guard(command, cwd)
				self.assertEqual((expected is None, expected or ""), (reason is None, expected if expected and expected in (reason or "") else ""), (command, cwd, reason))

	def test_pattern_over_separators(self):
		"""A pattern of the home that spans statements holds beside statements of an added project."""
		h, a = self.home, self.alpha
		(h / "out").mkdir(exist_ok=True)
		for pattern, command, cwd in ((r"curl .*\| *sh", "curl x | sh; cd %s; ls" % a, h), (r"curl .*\| *sh", "ls %s; curl x | sh" % a, self.root),
		                              (r"cd \S*out && make", "ls %s; cd %s/out && make" % (a, h), self.root), (r"(^|&&|;|\|)\s*deploy\b", "ls %s; echo x; deploy" % a, self.root)):
			with mock.patch.object(self.before_tool.guarded, "MAIN_CACHE_TOOLS", re.compile(pattern)):
				self.assertIn("HOME ONLY", self.guard(command, cwd) or "", (pattern, command))
		self.assertEqual(self.before_tool._without("a && b;c|d\ne||f", [1, 3]), "a &&;c|\ne||f")
		self.assertEqual(self.before_tool._without("a;b", [0, 1]), ";")

	def test_unclear_folder(self):
		"""The patterns of the home are left out only where the folder of a statement is certain: a command that may run at the home stays refused."""
		h, a = self.home, self.alpha
		(a / "sub").mkdir(exist_ok=True)
		(a / "-").mkdir(exist_ok=True)	# `cd -` goes back also where a folder has this name
		tool = "home-build"
		for command, cwd in (
			("cd %s; ls; cd -; " % a, h), ("cd %s; ls; cd $OLDPWD; " % a, h), ("H=%s; cd %s; ls; cd $H; " % (h, a), h), ("$HOME/../home/", a),
			("bash -c 'cd %s && home-build'; " % h, a), ("bash -c \"cd %s; home-build --x\"; " % h, a), ("(cd %s && home-build); " % h, a), ("( cd %s && home-build ); " % h, a),
			("pushd %s && " % h, a), ("cd $SESSION_MASTER_PROJECT_DIR && ", a), ("pushd %s; popd; " % a, h), ("eval go; ", a), ("source go; ", a), (". ./go; ", a),
			("`cat go`; ", a), ("{ cd ..; }; ", a), ("cat <<E\ncd %s\nE\n" % a, h), ("ls # x; cd %s\n" % a, h), ("X=1 cd %s; " % a, h), ("cd; ", a), ("cd %s >/dev/null; " % a, h),
			("cd %s/missing; " % a, h), ("ls &cd %s; " % h, a), ("function f {\ncd %s\n}\n" % a, h), ("test -d x && cd %s; " % a, h), ("test -d x &&\ncd %s\n" % a, h), ("ls || cd %s; " % a, h),
			("ls | cd %s; " % a, h), ("cd %s | ls; " % a, h), ("test -d x && cd %s || " % a, h), ("if false; then\ncd %s\nfi\n" % a, h), ("for x in y; do\ncd %s\ndone\n" % a, h),
			("echo 'a; cd %s; b'; " % a, h), ("sh go; ", a), ("bash go; ", a), ("popd; ", a), ("nohup /bin/sh go; ", a), ("ls ?; ", a), ("ls *; ", a), ("ls [a]; ", a), ("cd -P %s; " % a, h),
			("make -C%s x; " % h, a), ("make -C../home x; ", a), ("make -C.. x; ", a), ("P=x:%s; " % h, a), ("P=x:../home; ", a), ("cd %s && cd missing; " % a, h)):
			self.assertIn("HOME ONLY", self.guard(command + tool, cwd) or "", (command, cwd))
		for command, cwd in (("cd %s && ls; " % a, h), ("ls && cd %s && " % a, h), ("make x 2>&1; ", a), ("make x &>/dev/null; ", a), ("cd %s\n\n" % a, h), ("cd sub; cd ..; ", a), ("cd %s; ls | cat; " % a, h),
		                     ("cd sub && ls && ", a), ("ls -l --out=x -I src; ", a), ("cd ~/../alpha; ", h)):
			self.assertIsNone(self.guard(command + tool, cwd), (command, cwd))

	@unittest.skipIf(os.name == "nt", "links need rights")
	def test_folder_behind_a_link(self):
		"""The shell goes back from a link to the folder that holds it, the disk to that of its target."""
		link = self.home / "link"
		(self.alpha / "deep").mkdir(exist_ok=True)
		link.symlink_to(self.alpha / "deep")
		self.addCleanup(link.unlink)
		self.assertIn("HOME ONLY", self.guard("cd %s; cd ..; home-build" % link, self.home) or "")
		self.assertIsNone(self.guard("cd %s; home-build" % link, self.home))

	def test_text_without_own_message(self):
		"""Without a text of its own a project gets the kit's, with its own marker."""
		row = self.h.PROJECTS.rows["beta"]
		with mock.patch.dict(self.h.CONFIG, messages={}):
			self.assertEqual(self.guard("home-build", self.home), "BLOCKED (agent): this command is master-only (allowed with HOME_OUT= = your own build folder)")
		with mock.patch.dict(row, master_only_commands=["beta-build"]):
			self.assertEqual(self.guard("beta-build", self.beta), "BLOCKED (agent): this command is master-only")
			with mock.patch.dict(row, private_marker="B="):
				self.assertEqual(self.guard("beta-build", self.beta), "BLOCKED (agent): this command is master-only (allowed with B= = your own build folder)")

	def test_protected_files(self):
		"""A project without a list has the default one, not that of the home; its text is its own."""
		plan, notes = "echo x > docs/plan.md", "echo x > docs/open-tasks.md"
		for command, cwd, denied in ((plan, self.home, True), (plan, self.beta, False), (notes, self.beta, True)):
			reason = self.guard(command, cwd)
			self.assertEqual(bool(reason), denied, (command, cwd, reason))
		for name in ("handover.md", "open-questions.md", "open-tasks.md", "ledger.jsonl"):
			self.assertIsNotNone(self.guard("echo x > docs/" + name, self.beta), name)
		with mock.patch.dict(self.h.CONFIG, messages={"blocked_protected": "HOME {file}"}):
			self.assertEqual(self.guard(plan, self.home), "BLOCKED (agent): HOME %s" % (self.home / "docs/plan.md").as_posix())
		with mock.patch.dict(self.h.CONFIG, messages={"blocked_protected": "HOME TEXT"}):
			self.assertEqual(self.guard(notes, self.beta), "BLOCKED (agent): protected files are written only by the master session")
			with mock.patch.dict(self.h.PROJECTS.rows["beta"], messages={"blocked_protected": "BETA {file}"}):
				for command in (notes, "rm docs/open-tasks.md docs/open-questions.md", "cp a.md docs/guides/b.md && rm docs/guides/x.md docs/open-tasks.md"):
					self.assertEqual(self.guard(command, self.beta), "BLOCKED (agent): BETA %s" % (self.beta / "docs/open-tasks.md").as_posix())

	def configure(self, change):
		"""Apply CHANGE to the configuration file for the rest of the test."""
		path = self.kit / "session-master-config.json"
		old = path.read_text(encoding="utf-8")
		self.addCleanup(path.write_text, old, encoding="utf-8")
		new = json.loads(old)
		change(new)
		path.write_text(json.dumps(new), encoding="utf-8")

	def refusal(self, prompt):
		"""What the brief hook says to an agent start with PROMPT."""
		payload = {"hook_event_name": "PreToolUse", "tool_name": "Agent", "cwd": str(self.home), "tool_input": {"description": "x", "prompt": prompt}}
		_, out, err = self.run_kit("agent-brief-hook.py", stdin=json.dumps(payload))
		return out + err

	def test_brief_refusal(self):
		"""A brief without rules is sent to the rules and the template of the agent's project."""
		rows = [{"kind": "agent", "agent": "job-" + key, "project_id": key, "status": "docs/agent-status/job-%s.md" % key} for key in ("home", "alpha", "beta")]
		write(self.state / "procs.json", json.dumps(rows))
		self.addCleanup((self.state / "procs.json").unlink)
		alpha, beta = (json.dumps(str(p))[1:-1] for p in (self.alpha / "tools/brief.md", self.kit / "templates" / "brief-template.md"))
		for job, template in (("job-alpha", alpha), ("job-beta", beta), ("job-home", "tools/home-brief.md"), ("unknown", "tools/home-brief.md")):
			text = self.refusal("Status file: docs/agent-status/%s.md" % job)
			self.assertIn("(template: %s;" % template, text, job)
			self.assertIn("Read %s first" % (json.dumps(str(self.alpha / "docs/alpha-rules.md"))[1:-1] if job == "job-alpha" else "docs/hard-rules.md"), text, job)
		self.assertIn("(template: tools/home-brief.md;", self.refusal("no status file"))
		self.assertIn("(template: %s;" % alpha, self.refusal("Status file: docs/agent-status/job-alpha-20261222.md"), "a status file with its date")
		self.configure(lambda c: c["messages"].update(brief_hook_blocked="{nothing}"))
		text = self.refusal("Status file: docs/agent-status/job-alpha.md")
		self.assertIn("(template: %s;" % alpha, text, "an own text with an unknown field")
		self.assertIn(json.dumps(str(self.alpha / "docs/alpha-rules.md"))[1:-1], text)

	def test_read_nudge(self):
		"""The nudge after repeated reads names the search tools of the file's project; outside every project those of the selected one."""
		copies = {n: self.state / "copies" / n for n in ("a", "b", "h")}
		write(self.state / "copies.json", json.dumps({n: {"path": str(copies[n]), "source": str(s)} for n, s in (("a", self.alpha), ("b", self.beta), ("h", self.home))}))
		self.addCleanup((self.state / "copies.json").unlink)
		kit = self.kit.as_posix()
		for number, (folder, key, tools, own) in enumerate((
			(self.home, None, "home/search", None), (self.alpha, None, "alpha/search", None), (self.beta, None, kit, None), (self.root, None, "home/search", None),
			(copies["a"], None, "alpha/search", None), (copies["b"], None, kit, None), (copies["h"], "alpha", "home/search", None), (self.root, "alpha", "alpha/search", None),
			(self.root, "beta", kit, None), (self.alpha, None, "alpha/search", "alpha/search/"), (self.alpha, None, kit, 3))):
			if own:
				self.configure(lambda c: c["projects"]["alpha"].update(reread_guard={"search_dir": own}))
			path = folder / "module.py"
			write(path, "x\n" * 500)
			payload = {"hook_event_name": "PostToolUse", "tool_name": "Read", "session_id": "s-%d" % number, "cwd": str(self.home), "tool_input": {"file_path": str(path)}}
			first, second = (self.run_kit("reread-guard-hook.py", stdin=json.dumps(payload), key=key)[1] for _ in range(2))
			self.assertIn("LARGE FILE TIP", first)
			self.assertIn("use `python3 -I %s/code-search.py outline " % tools, first)
			self.assertIn("prefer `python3 -I %s/code-search.py outline/def/q`" % tools, second)


class Briefs(Base):
	"""Briefs of the home and of both projects."""

	def test_briefs(self):
		"""Template, INSTALL line, closing hint and the choice between a file and the screen follow the project of the task."""
		seen = {}
		for key in ("home", "alpha", "beta"):
			with contextlib.redirect_stderr(io.StringIO()) as err, mock.patch.object(self.h.PROJECTS, "selected", key):
				text = self.text_of(self.briefs.brief, "j-" + key, board="B1", register=False)
			files = list(self.root.rglob("j-%s.md" % key))	# whatever folder the briefs of the project have
			seen[key] = (bool(files), files[0].read_text(encoding="utf-8") if files else text, err.getvalue())
		self.assertEqual([seen[k][0] for k in ("home", "alpha", "beta")], [False, True, False], "tooling.brief_write")
		for key, has in (("home", "HOME"), ("alpha", "ALPHA")):
			_, text, err = seen[key]
			self.assertIn(has + " TEMPLATE", text)
			self.assertIn("5. INSTALL: %s B1 j-%s" % (has, key), text)
			self.assertIn(has + " FILL", err)
		_, text, err = seen["beta"]
		for part in ("HOME TEMPLATE", "INSTALL: HOME"):
			self.assertNotIn(part, text)
		self.assertIn("7. REPORT", text)
		self.assertIn(self.h.MESSAGES["brief_fill"], err)

	def test_brief_without_a_board(self):
		"""The INSTALL line of the template stays without a board; a project that is gone means the template of the home."""
		with contextlib.redirect_stderr(io.StringIO()), mock.patch.object(self.h.PROJECTS, "selected", "home"):
			self.assertIn("5. INSTALL: HOME default.", self.text_of(self.briefs.brief, "no-board", register=False))
		self.assertEqual(self.briefs._template_path("removed"), os.path.join(str(self.home), "tools/home-brief.md"))
		with mock.patch.dict(self.h.TOOLING, template=None):
			self.assertTrue(os.path.samefile(self.briefs._template_path("home"), self.kit / "templates" / "brief-template.md"))

	def test_wrong_switch_writes_the_file(self):
		"""A wrong `brief_write` of the home: one line, and the brief is written as by default."""
		with contextlib.redirect_stderr(io.StringIO()) as err, mock.patch.object(self.h.PROJECTS, "selected", "home"), mock.patch.dict(self.h.TOOLING, brief_write="no"):
			self.text_of(self.briefs.brief, "j-wrong", register=False)
		self.assertEqual(len(list(self.root.rglob("j-wrong.md"))), 1)
		self.assertIn("session-master: tooling.brief_write: expected true or false; the default applies\n", err.getvalue())

	def test_folder_without_a_task(self):
		"""`brief --repo` in an added project without a task works for that project and registers its agent there."""
		copy = self.state / "copies" / "r" / "repo"
		copy.mkdir(parents=True)
		write(self.state / "copies.json", json.dumps({"r": {"path": str(copy), "source": str(self.alpha)}}))
		self.addCleanup((self.state / "copies.json").unlink)
		(self.alpha / "src").mkdir(exist_ok=True)
		for number, (folder, name, key) in enumerate(((self.alpha, "ALPHA", "alpha"), (self.alpha / "src", "ALPHA", "alpha"), (copy, "ALPHA", "alpha"), (self.root, "HOME", "home"))):
			job = "repo-%d" % number
			with contextlib.redirect_stderr(io.StringIO()):
				text = self.text_of(self.briefs.brief, job, board="B1", repo=str(folder), provider="claude", model="mid", owner="me")
			files = [p for p in self.root.rglob("*%s.md" % job) if p.parent.name != "agent-status"]	# whatever folder the briefs of the project have
			text = files[0].read_text(encoding="utf-8") if files else text
			self.assertIn(name + " TEMPLATE", text)
			self.assertIn("5. INSTALL: %s B1 " % name, text)
			self.assertEqual([e["project_id"] for e in self.running.read_procs() if e.get("agent", "").endswith(job)], [key])
		with mock.patch.object(self.h.PROJECTS, "selected", "beta"), self.assertRaisesRegex(self.m.KitError, "conflicts with task project beta"):
			self.briefs.brief("repo-x", repo=str(self.alpha), register=False)
		(self.state / "procs.json").unlink()

	def test_check_of_a_brief(self):
		"""The placeholders that count are those of the template of the agent's project."""
		path = self.root / "ready.md"
		write(path, "<HOME part> <ALPHA part>\n")
		for entry, part in (({"project_id": "alpha"}, "<ALPHA part>"), ({}, "<HOME part>")):
			with mock.patch.object(self.m._submod("agent_messages"), "_entry", return_value=entry), contextlib.redirect_stdout(io.StringIO()) as out, \
			     self.assertRaises(self.m.KitError):
				self.briefs.brief_check("job", str(path))
			self.assertIn("1 placeholder(s) left: " + part, out.getvalue())

	def test_successor(self):
		"""`brief --continue` prints or writes as the project of the job says."""
		for key, written in (("home", False), ("alpha", True)):
			job = "next-" + key
			own = getattr(self.status_files, "status_dir", None)	# where a project has its own status folder
			write((Path(own(key)) if own else self.home / "docs/agent-status") / (job + ".md"), "x\nSTATUS: HANDOFF\n")
			with contextlib.redirect_stderr(io.StringIO()), mock.patch.object(self.h.PROJECTS, "selected", key):
				text = self.text_of(self.briefs.brief_continue, job, model="mid", register=False)
			self.assertEqual(bool(list(self.root.rglob(job + "-continue.md"))), written, text)


class HomeOnly(Base):
	"""Without added projects every value and every process counts as before."""
	projects = False

	def test_values(self):
		"""The home's own settings apply, whatever project an old registry entry names."""
		self.assertIsNone(self.h.PROJECTS)
		for key in ("home", "alpha"):
			self.assertEqual([self.h.tooling(n, key) for n in ("build_cmd", "skip_dirs", "brief_write", "code_exts")], ["home-make", ["backup"], False, [".homesrc"]])
			self.assertEqual(self.h.msg("brief_fill", key), "HOME FILL")
			self.assertEqual(self.briefs._template_path(key), os.path.join(str(self.home), "tools/home-brief.md"))
		self.assertIsNone(self.demos.demo_project())

	def test_check_and_queue_without_secrets(self):
		"""Without added projects the check and a queued command get no secrets but those of the home's list."""
		d, ran = self.demos, []
		self.addCleanup(Path(d.AFTER_Q).unlink, missing_ok=True)
		with mock.patch.object(d, "_watcher_running", return_value=True):
			self.text_of(d.after_demo_add, "cmd")
		with mock.patch.dict(os.environ, ZZ_CI_TOKEN="v", ZZ_NEEDED_KEY="v"), mock.patch.dict(self.h.CONFIG, agent_env=["ZZ_NEEDED_KEY"]):
			with mock.patch.object(self.h, "tooling", return_value=[sys.executable, "-c", SECRETS]):
				self.assertIn("['ZZ_NEEDED_KEY']", self.text_of(self.hints.build_hint))
			with open(d.AFTER_WATCH_LOCK, "a+") as wfd, self.table(), mock.patch.object(self.h, "config_changed", return_value=False), \
			     mock.patch.object(d.processes, "run_shell", side_effect=lambda cmd, *a, env, **k: ran.append(sorted(n for n in env if n.startswith("ZZ_"))) or 0):
				d._watch_queue(wfd, lambda: None, 0, 5)
		self.assertEqual(ran, [["ZZ_NEEDED_KEY"]])

	def test_demos_and_builds(self):
		"""A program outside the project does not count; the queue entry has no project; the check has no variable."""
		with self.table((1, RUN, self.home), (2, RUN, self.alpha), (3, RUN, self.state), (4, RUN, None)):
			self.assertEqual(self.open_pids(), [1, 3, 4])
			with mock.patch.object(self.demos, "_watcher_running", return_value=True):
				self.text_of(self.demos.after_demo_add, "x")
		self.assertNotIn("project_id", json.loads(Path(self.demos.AFTER_Q).read_text(encoding="utf-8"))[0])
		write(self.home / "docs/agent-status/old.md", "x.homesrc\n")
		old = {"kind": "agent", "agent": "old", "status": "docs/agent-status/old.md", "project_id": "gone"}
		with mock.patch.object(self.running, "read_procs", return_value=[old]), mock.patch.object(self.hints.registry, "agent_state", return_value="RUNNING"):
			self.assertIn("build: not checked, code agent(s) still RUNNING: old", self.text_of(self.hints.build_hint))
		(self.home / "docs/agent-status/old.md").unlink()
		self.addCleanup(os.chdir, self.home)
		os.chdir(self.state)	# the check runs in the project, wherever the command was started
		for key in (None, "alpha"):
			self.assertEqual(self.text_of(self.hints.build_hint, key),
			                 "BUILD STALE and no code agent RUNNING -> compile the main build now (home-make) | HOME stale in home for None\n")

	def test_read_nudge(self):
		"""The nudge names the search tools of the home."""
		path = self.home / "module.py"
		write(path, "x\n" * 500)
		payload = {"hook_event_name": "PostToolUse", "tool_name": "Read", "session_id": "s", "cwd": str(self.home), "tool_input": {"file_path": str(path)}}
		self.assertIn("use `python3 -I home/search/code-search.py outline ", self.run_kit("reread-guard-hook.py", stdin=json.dumps(payload))[1])

	def test_wrong_rule(self):
		"""A rule that is no regular expression costs one line; the others and the command go on. The queued commands keep the environment."""
		with mock.patch.object(self.demos, "BUSY_RULES", [{"regex": TOO_LARGE}, {"regex": TOKEN}]), self.table((1, RUN, self.home)):
			self.assertEqual(self.warned(lambda: self.open_pids())[0], [1])
		self.assertTrue(self.demos._environment() is None, "an environment although no project was added")
		self.assertIsNone(self.h.asked_project())
		self.assertEqual([self.demos._queued_project({"project_id": k}) for k in (None, "home", "alpha")], [(None, True), ("home", True), ("alpha", False)])
		self.assertEqual(self.status_files.recent_files({"agent": "nobody", "project_id": "alpha"}), [])

	def test_guard(self):
		"""The home's patterns hold for every command, also one that names or runs in another folder."""
		for command, cwd, denied in (("home-build", self.alpha, True), ("cd out && make", self.home, True), ("HOME_OUT=1 home-build", self.home, False)):
			_, data = self.m.P.normalize_hook_payload({"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": str(cwd), "tool_input": {"command": command}})
			with mock.patch.object(self.before_tool.master_lock, "master_blocks", return_value="other"):
				self.assertEqual("HOME ONLY MASTER" in (self.before_tool._hook_builtin_reason(data) or ""), denied, command)


if __name__ == "__main__":
	unittest.main(argv=sys.argv[:1])
