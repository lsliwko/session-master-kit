#!/usr/bin/env python3
"""Recommended Claude Code output style: the session advice preview and the explicit project-local write."""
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
P = tkit.load_path("test_output_style_providers", tkit.kit_path("providers", folder=ROOT / "session-master-kit"))
CLAUDE = P.get_provider("claude")


def write(path, data):
	"""Write DATA as JSON (or a raw string) to PATH, creating its folder."""
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")


class TestOutputStyle(unittest.TestCase):
	"""Advice and apply for `outputStyle` in <project>/.claude/settings.local.json."""
	def setUp(self):
		"""Create an empty project and home; no tuned limits, so only the style can be advised."""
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
		servers = mock.patch.object(CLAUDE, "builtin_mcp_changes", return_value=[])	# the built-in MCP item has its own tests
		servers.start()
		self.addCleanup(servers.stop)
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

	def test_preview_is_read_only(self):
		"""No style anywhere: one short warning and a console message naming the change and the apply command; nothing written."""
		before = self.snapshot()
		with mock.patch.object(P, "write_atomic", side_effect=AssertionError), mock.patch("subprocess.Popen", side_effect=AssertionError):
			result = self.advice()
		self.assertEqual(set(result), {"warning", "message"})
		self.assertEqual(result["warning"], "Set the Claude Code output style to Concise (applies after /clear or a restart).")
		self.assertIn('outputStyle = "Concise" in .claude/settings.local.json (currently unset; applies after /clear or a restart)',
		              result["message"].splitlines())
		self.assertIn("how to set Claude Code output style in this project only", result["message"])
		self.assertIn("no permission", result["message"])
		self.assertNotIn("context-tune", result["message"])	# the exact line to change, no command
		self.assertNotIn("compaction settings", result["warning"])
		self.assertEqual(before, self.snapshot())

	def test_default_counts_as_unset(self):
		"""A "default" style at any level is still advised; the local value is reported."""
		write(self.user, {"outputStyle": "default"})
		write(self.local, {"outputStyle": "Default"})
		self.assertIn("(currently default;", self.advice()["message"])
		self.assertEqual(CLAUDE.output_style_change(str(self.project)), ("Default", "Concise"))

	def test_custom_style_respected(self):
		"""Another style chosen in the project, local or user settings gives no advice and no write."""
		for path in (self.shared, self.local, self.user):
			with self.subTest(path=path.name):
				write(path, {"outputStyle": "Explanatory"})
				before = self.snapshot()
				self.assertIsNone(self.advice())
				self.assertEqual(CLAUDE.apply_output_style(str(self.project), self.write_atomic), [])
				self.assertEqual(before, self.snapshot())
				path.unlink()
		write(self.user, {"outputStyle": "Explanatory"})
		write(self.local, {"outputStyle": "default"})
		self.assertIsNone(self.advice())

	def test_already_set(self):
		"""Concise in effect from any level needs no change; a local "default" over a user Concise is advised."""
		for path in (self.local, self.shared, self.user):
			with self.subTest(path=path.name):
				write(path, {"outputStyle": "Concise"})
				self.assertIsNone(self.advice())
				self.assertEqual(CLAUDE.apply_output_style(str(self.project), self.write_atomic), [])
				path.unlink()
		write(self.user, {"outputStyle": "Concise"})
		write(self.local, {"outputStyle": "default"})
		self.assertIsNotNone(self.advice())

	def test_apply_keeps_other_keys(self):
		"""The explicit apply writes the style once with the atomic writer and keeps every other key; dry run writes nothing."""
		write(self.local, {"permissions": {"allow": ["Bash(ls)"]}, "modelSettings": {"m": {"autoCompactWindow": 300000}}})
		before = self.snapshot()
		self.assertEqual(CLAUDE.apply_output_style(str(self.project), self.write_atomic, dry_run=True), [(None, "Concise")])
		self.assertEqual(before, self.snapshot())
		self.assertEqual(CLAUDE.apply_output_style(str(self.project), self.write_atomic), [(None, "Concise")])
		self.assertEqual(self.written, [os.path.join(str(self.project), CLAUDE.COMPACT_SETTINGS_FILE)])
		self.assertEqual(json.loads(self.local.read_text(encoding="utf-8")), {
			"permissions": {"allow": ["Bash(ls)"]}, "modelSettings": {"m": {"autoCompactWindow": 300000}}, "outputStyle": "Concise"})
		self.assertIsNone(self.advice())
		self.assertEqual(CLAUDE.apply_output_style(str(self.project), self.write_atomic), [])
		self.assertEqual(len(self.written), 1)
		self.assertFalse(self.user.exists())

	def test_read_only_file_is_not_replaced(self):
		"""A read-only settings file is refused, as for the cache lifetime."""
		write(self.local, {"other": 1})
		os.chmod(self.local, 0o444)
		self.addCleanup(os.chmod, self.local, 0o644)
		before = self.local.read_bytes()
		with self.assertRaisesRegex(OSError, "read-only"):
			CLAUDE.apply_output_style(str(self.project), self.write_atomic)
		self.assertEqual(self.local.read_bytes(), before)

	def test_apply_creates_missing_file(self):
		"""A missing local settings file is created with the style only."""
		self.assertEqual(CLAUDE.apply_output_style(str(self.project), self.write_atomic), [(None, "Concise")])
		self.assertEqual(json.loads(self.local.read_text(encoding="utf-8")), {"outputStyle": "Concise"})

	def test_broken_settings_file(self):
		"""A damaged settings file at any level gives no advice; apply raises and leaves every file as it was."""
		for path, data in ((self.local, "{"), (self.local, "[]"), (self.shared, "{"), (self.user, '"text"')):
			with self.subTest(path=path.name, data=data):
				write(path, data)
				before = self.snapshot()
				self.assertIsNone(self.advice())
				with self.assertRaises(ValueError):
					CLAUDE.apply_output_style(str(self.project), self.write_atomic)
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
		"""Providers without an output style setting show nothing for it."""
		for name in ("aider", "gemini", "gpt"):
			with self.subTest(provider=name):
				provider = P.get_provider(name)
				self.assertEqual(provider.OUTPUT_STYLE_KEY, "")
				self.assertIsNone(provider.output_style_change(str(self.project)))
				self.assertEqual(provider.apply_output_style(str(self.project), self.write_atomic), [])
		self.assertIsNone(self.advice("aider"))
		self.assertIsNone(self.advice("gemini"))
		self.assertEqual(self.written, [])


if __name__ == "__main__":
	unittest.main(verbosity=2)
