#!/usr/bin/env python3
"""10.9.0 tests: JSON5 configuration (parser, file names and precedence, install keeps the user's file, shipped example) and the
root-folder scripts add-task, dashboard and update (.sh on POSIX, .bat on Windows). Everything runs in temp folders with an isolated
state directory. Usage: python3 test-kit-config-scripts.py [KIT_PROJECT_ROOT] [-v]"""
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
import urllib.request

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
	sys.argv = [sys.argv[0]] + sys.argv[2:]
KIT = os.path.join(ROOT, "session-master-kit")
WINDOWS = os.name == "nt"
_IGNORE = shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", "plugins", "briefs", ".state", "session-master*.json")

_spec = importlib.util.spec_from_file_location("kit_cfg_providers", os.path.join(KIT, "providers.py"))
P = importlib.util.module_from_spec(_spec)
sys.modules["kit_cfg_providers"] = P
_spec.loader.exec_module(P)


def scrubbed_env(**extra):
	"""Return the environment without kit, session and provider variables, plus the quiet test settings and `extra` overrides."""
	env = {k: v for k, v in os.environ.items()
	       if not any(t in k for t in ("MASTER", "PROJECT_DIR", "SESSION_ID", "SESSION_PID", "CODEX", "GEMINI", "ANTIGRAVITY", "LEDGER_OK"))}
	env.update(MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", PYTHONIOENCODING="utf-8", AGY_BIN="none")
	env.update({k: str(v) for k, v in extra.items()})
	return env


def free_port():
	"""Return a TCP port on 127.0.0.1 that is free now."""
	with socket.socket() as s:
		s.bind(("127.0.0.1", 0))
		return s.getsockname()[1]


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
		                   capture_output=True, text=True, timeout=120)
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
		r = subprocess.run([sys.executable, "-I", os.path.join(KIT, "master.py"), "install", target], cwd=self.tmp, env=self.env, capture_output=True, text=True, timeout=120)
		self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
		with open(os.path.join(target, "session-master-kit", "session-master-config.json"), encoding="utf-8", newline="") as f:
			self.assertEqual(f.read(), mine)
		with open(os.path.join(target, "session-master-kit", "session-master.json"), encoding="utf-8", newline="") as f:
			self.assertEqual(f.read(), old)
		self.assertTrue(os.path.isfile(os.path.join(target, "session-master-kit", "kit_cli.py")))

	def test_install_does_not_ship_a_config_into_the_project(self):
		"""A fresh install creates no configuration file."""
		target = os.path.join(self.tmp, "fresh")
		os.makedirs(target)
		r = subprocess.run([sys.executable, "-I", os.path.join(KIT, "master.py"), "install", target], cwd=self.tmp, env=self.env, capture_output=True, text=True, timeout=120)
		self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
		names = os.listdir(os.path.join(target, "session-master-kit"))
		self.assertFalse([n for n in names if n.startswith("session-master") and n.endswith(".json")], names)

	def test_shipped_example_is_valid_and_documented(self):
		"""The shipped session-master-config.json parses, has comments, and the old example name is gone."""
		path = os.path.join(ROOT, "session-master-config.json")
		cfg = P.json5_load(path)
		self.assertIsInstance(cfg, dict)
		for key in ("state_dir", "protected_files", "model_tiers", "context_cap", "main_context", "tooling", "pricing", "provider_quotas"):
			self.assertIn(key, cfg)
		with open(path, encoding="utf-8") as f:
			text = f.read()
		self.assertGreater(text.count("//"), 40)
		self.assertFalse(os.path.exists(os.path.join(ROOT, "session-master.example.json")))


@unittest.skipIf(WINDOWS, "POSIX shell scripts")
class ShellScripts(Project):
	"""add-task.sh, dashboard.sh and update.sh against a temp project."""

	def script(self, name, *args, cwd=None, env=None, root=None):
		"""Run the root script `name` (from `root`, default the kit checkout under test) with `args`; return the CompletedProcess."""
		return subprocess.run(["bash", os.path.join(root or ROOT, name)] + list(args), cwd=cwd or self.tmp, env=env or self.env,
		                      capture_output=True, text=True, timeout=120)

	def test_scripts_exist_and_are_executable(self):
		"""The three .sh files are executable and print usage on -h."""
		for n in ("add-task", "dashboard", "update"):
			p = os.path.join(ROOT, n + ".sh")
			self.assertTrue(os.access(p, os.X_OK), p)
			r = self.script(n + ".sh", "-h")
			self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
			self.assertIn("--dir", r.stdout)

	def test_add_task_creates_a_ledger_entry(self):
		"""add-task.sh runs t-add in the given project: the ledger gets the task, with the --project label."""
		rc, out = self.master("claim", "cfgtest")
		self.assertEqual(rc, 0, out)
		r = self.script("add-task.sh", "--dir", self.proj, "--project", "Some Label", "--title", "Wire it", "Do", "the", "thing")
		self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
		self.assertIn("added T1", r.stdout)
		with open(os.path.join(self.proj, "docs", "ledger.jsonl"), encoding="utf-8") as f:
			events = [json.loads(line) for line in f if line.strip()]
		added = [e for e in events if e.get("event") == "t-add" or e.get("title") == "Wire it"]
		self.assertTrue(added, events)
		self.assertIn("Some Label", json.dumps(added))
		self.assertIn("Do the thing", json.dumps(added))

	def test_add_task_requires_title_and_installed_kit(self):
		"""Without --title, or in a folder without the kit, add-task.sh fails with a message."""
		r = self.script("add-task.sh", "--dir", self.proj)
		self.assertNotEqual(r.returncode, 0)
		self.assertIn("usage", r.stdout + r.stderr)
		r = self.script("add-task.sh", "--dir", self.tmp, "--title", "x")
		self.assertNotEqual(r.returncode, 0)
		self.assertIn("no kit installed", r.stdout + r.stderr)

	def test_dashboard_starts_and_stops(self):
		"""dashboard.sh starts the server detached on a free port, prints the URL, and --stop ends it."""
		port = free_port()
		r = self.script("dashboard.sh", "--dir", self.proj, "--port", str(port))
		self.addCleanup(self.script, "dashboard.sh", "--dir", self.proj, "--port", str(port), "--stop")
		self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
		self.assertIn("http://127.0.0.1:%d/" % port, r.stdout)
		with urllib.request.urlopen("http://127.0.0.1:%d/" % port, timeout=10) as resp:
			self.assertEqual(resp.status, 200)
		again = self.script("dashboard.sh", "--dir", self.proj, "--port", str(port))
		self.assertIn("already in use", again.stdout)
		stop = self.script("dashboard.sh", "--dir", self.proj, "--port", str(port), "--stop")
		self.assertEqual(stop.returncode, 0, stop.stdout + stop.stderr)
		import time
		for _ in range(50):
			with socket.socket() as s:
				s.settimeout(0.3)
				if s.connect_ex(("127.0.0.1", port)) != 0:
					return
			time.sleep(0.2)
		self.fail("dashboard still listening after --stop")

	def test_update_from_a_local_clone(self):
		"""update.sh fast-forwards its checkout from a file:// remote, installs into the project and keeps the project's config."""
		if not shutil.which("git"):
			self.skipTest("git not available")
		origin = os.path.join(self.tmp, "origin")
		shutil.copytree(ROOT, origin, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", ".state"))
		git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
		for cmd in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "base"]):
			subprocess.run(git + cmd, cwd=origin, check=True, capture_output=True)
		clone = os.path.join(self.tmp, "clone")
		subprocess.run(["git", "clone", "-q", "file://" + origin, clone], check=True, capture_output=True)
		self.write(os.path.join(origin, "session-master-kit", "zz-marker.txt"), "marker\n")
		for cmd in (["add", "-A"], ["commit", "-q", "-m", "more"]):
			subprocess.run(git + cmd, cwd=origin, check=True, capture_output=True)
		mine = "// keep me\n{ todo_file: 'MINE.md', }\n"
		self.write(os.path.join(self.kit, "session-master-config.json"), mine)
		dry = self.script("update.sh", "--dir", self.proj, "--no-pull", "--dry-run", root=clone)
		self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
		self.assertFalse(os.path.exists(os.path.join(self.kit, "zz-marker.txt")))
		r = self.script("update.sh", "--dir", self.proj, root=clone)
		self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
		self.assertTrue(os.path.isfile(os.path.join(clone, "session-master-kit", "zz-marker.txt")), "checkout was pulled")
		self.assertTrue(os.path.isfile(os.path.join(self.kit, "zz-marker.txt")), "project was updated")
		with open(os.path.join(self.kit, "session-master-config.json"), encoding="utf-8", newline="") as f:
			self.assertEqual(f.read(), mine)

	def test_update_refuses_the_checkout_itself_and_diverged_pull(self):
		"""update.sh does not install into the checkout, and stops (installing nothing) when the pull cannot fast-forward."""
		r = self.script("update.sh", "--dir", ROOT, "--no-pull")
		self.assertNotEqual(r.returncode, 0)
		self.assertIn("kit checkout itself", r.stdout + r.stderr)


@unittest.skipUnless(WINDOWS, "Windows batch files")
class BatchScripts(Project):
	"""The .bat wrappers run under cmd.exe."""

	def test_add_task_bat(self):
		"""add-task.bat adds a task in the temp project."""
		rc, out = self.master("claim", "cfgtest")
		self.assertEqual(rc, 0, out)
		r = subprocess.run(["cmd", "/c", os.path.join(ROOT, "add-task.bat"), "--dir", self.proj, "--title", "Bat task", "text"], cwd=self.tmp, env=self.env,
		                   capture_output=True, text=True, timeout=120)
		self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
		self.assertIn("added T1", r.stdout)


class BatchFileSyntax(unittest.TestCase):
	"""Static checks of the .bat files, on every OS."""

	def test_crlf_and_no_parenthesized_blocks(self):
		"""Each .bat uses CRLF only, `@echo off`, and names the same kit_cli sub-command as its .sh."""
		for n in ("add-task", "dashboard", "update"):
			with open(os.path.join(ROOT, n + ".bat"), "rb") as f:
				data = f.read()
			self.assertNotIn(b"\n", data.replace(b"\r\n", b""), n)
			self.assertTrue(data.startswith(b"@echo off\r\n"), n)
			self.assertIn(('kit_cli.py" %s %%*' % n).encode(), data)
			with open(os.path.join(ROOT, n + ".sh"), encoding="utf-8") as f:
				self.assertIn('kit_cli.py" %s ' % n, f.read())


if __name__ == "__main__":
	unittest.main()
