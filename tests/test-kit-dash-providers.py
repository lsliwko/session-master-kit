#!/usr/bin/env python3
"""Offline test: the dashboard Providers panel shows the Claude row with usage and known models, and states a missing quota source."""

import importlib.util
import os
import sys
import tempfile
from unittest import mock

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load(name, path):
	"""Import the kit module from its file and return it."""
	spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, path))
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


D = _load("dash_providers_test", "session-master-kit/dashboard.py")
R = _load("dash_providers_render_test", "session-master-kit/dashboard_render.py")

USAGE = {"provider": "claude", "remaining_pct": None, "status": "unknown", "window": "", "resets_at": "", "source": "local-stats",
         "detail": "7d local usage", "plan": "", "windows": [], "recovered_note": "", "used_24h_tokens": 611000000,
         "used_7d_tokens": 5516000000, "used_24h_usd": 948.35, "used_7d_usd": 10359.91, "has_override": False}


def _catalog(config):
	"""Return the providers catalog read with a fixture state dir, CONFIG and a Claude usage record without quota percentage."""
	original = (D.M.CONFIG, D.M.STATE, D.PQ, D.MQ)
	try:
		D.M.CONFIG = config
		D.M.STATE = tempfile.mkdtemp()
		D.PQ = mock.Mock(spec=["probe_all_providers", "resolve_thresholds", "probe_codex_models"])
		D.PQ.resolve_thresholds.return_value = {}
		D.PQ.probe_all_providers.return_value = {"claude": dict(USAGE)}
		D.PQ.probe_codex_models.return_value = []
		D.MQ = None
		with mock.patch.object(D.M, "read_lock", return_value={"provider": "claude"}), \
			mock.patch.object(D.P, "probe_ollama_models", return_value=("unavailable", [])), \
			mock.patch.object(D, "_general_settings_path", return_value=os.path.join(D.M.STATE, "missing.json")), \
			mock.patch.object(D, "_detect_provider_available", return_value=True):
			return D._read_general_settings()
	finally:
		D.M.CONFIG, D.M.STATE, D.PQ, D.MQ = original


def _row(gs, pid="claude"):
	"""Return the catalog row of provider PID."""
	return next(r for r in gs["providers_catalog"] if r["id"] == pid)


def _panel(gs):
	"""Render the whole page for general settings GS and return the HTML."""
	snap = dict(project="Demo", generated_at="", kit_version="1.0.0", procs=[], by_activity=[],
	            open_tasks=[], open_questions=[], by_provider={}, master=dict(name="", alive=False),
	            general_settings=gs, context=dict(provider="", model="", last_tokens=0, soft=1, hard=2),
	            totals=dict(est_usd=0, cache_hit_pct=0, cache_read=0, total_in=0, fresh=0, rereads=0, transcripts=0))
	return D.render_html(snap, auto_refresh=False)


def test_claude_models_known_with_availability_note():
	"""The Claude row lists the known models and flags them as not verifiable."""
	row = _row(_catalog({}))
	assert row["models"] == ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2"], row["models"]
	assert row["model_discovery"] == "known" and all(d["available"] for d in row["models_detail"])
	html = D._render_provider_model_availability(row)
	for m in row["models"]:
		assert m in html
	assert "not verified" in html.lower() or "not verifiable" in html.lower()


def test_config_overrides_known_models():
	"""config provider_models replaces the built-in Claude list."""
	row = _row(_catalog({"provider_models": {"claude": ["claude-x-1"]}}))
	assert row["models"] == ["claude-x-1"]


def test_unknown_quota_text_and_usage():
	"""A Claude row without a quota percentage still shows its usage and says there is no local quota source."""
	gs = _catalog({})
	row = _row(gs)
	assert row["quota"]["remaining_pct"] is None and row["quota"]["used_7d_tokens"] == 5516000000
	html = _panel(gs)
	i = html.index("data-gs-prov-row='claude'")
	part = html[i:html.index("data-gs-prov-row=", i + 10)] if "data-gs-prov-row=" in html[i + 10:] else html[i:]
	assert "No local quota source" in part, part[:2000]
	assert "claude-opus-5-5" in part and "7d:" in part and "$10359.91" in part


def test_gemini_models_known():
	"""The Gemini row lists the built-in known models; config provider_models replaces them."""
	gs = _catalog({})
	D.P.known_models  # attribute exists
	assert D.P.known_models("gemini", {}) == ["gemini-4-neon-high", "gemini-4-neon-xhigh", "gemini-3.5-flash-lite"]
	assert D.P.known_models("gemini", {"provider_models": {"gemini": ["g-x"]}}) == ["g-x"]
	assert gs["providers_catalog"]


def test_plan_budget_gives_allowance():
	"""A configured provider_quotas.budgets.claude weekly token budget turns local usage into a remaining percentage."""
	PQ = _load("pq_budget_test", "session-master-kit/provider_quota.py")
	stats = {"tokens_7d": 250, "tokens_24h": 0, "usd_7d": 0.0, "usd_24h": 0.0}
	cfg = {"provider_quotas": {"budgets": {"claude": {"weekly_token_budget": 1000}}}}
	probe = PQ._probe_budget_fallback("claude", stats, config=cfg)
	assert probe["remaining_pct"] == 75.0 and probe["source"] == "local-budget", probe
	assert PQ._probe_budget_fallback("claude", stats, config={}) is None


if __name__ == "__main__":
	failed = 0
	for name, fn in sorted(globals().items()):
		if name.startswith("test_") and callable(fn):
			try:
				fn()
				print("PASS", name)
			except Exception as exc:
				failed += 1
				print("FAIL", name, repr(exc)[:600])
	print("ALL PASS" if not failed else f"{failed} FAILED")
	sys.exit(1 if failed else 0)
