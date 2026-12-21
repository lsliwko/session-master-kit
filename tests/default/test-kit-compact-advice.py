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
	"""Read-only compaction advice for Claude Code and Gemini CLI masters."""
	def setUp(self):
		"""Create a project with a config, applied limits and no host settings files."""
		temp = tempfile.TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.root = Path(temp.name)
		self.project = self.root / "project"
		self.state = self.project / "local-state"
		self.cache = self.state / "context-limits.json"
		self.config = self.project / "session-master-kit" / "session-master.json"
		self.claude = self.project / ".claude" / "settings.local.json"
		self.gemini = self.project / ".gemini" / "settings.json"
		env = mock.patch.dict(os.environ, {"HOME": str(self.root / "home"), "USERPROFILE": str(self.root / "home")}, clear=True)
		env.start()
		self.addCleanup(env.stop)
		self.cfg = {"state_dir": "local-state", "context_tuning": {"enabled": True, "compact_buffer": 27000},
		            "context_cap": {"tokens": 120000}, "main_context": {"auto_compact": {
		                "claude_settings": "~/elsewhere.json", "gemini_settings": "~/elsewhere.json"}}}
		write(self.config, self.cfg)
		write(self.cache, {"models": {
			"claude-opus": {"provider": "claude", "applied": True, "hard": 315000, "soft": 211000, "recommended": 500000},
			"gemini-pro": {"provider": "gemini", "applied": True, "hard": 400000, "soft": 270000},
		}})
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
		self.assertIn("modelSettings.claude-opus.autoCompactWindow = 342000 (currently unset)", lines)
		self.assertTrue(any(line.startswith('outputStyle = "Concise"') for line in lines))
		self.assertIn("Claude Code compaction and output style", result["message"])
		self.assertEqual(sum("--apply-claude" in line for line in lines), 2)	# the dry run and the apply line
		self.assertNotIn("outputStyle", self.advice("gemini", "gemini-cli")["message"])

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
				("claude", None, ".claude/settings.local.json", "modelSettings.claude-opus.autoCompactWindow = 342000"),
				("gemini", "gemini-cli", ".gemini/settings.json", "model.compressionThreshold = 0.427"),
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
				command = f"python3 -I session-master-kit/master.py context-tune --apply-{name} --settings {path}"
				self.assertIn(command + " --dry-run", message.splitlines())
				self.assertIn(command, message.splitlines())
				self.assertEqual(result, self.advice(name, proto))
		self.assertEqual(before, self.snapshot())

	def test_claude_applied_provider_and_agent_limits(self):
		"""An applied limit beats the provider rule, other models use the rule, and a running agent's larger cap never raises its model's window."""
		self.cfg["context_tuning"]["enabled"] = False
		write(self.config, self.cfg)
		write(self.state / "general-settings.json", {"provider_rules": {"claude": {"master_context": 250000}}})
		write(self.cache, {"models": {
			"claude-opus": {"provider": "claude", "applied": True, "hard": 315000, "soft": 200000, "ceiling": 450000},
			"claude-other": {"provider": "claude", "hard": 220000, "soft": 190000},
			"claude-mid": {"provider": "claude"},
		}})
		write(self.state / "procs.json", [{"kind": "agent", "provider": "claude", "observed_model": "claude-mid",
		                                    "context_limit": {"tokens": 320000}}])
		write(self.claude, {"modelSettings": {"claude-opus": {"autoCompactWindow": 342000},
		                                      "claude-other": {"autoCompactWindow": 190000}}})
		before = self.snapshot()
		message = self.advice("claude")["message"]
		self.assertNotIn("claude-opus", message)
		self.assertIn("claude-other.autoCompactWindow = 277000 (currently 190000)", message)
		self.assertIn("claude-mid.autoCompactWindow = 277000", message)	# hard limit + buffer, not the agent's 320000 + margin
		self.assertEqual(before, self.snapshot())

	def test_claude_matched_then_changed(self):
		"""Matching settings give no advice; a changed buffer gives advice again."""
		write(self.claude, {"modelSettings": {"claude-opus": {"autoCompactWindow": 342000}}})
		self.assertIsNone(self.advice("claude"))
		self.cfg["context_tuning"]["compact_buffer"] = 55000
		write(self.config, self.cfg)
		self.assertIn("370000 (currently 342000)", self.advice("claude")["message"])

	def test_enabled_tuning_keeps_active_limit_until_applied(self):
		"""With tuning on, an unapplied tuned limit is advised; with tuning off it gives no advice."""
		write(self.cache, {"models": {
			"claude-opus": {"provider": "claude", "hard": 270000, "soft": 180000, "recommended": 480000},
			"gemini-pro": {"provider": "gemini", "hard": 320000, "soft": 200000, "recommended": 480000},
		}})
		self.assertIn("autoCompactWindow = 297000", self.advice("claude")["message"])
		self.assertIn("compressionThreshold = 0.347", self.advice("gemini", "gemini-cli")["message"])
		self.cfg["context_tuning"]["enabled"] = False
		write(self.config, self.cfg)
		self.assertIsNone(self.advice("claude"))
		self.assertIsNone(self.advice("gemini", "gemini-cli"))

	def test_gemini_minimum_threshold_and_project_state(self):
		"""Gemini advice honours the minimum threshold and a project-specific state folder."""
		self.cfg["context_tuning"]["model_windows"] = {"gemini-small": 800000}
		write(self.config, self.cfg)
		state = self.project / "override"
		write(state / "general-settings.json", {"provider_rules": {"gemini": {"master_context": 205000}}})
		write(state / "context-limits.json", {"models": {
			"gemini-small": {"provider": "gemini", "hard": 190000},
			"gemini-pro": {"provider": "gemini", "hard": 400000, "applied": True, "soft": 270000},
			"unknown": {"provider": "gemini", "hard": 120000},
		}})
		write(self.gemini, {"model": {"compressionThreshold": 0.4}})
		with mock.patch.dict(os.environ, {"SESSION_MASTER_DIR": str(state)}):
			before = self.snapshot()
			message = self.advice("gemini", "gemini-cli")["message"]
			self.assertIn("model.compressionThreshold = 0.29 (currently 0.4)", message)
			self.assertEqual(before, self.snapshot())
			write(self.gemini, {"model": {"compressionThreshold": 0.29}})
			self.assertIsNone(self.advice("gemini", "gemini-cli"))

	def test_cli_claim_only(self):
		"""Gemini advice needs a verified Gemini CLI claim, not Antigravity or another session."""
		provider = P.get_provider("gemini")
		for protocol in (None, "antigravity", "gemini"):
			self.assertIsNone(self.advice("gemini", protocol))
		with mock.patch.dict(os.environ, {"GEMINI_SESSION_ID": "cli"}):
			claim = P.env_session_ids(1, provider="gemini")
			self.assertEqual(claim["protocol"], "gemini-cli")
			self.assertIsNotNone(provider.applySessionOptimizations(str(self.project), claim))
			self.assertNotIn("protocol", P.env_session_ids(1, provider="claude"))
			for key in ("ANTIGRAVITY_CONVERSATION_ID", "SESSION_MASTER_SESSION_ID"):
				with mock.patch.dict(os.environ, {key: "other"}):
					claim = P.env_session_ids(1, provider="gemini")
					self.assertNotIn("protocol", claim)
					self.assertIsNone(provider.applySessionOptimizations(str(self.project), claim))

	def test_inactive_or_damaged_cache(self):
		"""A missing, damaged or incomplete limits cache gives no advice."""
		self.cache.unlink()
		self.assertIsNone(self.advice("claude"))
		self.cache.write_text("{", encoding="utf-8")
		self.assertIsNone(self.advice("gemini", "gemini-cli"))
		for data in ({"models": []}, {"models": {
			"claude-opus": {"provider": "claude", "recommended": 400000, "ceiling": 600000},
			"claude-bad": {"provider": "claude", "hard": True},
			"gemini-pro": {"provider": "gemini", "skipped": "too few samples", "ceiling": 320000},
			"unknown": {"provider": "gemini", "hard": 210000},
		}}):
			write(self.cache, data)
			self.assertIsNone(self.advice("claude"))
			self.assertIsNone(self.advice("gemini", "gemini-cli"))

	def test_invalid_settings_and_untrusted_values(self):
		"""Invalid host settings give no advice and never echo untrusted values."""
		write(self.claude, {"modelSettings": {"claude-opus": {"autoCompactWindow": "private"}}})
		self.assertNotIn("private", self.advice("claude")["message"])
		write(self.claude, {"modelSettings": []})
		write(self.gemini, {"model": []})
		self.assertIsNone(self.advice("claude"))
		self.assertIsNone(self.advice("gemini", "gemini-cli"))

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
