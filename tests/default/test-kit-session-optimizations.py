#!/usr/bin/env python3
"""Read-only session advice for the current master."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit as tkit
sys.path.pop(0)

ROOT = Path(__file__).resolve().parents[2]
P = tkit.load_path("test_optimization_providers", tkit.kit_path("providers", folder=ROOT / "session-master-kit"))
CODEX = P.get_provider("gpt")
WORKERS = "[agents]\nmax_concurrent_threads_per_session = 8\n"
POLICY = 'approval_policy = "never"\n'


class TestSessionOptimizations(unittest.TestCase):
	"""Codex session settings advice for 8 native workers and approval_policy never."""
	def setUp(self):
		"""Create an empty Codex home and a project with an empty .codex folder."""
		temp = tempfile.TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.home = Path(temp.name) / "codex"
		self.project = Path(temp.name) / "project"
		self.config = self.project / ".codex" / "config.toml"
		self.config.parent.mkdir(parents=True)
		self.home.mkdir()
		self.master = dict(provider="gpt", thread_id="master", session_id="shared")
		env = mock.patch.dict(os.environ, CODEX_HOME=str(self.home), CODEX_TRANSCRIPTS_DIR="")
		env.start()
		self.addCleanup(env.stop)

	def advice(self):
		"""Return the Codex advice for the test master."""
		return CODEX.applySessionOptimizations(str(self.project), self.master)

	def rollout(self, *policies, thread="master", cwd=None, sessions=None):
		"""Write a master rollout with one turn context per approval policy and return its path."""
		sessions = sessions or self.home / "sessions"
		sessions.mkdir(exist_ok=True)
		path = sessions / "rollout-master.jsonl"
		with path.open("w", encoding="utf-8") as f:
			f.write(json.dumps(dict(type="session_meta", payload=dict(id=thread, cwd=str(cwd or self.project)))) + "\n")
			for policy in policies:
				f.write(json.dumps(dict(type="turn_context", payload=dict(approval_policy=policy))) + "\n")
		return path

	def test_missing_and_read_only_message(self):
		"""Missing settings give a warning and a read-only console message, without changing files."""
		with mock.patch("subprocess.Popen", side_effect=AssertionError):
			result = self.advice()
		self.assertEqual(set(result), {"warning", "message"})
		self.assertIn("8", result["warning"])
		self.assertIn("never", result["warning"])
		self.assertIn("unknown", result["warning"])
		for phrase in ("explain", "console", "new Codex master", "no approval", "disables approval prompts",
		               "codex -a never -c agents.max_concurrent_threads_per_session=8"):
			self.assertIn(phrase, result["message"])
		self.assertFalse(self.config.exists())
		self.assertFalse(list(self.home.iterdir()))
		self.assertIsNone(P.get_provider("aider").applySessionOptimizations(str(self.project), {}))

	def test_config_layers_and_partial_settings(self):
		"""User and project configs combine; profiles and partial settings are read correctly."""
		for legacy in (False, True):
			with self.subTest(legacy=legacy), mock.patch.dict(sys.modules, {"tomllib": None} if legacy else {}):
				(self.home / "config.toml").write_text(POLICY + "[agents]\nmax_threads = 4\n", encoding="utf-8")
				self.config.write_text("[profiles.example]\n" + POLICY, encoding="utf-8")
				self.assertNotIn("approval_policy", self.advice()["warning"])
				self.config.write_text(WORKERS, encoding="utf-8")
				self.assertIsNone(self.advice())
				self.config.write_text("approval_policy='on-request'\n[agents]\nmax_threads = 8 # legacy\n", encoding="utf-8")
				warning = self.advice()["warning"]
				self.assertIn("approval_policy", warning)
				self.assertNotIn("worker", warning)

	def test_turn_context_takes_precedence_only_for_master(self):
		"""A turn context overrides the config only for the master's own thread and project."""
		self.config.write_text(POLICY + WORKERS, encoding="utf-8")
		self.rollout("on-request", thread="shared")
		self.assertIsNone(self.advice())
		self.rollout("on-request", cwd=self.home)
		self.assertIsNone(self.advice())
		self.rollout("never", "on-request")
		self.assertIn("approval_policy", self.advice()["warning"])
		self.config.write_text(WORKERS, encoding="utf-8")
		self.rollout("on-request", "never", sessions=self.home / "override")
		with mock.patch.dict(os.environ, CODEX_TRANSCRIPTS_DIR=str(self.home / "override")):
			self.assertIsNone(self.advice())

	def test_unknown_values_and_linked_config(self):
		"""Unparseable values and linked config files are reported as unknown."""
		self.config.write_text("approval_policy = never\n" + WORKERS, encoding="utf-8")
		for legacy in (False, True):
			with self.subTest(legacy=legacy), mock.patch.dict(sys.modules, {"tomllib": None} if legacy else {}):
				self.assertIn("unknown", self.advice()["warning"])
		self.config.write_text(POLICY + WORKERS, encoding="utf-8")
		with mock.patch("os.path.islink", return_value=True), mock.patch("builtins.open", side_effect=AssertionError):
			self.assertIn("unknown", self.advice()["warning"])

	def test_bounded_tail_and_no_config_echo(self):
		"""Reads are bounded and the advice never repeats config values."""
		self.config.write_text('approval_policy = "private-setting"\n' + WORKERS, encoding="utf-8")
		path = self.rollout("never")
		with path.open("a", encoding="utf-8") as f:
			f.write("x" * 300000)
		result = self.advice()
		self.assertIn("unverified", result["warning"])
		self.assertNotIn("private-setting", str(result))
		self.assertEqual(self.config.read_text(encoding="utf-8"), 'approval_policy = "private-setting"\n' + WORKERS)
		self.config.write_text(POLICY + WORKERS + "#" * 300000, encoding="utf-8")
		self.assertIn("unknown", self.advice()["warning"])


if __name__ == "__main__":
	unittest.main(verbosity=2)
