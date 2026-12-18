"""Live scenarios for test-kit-build-stale-quotes-statusline-and-cli.py. Run via integration/run.py."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-build-stale-quotes-statusline-and-cli")
PROJ = base.PROJ
TMP = base.TMP
re = base.re
run = base.run
shutil = base.shutil
subprocess = base.subprocess
time = base.time


class SmallScripts(base.SmallScripts):
	"""Inspect the processes of a running session."""
	def test_session_procs(self):
		"""Descendants of a session pid, a gone session, a detached job process, usage errors."""
		self.assertEqual(run("session-procs.py", [])[0], 2)
		self.assertEqual(run("session-procs.py", ["abc"])[0], 2)
		rc, o, _ = run("session-procs.py", ["2147483000"])
		self.assertIn("is gone", o)
		self.assertEqual(rc, 0)
		if os.name == "nt":
			return
		sess = subprocess.Popen([sys.executable, "-c", "import subprocess,time; subprocess.Popen(['sleep','60']); time.sleep(60)"],
		                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)	# the orphaned `sleep` must not keep a pipe of this test open
		tag = "kitsmalljob%d" % os.getpid()
		other = os.path.join(TMP, "other-project")	# has its own kit: its job of the same name is not listed
		os.makedirs(os.path.join(other, "session-master-kit"))
		open(os.path.join(other, "session-master-kit", "master.py"), "w").close()
		outside = os.path.join(TMP, "outside")
		os.makedirs(outside)
		for mark, cwd in (("-own", PROJ), ("-other", other), ("-outside", outside)):
			subprocess.run(["sh", "-c", "%s -c 'import time; time.sleep(60)' %s >/dev/null 2>&1 &" % (sys.executable, tag + mark)], cwd=cwd,
			               env={k: v for k, v in os.environ.items() if not k.startswith(("SESSION_MASTER", "PWD", "OLDPWD"))})
		try:
			time.sleep(1.0)
			rc, o, _ = run("session-procs.py", [str(sess.pid), tag])
			self.assertEqual(rc, 1)
			self.assertIn("CHILD", o)
			lines = {mark: [l for l in o.splitlines() if l.startswith("DETACHED") and tag + mark in l] for mark in ("-own", "-other", "-outside")}
			self.assertEqual({k: len(v) for k, v in lines.items()}, {"-own": 1, "-other": 0, "-outside": 1}, o)
			self.assertNotIn("outside this project", lines["-own"][0])
			self.assertIn("outside this project", lines["-outside"][0])
			for m in re.finditer(r"DETACHED\s+(\d+)", o):
				try:
					os.kill(int(m.group(1)), 15)
				except OSError:
					pass
		finally:
			sess.kill()
			sess.wait()
			shutil.which("pkill") and subprocess.run(["pkill", "-f", tag])
		rc, o, _ = run("session-procs.py", [str(sess.pid), tag])
		self.assertIn("gone", o)


if __name__ == "__main__":
	cases.run(SmallScripts)
