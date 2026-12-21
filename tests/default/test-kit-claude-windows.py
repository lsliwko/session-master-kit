"""Claude auto-compaction follows applied model limits before provider-wide defaults."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit
sys.path.pop(0)

P = tkit.load("providers")
T = P._context_tuning_module()


@mock.patch.dict(os.environ, {"CONTEXT_CAP_TOKENS": ""})
class ClaudeWindows(unittest.TestCase):
	"""Claude compaction windows prefer applied model limits over the provider-wide rule."""
	def setUp(self):
		"""Two Claude models: one with an applied limit, one with only a tuned limit."""
		self.doc = {"models": {
			"claude-opus": {"provider": "claude", "hard": 315000, "soft": 210000, "applied": True, "ceiling": 450000},
			"claude-sonnet": {"provider": "claude", "hard": 220000, "soft": 150000, "ceiling": 300000},
		}}

	def test_provider_rule_only_for_unapplied_model(self):
		"""The provider-wide rule replaces only the limit of a model that was not applied."""
		settings = {"provider_rules": {"claude": {"master_context": 250000}}}
		for enabled in (False, True):
			with self.subTest(enabled=enabled):
				cfg = {"context_tuning": {"enabled": enabled, "compact_buffer": 27000}}
				self.assertEqual(T.claude_windows(self.doc, cfg, settings, P),
				                 {"claude-opus": 342000, "claude-sonnet": 277000})

	def test_without_provider_rule(self):
		"""Without a provider rule, an unapplied model uses its tuned limit only while tuning is on; otherwise it is left alone."""
		for enabled, expected in ((False, {"claude-opus": 342000}), (True, {"claude-opus": 342000, "claude-sonnet": 247000})):
			with self.subTest(enabled=enabled):
				cfg = {"context_tuning": {"enabled": enabled, "compact_buffer": 27000}}
				self.assertEqual(T.claude_windows(self.doc, cfg, {}, P), expected)

	def test_model_without_limit_gets_its_recommendation(self):
		"""A model with no active limit uses its own recommendation, never the ceiling or another tier's limit."""
		doc = {"models": {"claude-sonnet": {"provider": "claude", "recommended": 150000, "ceiling": 300000},
		                  "claude-haiku": {"provider": "claude", "ceiling": 400000}}}
		cfg = {"context_tuning": {"enabled": True, "compact_buffer": 34000}}
		self.assertEqual(T.claude_windows(doc, cfg, {}, P), {"claude-sonnet": 184000})

	def test_agent_cap_never_raises_the_window(self):
		"""Estimated per-agent caps (up to 400k) and a running agent's own cap leave the window at hard limit + buffer."""
		doc = {"models": {
			"claude-opus-5-5": {"provider": "claude", "tier": "top", "hard": 150000, "soft": 115000, "applied": True, "recommended": 150000},
			"claude-sonnet-5-5": {"provider": "claude", "tier": "mid", "recommended": 150000, "ceiling": 300000},
			"claude-fable-5-1": {"provider": "claude", "tier": "deep", "hard": 400000, "soft": 300000, "applied": True},
		}}
		cfg = {"context_tuning": {"enabled": True, "compact_buffer": 34000}, "context_cap": {"estimate_per_agent": True, "max_agent_tokens": 400000}}
		expected = {"claude-opus-5-5": 184000, "claude-sonnet-5-5": 184000, "claude-fable-5-1": 434000}
		self.assertEqual(T.claude_windows(doc, cfg, {}, P), expected)
		with mock.patch.object(P, "agent_context_rows", return_value=[
				{"provider": "claude", "kind": "agent", "requested_model": "claude-opus-5-5", "context_limit": {"tokens": 400000}}]):
			self.assertEqual(T.claude_windows(doc, cfg, {}, P, state="unused"), expected)

	def test_claude_default_buffer(self):
		"""Without a project compact_buffer, Claude top, mid and default tiers add 34000; the deep tier keeps 45000."""
		doc = {"models": {
			"claude-opus-5-5": {"provider": "claude", "hard": 150000, "soft": 115000, "applied": True},
			"claude-fable-5-1": {"provider": "claude", "hard": 400000, "soft": 300000, "applied": True},
		}}
		self.assertEqual(T.claude_windows(doc, {}, {}, P), {"claude-opus-5-5": 184000, "claude-fable-5-1": 445000})


if __name__ == "__main__":
	unittest.main()
