#!/usr/bin/env python3
"""A test never writes into the caller's folders: every variable that names a state, cache, project or ledger folder is dropped
when a test file isolates its home.
Usage: python3 -I tests/default/test-kit-isolation.py"""
import os
import re
import subprocess
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

CHILD = """import os, subprocess, sys
sys.path.insert(0, %r)
import kit as tkit
left = sorted(k for k in tkit.FOLDER_ENVS if k in os.environ)
if left:
	sys.exit("kept: " + " ".join(left))
project = tkit.temp_dir("kit-isolation-proj-")
tkit.copy_kit(os.path.join(project, "session-master-kit"))
env = dict(os.environ, CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1")
sys.exit(subprocess.run([sys.executable, "-I", os.path.join(project, "session-master-kit", "master.py"), "claim", "isolated"],
                        env=env, cwd=project, timeout=120).returncode)
"""


class Isolation(unittest.TestCase):
	"""The variables of a live session are dropped."""

	def test_decoy_folders_stay_empty(self):
		"""A test file started with every folder variable set to a decoy writes nothing there."""
		tmp = tkit.temp_dir("kit-isolation-")
		decoy = os.path.join(tmp, "decoy")
		os.mkdir(decoy)
		script = os.path.join(tmp, "test-kit-child.py")
		tkit.write(script, CHILD % tkit.TESTS)
		env = dict(os.environ, **{k: os.path.join(decoy, k) for k in tkit.FOLDER_ENVS})
		r = subprocess.run([sys.executable, "-I", script], env=env, cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=150)
		self.assertEqual(r.returncode, 0, r.stdout.decode("utf-8", "replace"))
		self.assertEqual(os.listdir(decoy), [])

	def test_list_names_every_folder_variable_the_kit_reads(self):
		"""Read from the sources: a new SMK_ variable of a folder or file must be in the list."""
		found = set()
		for folder, _dirs, files in os.walk(os.path.join(os.path.dirname(tkit.TESTS), "session-master-kit")):
			for name in files:
				if name.endswith(".py"):
					with open(os.path.join(folder, name), encoding="utf-8") as f:
						found |= set(re.findall(r"environ(?:\.get\(|\[)\s*\"(SMK_[A-Z_]*(?:DIR|FILE|SETTINGS|ROOT))\"", f.read()))
		self.assertTrue(found)
		self.assertEqual(found - set(tkit.FOLDER_ENVS), set())

	def test_list_names_the_folder_variables_of_every_host(self):
		"""A host added later with its own folder variable must be added to the list."""
		tkit.load("master")
		from smk.project import folders
		for key in ("project_dir_envs", "master_dir_envs", "rag_dir_envs"):
			self.assertEqual(set(folders.HOSTS[key]) - set(tkit.FOLDER_ENVS), set(), key)
		self.assertTrue(folders.HOSTS["master_dir_envs"])


if __name__ == "__main__":
	unittest.main(verbosity=2)
