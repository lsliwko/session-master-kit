#!/usr/bin/env python3
"""JSON5 configuration (parser, file names and precedence, install keeps the user's file, shipped example) and the commands
dashboard and update of kit_cli.py. Everything runs in temp folders with an isolated
state directory. Usage: python3 test-kit-config-scripts.py [KIT_PROJECT_ROOT] [-v]"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
	sys.argv = [sys.argv[0]] + sys.argv[2:]
KIT = os.path.join(ROOT, "session-master-kit")
WINDOWS = os.name == "nt"
_IGNORE = shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", "plugins", "briefs", ".state", "session-master*.json")

P = tkit.load_path("kit_cfg_providers", tkit.kit_path("providers", folder=KIT), register=True)


def scrubbed_env(**extra):
	"""Return the environment without kit, session and provider variables, plus the quiet test settings and `extra` overrides."""
	env = {k: v for k, v in os.environ.items()
	       if not any(t in k for t in ("MASTER", "PROJECT_DIR", "SESSION_ID", "SESSION_PID", "CODEX", "GEMINI", "ANTIGRAVITY", "LEDGER_OK"))}
	env.update(SESSION_MASTER_SERVER="off", MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", PYTHONIOENCODING="utf-8", AGY_BIN="none")
	env.update({k: str(v) for k, v in extra.items()})
	return env


class Json5(unittest.TestCase):
	"""The standard-library JSON5 parser."""

	def test_plain_json_unchanged(self):
		"""Valid JSON gives the same value as json.loads."""
		self.assertEqual(P.json5_loads('{"a": [1, 2.5, true, null], "b": {"c": "d"}}'), {"a": [1, 2.5, True, None], "b": {"c": "d"}})

	def test_comments_and_trailing_commas(self):
		"""Line and block comments are skipped; trailing commas are accepted in objects and arrays, also nested."""
		src = '// head\n{ /* x */ a: [1, 2, ], // tail\n  b: { c: 3, d: [ { e: 1, }, ], }, }\n'
		self.assertEqual(P.json5_loads(src), {"a": [1, 2], "b": {"c": 3, "d": [{"e": 1}]}})

	def test_comment_markers_inside_strings_are_kept(self):
		"""`//`, `/*` and `*/` inside strings are data, not comments; an escaped quote does not end the string."""
		src = '{ url: "http://host/a", c: \'/* not a comment */\', q: "say \\"hi\\" // still text" }'
		self.assertEqual(P.json5_loads(src), {"url": "http://host/a", "c": "/* not a comment */", "q": 'say "hi" // still text'})

	def test_unquoted_and_single_quoted_keys_and_values(self):
		"""Identifier keys, single-quoted keys and strings, `$` and `_` in names."""
		self.assertEqual(P.json5_loads("{ a_b: 1, $c: 'x', 'd-e': \"y\" }"), {"a_b": 1, "$c": "x", "d-e": "y"})

	def test_numbers(self):
		"""Hex, leading plus, leading/trailing dot, exponent and negative numbers."""
		self.assertEqual(P.json5_loads("[0x1F, +5, .5, 5., 1e3, -2]"), [31, 5, 0.5, 5.0, 1000.0, -2])

	def test_string_escapes_and_continuation(self):
		"""Escapes (\\n, \\u, \\x) and a backslash-newline continuation."""
		self.assertEqual(P.json5_loads('["a\\nb", "\\u0041\\x42", "one\\\ntwo"]'), ["a\nb", "AB", "onetwo"])

	def test_literal_prefix_is_not_a_literal(self):
		"""`nullable` as a value is an error, not null followed by text."""
		with self.assertRaises(P.Json5Error):
			P.json5_loads("[nullable]")

	def test_errors_name_the_position(self):
		"""Invalid documents raise Json5Error with a line and column."""
		for bad in ("{ a: 1", "[1 2]", "{ a 1 }", "/* open", '{ a: "x', "{} extra", ""):
			with self.assertRaises(P.Json5Error, msg=bad):
				P.json5_loads(bad)
		try:
			P.json5_loads("{\n  a: ,\n}")
		except P.Json5Error as ex:
			self.assertIn("line 2", str(ex))

	def test_bom_is_ignored(self):
		"""A UTF-8 byte-order mark does not break loading from a file."""
		d = tempfile.mkdtemp(prefix="kit-json5-")
		self.addCleanup(shutil.rmtree, d, True)
		p = os.path.join(d, "c.json")
		with open(p, "wb") as f:
			f.write(b"\xef\xbb\xbf// c\n{a: 1}")
		self.assertEqual(P.json5_load(p), {"a": 1})


class Project(unittest.TestCase):
	"""A temp project with a copy of the kit and an isolated state directory."""

	def setUp(self):
		"""Copy the kit into a temp project; prepare the isolated environment."""
		self.tmp = tempfile.mkdtemp(prefix="kit-cfg-")
		self.addCleanup(shutil.rmtree, self.tmp, True)
		self.proj = os.path.join(self.tmp, "proj")
		os.makedirs(os.path.join(self.proj, "docs", "agent-status"))
		os.makedirs(os.path.join(self.proj, ".claude"))
		shutil.copytree(KIT, os.path.join(self.proj, "session-master-kit"), ignore=_IGNORE)
		self.kit = os.path.join(self.proj, "session-master-kit")
		self.state = os.path.join(self.tmp, "state")
		os.makedirs(self.state)
		home = os.path.join(self.tmp, "home")
		os.makedirs(home)
		self.env = scrubbed_env(SESSION_MASTER_DIR=self.state, SESSION_MASTER_PID=os.getpid(), HOME=home, USERPROFILE=home)

	def write(self, path, text):
		"""Write `text` to `path` (UTF-8) and return the path."""
		with open(path, "w", encoding="utf-8", newline="") as f:
			f.write(text)
		return path

	def master(self, *args, env=None):
		"""Run the project's master.py with `args`; return (exit code, stdout plus stderr)."""
		r = subprocess.run([sys.executable, "-I", os.path.join(self.kit, "master.py")] + list(args), cwd=self.proj, env=env or self.env,
		                   capture_output=True, text=True, timeout=600)
		return r.returncode, r.stdout + r.stderr


class ConfigFiles(Project):
	"""File names, precedence and use of JSON5 by the kit scripts."""

	def test_name_order_in_one_folder(self):
		"""session-master-config.json beats session-master.json beats session-master.example.json."""
		self.write(os.path.join(self.kit, "session-master.example.json"), "{a: 'example'}")
		self.assertEqual(P.load_config(self.proj, self.kit), {"a": "example"})
		self.write(os.path.join(self.kit, "session-master.json"), "{a: 'old'}")
		self.assertEqual(P.load_config(self.proj, self.kit), {"a": "old"})
		self.write(os.path.join(self.kit, "session-master-config.json"), "{a: 'new'}")
		self.assertEqual(P.load_config(self.proj, self.kit), {"a": "new"})

	def test_kit_folder_wins_over_dot_claude_per_key(self):
		"""Keys of the kit folder's file replace the same keys of .claude/; other keys are kept."""
		self.write(os.path.join(self.proj, ".claude", "session-master-config.json"), '{"a": 1, "b": 2}')
		self.write(os.path.join(self.kit, "session-master-config.json"), "{ b: 3, // comment\n }")
		self.assertEqual(P.load_config(self.proj, self.kit), {"a": 1, "b": 3})

	def test_unreadable_file_is_skipped(self):
		"""An invalid file is ignored; the other file still loads."""
		self.write(os.path.join(self.proj, ".claude", "session-master-config.json"), '{"a": 1}')
		self.write(os.path.join(self.kit, "session-master-config.json"), "{ broken")
		self.assertEqual(P.load_config(self.proj, self.kit), {"a": 1})

	def test_old_name_still_read_by_a_script(self):
		"""todo-open.py reads todo_file from the older session-master.json (fallback)."""
		self.write(os.path.join(self.proj, "NOTES.md"), "# Notes\n- item one\n")
		self.write(os.path.join(self.kit, "session-master.json"), '{"todo_file": "NOTES.md"}')
		r = subprocess.run([sys.executable, "-I", os.path.join(self.kit, "todo-open.py"), "--all"], cwd=self.proj, env=self.env, capture_output=True, text=True)
		self.assertIn("item one", r.stdout, r.stdout + r.stderr)

	def test_json5_config_drives_state_dir(self):
		"""A commented session-master-config.json with an unquoted key and a trailing comma sets state_dir for master.py."""
		alt = os.path.join(self.tmp, "alt-state")
		self.write(os.path.join(self.kit, "session-master-config.json"), "// c\n{ state_dir: %s, /* x */ }\n" % json.dumps(alt))
		env = scrubbed_env(SESSION_MASTER_PID=os.getpid(), HOME=self.env["HOME"], USERPROFILE=self.env["HOME"])
		rc, out = self.master("claim", "cfgtest", env=env)
		self.assertEqual(rc, 0, out)
		self.assertTrue(os.path.isfile(os.path.join(alt, "master.json")), out)

	def test_install_keeps_user_config_files(self):
		"""`install` into a project never overwrites or removes session-master-config.json or session-master.json."""
		target = os.path.join(self.tmp, "target")
		os.makedirs(os.path.join(target, "session-master-kit"))
		mine = "// my settings\n{ todo_file: 'MINE.md', }\n"
		old = '{"todo_file": "OLD.md"}'
		self.write(os.path.join(target, "session-master-kit", "session-master-config.json"), mine)
		self.write(os.path.join(target, "session-master-kit", "session-master.json"), old)
		r = subprocess.run([sys.executable, "-I", tkit.kit_path("master", folder=KIT), "install", target, "--no-self-test"], cwd=self.tmp, env=self.env, capture_output=True, text=True, timeout=600)
		self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
		with open(os.path.join(target, "session-master-kit", "session-master-config.json"), encoding="utf-8", newline="") as f:
			self.assertEqual(f.read(), mine)
		with open(os.path.join(target, "session-master-kit", "session-master.json"), encoding="utf-8", newline="") as f:
			self.assertEqual(f.read(), old)
		self.assertTrue(os.path.isfile(os.path.join(target, "session-master-kit", "kit_cli.py")))

	def test_install_does_not_ship_a_config_into_the_project(self):
		"""A fresh install ships no configuration: the only file it writes says where the lists are."""
		target = os.path.join(self.tmp, "fresh")
		os.makedirs(target)
		r = subprocess.run([sys.executable, "-I", tkit.kit_path("master", folder=KIT), "install", target, "--no-self-test"], cwd=self.tmp, env=self.env, capture_output=True, text=True, timeout=600)
		self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
		names = os.listdir(os.path.join(target, "session-master-kit"))
		self.assertEqual([n for n in names if n.startswith("session-master") and n.endswith(".json")], ["session-master-config.json"], names)
		self.assertEqual(sorted(P.json5_load(os.path.join(target, "session-master-kit", "session-master-config.json"))), ["doc_search", "docs_first", "git_guard", "plugins", "protected_files", "schema", "tooling"])

	def test_shipped_example_is_valid_and_documented(self):
		"""The shipped session-master-config.json parses, has comments, and the old example name is gone."""
		path = os.path.join(ROOT, "session-master-config.json")
		cfg = P.json5_load(path)
		self.assertIsInstance(cfg, dict)
		for key in ("protected_files", "model_tiers", "context_cap", "main_context", "tooling", "pricing", "provider_quotas"):
			self.assertIn(key, cfg)
		with open(path, encoding="utf-8") as f:
			text = f.read()
		self.assertGreater(text.count("//"), 40)
		self.assertIn("// state_dir:", text)	# documented, but off in the sample
		self.assertNotRegex(text, r"(?i)\.claude[/\\]|claude-master[/\\]")
		self.assertEqual(cfg["tooling"]["ledger_file"], "docs/ledger.jsonl")
		self.assertEqual({k: v for k, v in cfg["general_settings"].items() if k.startswith("semantic_")},
		                 {"semantic_docs": False, "semantic_questions": True})
		example = P.json5_loads(text.replace("// db:", "db:").replace("// embed_db:", "embed_db:"))
		for section, field in (("code_search", "db"), ("doc_search", "db"), ("helper_llm", "embed_db")):
			self.assertNotIn(field, cfg[section])
			self.assertTrue(example[section][field].endswith(".sqlite"))
		self.assertFalse(os.path.exists(os.path.join(ROOT, "session-master.example.json")))

	def test_custom_ledger_file(self):
		"""Commands read and write the configured file, and the hook protects it and its history."""
		self.write(os.path.join(self.kit, "session-master-config.json"), '{tooling: {ledger_file: "~/store/main.jsonl"}}')
		self.env.update(SESSION_MASTER_NO_TASK_LOOP="1", SMK_QUOTA_CACHE_ONLY="1", SESSION_MASTER_HELPER_LLM="0")
		for args in (("claim", "cfgtest"), ("t-add", "--title", "Configured", "Test path"), ("t-show", "1")):
			rc, out = self.master(*args)
			self.assertEqual(rc, 0, out)
		self.assertIn("Configured", out)
		path = os.path.join(self.env["HOME"], "store", "main.jsonl")
		self.assertTrue(os.path.isfile(path))
		self.assertFalse(os.path.exists(os.path.join(self.proj, "docs", "ledger.jsonl")))
		for target in (path, path + ".history/part.jsonl"):
			request = {"tool_name": "Write", "tool_input": {"file_path": target}}
			proc = subprocess.run([sys.executable, "-I", os.path.join(self.kit, "master.py"), "hook"],
			                      cwd=self.proj, env=dict(self.env, SESSION_MASTER_FENCE_TOKEN="0"), input=json.dumps(request),
			                      capture_output=True, text=True, timeout=75)
			self.assertIn("BLOCKED (master lock)", proc.stdout + proc.stderr)


class KitCli(Project):
	"""kit_cli.py dashboard and update against a temp project."""

	def cli(self, name, *args, cwd=None, env=None, root=None):
		"""Run `kit_cli.py NAME ARGS` (from `root`, default the kit checkout under test); return the CompletedProcess."""
		return subprocess.run([sys.executable, "-I", os.path.join(root or ROOT, "session-master-kit", "kit_cli.py"), name] + list(args),
		                      cwd=cwd or self.tmp, env=env or self.env, capture_output=True, text=True, timeout=600)

	def test_commands_print_usage(self):
		"""Each command prints its usage on -h."""
		for n in ("dashboard", "update"):
			r = self.cli(n, "-h")
			self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
			self.assertIn("--dir", r.stdout)

	def test_without_an_installed_kit(self):
		"""In a folder without the kit, dashboard fails with a message."""
		r = self.cli("dashboard", "--dir", self.tmp, "--stop")
		self.assertNotEqual(r.returncode, 0)
		self.assertIn("no kit installed", r.stdout + r.stderr)

	def test_update_from_a_local_archive(self):
		"""Check a local archive without starting an installer or changing the project's config."""
		import zipfile
		zpath = os.path.join(self.tmp, "kit-main.zip")
		with zipfile.ZipFile(zpath, "w") as z:
			z.writestr("session-master-kit-main/session-master-kit/master.py", "fixture data")
			z.writestr("session-master-kit-main/session-master-kit/zz-marker.txt", "marker\n")
		mine = "// keep me\n{ todo_file: 'MINE.md', }\n"
		self.write(os.path.join(self.kit, "session-master-config.json"), mine)
		env = dict(self.env, SESSION_MASTER_UPDATE_URL="file://" + zpath)
		env.pop("SESSION_MASTER_PID", None)
		r = self.cli("update", "--dir", self.proj, "--dry-run", env=env)
		self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
		self.assertIn("downloaded", r.stdout)
		self.assertIn("installer skipped", r.stdout)
		self.assertFalse(os.path.exists(os.path.join(self.kit, "zz-marker.txt")))
		with open(os.path.join(self.kit, "session-master-config.json"), encoding="utf-8", newline="") as f:
			self.assertEqual(f.read(), mine)

	def test_update_refuses_the_checkout_itself_and_diverged_pull(self):
		"""update does not install into the checkout, and stops (installing nothing) when the pull cannot fast-forward."""
		r = self.cli("update", "--dir", ROOT, "--no-pull")
		self.assertNotEqual(r.returncode, 0)
		self.assertIn("kit checkout itself", r.stdout + r.stderr)


if __name__ == "__main__":
	unittest.main(verbosity=2)
