"""Live scenarios for test-kit-parallel-test-runner.py. Run via integration/run.py."""
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-parallel-test-runner")
HERE = base.HERE
RP = base.RP
subprocess = base.subprocess
time = base.time


class Parallel(base.Parallel):
	"""Check parallel runner timeouts, termination and sandbox cleanup."""
	def setUp(self):
		"""Add the hanging child only in the timeout and signal tests."""
		super().setUp()
		with open(os.path.join(self.kit, "tests", "c-hang.py"), "w") as f:
			f.write("import time\nprint('ready', flush=True)\ntime.sleep(60)\n")

	def test_pass_fail_timeout_and_cleanup(self):
		"""Exit codes and output are kept, a hang is killed with rc 124, the sandbox root is empty after each file, results land in --out."""
		out = os.path.join(self.base, "out")
		os.makedirs(out)
		r = self.runner(out, timeout=3)
		ok = r.run([("a-pass.py", [], ["$P"]), ("b-fail.py", [], []), ("c-hang.py", [], [])])
		self.assertFalse(ok)
		res = {n: (rc, o) for n, rc, _s, o in r.results}
		self.assertEqual(res["a-pass.py"][0], 0)
		self.assertIn("ok True", res["a-pass.py"][1])
		self.assertIn(os.path.join("kit"), res["a-pass.py"][1])
		self.assertEqual(res["b-fail.py"][0], 3)
		self.assertIn("boom", res["b-fail.py"][1])
		self.assertEqual(res["c-hang.py"][0], 124)
		self.assertIn("TIMEOUT", res["c-hang.py"][1])
		self.assertEqual(open(os.path.join(out, "b-fail.py.rc")).read(), "3")
		self.assertIn("boom", open(os.path.join(out, "b-fail.py.out")).read())
		self.assertEqual(os.listdir(r.root), ["run.pid"], "sandboxes are deleted")
		r.cleanup()
		self.assertFalse(os.path.exists(r.root))

	def test_sigterm_deletes_sandboxes(self):
		"""SIGTERM during a run stops the hanging file and removes the whole temp root."""
		import signal
		env = dict(os.environ, TMPDIR=self.tmp)
		suite = os.path.join(self.base, "suite.sh")
		open(suite, "w").write('python3 "$P/tests/c-hang.py"\n')
		p = subprocess.Popen([sys.executable, "-I", os.path.join(HERE, "run-parallel.py"), "--kit", self.kit, "--suite", suite], env=env,
		                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
		for _ in range(500):
			if any(b"ready" in log.read_bytes() for log in Path(self.tmp).glob("smkt-*/w*/out.txt")):
				break
			time.sleep(0.1)
		else:
			p.terminate()
			p.communicate(timeout=150)
			self.fail("hanging child never started")
		p.send_signal(signal.SIGTERM)
		p.communicate(timeout=150)
		self.assertEqual(os.listdir(self.tmp), [])

	def killed_run(self):
		"""Start run-parallel.py on the hanging file, kill it without a chance to clean up and return the name of its run folder."""
		suite = os.path.join(self.base, "suite.sh")
		with open(suite, "w") as f:
			f.write('python3 "$P/tests/c-hang.py"\n')
		p = subprocess.Popen([sys.executable, "-I", os.path.join(HERE, "run-parallel.py"), "--kit", self.kit, "--suite", suite],
		                     env=dict(os.environ, TMPDIR=self.tmp, TEMP=self.tmp, TMP=self.tmp), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
		end = time.time() + 300
		while time.time() < end and not [d for d in os.listdir(self.tmp) if os.path.isfile(os.path.join(self.tmp, d, "run.pid"))]:
			time.sleep(0.1)
		p.kill()
		p.wait()
		return os.listdir(self.tmp)

	def test_next_run_removes_a_killed_one(self):
		"""The folder of a killed run goes at the next start; a running one, another checkout's and a new one without a process id stay."""
		dead = self.killed_run()
		self.assertEqual(len(dead), 1)
		prefix = dead[0][:-8]
		running = RP.run_folder(self.tmp)
		self.assertFalse(os.path.exists(os.path.join(self.tmp, dead[0])))
		self.assertTrue(os.path.basename(running).startswith(prefix))
		with open(os.path.join(running, "run.pid")) as f:
			self.assertEqual(f.read(), str(os.getpid()))
		other = os.path.join(self.tmp, "smkt-00000000-abcdefgh")
		fresh, old, damaged = (os.path.join(self.tmp, prefix + n) for n in ("fresh000", "old00000", "damaged0"))
		for d in (other, fresh, old, damaged):
			os.makedirs(os.path.join(d, "x"))
		with open(os.path.join(damaged, "run.pid"), "w") as f:
			f.write("no number")
		for d in (other, old, damaged):
			os.utime(d, (time.time() - 2 * RP.ORPHAN_S,) * 2)
		again = RP.run_folder(self.tmp)
		self.assertEqual(sorted(os.listdir(self.tmp)), sorted(os.path.basename(d) for d in (running, again, other, fresh)))


if __name__ == "__main__":
	cases.run(Parallel)
