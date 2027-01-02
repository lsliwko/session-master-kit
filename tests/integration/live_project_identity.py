"""Live scenarios for test-kit-project-identity.py. Run via integration/run.py."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-project-identity")
A = base.A
B = base.B
KIDS = base.KIDS
SRC = base.SRC
T = base.T
WIN = base.WIN
child = base.child
env = base.env
get = base.get
mock = base.mock
put = base.put
start_of = base.start_of
subprocess = base.subprocess
time = base.time
tearDownModule = base.tearDownModule


def setUpModule():
	"""Bind the master after the fixture creates it."""
	global M
	base.setUpModule()
	M = base.M


class RecordedProcesses(base.RecordedProcesses):
	"""Check ownership of recorded keep-awake processes."""
	def test_caffeine(self):
		"""`caffeine stop` ends the recorded process only; a process named by an old record without a start time is left alone: its number may belong to another one."""
		tool = mock.patch.object(M, "keepawake_argv", return_value=[sys.executable, "-c", "pass"])	# a system without a keep-awake tool does nothing
		tool.start()
		self.addCleanup(tool.stop)
		other = child(B, M.KEEPAWAKE_MARKER)
		start = start_of(other.pid)
		self.assertTrue(start)
		put(M.CAFFEINE, {"pid": other.pid, "lstart": "Mon Jan  1 00:00:00 2001" if not start.isdigit() else "1", "until": time.time() + 9999})
		M.caffeine(0, quiet=True)
		time.sleep(0.3)
		self.assertIsNone(other.poll(), "the process of another project was ended")
		self.assertTrue(M.keepawake_alive(other.pid, start))
		put(M.CAFFEINE, {"pid": other.pid, "lstart": start, "until": time.time() + 9999})
		M.caffeine(0, quiet=True)
		other.wait(timeout=75)
		old = child(A, M.KEEPAWAKE_MARKER)
		put(M.CAFFEINE, {"pid": old.pid, "until": time.time() + 9999})
		M.caffeine(0, quiet=True)
		time.sleep(0.3)
		self.assertIsNone(old.poll(), "a process named by a record without a start time was ended")
		self.assertEqual(get(M.CAFFEINE), {})

	def test_caffeine_record(self):
		"""A start records the start time, and a Python child names the project on its command line."""
		argv = [sys.executable, "-c", "import time;time.sleep(60)  # " + M.KEEPAWAKE_MARKER]
		with mock.patch.object(M, "keepawake_argv", return_value=argv):
			M.caffeine(5, quiet=True)
		rec = get(M.CAFFEINE)
		try:
			time.sleep(0.5)
			self.assertTrue(M.PC.names_path(M.PC.command_line_of(rec["pid"]), A))
			if not WIN:	# the process table of Windows may be one second old
				self.assertTrue(M.same_start(rec["lstart"], start_of(rec["pid"])))
		finally:
			with mock.patch.object(M, "keepawake_argv", return_value=argv):
				M.caffeine(0, quiet=True)


if __name__ == "__main__":
	cases.run(RecordedProcesses)
