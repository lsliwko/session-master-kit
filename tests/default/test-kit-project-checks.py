#!/usr/bin/env python3
"""The plugin project_checks: every check is off without its setting and refuses a planted breach with it; the one rules list."""
import functools
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper)
sys.path.pop(0)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
KIT = os.path.join(ROOT, "session-master-kit")
PLUGIN = os.path.join(KIT, "tools", "plugins", "project_checks.py")
RULES = os.path.join(KIT, "templates", "starter", "docs", "hard-rules.md")
sys.path.insert(0, KIT)
EVERY = {"protected": {"folders": ["backup/"], "scripts": ["release*.sh"]}, "release_gate": True, "links": True, "loose_files": True,
         "large_files": 1, "line_ends": True, "browser": True, "rule_checks": True, "demo_install": True}


class Api:
	"""The part of the plugin API which the checks use."""

	def __init__(self, project, state, settings):
		self.project_dir, self.state, self.settings = project, state, settings

	def config(self):
		return self.settings

	def state_path(self, name):
		return os.path.join(self.state, name)


def bind_kit():
	"""Load the kit of this tree once, in a temporary project, as master.py does before it loads plugins."""
	tmp = os.path.realpath(tempfile.mkdtemp(prefix="checks-kit-"))
	unittest.addModuleCleanup(shutil.rmtree, tmp, True)
	os.makedirs(os.path.join(tmp, ".claude"))
	clean = {k: v for k, v in os.environ.items() if not k.startswith(("MASTER_", "SESSION_MASTER", "CLAUDE_"))}
	with mock.patch.dict(os.environ, dict(clean, CLAUDE_PROJECT_DIR=tmp, CLAUDE_MASTER_DIR=os.path.join(tmp, "state"), MASTER_NO_PLUGINS="1"), clear=True):
		tkit.load_path("kit_master_checks", os.path.join(KIT, "master.py"), register=True)


def setUpModule():
	bind_kit()


def load():
	spec = importlib.util.spec_from_file_location("project_checks", PLUGIN)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


def write(path, text):
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "w", encoding="utf-8", newline="") as f:
		f.write(text)


class Checks(unittest.TestCase):
	def setUp(self):
		self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="checks-"))
		self.addCleanup(shutil.rmtree, self.tmp, True)
		self.project = os.path.join(self.tmp, "project")
		os.makedirs(os.path.join(self.project, "docs"))
		self.module = load()

	def use(self, settings):
		self.module.API = Api(self.project, self.tmp, settings)

	def refused(self, tool, inp):
		got = self.module.check(tool, inp, {"cwd": self.project})
		return got[1] if got else ""

	def shell(self, command):
		return self.refused("Bash", {"command": command})

	def git(self, *args):
		subprocess.run(["git", "-C", self.project, "-c", "user.name=t", "-c", "user.email=t@t"] + list(args), check=True, capture_output=True)

	def repo(self):
		self.git("init", "-q")
		write(os.path.join(self.project, "docs", "guides", "a.md"), "# A\n")
		write(os.path.join(self.project, "README.md"), "[a](docs/guides/a.md)\n")
		self.git("add", ".")
		self.git("commit", "-qm", "start")

	def breaches(self):
		"""(setting, tool, input, words of the refusal) of one planted breach per check which needs no repository."""
		p = self.project
		write(os.path.join(p, "crlf.txt"), "a\r\n")
		return [
			("protected", "Read", {"file_path": p + "/backup/x"}, "protected folder"),
			("protected", "Bash", {"command": "cat backup/x"}, "protected folder"),
			("protected", "Bash", {"command": "bash release-all.sh"}, "only the user starts"),
			("loose_files", "Write", {"file_path": p + "/x.log", "content": "a"}, "temporary"),
			("loose_files", "Write", {"file_path": p + "/docs/x.md", "content": "a"}, "lie directly in docs"),
			("loose_files", "Bash", {"command": "touch tools/x.py"}, "loose in tools"),
			("line_ends", "Write", {"file_path": p + "/crlf.txt", "content": "a\nb\n"}, "CRLF"),
			("browser", "Bash", {"command": "chromium --headless http://x"}, "keychain"),
			("release_gate", "Bash", {"command": "gh release create v1.2.3"}, "no recorded yes"),
		]

	def test_off_without_settings_and_refused_with_them(self):
		for name, tool, inp, words in self.breaches():
			with self.subTest(check=name, input=inp):
				self.use({})
				self.assertEqual("", self.refused(tool, inp))
				self.use({key: value for key, value in EVERY.items() if key != name})
				self.assertNotIn(words, self.refused(tool, inp))
				self.use({name: EVERY[name]})
				self.assertIn(words, self.refused(tool, inp))

	def test_allowed_calls(self):
		self.use(EVERY)
		for command in ("grep backup README.md", "echo gh release create v1.2.3", "touch .smk/tmp/x.log", "cat docs/index.md",
		                "chromium --headless --use-mock-keychain --password-store=basic http://x"):
			with self.subTest(command=command):
				self.assertEqual("", self.shell(command))

	@unittest.skipUnless(shutil.which("git"), "no git on this machine")
	def test_large_files_and_links_at_add_and_commit(self):
		self.repo()
		write(os.path.join(self.project, "big.bin"), "x" * 1100000)
		self.use({})
		self.assertEqual("", self.shell("git add big.bin"))
		self.use({"large_files": 1})
		self.assertIn("over 1 MB", self.shell("git add big.bin"))
		os.remove(os.path.join(self.project, "big.bin"))
		self.git("rm", "-q", "docs/guides/a.md")
		self.assertEqual("", self.shell("git commit -m gone"))
		self.use({"links": True})
		self.assertIn("README.md", self.shell("git commit -m gone"))
		write(os.path.join(self.project, "README.md"), "nothing\n")
		self.git("add", "README.md")
		self.assertEqual("", self.shell("git commit -m gone"))

	def test_release_gate_with_the_yes(self):
		yes = mock.patch.object(self.module, "recorded_yes", lambda version, key: version == "1.2.3")
		write(os.path.join(self.project, "VERSION"), "1.2.3\n")
		with yes:
			self.use({"release_gate": True})
			self.assertEqual("", self.shell("npm publish"))
			self.use({"release_gate": {"review": True}})
			self.assertIn("no passed review", self.shell("npm publish"))
			self.use({"release_gate": {"per_day": 1}})
			self.assertEqual("", self.shell("npm publish"))
			self.assertEqual("", self.shell("npm publish"), "the same release again")
			write(os.path.join(self.project, "VERSION"), "1.2.4\n")
		with mock.patch.object(self.module, "recorded_yes", lambda version, key: True):
			self.assertIn("at most 1", self.shell("npm publish"))

	def test_two_reviews_at_once_are_both_recorded(self):
		from smk.pluginhost import loader
		from smk.upkeep import batch
		self.use({})
		self.module.API.lock = functools.partial(loader.PluginAPI.lock, self.module.API)
		read, other = self.module.stored, []

		def meanwhile(name, default):
			found = read(name, default)
			if not other:	# the second command starts between this read and its write
				other.append(threading.Thread(target=self.module.release_review, args=(["1.2.4", "1"],)))
				other[0].start()
				other[0].join(1)
			return found
		passed = {"batches": {"1": {"project": "home", "state": "passed"}}}
		with mock.patch.object(batch, "read", lambda: passed), mock.patch.object(self.module, "stored", meanwhile), mock.patch("builtins.print"):
			self.module.release_review(["1.2.3", "1"])
			other[0].join(150)
		self.assertEqual({"home 1.2.3": "1", "home 1.2.4": "1"}, read("reviews.json", {}))

	def test_recorded_yes_needs_the_option(self):
		prompt = "Release?\n(a) Release 1.2.3\n(b) Wait\n"
		self.assertTrue(self.module.chose_it("a", prompt, "1.2.3"))
		self.assertFalse(self.module.chose_it("b", prompt, "1.2.3"))
		self.assertFalse(self.module.chose_it("a, but later", prompt, "1.2.3"))
		self.assertFalse(self.module.chose_it("a", prompt, "1.2.30"))
		self.assertFalse(self.module.chose_it("a", "(a) Release 1.2.3-rc.1\n", "1.2.3"))
		self.assertFalse(self.module.chose_it("a", prompt, "1.2.3-rc.1"))
		self.assertEqual("1.2.3-rc.1", self.module.VERSION.search("gh release create v1.2.3-rc.1")[1])

	def test_no_install_while_a_demo_is_open(self):
		from smk.agents import demos
		self.use({"demo_install": True})
		with mock.patch.object(demos, "busy_matches", lambda *a, **k: [(1, "app")]):
			self.assertIn("demo", self.shell("python3 -I session-master-kit/master.py merge-copies job"))
			self.assertIn("demo", self.shell("python3 tools/install.py"))
			self.assertEqual("", self.shell("python3 -I session-master-kit/master.py merge-copies job --dry"))
		with mock.patch.object(demos, "busy_matches", lambda *a, **k: []):
			self.assertEqual("", self.shell("python3 tools/install.py"))

	def test_rules_without_a_check_are_named(self):
		write(os.path.join(self.project, "docs", "hard-rules.md"), "# R\n1. A. Check: x.\n2. B.\n3. <blank>\n")
		self.use({})
		self.assertEqual([], self.module.rule_lines())
		self.use({"rule_checks": True})
		self.assertEqual(1, len(self.module.rule_lines()))
		self.assertIn(": 2 (", self.module.rule_lines()[0])
		self.assertEqual([], self.module.unchecked(RULES), "every rule of the kit's own list names its check")


class Upgrade(unittest.TestCase):
	def test_an_existing_project_stays_as_it_was(self):
		"""An update adds no plugin and no setting to a project in use and keeps its rules file, so no check is on."""
		tmp = os.path.realpath(tempfile.mkdtemp(prefix="checks-up-"))
		self.addCleanup(shutil.rmtree, tmp, True)
		project = os.path.join(tmp, "project")
		os.makedirs(project)
		env = dict(tkit.clean_env(SESSION_MASTER_WORK_ZONE="off"), HOME=tmp)

		def install():
			done = subprocess.run([sys.executable, "-I", os.path.join(KIT, "master.py"), "install", project], env=env, cwd=tmp,
				capture_output=True, text=True, timeout=600)
			self.assertEqual(0, done.returncode, done.stdout + done.stderr)

		install()
		kit = os.path.join(project, "session-master-kit")
		config, plugins = os.path.join(kit, "session-master-config.json"), os.path.join(kit, "plugins")
		shutil.rmtree(plugins)
		rules = os.path.join(project, "docs", "hard-rules.md")
		write(config, json.dumps({"state_dir": ".sm-state"}))
		write(rules, "# Mine\n\n3. MY RULE.\n16. OTHER.\n")
		install()
		with open(config, encoding="utf-8") as f:
			self.assertEqual({"state_dir": ".sm-state"}, json.load(f))
		with open(rules, encoding="utf-8") as f:
			self.assertEqual("# Mine\n\n3. MY RULE.\n16. OTHER.\n", f.read())
		self.assertFalse([n for n in os.listdir(plugins) if n != "__pycache__"] if os.path.isdir(plugins) else [])


def numbering_faults(text):
	"""Gaps and double numbers of a rules list."""
	numbers = [int(n) for n in re.findall(r"(?m)^(\d+)\. ", text)]
	return [] if numbers == list(range(1, len(numbers) + 1)) else numbers


def unknown_rules(text, count):
	"""Rule numbers named in TEXT which the list of COUNT rules does not hold."""
	found = []
	for match in re.finditer(r"\b[Rr]ules? (\d+[a-z]?(?:(?:, | and | or |-)\d+[a-z]?\b)*)", text):
		found += [n for n in re.findall(r"\d+[a-z]?", match[1]) if not (n.isdigit() and 1 <= int(n) <= count)]
	return found


class RulesList(unittest.TestCase):
	def test_numbers_run_from_one_without_gaps(self):
		self.assertTrue(numbering_faults("2. x\n"))
		self.assertTrue(numbering_faults("1. a\n1. b\n"))
		self.assertTrue(numbering_faults("1. a\n3. b\n"))
		with open(RULES, encoding="utf-8") as f:
			self.assertEqual([], numbering_faults(f.read()))
		self.assertFalse(os.path.exists(os.path.join(KIT, "templates", "hard-rules.md")), "one list only")

	def test_every_named_rule_number_exists(self):
		self.assertEqual(["99", "29a"], unknown_rules("see rule 99 and rules 2 and 29a", 33))
		with open(RULES, encoding="utf-8") as f:
			count = len(re.findall(r"(?m)^\d+\. ", f.read()))
		found = []
		for folder, subfolders, names in os.walk(ROOT):
			subfolders[:] = [n for n in subfolders if n not in (".git", "__pycache__", "data", ".smk")]
			for name in names:
				if name.endswith((".py", ".md", ".js", ".ts", ".sh", ".json", ".toml")) and name not in ("CHANGELOG.md", os.path.basename(__file__)):
					path = os.path.join(folder, name)
					with open(path, encoding="utf-8", errors="replace") as f:
						found += ["%s: rule %s" % (os.path.relpath(path, ROOT), n) for n in unknown_rules(f.read(), count)]
		self.assertEqual([], found)


if __name__ == "__main__":
	unittest.main()
