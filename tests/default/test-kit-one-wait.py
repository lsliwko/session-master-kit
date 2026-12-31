#!/usr/bin/env python3
"""One blocking wait (`master.py proc-wait --file/--match/--timeout`) and the command output limit of Claude agents.
Usage: python3 test-kit-one-wait.py [KIT_PROJECT_ROOT]"""
import contextlib
import io
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
KIT = os.path.join(ROOT, "session-master-kit")


class OneWait(unittest.TestCase):
	def setUp(self):
		self.tmp = tempfile.TemporaryDirectory()
		self.addCleanup(self.tmp.cleanup)
		self.dir = Path(self.tmp.name)
		self.env = {k: v for k, v in os.environ.items() if not k.startswith(("SESSION_MASTER_", "CLAUDE"))}
		self.env.update(CLAUDE_PROJECT_DIR=str(self.dir), SESSION_MASTER_DIR=str(self.dir / "state"), MASTER_NO_CAFFEINE="1")

	def wait(self, *args):
		return subprocess.run([sys.executable, "-I", os.path.join(KIT, "master.py"), "proc-wait", *map(str, args)],
		                      env=self.env, cwd=self.dir, capture_output=True, text=True, timeout=300)

	def check(self, done, code, start):
		self.assertEqual((done.returncode, len(done.stdout.splitlines())), (code, 1), done.stdout + done.stderr)
		self.assertTrue(done.stdout.startswith(start), done.stdout)

	def test_match_present(self):
		log = self.dir / "s.md"
		log.write_text("start\n12:00 STATUS: DONE")	# no final newline
		done = self.wait("--file", log, "--match", "STATUS: DONE$", "--timeout", 150)
		self.check(done, 0, "WAIT: match in")
		self.assertIn("12:00 STATUS: DONE", done.stdout)

	def test_match_later_in_a_new_file(self):
		log = self.dir / "late.log"
		timer = threading.Timer(1.5, lambda: log.write_text("one\nREADY 7\n"))
		timer.start()
		self.addCleanup(timer.cancel)
		self.check(self.wait("--file", log, "--match", r"READY \d", "--timeout", 150), 0, "WAIT: match in")

	def test_unfinished_line_completed(self):
		log = self.dir / "part.log"
		log.write_text("REA")
		def finish():
			with open(log, "a") as f:
				f.write("DY\n")
		timer = threading.Timer(1.5, finish)
		timer.start()
		self.addCleanup(timer.cancel)
		self.check(self.wait("--file", log, "--match", "^READY$", "--timeout", 150), 0, "WAIT: match in")

	def test_process_ends(self):
		child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1.5)"])
		threading.Thread(target=child.wait, daemon=True).start()
		self.check(self.wait(child.pid, "--timeout", 150), 0, "WAIT: pid %d ended" % child.pid)

	def test_time_limit(self):
		self.check(self.wait(os.getpid(), "--timeout", 1), 3, "WAIT: time limit of 1 s")
		self.check(self.wait("--file", self.dir / "none", "--match", "x", "--timeout", 0), 3, "WAIT: time limit")

	def test_bad_arguments(self):
		for args in (("--file", "f"), ("--match", "x"), ("--timeout", 5), ("1", "--timeout", "soon"), ("--file", "f", "--match", "("),
		             ("abc", "--timeout", 1), ("0", "--timeout", 1), ("1", "--timeout", "-1")):
			done = self.wait(*args)
			self.assertEqual((done.returncode, done.stdout), (2, ""), (args, done.stderr))


class InProcess(unittest.TestCase):
	"""one_wait alone: no kit project is needed."""

	def setUp(self):
		sys.path.insert(0, KIT)
		self.addCleanup(sys.path.remove, KIT)
		import master  # noqa: F401  (sets up the kit's modules)
		from smk.cli import agent_commands
		self.wait = agent_commands.one_wait

	def test_a_rewritten_file_is_read_from_its_start(self):
		with tempfile.TemporaryDirectory() as tmp:
			log = Path(tmp, "log")
			log.write_text("a long first line\n")
			rewrite = lambda _s: log.write_text("READY\n")
			with patch("time.sleep", rewrite), contextlib.redirect_stdout(io.StringIO()):
				self.assertEqual(self.wait([], str(log), re.compile("READY"), 2, every=0.01), 0)

	@unittest.skipIf(sys.platform == "win32", "no zombies on Windows")
	def test_a_zombie_has_ended(self):
		child = subprocess.Popen([sys.executable, "-c", "print(1)"], stdout=subprocess.PIPE)
		self.addCleanup(child.wait)
		with child.stdout:
			child.stdout.read()	# its output is closed: it has ended or is about to
		with contextlib.redirect_stdout(io.StringIO()) as out:
			self.assertEqual(self.wait([child.pid], None, None, 25, every=0.05), 0)
		self.assertIn("ended", out.getvalue())


class OutputLimit(unittest.TestCase):
	def env_of(self, base):
		sys.path.insert(0, KIT)
		try:
			import providers
			return providers.get_provider("claude").agent_environment(base, {})
		finally:
			sys.path.remove(KIT)

	def test_default(self):
		self.assertEqual(self.env_of({}).get("BASH_MAX_OUTPUT_LENGTH"), "10000")

	def test_a_set_value_wins(self):
		self.assertEqual(self.env_of({"BASH_MAX_OUTPUT_LENGTH": "25000"}).get("BASH_MAX_OUTPUT_LENGTH"), "25000")

	def test_ground_rules_name_both(self):
		text = Path(KIT, "templates", "agent-ground-rules.md").read_text(encoding="utf-8")
		for word in ("log file", "`tail` and `grep`", "master.py proc-wait", "sleep loop"):
			self.assertIn(word, text)


if __name__ == "__main__":
	unittest.main()
