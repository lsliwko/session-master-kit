#!/usr/bin/env python3
"""Claude Code autoCompactWindow buffer: `context_tuning.compact_buffer` (kit default 45000, Claude default 34000) is added to the
hard limit by `claude_windows`, a configured value is honoured, 0 keeps the unbuffered window and a dry run writes nothing.
Usage: python3 test-kit-compact-margin.py [KIT_PROJECT_ROOT] [-v]"""
import json
import os
import shutil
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
MODEL = "claude-opus-5-5"
DOC = {"models": {MODEL: {"provider": "claude", "hard": 200000, "soft": 150000, "applied": True, "ceiling": 200000}}}


def window(config):
	"""Return the Claude window of the opus model for the kit CONFIG."""
	return T.claude_windows(DOC, config, {}, P)[MODEL]


class CompactBuffer(unittest.TestCase):
	"""The window is the hard limit plus the compaction buffer."""

	def test_default_buffer(self):
		"""No configuration: hard 200000 -> window 234000 with the Claude buffer (tuning on or off); the kit default stays 45000."""
		self.assertEqual(T.tune_config({})["compact_buffer"], 45000)
		self.assertEqual(T.tune_buffer({}, T.tune_config({}), "claude", MODEL), 34000)
		self.assertEqual(T.tune_buffer({}, T.tune_config({}), "gemini", "gemini-2.5-pro"), 45000)
		self.assertEqual(window({}), 234000)
		self.assertEqual(window({"context_tuning": {"enabled": True}}), 234000)

	def test_configured_buffer(self):
		"""A configured buffer replaces the default; a wrong type is ignored."""
		self.assertEqual(window({"context_tuning": {"compact_buffer": 50000}}), 250000)
		self.assertEqual(window({"context_tuning": {"compact_buffer": "x"}}), 234000)

	def test_zero_buffer_is_old_behaviour(self):
		"""Buffer 0 gives the unbuffered window: the hard limit; a sub-agent cap never raises it."""
		self.assertEqual(window({"context_tuning": {"compact_buffer": 0}}), 200000)
		self.assertEqual(window({"context_tuning": {"compact_buffer": 0}, "context_cap": {"tokens": 150000}}), 200000)
		self.assertEqual(window({"context_tuning": {"compact_buffer": 0}, "context_cap": {"tokens": 390000}}), 200000)
		self.assertEqual(T.claude_window(200000, 150000), 200000)

	def test_dry_run_writes_nothing(self):
		"""apply_claude_windows with dry_run reports the 234000 change and leaves the file alone; a real run writes it."""
		tmp = tempfile.mkdtemp(prefix="kitmargin-")
		self.addCleanup(shutil.rmtree, tmp, True)
		path = os.path.join(tmp, "settings.local.json")
		before = json.dumps({"other": 1})
		with open(path, "w") as f:
			f.write(before)
		wins = T.claude_windows(DOC, {}, {}, P)
		ch = T.apply_claude_windows(path, wins, P.write_atomic, dry_run=True)
		self.assertEqual(ch, [(MODEL, None, 234000)])
		with open(path) as f:
			self.assertEqual(f.read(), before)
		T.apply_claude_windows(path, wins, P.write_atomic)
		with open(path) as f:
			self.assertEqual(json.load(f)["modelSettings"][MODEL]["autoCompactWindow"], 234000)
		self.assertEqual(T.apply_claude_windows(path, wins, P.write_atomic), [])


class GeminiThreshold(unittest.TestCase):
	"""Gemini CLI uses one fractional threshold and preserves other settings."""

	def test_thresholds(self):
		model = "gemini-2.5-pro"
		doc = {"models": {model: {"provider": "gemini", "hard": 200000, "ceiling": 300000},
		                  "unknown": {"provider": "gemini", "hard": 200000}, MODEL: DOC["models"][MODEL]}}
		self.assertEqual(T.gemini_windows(doc, {}, {}), {model: 0.345})
		cfg = {"context_tuning": {"enabled": True, "compact_buffer": 50000, "model_windows": {model: 500000}}}
		self.assertEqual(T.gemini_windows(doc, cfg, {}), {model: 0.5})
		settings = {"provider_rules": {"gemini": {"master_context": 400000}}}
		self.assertEqual(T.gemini_windows(doc, cfg, settings), {model: 0.9})
		doc["models"][model]["applied"] = True
		self.assertEqual(T.gemini_windows(doc, {}, settings), {model: 0.245})
		cfg["context_tuning"]["model_windows"][model] = 200000
		self.assertEqual(T.gemini_windows(doc, cfg, {}), {model: 1.0})
		self.assertEqual(T.gemini_windows(doc, {"context_tuning": {"compact_buffer": 0}}, {}), {model: 0.2})

	def test_settings_merge(self):
		with tempfile.TemporaryDirectory() as tmp:
			path = os.path.join(tmp, ".gemini", "settings.json")
			wins = {"gemini-2.5-pro": 0.245, "gemini-2.5-flash": 0.345}
			self.assertEqual(T.apply_gemini_windows(path, {}, P.write_atomic), [])
			self.assertEqual(T.apply_gemini_windows(path, wins, P.write_atomic, dry_run=True), [("gemini-2.5-pro", None, 0.245)])
			self.assertFalse(os.path.exists(os.path.dirname(path)))
			T.apply_gemini_windows(path, wins, P.write_atomic)
			self.assertEqual(BASE.jload(path), {"model": {"compressionThreshold": 0.245}})
			original = {"model": {"name": "gemini-2.5-pro", "compressionThreshold": 0.8}, "hooks": {"BeforeAgent": []}, "other": 1}
			P.write_atomic(path, json.dumps(original))
			self.assertEqual(T.apply_gemini_windows(path, wins, P.write_atomic, dry_run=True), [("gemini-2.5-pro", 0.8, 0.245)])
			self.assertEqual(BASE.jload(path), original)
			T.apply_gemini_windows(path, wins, P.write_atomic)
			original["model"]["compressionThreshold"] = 0.245
			self.assertEqual(BASE.jload(path), original)
			self.assertEqual(T.apply_gemini_windows(path, wins, P.write_atomic), [])
			for invalid in ("{", "[]", '{"model": []}', '{"other": 1, "other": 2}'):
				P.write_atomic(path, invalid)
				with self.assertRaises(ValueError):
					T.apply_gemini_windows(path, wins, P.write_atomic)
				self.assertEqual(BASE.text(path), invalid)


class GeminiCommand(BASE.Project):
	"""Apply the Gemini threshold from a real fixture ledger through the CLI."""

	def test_apply_gemini(self):
		P.write_atomic(os.path.join(self.state, "session-stats.jsonl"), json.dumps(BASE.session_row("gemini-2.5-pro", 40000, 140000, 50, provider="gemini")) + "\n")
		path = os.path.join(self.proj, ".gemini", "settings.json")
		rc, out, err = self.run_k("master.py", "context-tune", "--apply-gemini", "--dry-run")
		self.assertEqual(rc, 0, err)
		self.assertIn("compressionThreshold unset -> 0.345 (dry run)", out)
		self.assertFalse(os.path.exists(path))
		self.assertFalse(os.path.exists(T.tuned_path(self.state)))
		rc, out, err = self.run_k("master.py", "context-tune", "--apply-gemini")
		self.assertEqual(rc, 0, err)
		self.assertEqual(BASE.jload(path)["model"]["compressionThreshold"], 0.345)
		cfg = {"context_tuning": {"enabled": True, "compact_buffer": 0}, "main_context": {"auto_compact": {"gemini_settings": "custom.json"}}}
		P.write_atomic(os.path.join(self.proj, "session-master-kit", "session-master-config.json"), json.dumps(cfg))
		rc, out, err = self.run_k("master.py", "context-tune", "--apply-gemini", "--settings", "override.json")
		self.assertEqual(rc, 0, err)
		self.assertEqual(BASE.jload(os.path.join(self.proj, "override.json"))["model"]["compressionThreshold"], 0.3)
		self.assertFalse(os.path.exists(os.path.join(self.proj, "custom.json")))
		rc, out, err = self.run_k("master.py", "context-tune", "--apply-gemini")
		self.assertEqual(rc, 0, err)
		self.assertEqual(BASE.jload(os.path.join(self.proj, "custom.json"))["model"]["compressionThreshold"], 0.3)
		self.assertEqual(BASE.jload(path)["model"]["compressionThreshold"], 0.345)
		self.assertEqual(T.compact_config({"auto_compact": {"gemini_settings": " ~/.gemini/settings.json "}})["gemini_settings"],
		                 os.path.expanduser("~/.gemini/settings.json"))
		cfg["context_tuning"]["compact_buffer"] = 50000
		P.write_atomic(os.path.join(self.proj, "session-master-kit", "session-master-config.json"), json.dumps(cfg))
		os.remove(T.tuned_path(self.state))
		self.prompt(self.gemini_transcript("g", 40000), event="BeforeAgent")
		self.assertEqual(BASE.jload(os.path.join(self.proj, "custom.json"))["model"]["compressionThreshold"], 0.35)


if __name__ == "__main__":
	unittest.main()
