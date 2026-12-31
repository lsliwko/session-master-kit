"""Live scenarios for test-kit-build-stale-quotes-statusline-and-cli.py. Run via integration/run.py."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-build-stale-quotes-statusline-and-cli")
PROJ = base.PROJ
TMP = base.TMP
run = base.run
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
		pc = base.tkit.load("platform_compat")
		sess = subprocess.Popen([sys.executable, "-c", "import subprocess,time; subprocess.Popen(['sleep','300']); time.sleep(300)"],
		                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **pc.group_kwargs())
		tag = "kitsmalljob%d" % os.getpid()
		other = os.path.join(TMP, "other-project")	# has its own kit: its job of the same name is not listed
		os.makedirs(os.path.join(other, "session-master-kit"))
		open(os.path.join(other, "session-master-kit", "master.py"), "w").close()
		outside = os.path.join(TMP, "outside")
		os.makedirs(outside)
		marker = os.path.join(TMP, "detached.running")
		open(marker, "w").close()
		try:
			for mark, cwd in (("-own", PROJ), ("-other", other), ("-outside", outside)):
				# Keep the job name visible in short process listings on both Linux and macOS.
				name = tag + mark + ".py"
				with open(os.path.join(cwd, name), "w") as f:
					f.write("import os, sys, time\nfor _ in range(600):\n"
					        "    if not os.path.exists(sys.argv[1]): break\n    time.sleep(0.1)\n")
				subprocess.check_call(["sh", "-c", '"$@" >/dev/null 2>&1 &', "sh", sys.executable, name, marker],
				                      cwd=cwd, env={k: v for k, v in os.environ.items() if not k.startswith(("SESSION_MASTER", "PWD", "OLDPWD"))})
			time.sleep(1.0)
			rc, o, _ = run("session-procs.py", [str(sess.pid), tag])
			self.assertEqual(rc, 1)
			self.assertIn("CHILD", o)
			lines = {mark: [l for l in o.splitlines() if l.startswith("DETACHED") and tag + mark in l] for mark in ("-own", "-other", "-outside")}
			self.assertEqual({k: len(v) for k, v in lines.items()}, {"-own": 1, "-other": 0, "-outside": 1}, o)
			self.assertNotIn("outside this project", lines["-own"][0])
			self.assertIn("outside this project", lines["-outside"][0])
		finally:
			pc.kill_tree(sess)
			sess.wait()
			os.unlink(marker)
		rc, o, _ = run("session-procs.py", [str(sess.pid), tag])
		self.assertIn("gone", o)


if __name__ == "__main__":
	cases.run(SmallScripts)
