#!/usr/bin/env python3
"""Built-in Claude Code MCP servers recommended off: the session advice preview and the explicit project-local write."""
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
P = tkit.load_path("test_builtin_mcp_providers", tkit.kit_path("providers", folder=ROOT / "session-master-kit"))
CLAUDE = P.get_provider("claude")
CHROME = {"serverName": "claude-in-chrome"}
BOTH = [("claude-in-chrome", 'deniedMcpServers += {"serverName": "claude-in-chrome"}'), ("claude-artifacts", "enableArtifact = false")]


def write(path, data):
	"""Write DATA as JSON (or a raw string) to PATH, creating its folder."""
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")


class TestBuiltinMcp(unittest.TestCase):
	"""Advice and apply for `deniedMcpServers` / `enableArtifact` in <project>/.claude/settings.local.json."""
	def setUp(self):
		"""Create an empty project and home with the output style settled, so only the built-in servers can be advised."""
		temp = tempfile.TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.root = Path(temp.name)
		self.project = self.root / "project"
		self.project.mkdir()
		self.local = self.project / ".claude" / "settings.local.json"
		self.shared = self.project / ".claude" / "settings.json"
		self.user = self.root / "home" / ".claude" / "settings.json"
		env = mock.patch.dict(os.environ, {"HOME": str(self.root / "home"), "USERPROFILE": str(self.root / "home")}, clear=True)
		env.start()
		self.addCleanup(env.stop)
		style = mock.patch.object(CLAUDE, "output_style_change", return_value=None)	# the output style item has its own tests
		style.start()
		self.addCleanup(style.stop)
		self.written = []

	def advice(self, name="claude"):
		"""Return the session advice of provider NAME for the test project."""
		return P.get_provider(name).applySessionOptimizations(str(self.project), {"provider": name})

	def write_atomic(self, path, text):
		"""Record and perform one settings write."""
		self.written.append(path)
		P.write_atomic(path, text)

	def snapshot(self):
		"""Map every file under the temporary root to its bytes."""
		return {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

	def changes(self, servers=None):
		"""Return builtin_mcp_changes() for the test project."""
		return CLAUDE.builtin_mcp_changes(str(self.project), servers)

	def test_preview_is_read_only(self):
		"""Nothing set: one warning naming both servers and one line per server to change; nothing written."""
		before = self.snapshot()
		with mock.patch.object(P, "write_atomic", side_effect=AssertionError), mock.patch("subprocess.Popen", side_effect=AssertionError):
			result = self.advice()
		self.assertEqual(set(result), {"warning", "message"})
		self.assertEqual(result["warning"], "Switch off the built-in Claude Code MCP servers claude-in-chrome, claude-artifacts for this "
		                                    "project (applies to new sessions).")
		lines = result["message"].splitlines()
		self.assertIn('claude-in-chrome off: deniedMcpServers += {"serverName": "claude-in-chrome"} in .claude/settings.local.json '
		              "(applies to new sessions)", lines)
		self.assertIn("claude-artifacts off: enableArtifact = false in .claude/settings.local.json (applies to new sessions)", lines)
		self.assertIn("how to set Claude Code built-in MCP servers in this project only", result["message"])
		self.assertIn("no permission", result["message"])
		self.assertNotIn("context-tune", result["message"])	# the exact lines to change, no command or --only hint
		self.assertNotIn("--only", result["message"])
		self.assertEqual(before, self.snapshot())

	def test_items_listed_together(self):
		"""With the output style also advised, the notice names both items and the message lists the lines of both."""
		with mock.patch.object(CLAUDE, "output_style_change", return_value=(None, "Concise")):
			result = self.advice()
		self.assertIn("output style to Concise", result["warning"])
		self.assertIn("Switch off the built-in", result["warning"])
		self.assertIn("Claude Code output style and built-in MCP servers", result["message"])
		self.assertIn('outputStyle = "Concise"', result["message"])
		self.assertIn("enableArtifact = false", result["message"])

	def test_already_off_at_any_level(self):
		"""A deny entry or an Artifacts switch at the project, local or user level needs no change for that server."""
		for path in (self.shared, self.local, self.user):
			with self.subTest(path=str(path.relative_to(self.root))):
				write(path, {"deniedMcpServers": [CHROME]})
				self.assertEqual(self.changes(), BOTH[1:])
				write(path, {"deniedMcpServers": [CHROME], "enableArtifact": False})
				self.assertEqual(self.changes(), [])
				self.assertIsNone(self.advice())
				write(path, {"disableArtifact": True})
				self.assertEqual(self.changes(), BOTH[:1])
				path.unlink()

	def test_user_choice_respected(self):
		"""An allowedMcpServers entry naming the server, or any enableArtifact value, is the user's choice: no advice, no write."""
		write(self.user, {"allowedMcpServers": [CHROME], "enableArtifact": True})
		before = self.snapshot()
		self.assertEqual(self.changes(), [])
		self.assertIsNone(self.advice())
		self.assertEqual(CLAUDE.apply_builtin_mcp(str(self.project), self.write_atomic), [])
		self.assertEqual(before, self.snapshot())
		write(self.user, {"allowedMcpServers": [{"serverName": "other"}], "disableArtifact": False})	# false is ignored by the host
		self.assertEqual(self.changes(), BOTH)

	def test_apply_keeps_other_keys(self):
		"""The explicit apply appends to the local deny list, keeps every other key and writes once; dry run writes nothing."""
		write(self.local, {"permissions": {"allow": ["Bash(ls)"]}, "deniedMcpServers": [{"serverName": "other"}], "outputStyle": "Concise"})
		before = self.snapshot()
		self.assertEqual(CLAUDE.apply_builtin_mcp(str(self.project), self.write_atomic, dry_run=True), BOTH)
		self.assertEqual(before, self.snapshot())
		self.assertEqual(CLAUDE.apply_builtin_mcp(str(self.project), self.write_atomic), BOTH)
		self.assertEqual(self.written, [os.path.join(str(self.project), CLAUDE.COMPACT_SETTINGS_FILE)])
		self.assertEqual(json.loads(self.local.read_text(encoding="utf-8")), {
			"permissions": {"allow": ["Bash(ls)"]}, "deniedMcpServers": [{"serverName": "other"}, CHROME], "outputStyle": "Concise",
			"enableArtifact": False})
		self.assertIsNone(self.advice())
		self.assertEqual(CLAUDE.apply_builtin_mcp(str(self.project), self.write_atomic), [])
		self.assertEqual(len(self.written), 1)
		self.assertFalse(self.user.exists())
		self.assertFalse(self.shared.exists())

	def test_read_only_file_is_not_replaced(self):
		"""A read-only settings file is refused, as for the cache lifetime."""
		write(self.local, {"other": 1})
		os.chmod(self.local, 0o444)
		self.addCleanup(os.chmod, self.local, 0o644)
		before = self.local.read_bytes()
		with self.assertRaisesRegex(OSError, "read-only"):
			CLAUDE.apply_builtin_mcp(str(self.project), self.write_atomic)
		self.assertEqual(self.local.read_bytes(), before)

	def test_apply_one_server(self):
		"""SERVERS limits the apply to the named servers; a missing local file is created."""
		self.assertEqual(CLAUDE.apply_builtin_mcp(str(self.project), self.write_atomic, servers=["claude-artifacts"]), BOTH[1:])
		self.assertEqual(json.loads(self.local.read_text(encoding="utf-8")), {"enableArtifact": False})
		self.assertEqual(self.changes(), BOTH[:1])
		self.assertEqual(CLAUDE.apply_builtin_mcp(str(self.project), self.write_atomic, servers=["claude-in-chrome"]), BOTH[:1])
		self.assertEqual(json.loads(self.local.read_text(encoding="utf-8")), {"enableArtifact": False, "deniedMcpServers": [CHROME]})
		self.assertEqual(CLAUDE.apply_builtin_mcp(str(self.project), self.write_atomic, servers=[]), [])

	def test_broken_settings_file(self):
		"""A damaged settings file, or a local deny list that is not a list, gives no advice; apply raises and leaves every file as it was."""
		for path, data in ((self.local, "{"), (self.local, "[]"), (self.local, {"deniedMcpServers": "claude-in-chrome"}),
		                   (self.shared, "{"), (self.user, '"text"')):
			with self.subTest(path=path.name, data=data):
				write(path, data)
				before = self.snapshot()
				self.assertIsNone(self.advice())
				with self.assertRaises(ValueError):
					CLAUDE.apply_builtin_mcp(str(self.project), self.write_atomic)
				self.assertEqual(before, self.snapshot())
				self.assertEqual(self.written, [])
				path.unlink()

	def test_linked_or_home_project(self):
		"""A linked settings file or a home-folder project gives no advice."""
		outside = self.root / "outside.json"
		write(outside, {})
		self.local.parent.mkdir()
		try:
			self.local.symlink_to(outside)
		except OSError:
			self.skipTest("symlinks unavailable")
		self.assertIsNone(self.advice())
		self.local.unlink()
		with mock.patch.object(P, "is_home_or_parent", return_value=True):
			self.assertIsNone(self.advice())

	def test_other_providers_unchanged(self):
		"""Providers without built-in servers to switch off show and write nothing for them."""
		for name in ("aider", "gemini", "gpt"):
			with self.subTest(provider=name):
				provider = P.get_provider(name)
				self.assertEqual(provider.BUILTIN_MCP_OFF, ())
				self.assertEqual(provider.builtin_mcp_changes(str(self.project)), [])
				self.assertEqual(provider.apply_builtin_mcp(str(self.project), self.write_atomic), [])
		self.assertIsNone(self.advice("gemini"))
		self.assertEqual(self.written, [])


if __name__ == "__main__":
	unittest.main(verbosity=2)
