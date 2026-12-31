#!/usr/bin/env python3
"""A dashboard that one of a kit before 15.1.0 starts as its successor takes its record out of the project; it is found and stopped there.
A real dashboard on a free port, a temporary home, state and project.
Run via integration/run.py --only live-side-files-dashboard"""
import os
import subprocess
import sys
import time
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else tkit.ROOT
KIT = tkit.kit_dir(root=ROOT)
sys.path.insert(0, KIT)
import kit_loader  # noqa: E402
kit_loader.install()
from smk.dashboard import ownership  # noqa: E402
OLD_PARENT = """import os, sys
kit, project, port = sys.argv[1:]
sys.path.insert(0, kit)
import kit_loader
kit_loader.install()
from smk.base import platform_compat
from smk.dashboard import ownership
state = os.path.join(kit, ".state")	# a dashboard of a kit before 15.1.0 starts its successor: its own record and lock lie here
argv, own = [sys.executable, "-I", os.path.join(kit, "dashboard.py"), "--port", port], {"pid": os.getpid(), "port": int(port), "generation": "old"}
with platform_compat.state_files().locked(os.path.join(state, "dashboard"), 5):
	ownership.publish(ownership.marker(state, int(port)), own)
	log = {k: open(os.devnull, "w") for k in ("stdout", "stderr")}
	print(ownership.launch(argv, state, project, int(port), timeout=60, previous=own, **log)["pid"])
"""


class SuccessorOfAnOlderKit(unittest.TestCase):
	"""The installed kit in a temporary project."""

	def setUp(self):
		"""Install the kit into an empty project; the first command makes the state folder."""
		self.proj = tkit.temp_project("kit-side-dash-")
		self.root = os.path.realpath(self.proj.proj)
		self.env = dict(self.proj.env, SESSION_MASTER_PID=str(os.getpid()), MASTER_NO_PLUGINS="1")
		self.kit = os.path.join(self.root, "session-master-kit")
		self.run_ok(os.path.join(KIT, "installer.py"), "install", self.root, "--no-self-test")
		self.run_ok(os.path.join(self.kit, "master.py"), "claim", "alpha")

	def run_ok(self, *argv):
		"""Run a script of the kit; it must exit with 0."""
		code, out, err = self.proj.run(*argv, env=self.env)
		self.assertEqual(code, 0, out + err)

	def test_first_command(self):
		"""The dashboard starts as the first command of a project: no state folder, no server key yet."""
		stop = (os.path.join(self.kit, "kit_cli.py"), "dashboard", "--dir", self.root)
		env = dict(self.env, SESSION_MASTER_DIR=os.path.join(self.proj.tmp, "not-there-yet"))
		self.addCleanup(self.proj.run, *stop, "--stop", env=env)
		code, out, err = self.proj.run(*stop, "--port", str(tkit.free_port()), env=env)
		self.assertEqual((code, "dashboard started" in out), (0, True), out + err)

	def test_record_moves(self):
		"""The successor writes its record into the side folder, removes the old one and is stopped by the command."""
		port, old, new = tkit.free_port(), os.path.join(self.kit, ".state"), tkit.kit_state(self.kit, self.env)
		os.makedirs(old, exist_ok=True)
		stop = (os.path.join(self.kit, "kit_cli.py"), "dashboard", "--dir", self.root, "--stop")
		run = subprocess.run([sys.executable, "-I", "-c", OLD_PARENT, self.kit, self.root, str(port)], capture_output=True, text=True, env=self.env, timeout=450)
		self.addCleanup(self.proj.run, *stop, env=self.env)
		self.assertEqual(run.returncode, 0, run.stderr)
		record = os.path.join(new, "dashboard-%d.pid" % port)
		end = time.time() + 100
		while time.time() < end and not (os.path.exists(record) and ownership.records(old) == []):
			time.sleep(0.1)
		self.assertEqual(tkit.read(record), run.stdout.strip())
		self.assertEqual(ownership.records(old), [])
		self.run_ok(*stop)
		self.assertFalse(os.path.exists(record))
		self.run_ok(os.path.join(KIT, "installer.py"), "install", self.root, "--no-self-test")
		self.assertFalse(os.path.exists(old))


if __name__ == "__main__":
	unittest.main(verbosity=0)
