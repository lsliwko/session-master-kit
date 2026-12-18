#!/usr/bin/env python3
"""Regression tests of dashboard fixes: calendar-day chart bars (B1), ledger-only runs capped at the usage window (B7),
hourly cache keyed by its inputs (B8).
Usage: python3 test-kit-dash-usage-windows-and-hourly-cache.py [KIT_PROJECT_ROOT]"""
import os
import sys
import time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "session-master-kit"))
import dashboard_metrics as DM  # noqa: E402
import dashboard_render as DR  # noqa: E402



def _hours(n, end):
	"""Return N hourly buckets ending at epoch END, each holding 1 input token."""
	return [{"epoch": end - (n - 1 - i) * 3600, "input": 1, "cache_creation": 0, "output": 0, "cache_read": 0, "fresh": 1, "requests": 1} for i in range(n)]


def test_b1_bars_are_calendar_days():
	"""Weekly bars hold one local calendar day each, labelled with that day (the last bar is today)."""
	end = int(time.time() // 3600) * 3600
	rolled = DR._rollup_token_buckets(_hours(7 * 24, end), 7)
	days = [time.strftime("%Y-%m-%d", time.localtime(b["epoch"])) for b in rolled]
	assert len(set(days)) == len(days) and len(days) <= 7, days
	assert rolled[-1]["hour"] == time.strftime("%b %d", time.localtime(end)), (rolled[-1]["hour"], days)
	assert 6 * 24 < sum(b["input"] for b in rolled) <= 7 * 24


def test_b7_excess_over_window_reported():
	"""Source check: the excess of the agent rows over the usage window is computed (the API panel carries it as `over_window`)."""
	assert "by_agent_over_window" in open(os.path.join(os.path.dirname(DM.__file__), "smk", "dashboard", "metrics_windows.py"), encoding="utf-8").read()


def test_b8_hourly_cache_keyed_by_inputs():
	"""A changed stats row list is not served from the cached hourly buckets."""
	DM._HOURLY_CACHE.clear()
	now = None
	rows1 = [{"start": "2026-01-01T00:00:00Z", "fresh": 1}]
	DM._collect_hourly_tokens_24h(rows1, now=now, window_days=1)
	first = DM._HOURLY_CACHE[1]
	DM._collect_hourly_tokens_24h(rows1, now=now, window_days=1)
	assert DM._HOURLY_CACHE[1] is first, "same inputs reuse the cache"
	DM._collect_hourly_tokens_24h(rows1 + [{"start": "2026-01-01T01:00:00Z", "fresh": 2}], now=now, window_days=1)
	assert DM._HOURLY_CACHE[1] is not first, "changed inputs rebuild"


def test_fmt_dur_works_unbound():
	"""_fmt_dur formats durations in a freshly loaded dashboard_render module that bind() never touched (no NameError on TP)."""
	import importlib.util
	mod = tkit.load_path("dr_unbound", tkit.kit_path("dashboard_render", root=ROOT))
	assert mod.TP is None
	assert mod._fmt_dur(None) == "—"
	assert mod._fmt_dur(45) == "45.00 s"
	assert mod._fmt_dur(0.1251) == "0.13 s"
	assert mod._fmt_dur(59.99995787499938) == "60.00 s"
	assert mod._fmt_dur(125 * 60) == "2h 5m"


if __name__ == "__main__":
	failed = 0
	for name, fn in sorted(globals().items()):
		if name.startswith("test_") and callable(fn):
			try:
				fn()
				print("PASS", name)
			except AssertionError as exc:
				failed += 1
				print("FAIL", name, exc)
	print("ALL PASS" if not failed else "%d FAILED" % failed)
	sys.exit(1 if failed else 0)
