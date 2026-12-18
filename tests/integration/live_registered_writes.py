"""Registered file boundaries with local fixture directories and stub process registration."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "session-master-kit"))
project = tempfile.TemporaryDirectory()
os.environ.update(SESSION_MASTER_PROJECT_DIR=project.name, SESSION_MASTER_DIR=project.name, MASTER_NO_PLUGINS="1")

import master  # Initialize the same package loader as the CLI.
from smk.agents import status_files
from smk.base import platform_compat as PC
from smk.base.errors import KitError
from smk.pluginhost import loader


class Writes(unittest.TestCase):
	"""Test direct appends and the callers that own the destination."""

	def setUp(self):
		"""Keep state, project and explicitly registered external paths separate."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = Path(tmp.name).resolve()
		self.target = self.root / "external file.md"
		self.target.write_bytes(b"Prior\r\nSTATUS: DONE\r\n")
		self.state = self.root / "state"
		self.row = dict(kind="agent", agent="job", status=str(self.target))
		for change in (patch.object(loader.home, "STATE", str(self.state)),
		               patch.object(loader.home, "REPO", str(self.root / "project")),
		               patch.object(status_files.running, "read_procs", return_value=[self.row])):
			change.start()
			self.addCleanup(change.stop)
		self.api = loader.PluginAPI(loader._new_plugin_rec("sample", ""))

	def link(self, path, target):
		"""Create a fixture link where the host permits it."""
		try:
			path.symlink_to(target, target_is_directory=target.is_dir())
		except OSError:
			self.skipTest("links unavailable")

	def test_registration(self):
		"""Only the file assigned to this job may receive its restart marker."""
		other = self.root / "not-registered.md"
		for args in ((other,), (other, self.row)):
			with self.assertRaises(KitError):
				status_files._append_agent_restart(*args)
		self.assertFalse(other.exists())
		status_files._append_agent_restart(self.target)
		data = self.target.read_bytes()
		self.assertTrue(data.startswith(b"Prior\r\nSTATUS: DONE\r\n\r\n"))
		self.assertTrue(data.endswith(b"Follow-up started.\r\n"))
		work = self.root / "external work"
		status_files._append_agent_restart(work / "status.md", dict(work_dir=str(work)))
		self.assertTrue((work / "status.md").is_file())

	def test_links(self):
		"""A registered name cannot write through hard links or a substituted parent."""
		hard = self.root / "hard.md"
		os.link(self.target, hard)
		with self.assertRaises(OSError):
			status_files._append_agent_restart(self.target)
		hard.unlink()
		self.link(self.root / "redirect", self.root)
		path = self.root / "redirect" / self.target.name
		with self.assertRaises(OSError):
			status_files._append_agent_restart(path, dict(status=str(path)))
		self.assertEqual(self.target.read_bytes(), b"Prior\r\nSTATUS: DONE\r\n")

	def test_implicit_registration(self):
		"""A hook or brief cannot register an arbitrary external status path."""
		registry = loader.registry
		with patch.object(registry.processes, "proc_start_time", return_value="fixture"), \
		     patch.object(registry.running, "read_procs", return_value=[]), patch.object(registry.running, "write_procs") as save:
			for options in (dict(by="agent-hook"), dict(brief_path="brief.md")):
				with self.assertRaises(KitError):
					registry.agent_add("owner", "job", "test", str(self.target), me=42, tasks=[1], **options)
			save.assert_not_called()

	def test_repair(self):
		"""Automatic status correction requires one unambiguous regular report in the configured folder."""
		report = self.root / "reports" / "job.md"
		report.parent.mkdir()
		os.link(self.target, report)
		with patch.dict(loader.home.TOOLING, status_dir=str(report.parent)):
			self.assertFalse(loader.registry.set_status_path({}, str(report), []))
			report.unlink()
			report.write_bytes(b"progress")
			self.assertTrue(loader.registry.set_status_path({}, str(report), []))

	def test_swap(self):
		"""Replace the registered file just before open. No bytes may reach the replacement."""
		victim = self.root / "other"
		victim.write_bytes(b"untouched")
		real = os.open
		def swap(name, flags, *args, **kw):
			"""Model replacement after validation, including a regular-file substitution."""
			if flags & os.O_APPEND:
				os.replace(victim, self.target)
			return real(name, flags, *args, **kw)

		with patch.object(PC.os, "open", side_effect=swap), self.assertRaises(OSError):
			status_files._append_agent_restart(self.target)
		self.assertEqual(self.target.read_bytes(), b"untouched")

	def test_logs(self):
		"""Reject redirected plugin state, command logs, log locks and database sidecars."""
		for leaf in (".", "..", ""):
			with self.assertRaises(ValueError):
				self.api.state_path(leaf)
		path = Path(self.api.state_path("plugin.log"))
		self.link(path, self.target)
		self.api.log("unsafe")
		self.link(path.parent / "db-wal", self.target)
		with self.assertRaises(OSError):
			self.api.sqlite("db")
		command = self.root / "external.jsonl"
		with patch.dict(loader.home.CONFIG, plugin_command_log=str(command)):
			self.link(self.root / "external.jsonl.lock", self.target)
			self.api.run([])
			self.assertFalse(command.exists())
		self.link(self.state / "plugins" / "other", self.root)
		with self.assertRaises(OSError):
			loader.PluginAPI(loader._new_plugin_rec("other", "")).state_path("x")
		self.assertEqual(self.target.read_bytes(), b"Prior\r\nSTATUS: DONE\r\n")

	def test_spawn(self):
		"""Allow an external spawn log only when listed by the operator."""
		log = self.root / "child.log"
		with patch.object(loader.processes, "spawn_detached", return_value=42) as start, \
		     patch.object(loader.master_lock, "live_lock", return_value={}), patch.object(loader.registry, "proc_add"), \
		     patch.object(self.api, "config", side_effect=[{}, {"spawn_logs": [str(log)]}]):
			self.assertIsNone(self.api.spawn(["sample"], "test", str(log)))
			start.assert_not_called()
			self.assertEqual(self.api.spawn(["sample"], "test", str(log)), 42)
			self.assertTrue(log.is_file())


if __name__ == "__main__":
	unittest.main(argv=sys.argv[:1], verbosity=2)
