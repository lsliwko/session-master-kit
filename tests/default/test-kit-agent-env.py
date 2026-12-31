#!/usr/bin/env python3
"""Secrets stay out of the environment of agents, helper CLIs, checks and tests. Every name and value here is invented."""
import ast
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import kit as tkit  # noqa: E402

sys.path.insert(0, os.path.join(tkit.ROOT, "session-master-kit"))
from smk.project import agent_env  # noqa: E402
from smk.project import settings  # noqa: E402
from smk.copies import copies  # noqa: E402
import machine_runs  # noqa: E402
from smk.search import helper_llm  # noqa: E402
import providers as P  # noqa: E402

LEFT = ("ZZ_KEY", "zz_token", "ZZ_SECRET_X", "ZZ_PASSWORD", "ZZ_PASSWD", "ZZ_PASS", "ZZ_CREDENTIAL", "ZZ_CREDENTIALS", "ZZ_PAT",
        "ZZ_APIKEY", "ZZ_ACCESSKEY", "ZZ_SECRETKEY", "ZZ_PRIVATEKEY", "ZZ_APITOKEN", "ZZ_AUTHTOKEN", "PGPASSWORD", "ZZ_ACCESS_KEY_ID", "MYSQL_PWD", "zz_db_pwd",
        "ZZ_PASSPHRASE", "SSHPASS", "ZZ_ROOT_PW", "ZZ_API_KEYS", "ZZ_TOKENS_X", "ZZ_SECRETS", "ZZ_PASSWORDS", "ZZ_MAX_KEYS")
STAYS = ("PATH", "KEYBOARD_LAYOUT", "SSH_AUTH_SOCK", "ZZ_KEYBINDINGS", "ZZ_MAX_TOKENS", "ZZ_PASSAGE", "ZZ_PATTERN", "SSH_ASKPASS", "PWD", "OLDPWD", "ZZ_PWDFILE",
         "MAX_THINKING_TOKENS", "REDISCLI_AUTH", "ZZ_SESSION_COOKIE", "ZZ_PWAGE")


class Rule(unittest.TestCase):
	"""Tests for which environment variables an agent is given."""
	def test_names(self):
		"""Names that look like secrets are left out and others stay."""
		out, left = agent_env.clean(dict.fromkeys(LEFT + STAYS, "v"))
		self.assertEqual(sorted(out), sorted(STAYS))
		self.assertEqual(left, sorted(LEFT))

	def test_password_in_a_value(self):
		"""A value holding a password in an address is left out."""
		env = {"ZZ_DB": "postgres://u:invented@host/db", "ZZ_REDIS": "redis://:invented@host", "ZZ_PLAIN": "https://host:8080/a@b",
		       "ZZ_USER": "ssh://user@host", "ZZ_LIST": "http://host http://x:1", "ZZ_IN_TEXT": "-u https://u:invented@host/", "ZZ_BUCKET": "s3://u:invented@host", "ZZ_EMPTY": "https://u:@host"}
		self.assertEqual(agent_env.clean(env)[1], ["ZZ_BUCKET", "ZZ_DB", "ZZ_IN_TEXT", "ZZ_REDIS"])

	def test_kit_names_and_listed_names_stay(self):
		"""The kit's own token names and listed names stay."""
		env = dict.fromkeys(("SESSION_MASTER_FENCE_TOKEN", "SMK_AGENT_RUN_TOKEN", "SESSION_MASTER_OTHER_TOKEN", "ZZ_KEY", "zz_key"), "v")
		self.assertEqual(agent_env.clean(env, ("ZZ_KEY",))[1], ["SESSION_MASTER_OTHER_TOKEN", "zz_key"])

	def test_lists_of_projects(self):
		"""The allowed names come from the project's list, or the home list for the home project."""
		config = {"agent_env": ["ZZ_HOME_KEY"]}
		projects = types.SimpleNamespace(rows={"other": {"agent_env": ["ZZ_OTHER_KEY"]}, "bare": {}, "home": {}})
		self.assertEqual(agent_env.allowed(config), ("ZZ_HOME_KEY",))
		self.assertEqual(agent_env.allowed(config, projects, "home"), ("ZZ_HOME_KEY",))
		self.assertEqual(agent_env.allowed(config, projects, "other"), ("ZZ_OTHER_KEY",))
		self.assertEqual(agent_env.allowed(config, projects, "bare"), ())
		self.assertEqual(agent_env.allowed({}, None, "other"), ())

	def test_only_exact_names_are_taken(self):
		"""Patterns and other invalid entries are skipped with a warning."""
		with mock.patch("sys.stderr", new_callable=io.StringIO) as err, mock.patch.object(settings, "_WARNED", set()):
			self.assertEqual(agent_env.allowed({"agent_env": ["ZZ_A_KEY", "ZZ_*", "A B", 3]}), ("ZZ_A_KEY",))
			self.assertEqual(agent_env.allowed({"agent_env": "ZZ_A_KEY"}), ())
			self.assertEqual(settings.usable("zz", {"agent_env": ["ZZ_?"]})["agent_env"], [])
			self.assertEqual(settings.usable("zz", {"agent_env": ["ZZ_B_KEY", "*"]})["agent_env"], ["ZZ_B_KEY"])
		self.assertIn("agent_env: 3 of 4 entries skipped: not an exact variable name", err.getvalue())
		self.assertIn("projects.zz.agent_env", err.getvalue())

	def test_listed_names_with_digits_and_small_letters(self):
		"""Names with digits and lower case letters are accepted."""
		self.assertEqual(settings.usable("zz", {"agent_env": ["ZZ_S3_KEY", "zz_low_key"]})["agent_env"], ["ZZ_S3_KEY", "zz_low_key"])

	def test_note_names_only(self):
		"""The note lists the names left out and no values."""
		self.assertEqual(agent_env.note(["ZZ_A", "ZZ_B"]), "session-master: variables left out because they look like secrets: ZZ_A, ZZ_B\n")

	def test_sign_in_names(self):
		"""Each provider names the variables it signs in with."""
		self.assertEqual({p: P.get_provider(p).SIGN_IN_ENVS for p in ("claude", "gpt", "gemini", "copilot", "kimi", "aider")},
		                 {"claude": ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"), "gpt": ("OPENAI_API_KEY",),
		                  "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"), "copilot": ("COPILOT_GITHUB_TOKEN",), "kimi": ("KIMI_MODEL_API_KEY",),
		                  "aider": ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY", "OPENROUTER_API_KEY")})


class Starts(unittest.TestCase):
	"""The other places that start something for an agent."""

	def setUp(self):
		"""Make a temporary folder and put secret variables into the environment."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.tmp = tmp.name
		patch = mock.patch.dict(os.environ, ZZ_CI_TOKEN="v", ZZ_NEEDED_KEY="v", ANTHROPIC_API_KEY="v", OPENAI_API_KEY="v")
		patch.start()
		self.addCleanup(patch.stop)

	def test_test_command_of_a_merge(self):
		"""The test command of a merge gets only the secrets its project allows."""
		show = [sys.executable, "-c", "import os; print(sorted(n for n in os.environ if n.startswith('ZZ_')))"]
		projects = types.SimpleNamespace(rows={"other": {"agent_env": ["ZZ_NEEDED_KEY"]}}, of=lambda path: "other" if path == self.tmp else None)
		with mock.patch.object(copies, "copies_dir", return_value=self.tmp):
			for master, names in ((None, "[]"), (types.SimpleNamespace(CONFIG={"agent_env": ["ZZ_CI_TOKEN"]}, PROJECTS=None), "['ZZ_CI_TOKEN']"),
			                      (types.SimpleNamespace(CONFIG={}, PROJECTS=projects), "['ZZ_NEEDED_KEY']")):
				with mock.patch.object(copies, "M", master):
					ok, log, _ = copies.run_tests(self.tmp, show, "job")
				self.assertEqual((ok, Path(log).read_text().strip().splitlines()[-1]), (True, names))

	def test_helper_cli(self):
		"""A helper CLI starts with its sign-in and listed variables only."""
		seen, color = [], []

		def popen(argv, **kw):
			"""Record the secret names and the color setting, then fail the start."""
			seen.append(sorted(n for n in kw["env"] if n.startswith(("ZZ_", "ANTHROPIC_", "OPENAI_"))))
			color.append(kw["env"].get("NO_COLOR"))
			raise OSError("no start")

		providers = types.SimpleNamespace(temp_folder=lambda *a, **k: tempfile.mkdtemp(dir=self.tmp), project_dir=lambda kit: self.tmp,
		                                  load_config=lambda project, kit: {"agent_env": ["ZZ_NEEDED_KEY"]}, get_provider=P.get_provider)
		with mock.patch.object(helper_llm, "_providers", return_value=providers), mock.patch.object(helper_llm, "cli_path", lambda name: "x"), \
		     mock.patch.object(helper_llm.subprocess, "Popen", popen), self.assertRaises(helper_llm.HelperError):
			helper_llm.cli_chat("claude", "hi", model="m")
		self.assertEqual((seen, color), ([["ANTHROPIC_API_KEY", "ZZ_NEEDED_KEY"]], ["1"]))

	def test_heavy_command(self):
		"""`heavy` commands: the list of the job's project applies, the slot id is added."""
		seen = []

		def popen(env, **kw):
			"""Record the secret and run names, then fail the start."""
			seen.append(sorted(n for n in env if n.startswith("ZZ_") or n == machine_runs.RUN_ENV))
			raise OSError("no start")

		rows = {"other": {"agent_env": ["ZZ_NEEDED_KEY"]}}
		for config, projects in (({"agent_env": ["ZZ_CI_TOKEN"]}, None), ({}, types.SimpleNamespace(rows=rows, current=lambda: "other"))):
			master = types.SimpleNamespace(CONFIG=config, PROJECTS=projects, PC=types.SimpleNamespace(command_args=lambda command: {}))
			with mock.patch.object(machine_runs, "M", master, create=True), mock.patch.object(machine_runs.subprocess, "Popen", popen), \
			     mock.patch.object(machine_runs, "_say"), mock.patch.dict(os.environ):
				os.environ.pop(machine_runs.RUN_ENV, None)
				machine_runs._execute(["x"], "slot" if projects else None)
		self.assertEqual(seen, [["ZZ_CI_TOKEN"], [machine_runs.RUN_ENV, "ZZ_NEEDED_KEY"]])

	def test_other_kimi_lines_still_fail(self):
		"""A stray output line of Kimi that is not the log line is still an error."""
		with self.assertRaises(ValueError):
			P.get_provider("kimi")._response(["stray text"])

	def test_gemini_keeps_the_log_line(self):
		"""Running the Gemini agent leaves the log line in the log file."""
		log = Path(self.tmp) / "agy.log"
		log.write_bytes(b"the line\n")
		P.get_provider("gemini").run_agent([], self.tmp, {}, log, log, log, str(log), "code", None, None, 0, None, lambda: None)
		self.assertEqual(log.read_bytes(), b"the line\n")


class Runner(unittest.TestCase):
	"""Tests for the environment that test runners and shell checks start with."""
	def test_tests_start_without_secrets(self):
		"""Tests start without secrets but keep plain and self-set variables."""
		with mock.patch.dict(os.environ, ZZ_RUN_TOKEN="v", ZZ_RUN_PLAIN="v"):
			names = sorted(tkit.clean_env(ZZ_EXTRA_KEY="v"))
		self.assertNotIn("ZZ_RUN_TOKEN", names)
		self.assertIn("ZZ_RUN_PLAIN", names)
		self.assertIn("ZZ_EXTRA_KEY", names)	# what a test sets itself stays

	def started(self, module, call):
		"""The names that start with ZZ_ in the environment of the process that CALL of MODULE starts."""
		seen = []

		def popen(argv, env, **kw):
			"""Record the test variables of the started process, then fail the start."""
			seen.append(sorted(n for n in env if n.startswith("ZZ_")))
			raise OSError("no start")

		with mock.patch.dict(os.environ, ZZ_RUN_TOKEN="v", ZZ_RUN_PLAIN="v"), mock.patch.object(module.subprocess, "Popen", popen), self.assertRaises(OSError):
			call()
		return seen

	def test_pack_runner_starts_without_secrets(self):
		"""The pack runner starts its suite without secrets."""
		with mock.patch.dict(os.environ), mock.patch.object(sys, "path", list(sys.path)):
			packs = tkit.load_path("agent_env_packs", os.path.join(tkit.TESTS, "run-packs.py"))
		self.assertEqual(self.started(packs, lambda: packs.suite("integration")), [["ZZ_RUN_PLAIN"]])

	def test_integration_worker_starts_without_secrets(self):
		"""The integration worker starts its process without secrets."""
		with mock.patch.dict(os.environ), mock.patch.dict(sys.modules), mock.patch.object(sys, "path", list(sys.path)), \
		     tempfile.TemporaryDirectory() as tmp:
			run = tkit.load_path("agent_env_integration", os.path.join(tkit.TESTS, "integration", "run.py"))
			with mock.patch.object(run.itlib, "TMP", tmp), mock.patch.object(run.itlib, "VERBOSE", False, create=True):
				self.assertEqual(self.started(run, lambda: run.Worker().run_one("x", lambda: None, 1)), [["ZZ_RUN_PLAIN"]])

	def shell_checks(self, script, *args):
		"""Run SCRIPT (a test-kit.sh) up to its first helper, where a stand-in python3 notes the names and ends the run.
		Return (exit status, the names that start with ZZ, or None when the run stopped before)."""
		with tempfile.TemporaryDirectory() as tmp:
			seen, fake = Path(tmp, "names"), Path(tmp, "python3")
			fake.write_text("#!%s\nimport os, sys\nif '--run-folder' in sys.argv:\n\topen(%r, 'w').write(' '.join(sorted(n for n in os.environ if n.startswith('ZZ'))))\n"
			                "\tsys.exit(1)\nos.execv(sys.executable, [sys.executable] + sys.argv[1:])\n" % (sys.executable, str(seen)))
			fake.chmod(0o755)
			env = tkit.clean_env(PATH=tmp + os.pathsep + os.environ["PATH"])
			env.update({"ZZ_CI_TOKEN": "v", "ZZ-A_KEY": "v", "ZZ_PLAIN": "v"})
			run = subprocess.run(["bash", str(script), *args], env=env, capture_output=True, timeout=300)
			return run.returncode, seen.read_text().split() if seen.exists() else None

	@unittest.skipIf(os.name == "nt", "test-kit.sh needs Bash")
	def test_shell_checks_start_without_secrets(self):
		"""Also a name that is no shell identifier is gone."""
		self.assertEqual(self.shell_checks(os.path.join(tkit.TESTS, "default", "test-kit.sh")), (1, ["ZZ_PLAIN"]))

	@unittest.skipIf(os.name == "nt", "test-kit.sh needs Bash")
	def test_shell_checks_keep_the_arguments(self):
		"""The second start gets the caller's arguments and no other: a folder that is no kit is refused."""
		with tempfile.TemporaryDirectory() as tmp:
			self.assertEqual(self.shell_checks(os.path.join(tkit.TESTS, "default", "test-kit.sh"), tmp), (2, None))

	@unittest.skipIf(os.name == "nt", "test-kit.sh needs Bash")
	def test_shell_checks_stop_without_the_rule(self):
		"""The shell checks fail when the rule that removes secrets is missing."""
		with tempfile.TemporaryDirectory() as tmp:
			Path(tmp, "tests", "default").mkdir(parents=True)
			Path(tmp, "INSTRUCTIONS.md").write_text("")
			script = shutil.copy(os.path.join(tkit.TESTS, "default", "test-kit.sh"), os.path.join(tmp, "tests", "default"))
			code, names = self.shell_checks(script)
		self.assertNotEqual(code, 0)
		self.assertIsNone(names)

	def test_no_assertion_prints_a_whole_environment(self):
		"""An assertion that gets a whole environment prints it when it fails: compare names (sorted(env)) or a truth value."""
		found = []
		for path in Path(tkit.TESTS).rglob("*.py"):
			source = path.read_text(encoding="utf-8")
			for call in ast.walk(ast.parse(source)):
				if not (isinstance(call, ast.Call) and getattr(call.func, "attr", "").startswith(("assertIn", "assertNotIn", "assertIsNone", "assertEqual"))):
					continue
				texts = [ast.get_source_segment(source, a) for a in call.args]
				contains = "In" in call.func.attr
				bad = texts[1] if contains else None
				if contains and (bad in ("env", 'rec["env"]', "os.environ") or bad.startswith("P.child_env(")):
					found.append((path.name, call.lineno))
				if not contains and any(t in ('run.call_args.kwargs["env"]', "self.demos._environment()", "os.environ") for t in texts):
					found.append((path.name, call.lineno))
		self.assertEqual(found, [])


if __name__ == "__main__":
	unittest.main()
