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
	"""Check ownership of recorded keep-awake and plugin processes."""
	def test_caffeine(self):
		"""`caffeine stop` ends the recorded process only; an old record without a start time is compared by its command line."""
		tool = mock.patch.object(M, "keepawake_argv", return_value=["unused"])	# a system without a keep-awake tool does nothing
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
		for rec in ({"pid": other.pid, "lstart": start}, {"pid": child(A, M.KEEPAWAKE_MARKER).pid}):
			put(M.CAFFEINE, dict(rec, until=time.time() + 9999))
			M.caffeine(0, quiet=True)
			proc = next(p for p in KIDS if p.pid == rec["pid"])
			proc.wait(timeout=15)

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

	def test_plugin(self):
		"""Parallel starts of the keep-awake plugin leave one process; a reused process id is not stopped."""
		state = os.path.join(T, "state-plugin")
		os.makedirs(state, exist_ok=True)
		code = """import importlib.util as u,json,os,sys
def load(n,p):
	s=u.spec_from_file_location(n,p);m=u.module_from_spec(s);sys.modules[n]=m;s.loader.exec_module(m);return sys.modules[n]
pc=load("smk_platform_compat",os.path.join(sys.argv[1],"platform_compat.py"))
pc.keepawake_python_argv=lambda s:[sys.executable,"-c","import time;time.sleep(60)  # "+pc.KEEPAWAKE_MARKER]
cmds={}
class Api:
	project_dir=sys.argv[3]
	config=staticmethod(lambda:{})
	state_path=staticmethod(lambda n:os.path.join(sys.argv[4],n))
	command=staticmethod(lambda n,f,**k:cmds.update({n:f}))
	log=on_claim=on_status=on=staticmethod(lambda *a:None)
load("ka",sys.argv[2]).register(Api)
sys.stdin.read()
sys.exit(cmds["keep-awake"](sys.argv[5:]))"""
		args = [sys.executable, "-I", "-c", code, os.path.join(A, "session-master-kit"), os.path.join(SRC, "examples", "plugins", "keep_awake.py"), A, state]

		def plugin(*words, count=1):
			"""Run the plugin command WORDS in COUNT processes at the same time; return the outputs."""
			procs = [subprocess.Popen(args + list(words), env=env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE) for _ in range(count)]
			for p in procs:
				p.stdin.close()
			out = [p.stdout.read().decode() for p in procs]
			for p in procs:
				p.stdout.close()
				self.assertEqual(p.wait(), 0)
			return out
		out = plugin("30", count=8)
		rec = get(os.path.join(state, "keep-awake.json"))
		self.assertEqual(len([o for o in out if "already on" in o]), 7, out)
		self.assertTrue(all("pid %d" % rec["pid"] in o for o in out), out)
		self.assertIn("pid %d" % rec["pid"], plugin("status")[0])
		self.assertTrue(M.PC.names_path(M.PC.command_line_of(rec["pid"]), A))
		other = child(B, M.KEEPAWAKE_MARKER)
		put(os.path.join(state, "keep-awake.json"), {"pid": other.pid, "lstart": "1", "until": time.time() + 999})
		plugin("stop")
		time.sleep(0.3)
		self.assertIsNone(other.poll(), "the process of another project was ended")
		put(os.path.join(state, "keep-awake.json"), rec)
		plugin("stop")
		end = time.time() + 15
		while M.PC.pid_running(rec["pid"]) and time.time() < end:
			time.sleep(0.1)
		self.assertFalse(M.PC.pid_running(rec["pid"]))


if __name__ == "__main__":
	cases.run(RecordedProcesses)
