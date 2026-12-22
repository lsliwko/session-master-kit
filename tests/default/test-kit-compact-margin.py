#!/usr/bin/env python3
"""The host's own compaction setting for the master limit: Claude Code gets one top-level window and Gemini CLI one threshold, both HOST_MARGIN
above the limit; other settings stay and a dry run writes nothing.
Usage: python3 test-kit-compact-margin.py [KIT_PROJECT_ROOT] [-v]"""
import json
import os
import sys
import tempfile
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BASE = tkit.load_path("kitcompact_base", os.path.join(ROOT, "tests", "default", "test-kit-compact.py"), register=True)
T = BASE.T
P = BASE.P


class MasterWindow(unittest.TestCase):
	"""Provider.apply_master_window for Claude Code and Gemini CLI."""

	def apply(self, provider, path, hard, config=None, dry_run=False):
		"""Write the window of PROVIDER for the master limit HARD into PATH; return the [(model, old, new)] changes."""
		return P.get_provider(provider).apply_master_window(path, hard, config or {}, P.write_atomic, dry_run=dry_run)

	def test_claude(self):
		"""The limit plus the host margin, never below the smallest window the host accepts; other keys stay, a file that is no object is refused."""
		with tempfile.TemporaryDirectory() as tmp:
			path = os.path.join(tmp, ".claude", "settings.local.json")
			self.assertEqual(self.apply("claude", path, 200000, dry_run=True), [(None, None, 234000)])
			self.assertFalse(os.path.exists(os.path.dirname(path)))
			self.assertEqual(self.apply("claude", path, 200000), [(None, None, 234000)])
			self.assertEqual(self.apply("claude", path, 200000), [])
			P.write_atomic(path, json.dumps({"permissions": {"allow": ["Bash(ls)"]}, "autoCompactWindow": 1}))
			self.assertEqual(self.apply("claude", path, 1000), [(None, 1, 100000)])
			self.assertEqual(BASE.jload(path), {"permissions": {"allow": ["Bash(ls)"]}, "autoCompactWindow": 100000})
			P.write_atomic(path, "[1, 2]")
			with self.assertRaises(ValueError):
				self.apply("claude", path, 200000)
			self.assertEqual(BASE.text(path), "[1, 2]")

	def test_gemini(self):
		"""One share of the top model's window, at most 1; hooks and other settings stay, a damaged or ambiguous file is refused."""
		model = P.resolve_model_tier("top", "gemini", {}, None)
		with tempfile.TemporaryDirectory() as tmp:
			path = os.path.join(tmp, ".gemini", "settings.json")
			self.assertEqual(self.apply("gemini", path, 211000, dry_run=True), [(model, None, 0.245)])
			self.assertFalse(os.path.exists(os.path.dirname(path)))
			self.apply("gemini", path, 211000)
			self.assertEqual(BASE.jload(path), {"model": {"compressionThreshold": 0.245}})
			original = {"model": {"name": model, "compressionThreshold": 0.8}, "hooks": {"BeforeAgent": []}, "other": 1}
			P.write_atomic(path, json.dumps(original))
			self.assertEqual(self.apply("gemini", path, 211000, dry_run=True), [(model, 0.8, 0.245)])
			self.assertEqual(BASE.jload(path), original)
			self.apply("gemini", path, 211000)
			original["model"]["compressionThreshold"] = 0.245
			self.assertEqual(BASE.jload(path), original)
			self.assertEqual(self.apply("gemini", path, 211000), [])
			small = {"context_tuning": {"model_windows": {"gemini": 200000}}}
			self.assertEqual(self.apply("gemini", path, 211000, small, dry_run=True), [(model, 0.245, 1.0)])
			for invalid in ("{", "[]", '{"model": []}', '{"other": 1, "other": 2}'):
				P.write_atomic(path, invalid)
				with self.assertRaises(ValueError):
					self.apply("gemini", path, 211000)
				self.assertEqual(BASE.text(path), invalid)


class GeminiCommand(BASE.Project):
	"""`context-tune --apply-gemini` through the CLI."""

	def test_apply_gemini(self):
		"""The master limit in use decides, not the recommendation; the file comes from --settings, the config or the default; the hook never writes it."""
		P.write_atomic(os.path.join(self.state, "session-stats.jsonl"), json.dumps(BASE.session_row("gemini-2.5-pro", 40000, 140000, 50, provider="gemini")) + "\n")
		path = os.path.join(self.proj, ".gemini", "settings.json")
		rc, out, err = self.run_k("master.py", "context-tune", "--apply-gemini", "--dry-run")
		self.assertEqual(rc, 0, err)
		self.assertIn("compressionThreshold unset -> 0.184 (dry run)", out)
		self.assertFalse(os.path.exists(path))
		self.assertFalse(os.path.exists(T.tuned_path(self.state)))
		rc, out, err = self.run_k("master.py", "context-tune", "--apply-gemini")
		self.assertEqual(rc, 0, err)
		self.assertEqual(BASE.jload(path)["model"]["compressionThreshold"], 0.184)
		P.write_atomic(os.path.join(self.state, "general-settings.json"), json.dumps({"provider_rules": {"gemini": {"master_context": 211000}}}))
		cfg = {"context_tuning": {"enabled": True}, "main_context": {"auto_compact": {"gemini_settings": "custom.json"}}}
		P.write_atomic(os.path.join(self.proj, "session-master-kit", "session-master-config.json"), json.dumps(cfg))
		rc, out, err = self.run_k("master.py", "context-tune", "--apply-gemini", "--settings", "override.json")
		self.assertEqual(rc, 0, err)
		self.assertEqual(BASE.jload(os.path.join(self.proj, "override.json"))["model"]["compressionThreshold"], 0.245)
		self.assertFalse(os.path.exists(os.path.join(self.proj, "custom.json")))
		os.remove(T.tuned_path(self.state))
		self.prompt(self.gemini_transcript("g", 40000), event="BeforeAgent")
		self.assertTrue(os.path.exists(T.tuned_path(self.state)))
		self.assertFalse(os.path.exists(os.path.join(self.proj, "custom.json")))	# the hook only recommends
		rc, out, err = self.run_k("master.py", "context-tune", "--apply-gemini")
		self.assertEqual(rc, 0, err)
		self.assertEqual(BASE.jload(os.path.join(self.proj, "custom.json"))["model"]["compressionThreshold"], 0.245)
		self.assertEqual(BASE.jload(path)["model"]["compressionThreshold"], 0.184)
		self.assertEqual(T.compact_config({"auto_compact": {"gemini_settings": " ~/.gemini/settings.json "}})["gemini_settings"],
		                 os.path.expanduser("~/.gemini/settings.json"))


if __name__ == "__main__":
	unittest.main()
