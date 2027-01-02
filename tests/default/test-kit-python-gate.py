#!/usr/bin/env python3
"""Python 3.12+ gate of kit_loader.py: entry files parse on 3.8, an older Python starts the command again or stops with one line,
hooks never block, the status line prints a short text, and the installer reports the interpreters (OK, INFO, WARN only)."""
import ast
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

PROBE = """import os, sys
path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kit_loader.py")
with open(path, encoding="utf-8") as f:
	exec(compile(f.read(), path, "exec"), {"__name__": "smk_kit_loader", "__file__": path})
print("ran", " ".join(sys.argv[1:]))
"""
FAKE = '#!/bin/sh\necho "fake:$*:$SESSION_MASTER_PYTHON_RESTARTED"\n'


def entry_files():
	"""kit_loader.py, every script of the kit folder that starts with #! and the test runner: the files an old Python reads first."""
	files = [tkit.kit_path("kit_loader.py"), os.path.join(tkit.ROOT, "tests", "run-packs.py")]
	for name in sorted(os.listdir(tkit.KIT)):
		path = os.path.join(tkit.KIT, name)
		if name.endswith(".py") and os.path.isfile(path):
			with open(path, "rb") as f:
				if f.read(2) == b"#!":
					files.append(path)
	return files


class Parse(unittest.TestCase):
	"""What an old Python reads before the gate must parse there."""

	def test_entry_files_parse_on_python_38(self):
		"""Each entry file parses with the Python 3.8 grammar; each kit entry script reaches kit_loader.py."""
		files = entry_files()
		self.assertGreater(len(files), 20)
		for path in files:
			with self.subTest(os.path.basename(path)), open(path, encoding="utf-8") as f:
				text = f.read()
				ast.parse(text, path, feature_version=(3, 8))
				if os.path.basename(path) not in ("kit_loader.py", "git_guard.py"):	# git_guard.py is copied alone next to an agent's git
					self.assertIn("kit_loader.py", text)


class Gate(unittest.TestCase):
	"""kit_loader.py with MIN_PYTHON raised above the running Python, next to small probe scripts."""

	def setUp(self):
		"""Temporary kit folder with the patched loader, probe scripts, and a clean environment."""
		self.tmp = tempfile.mkdtemp(prefix="kit-gate-")
		self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
		self.kit = os.path.join(self.tmp, "session-master-kit")
		self.bin = os.path.join(self.tmp, "bin")
		os.makedirs(self.kit)
		os.makedirs(self.bin)
		with open(tkit.kit_path("kit_loader.py"), encoding="utf-8") as f:
			text = f.read()
		self.assertIn("MIN_PYTHON = (3, 12)", text)
		tkit.write(os.path.join(self.kit, "kit_loader.py"), text.replace("MIN_PYTHON = (3, 12)", "MIN_PYTHON = (99, 0)"))
		for name in ("master.py", "statusline.py", "write-gate-hook.py"):
			tkit.write(os.path.join(self.kit, name), PROBE)
		self.env = {"PATH": self.bin, "HOME": self.tmp}
		if os.name == "nt":
			self.env["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", "")

	def run_probe(self, name, *args, **env):
		"""(exit code, stdout, stderr) of the probe NAME started with `-I -B -X utf8` and the environment plus ENV."""
		r = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", os.path.join(self.kit, name)] + list(args), stdout=subprocess.PIPE,
		                   stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, env=dict(self.env, **env), timeout=300)
		return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")

	def python_state(self):
		"""Folder of the interpreter records of the probe kit."""
		return os.path.join(tkit.kit_state(self.kit, self.env), "python")

	def fake(self, name="fake-python"):
		"""Path of an executable that prints its arguments and the loop guard variable instead of running Python."""
		path = os.path.join(self.bin, name)
		tkit.write(path, FAKE)
		os.chmod(path, 0o755)
		return path

	def test_no_newer_python_stops_with_one_line(self):
		"""A command exits 1, a hook exits 1 with `hook skipped` (never 2), the status line prints a short text and exits 0."""
		guard = {"SESSION_MASTER_PYTHON_RESTARTED": sys.executable}	# as after one restart: no further lookup
		rc, out, err = self.run_probe("master.py", "claim", **guard)
		self.assertEqual((rc, out), (1, ""))
		self.assertEqual(len(err.strip().splitlines()), 1, err)
		self.assertIn("session-master-kit: Python 99.0 or newer needed, this is Python %d.%d" % sys.version_info[:2], err)
		self.assertIn("SESSION_MASTER_PYTHON", err)
		for args in (("write-gate-hook.py",), ("master.py", "prompt-hook")):
			rc, out, err = self.run_probe(*args, **guard)
			self.assertEqual((rc, out), (1, ""), args)
			self.assertIn("session-master-kit hook skipped: Python 99.0", err)
		rc, out, err = self.run_probe("statusline.py", **guard)
		self.assertEqual((rc, out.strip(), err), (0, "SMK: Python 3.12+ needed", ""))
		with open(os.path.join(self.python_state(), "old-run.txt"), encoding="utf-8") as f:
			self.assertIn("Python %d.%d" % sys.version_info[:2], f.read())
		self.assertFalse(os.path.exists(os.path.join(self.kit, ".state")), "nothing is written into the kit folder")

	def test_loop_guard(self):
		"""An interpreter that is also too old runs the command once more, then stops with the line that names it."""
		rc, out, err = self.run_probe("master.py", "version", SESSION_MASTER_PYTHON=sys.executable)
		self.assertEqual((rc, out), (1, ""))
		self.assertIn("(%s)" % sys.executable, err)

	@unittest.skipIf(os.name == "nt", "POSIX exec of a shell script")
	def test_restart_order_and_arguments(self):
		"""SESSION_MASTER_PYTHON first, then the installer's record, then python3.N on PATH; flags and arguments are kept."""
		probe = os.path.join(self.kit, "master.py")
		first, recorded, on_path = self.fake(), self.fake("recorded-python"), self.fake("python3.30")
		self.assertEqual(self.run_probe("master.py", "a", "b c", SESSION_MASTER_PYTHON=first),
		                 (0, "fake:-I -B -X utf8 %s a b c:%s\n" % (probe, first), ""))
		tkit.write(os.path.join(self.python_state(), "interpreter.txt"), recorded + "\n")
		self.assertEqual(self.run_probe("master.py", "x")[1], "fake:-I -B -X utf8 %s x:%s\n" % (probe, recorded))
		os.unlink(recorded)
		self.assertEqual(self.run_probe("master.py", "x")[1], "fake:-I -B -X utf8 %s x:%s\n" % (probe, on_path))

	def test_py_launcher_list(self):
		"""Entries of `py -0p` (new and old launcher format) at 3.12 and newer, oldest first."""
		loader = tkit.load_path("smk_gate_probe", tkit.kit_path("kit_loader.py"))
		out = ("Installed Pythons found by py Launcher for Windows\n -V:3.15 *        C:\\Python 315\\python.exe\n"
		       " -V:3.12          C:\\Python312\\python.exe\n -V:3.9           C:\\Python39\\python.exe\n"
		       " -3.13-64         C:\\Python313\\python.exe\n -V:Other\\X      C:\\X\\python.exe\n")
		self.assertEqual(loader.py_launcher_pythons(out),
		                 ["C:\\Python312\\python.exe", "C:\\Python313\\python.exe", "C:\\Python 315\\python.exe"])
		self.assertEqual(loader.py_launcher_pythons(""), [])


class OldInterpreter(unittest.TestCase):
	"""The real kit on a real older Python, when the machine has one at /usr/bin/python3 (macOS: 3.9)."""

	def test_real_old_python_restarts(self):
		"""`master.py version` on the old Python runs again with this Python and prints the version."""
		old = "/usr/bin/python3"
		if os.name == "nt" or not os.path.isfile(old):
			self.skipTest("no " + old)
		r = subprocess.run([old, "-I", "-c", "import sys; print(sys.version_info < (3, 12))"], stdout=subprocess.PIPE, timeout=150)
		if r.stdout.strip() != b"True":
			self.skipTest(old + " is Python 3.12 or newer")
		env = {"PATH": "/usr/bin:/bin", "HOME": tempfile.gettempdir(), "SESSION_MASTER_PYTHON": sys.executable}
		r = subprocess.run([old, "-I", tkit.kit_path("master.py"), "version"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
		                   stdin=subprocess.DEVNULL, env=env, timeout=300)
		with open(os.path.join(tkit.KIT, "VERSION"), encoding="utf-8") as f:
			version = f.read().strip()
		self.assertEqual(r.returncode, 0, r.stderr)
		self.assertIn(version, r.stdout.decode("utf-8", "replace"))


class Report(unittest.TestCase):
	"""installer.python_report: the lines of install and platform-check."""

	def setUp(self):
		"""Installer module and a temporary kit folder."""
		self.installer = tkit.load("master", register=True)._submod("installer")
		self.dest = os.path.join(tempfile.mkdtemp(prefix="kit-pyreport-"), "session-master-kit")
		self.addCleanup(shutil.rmtree, os.path.dirname(self.dest), ignore_errors=True)
		self.folder = os.path.join(tkit.kit_state(self.dest), "python")
		env = patch.dict(os.environ)
		env.start()
		self.addCleanup(env.stop)
		os.environ.pop("SESSION_MASTER_PYTHON", None)

	def report(self, hook, found="", **kw):
		"""Rows with the hook interpreter HOOK ((version, path) or None) and FOUND as the lookup result of kit_loader."""
		with patch.object(self.installer, "_hook_python", return_value=hook), patch.object(self.installer._KL, "find_python", return_value=found):
			rows = self.installer.python_report(self.dest, **kw)
		self.assertTrue(rows and all(level in ("OK", "INFO", "WARN") for level, _ in rows), rows)
		return rows

	def levels(self, rows, text):
		"""Levels of the rows that contain TEXT."""
		return [level for level, line in rows if text in line]

	def test_record_and_dry_run(self):
		"""A dry run writes nothing; an install records this interpreter outside the project and clears the old-run note."""
		old = ("3.9.6", "/usr/bin/python3")
		rows = self.report(old, record=True, dry=True)
		self.assertEqual(self.levels(rows, "would record " + sys.executable), ["INFO"])
		self.assertEqual(self.levels(rows, "kit scripts start again with " + sys.executable), ["INFO"])
		self.assertFalse(os.path.exists(self.folder))
		tkit.write(os.path.join(self.folder, "old-run.txt"), "2026-01-01 00:00:00 Python 3.9.6 /usr/bin/python3 master.py hook\n")
		self.assertEqual(self.levels(self.report(old), "stopped on an older Python"), ["WARN"])
		rows = self.report(old, record=True)
		self.assertEqual(self.levels(rows, "recorded " + sys.executable), ["INFO"])
		self.assertFalse(os.path.exists(os.path.join(self.folder, "old-run.txt")))
		self.assertEqual(tkit.read(os.path.join(self.folder, "interpreter.txt")).strip(), sys.executable)
		self.assertFalse(os.path.exists(os.path.join(self.dest, ".state")), "nothing is written into the kit folder")
		self.assertEqual(self.levels(self.report(old), "kit scripts start again with " + sys.executable), ["INFO"])

	def test_hook_interpreter_levels(self):
		"""OK for a 3.12+ `python3`, WARN when it does not start, is old with nothing newer, or the record is gone."""
		self.assertEqual(self.levels(self.report(("3.12.0", "/x/python3")), "is Python 3.12.0"), ["OK"])
		self.assertEqual(self.levels(self.report(None), "does not start"), ["WARN"])
		with patch.object(self.installer.PC, "is_windows", return_value=True), patch.object(subprocess, "run", side_effect=[FileNotFoundError(), subprocess.CompletedProcess([], 0, b"3.13.1 C:/Python/python.exe")]):
			self.assertEqual(self.levels(self.installer.python_report(self.dest), "`python` of the hook commands is Python 3.13.1"), ["OK"])
		self.assertEqual(self.levels(self.report(("3.11.9", "/x/python3")), "hooks are skipped with a warning"), ["WARN"])
		self.assertEqual(self.levels(self.report(("3.11.9", "/x/python3"), found="/y/python3.13"), "start again with /y/python3.13"), ["INFO"])
		tkit.write(os.path.join(self.folder, "interpreter.txt"), os.path.join(self.dest, "gone", "python") + "\n")
		self.assertEqual(self.levels(self.report(("3.12.0", "/x/python3")), "no longer exists"), ["WARN"])


if __name__ == "__main__":
	unittest.main()
