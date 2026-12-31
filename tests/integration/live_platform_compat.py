"""Live scenarios for test-kit-platform-compat.py. Run via integration/run.py."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-platform-compat")
PC = base.PC
SLEEP = base.SLEEP
signal = base.signal
subprocess = base.subprocess
tempfile = base.tempfile
time = base.time


class RealProcesses(base.RealProcesses):
	"""Exercise detached processes and process group shutdown."""
	def test_spawn_detached_and_stop(self):
		"""Check reparenting, then exercise stop_process on a directly owned child."""
		with tempfile.TemporaryDirectory() as d:
			stop = os.path.join(d, "stop")
			code = ("import os,sys,time\nend=time.monotonic()+180\n"
			        "while time.monotonic()<end and not os.path.exists(sys.argv[1]): time.sleep(0.05)")
			pid = PC.spawn_detached([sys.executable, "-I", "-c", code, stop], os.path.join(d, "out.log"))
			try:
				self.assertTrue(PC.pid_alive(pid))
				self.assertTrue(PC.pid_running(pid))
				deadline = time.time() + 30
				row = None
				while time.time() < deadline:
					row = PC.process_row(pid)
					if row and row["ppid"] == 1:
						break
					time.sleep(0.1)
				self.assertTrue(row and PC.parent_gone(row))
			finally:
				open(stop, "w").close()
			deadline = time.time() + 30
			while time.time() < deadline and PC.process_row(pid):
				time.sleep(0.1)
			self.assertIsNone(PC.process_row(pid))
		with subprocess.Popen(SLEEP) as child:
			try:
				PC.stop_process(child.pid)
				self.assertIsNotNone(child.wait(timeout=25))
			finally:
				if child.poll() is None:
					child.kill()

	def test_kill_tree_kills_group(self):
		"""kill_tree stops a child started with group_kwargs together with its own child."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		code = "import subprocess,sys,time\nc=subprocess.Popen([sys.executable,'-I','-c','import time;time.sleep(60)',sys.argv[1]])\nprint(c.pid,flush=True)\ntime.sleep(60)"
		proc = subprocess.Popen([sys.executable, "-I", "-c", code, tmp.name], stdout=subprocess.PIPE, **PC.group_kwargs())
		grand = int(proc.stdout.readline())
		try:
			PC.kill_tree(proc)
			proc.wait(timeout=25)
			deadline = time.time() + 30
			while time.time() < deadline and PC.pid_alive(grand) and PC.process_row(grand):
				time.sleep(0.1)
			self.assertIsNone(PC.process_row(grand))
		finally:
			proc.stdout.close()
			base.tkit.signal_fixture(grand, getattr(signal, "SIGKILL", signal.SIGTERM), tmp.name)


if __name__ == "__main__":
	cases.run(RealProcesses)
