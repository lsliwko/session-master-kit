"""The kit's version-control calls start no program that a repository names; the dashboard server keeps many connections waiting."""
import contextlib
import io
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(__file__).resolve().parents[2]
KIT = ROOT / "session-master-kit"
GIT = shutil.which("git")
sys.dont_write_bytecode = True


@unittest.skipUnless(GIT and os.name == "posix", "needs git and a shell script as the marker program")
class MarkerProgram(unittest.TestCase):
	"""A repository whose settings name a file-system monitor program that writes a marker file."""

	def setUp(self):
		"""Build the repository and check once that plain git does run the program."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		base = Path(os.path.realpath(tmp.name))
		self.repo, self.bare, self.marker = base / "repo", base / "bare", base / "marker"
		script = base / "monitor.sh"
		script.write_text("#!/bin/sh\necho run >> '%s'\n" % self.marker, encoding="utf-8")
		script.chmod(0o755)
		env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
		env.update(HOME=str(base), GIT_CONFIG_NOSYSTEM="1")
		patch = mock.patch.dict(os.environ, env, clear=True)
		patch.start()
		self.addCleanup(patch.stop)
		for folder, options in ((self.repo, []), (self.bare, ["--bare"])):
			try:
				self.plain("init", "-q", *options, str(folder), cwd=base)
			except subprocess.CalledProcessError:
				self.skipTest("git writes are not possible here (an agent's read-only launcher)")
		(self.repo / "a.py").write_text("x = 1\n", encoding="utf-8")
		self.plain("add", "a.py")
		for folder in (self.repo, self.bare):
			config = folder / ".git" / "config" if folder == self.repo else folder / "config"
			with config.open("a", encoding="utf-8") as f:
				f.write('[core]\n\tfsmonitor = "%s"\n' % script)
				if folder == self.bare:
					f.write('\tbare = false\n\tworktree = "%s"\n' % self.repo)
		self.plain("status")
		self.assertTrue(self.marker.exists(), "this git runs no monitor program: the test would prove nothing")
		self.marker.unlink()

	def plain(self, *args, cwd=None):
		"""Run git without any of the kit's settings."""
		subprocess.run([GIT, *args], cwd=cwd or self.repo, check=True, capture_output=True, timeout=150)

	def guard(self, folder, *args):
		"""The exit code of the agents' git launcher in FOLDER."""
		work = self.marker.parent / "guard"
		work.mkdir(exist_ok=True)
		shutil.copyfile(KIT / "git_guard.py", work / "git")
		done = subprocess.run([sys.executable, "-I", str(work / "git"), *args], cwd=folder, capture_output=True, timeout=150,
		                      env=dict(os.environ, PATH=str(work) + os.pathsep + os.path.dirname(GIT)))
		return done.returncode

	def test_agent_launcher(self):
		"""Read commands of an agent run no program of the repository."""
		for args in (("status",), ("diff",), ("-C", str(self.repo), "status")):
			self.assertEqual(self.guard(self.repo, *args), 0, args)
		self.assertFalse(self.marker.exists())

	def test_agent_launcher_refuses_an_implicit_bare_repository(self):
		"""A folder that only looks like a bare repository is not picked up."""
		self.assertNotEqual(self.guard(self.bare, "status"), 0)
		self.assertFalse(self.marker.exists())

	def test_commit_command_calls(self):
		"""The git calls of git-commit."""
		master = tkit.load_path("safe_calls_master", Path(tkit.kit_path("master", folder=KIT)), register=True)
		self.assertTrue(master)
		from smk.session import git_commit
		self.assertEqual(git_commit._Repository(str(self.repo)).run("status")[0], 0)
		self.assertNotEqual(git_commit._Repository(str(self.bare)).run("rev-parse", "--git-dir")[0], 0)
		self.assertFalse(self.marker.exists())

	def test_dashboard_project_row(self):
		"""The last-commit date of the Projects panel."""
		tkit.load_path("safe_calls_master", Path(tkit.kit_path("master", folder=KIT)), register=True)
		from smk.dashboard import projects_panel
		seen = []
		real = subprocess.run
		with mock.patch.object(projects_panel.subprocess, "run", side_effect=lambda argv, **k: seen.append(argv) or real(argv, **k)):
			self.assertEqual(projects_panel.read_repository(str(self.repo))[0], "no commits")
		self.assertIn("core.fsmonitor=false", seen[0])
		self.assertIn("safe.bareRepository=explicit", seen[0])

	def test_release_check_calls(self):
		"""The git calls of the release check."""
		(self.repo / "a.py").write_text("x = 2\n", encoding="utf-8")
		tkit.load_path("safe_calls_master", Path(tkit.kit_path("master", folder=KIT)), register=True)
		seen = []
		real = subprocess.run
		from smk.cli import kit_commands
		with mock.patch.object(kit_commands.subprocess, "run", side_effect=lambda argv, **k: seen.append(argv) or real(argv, **k)):
			with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit):	# the folder is no release checkout
				kit_commands.cmd_release_check("release-check", [str(self.repo)])
		calls = [a for a in seen if a[0] == "git"]
		self.assertTrue(calls)
		for argv in calls:
			self.assertIn("core.fsmonitor=false", argv)
			self.assertIn("safe.bareRepository=explicit", argv)
		self.assertFalse(self.marker.exists())


class SameSettings(unittest.TestCase):
	"""The launcher runs on its own and repeats the settings of the package."""

	def test_launcher_and_package_agree(self):
		"""SAFE of git_guard.py is GIT_SAFE of platform_compat.py."""
		guard = tkit.load_path("safe_calls_guard", KIT / "git_guard.py")
		compat = tkit.load_path("safe_calls_compat", KIT / "smk" / "base" / "platform_compat.py")
		self.assertEqual(guard.SAFE, compat.GIT_SAFE)


class WaitingConnections(unittest.TestCase):
	"""Connections that arrive before the server accepts them."""

	def test_many_connections_wait(self):
		"""60 clients connect to a server that is busy; none is dropped or delayed."""
		tkit.load_path("safe_calls_dashboard", Path(tkit.kit_path("dashboard", folder=KIT)), register=True)
		from smk.dashboard import server
		listener = server._DashboardServer(("127.0.0.1", 0), None)
		self.addCleanup(listener.server_close)
		self.assertEqual(listener.request_queue_size, 128)
		clients = []
		self.addCleanup(lambda: [c.close() for c in clients])
		for n in range(60):
			clients.append(socket.socket())
			clients[-1].settimeout(0.5)
			clients[-1].connect(listener.server_address)


if __name__ == "__main__":
	unittest.main()
