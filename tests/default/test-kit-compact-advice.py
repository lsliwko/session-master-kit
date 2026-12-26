"""Project-local compaction advice through the provider registry."""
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
P = tkit.load_path("test_compact_advice_providers", tkit.kit_path("providers", folder=ROOT / "session-master-kit"))
T = P._context_tuning_module()


def write(path, data):
	"""Create a fixture under the temporary project."""
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(json.dumps(data), encoding="utf-8")


class TestCompactAdvice(unittest.TestCase):
	"""Read-only compaction advice for Claude Code masters."""
	def setUp(self):
		"""Create a project with a config, a master limit per provider and no host settings files."""
		temp = tempfile.TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.root = Path(temp.name)
		self.project = self.root / "project"
		self.state = self.project / "local-state"
		self.saved = self.state / "general-settings.json"
		self.config = self.project / "session-master-kit" / "session-master.json"
		self.claude = self.project / ".claude" / "settings.local.json"
		env = mock.patch.dict(os.environ, {"HOME": str(self.root / "home"), "USERPROFILE": str(self.root / "home")}, clear=True)
		env.start()
		self.addCleanup(env.stop)
		self.cfg = {"state_dir": "local-state", "context_tuning": {"enabled": True},
		            "context_cap": {"tokens": 120000}, "main_context": {"auto_compact": {
		                "claude_settings": "~/elsewhere.json", "gemini_settings": "~/elsewhere.json"}}}
		write(self.config, self.cfg)
		write(self.saved, {"provider_rules": {"claude": {"master_context": 315000}, "gemini": {"master_context": 400000}}})
		self.user = self.root / "home" / ".claude" / "settings.json"
		write(self.user, {"outputStyle": "Concise", "enableArtifact": False,	# style and built-in servers settled: only compaction is advised here
		                  "deniedMcpServers": [{"serverName": "claude-in-chrome"}]})

	def test_compaction_and_output_style_together(self):
		"""Both differences give one notice naming both and one message with both lines and one apply command."""
		self.user.unlink()
		result = self.advice("claude")
		self.assertIn("compaction settings differ", result["warning"])
		self.assertIn("output style to Concise", result["warning"])
		lines = result["message"].splitlines()
		self.assertIn("autoCompactWindow = 349000 (currently unset)", lines)
		self.assertTrue(any(line.startswith('outputStyle = "Concise"') for line in lines))
		self.assertIn("Claude Code compaction and output style", result["message"])
		self.assertNotIn("context-tune", result["message"])	# the lines to change, no command

	def advice(self, name, protocol=None):
		"""Return the provider's advice for a master of NAME with the claim PROTOCOL."""
		master = {"provider": name, "protocol": protocol}
		return P.get_provider(name).applySessionOptimizations(str(self.project), master)

	def snapshot(self):
		"""Map every file under the temporary root to its bytes, or None for folders."""
		return {path: path.read_bytes() if path.is_file() else None for path in self.root.rglob("*")}

	def test_missing_settings_inbox_only_no_writes_or_recompute(self):
		"""Missing settings produce inbox advice without writes, recomputation, commands or sockets."""
		before = self.snapshot()
		with mock.patch.object(T, "run_tune", side_effect=AssertionError), mock.patch("subprocess.Popen", side_effect=AssertionError), \
		        mock.patch("socket.socket", side_effect=AssertionError), mock.patch.object(P, "write_atomic", side_effect=AssertionError):
			for name, proto, path, key in (
				("claude", None, ".claude/settings.local.json", "autoCompactWindow = 349000"),
			):
				result = self.advice(name, proto)
				self.assertEqual(set(result), {"warning", "message"})
				self.assertTrue(result["warning"])
				self.assertNotIn(key, result["warning"])
				message = result["message"]
				self.assertIn(key + " (currently unset)", message)
				self.assertIn("user in the console", message)
				self.assertIn("no permission", message)
				self.assertNotIn("elsewhere", message)
				self.assertIn(f"Show the user these exact lines to change in {path} (key = new value); all other keys stay.", message.splitlines())
				self.assertNotIn("context-tune", message)
				self.assertNotIn("master.py", message)
				self.assertEqual(result, self.advice(name, proto))
		self.assertEqual(before, self.snapshot())

	def test_master_limit_decides(self):
		"""The master limit gives the one window; a sub-agent limit, a running agent's own cap, a recommendation and the tuning switch do not."""
		self.cfg["context_tuning"]["enabled"] = False
		write(self.config, self.cfg)
		write(self.saved, {"provider_rules": {"claude": {"master_context": 250000, "agent_context": 400000}}})
		write(self.state / "context-limits.json", {"version": 2, "providers": {"claude": {"master": {"recommended": 480000}}}})
		write(self.state / "procs.json", [{"kind": "agent", "provider": "claude", "observed_model": "claude-mid", "context_limit": {"tokens": 320000}}])
		write(self.claude, {"autoCompactWindow": 190000})
		before = self.snapshot()
		self.assertIn("\nautoCompactWindow = 284000 (currently 190000)\n", self.advice("claude")["message"])
		self.assertEqual(before, self.snapshot())
		write(self.claude, {"autoCompactWindow": 284000})
		self.assertIsNone(self.advice("claude"))
		write(self.saved, {"provider_rules": {"claude": {"master_context": 260000}}})
		self.assertIn("294000 (currently 284000)", self.advice("claude")["message"])

	def test_default_limit_or_damaged_settings(self):
		"""Without a limit of the project's own there is no advice, also with a damaged settings file or a recommendation."""
		write(self.state / "context-limits.json", {"version": 2, "providers": {"claude": {"master": {"recommended": 400000}}}})
		for text in (None, "{", "[]", json.dumps({"provider_rules": {"claude": {"master_context": True}, "gemini": {"master_context": 0}}})):
			self.saved.unlink() if text is None else self.saved.write_text(text, encoding="utf-8")
			self.assertIsNone(self.advice("claude"))
			self.assertIsNone(self.advice("gemini", "antigravity"))

	def test_invalid_settings_and_untrusted_values(self):
		"""Invalid host settings give no advice and never echo untrusted values."""
		write(self.claude, {"autoCompactWindow": "private"})
		self.assertNotIn("private", self.advice("claude")["message"])
		write(self.claude, [])
		self.assertIsNone(self.advice("claude"))
		self.assertIsNone(self.advice("gemini", "antigravity"))

	def test_linked_settings(self):
		"""A settings file that is a symbolic link gives no advice."""
		outside = self.root / "outside.json"
		write(outside, {})
		self.claude.parent.mkdir()
		try:
			self.claude.symlink_to(outside)
		except OSError:
			self.skipTest("symlinks unavailable")
		self.assertIsNone(self.advice("claude"))


if __name__ == "__main__":
	unittest.main(verbosity=2)
