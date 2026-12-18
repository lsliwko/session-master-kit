"""Live scenarios for test-kit-search-index-plugins-and-session-stats.py. Run via integration/run.py."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-search-index-plugins-and-session-stats")
FakeApi = base.FakeApi
KIT = base.KIT
ROOT = base.ROOT
contextlib = base.contextlib
env_for = base.env_for
fresh = base.fresh
io = base.io
json = base.json
kit_copy = base.kit_copy
load = base.load
subprocess = base.subprocess
time = base.time
write = base.write


class Plugins(base.Plugins):
	"""Check that keep-awake cleanup leaves unrelated processes alone."""
	def test_d2_keep_awake_never_signals_an_unrelated_process(self):
		"""A stored pid that belongs to some other process is not stopped by `keep-awake stop`."""
		other = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(60)"])
		try:
			state = fresh("ka-state")
			api = FakeApi(state, fresh("ka-proj"))
			load("keep_awake_t256", os.path.join(kit_copy(), "plugins", "keep_awake.py")).register(api)
			write(os.path.join(state, "plugins", "plugin", "keep-awake.json"), json.dumps({"pid": other.pid, "until": time.time() - 5}))
			with contextlib.redirect_stdout(io.StringIO()):
				api.commands["keep-awake"](["stop"])
			time.sleep(0.5)
			self.assertIsNone(other.poll(), "the unrelated process was signalled")
		finally:
			other.kill()
			other.wait()


class IndexWatch(unittest.TestCase):
	"""D41 (index-watch.py)."""

	def test_d41_two_starts_run_one_watcher(self):
		"""Two `start` commands at the same time start exactly one watcher."""
		proj, state, rag = fresh("iw-proj"), fresh("iw-state"), fresh("iw-rag")
		write(os.path.join(proj, ".claude", "x"), "")
		env = env_for(proj, state, rag)
		script = os.path.join(KIT, "index-watch.py")
		try:
			procs = [subprocess.Popen([sys.executable, "-I", script, "start", "--every", "60"], cwd=proj, env=env, stdout=subprocess.PIPE,
			                          stderr=subprocess.STDOUT, text=True) for _ in range(2)]
			outs = [p.communicate(timeout=60)[0] for p in procs]
			self.assertEqual(sum(1 for o in outs if "started pid" in o), 1, outs)
		finally:
			subprocess.run([sys.executable, "-I", script, "stop"], cwd=proj, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)

class Suite(base.Suite):
	"""Verify that the script suite exits when its child exits."""
	def test_d21_small_scripts_test_ends_when_its_process_ends(self):
		"""Through a pipe, tests/integration/live_session_procs.py ends in well under the 60 s of an orphaned `sleep`."""
		t0 = time.time()
		r = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tests", "integration", "live_session_procs.py"), ROOT], stdout=subprocess.PIPE,
		                   stderr=subprocess.STDOUT, timeout=300)
		self.assertEqual(r.returncode, 0, r.stdout[-500:])
		self.assertLess(time.time() - t0, 40)


if __name__ == "__main__":
	cases.run(Plugins, IndexWatch, Suite)
