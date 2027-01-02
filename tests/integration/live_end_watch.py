"""Live scenarios for test-kit-system-calls.py: real pauses which end with a process. Run via integration/run.py."""
import contextlib
import io
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-system-calls")
PC, MAC, WAKES, end, registry, sleeper = base.PC, base.MAC, base.WAKES, base.end, base.registry, base.sleeper
agent_commands, overview, server_guard = base.agent_commands, base.overview, base.server_guard


class EndWatch(unittest.TestCase):
	"""The pause ends with the process, and only then."""

	def ending(self, seconds=0.4):
		"""A process that ends after SECONDS and is reaped then."""
		child = sleeper(seconds)
		reaper = threading.Thread(target=child.wait)
		reaper.start()
		self.addCleanup(reaper.join)
		self.reaped = reaper.join	# the watch can tell the end before the process is reaped
		return child.pid

	def quick(self, call):
		"""The answer of CALL, which must come long before its pause of 20 s is over."""
		start = time.monotonic()
		answer = call()
		self.assertLess(time.monotonic() - start, 25)
		return answer

	@unittest.skipUnless(WAKES, "no such call on this system")
	def test_the_end_ends_the_pause_once(self):
		watch, pid, other = PC.EndWatch(), self.ending(), sleeper()
		self.addCleanup(end, other)
		self.assertIs(self.quick(lambda: watch.wait([other.pid, pid], 100)), True)
		self.reaped()
		self.assertIs(PC.pid_alive(pid), False)
		start = time.monotonic()
		self.assertIs(watch.wait([pid], 0.3), False)	# no loop without a pause around an ended process
		self.assertGreaterEqual(time.monotonic() - start, 0.25)
		self.assertIs(self.quick(lambda: PC.EndWatch().wait([pid], 100)), True)	# ended between the look and the pause

	def test_the_time_is_kept_and_nothing_stays_open(self):
		folder = "/dev/fd" if MAC else "/proc/self/fd"
		count = lambda: len(os.listdir(folder)) if os.path.isdir(folder) else 0
		watch = PC.EndWatch()
		watch.wait([os.getpid()], 0.01)
		before = count()
		start = time.monotonic()
		for _ in range(20):
			self.assertIs(watch.wait([os.getpid(), os.getppid()], 0.02), False)
		self.assertTrue(0.35 <= time.monotonic() - start < 60)
		self.assertEqual(count(), before)

	@unittest.skipUnless(WAKES, "no such call on this system")
	def test_the_loops(self):
		"""proc-wait, its bounded form and the watch over an adopted server see an end long before their next look."""
		out = io.StringIO()
		with contextlib.redirect_stdout(out):
			self.assertEqual(self.quick(lambda: agent_commands.one_wait([self.ending()], None, None, 150, every=100)), 0)
			adopted = server_guard._Adopted({"state": tempfile.gettempdir(), "project": base.ROOT}, {"pid": self.ending(), "port": 1}, None)
			with mock.patch.object(server_guard, "POLL", 100):
				self.assertIsNone(self.quick(adopted.wait))
			with registry([]):
				self.quick(lambda: overview.proc_wait([self.ending()]))
		self.assertIn("ENDED pid", out.getvalue())

	def test_the_file_is_still_looked_at(self):
		with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as out:
			log = os.path.join(tmp, "log")
			timer = threading.Timer(0.3, lambda: Path(log).write_text("READY\n"))
			timer.start()
			self.assertEqual(self.quick(lambda: agent_commands.one_wait([os.getpid()], log, re.compile("READY"), 30, every=0.1)), 0)
			timer.join()
		self.assertIn("match", out.getvalue())


if __name__ == "__main__":
	cases.run(EndWatch)
