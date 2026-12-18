#!/usr/bin/env python3
"""24 hours token chart in 15-minute buckets: bucketing of _collect_hourly_tokens_24h(bucket_seconds=900) and the 24 hours range of the usage API
serving them (longer ranges keep their daily bars).
Usage: python3 test-kit-token-chart-15min.py [KIT_PROJECT_ROOT]"""
import calendar
import os
import sys
import time
import types
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]) else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]):
	del sys.argv[1]
os.environ["TZ"] = "UTC"
if hasattr(time, "tzset"):
	time.tzset()
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(ROOT, "session-master-kit"))


def load(name):
	"""Import a kit module by file name."""
	return tkit.load_path("smk_" + name, os.path.join(ROOT, "session-master-kit", name + ".py"))


R = load("dashboard_render")
A = load("dashboard_api_v2")
T0 = calendar.timegm((2026, 12, 14, 15, 0, 0))


def buckets(step, count, values=None):
	"""Return COUNT buckets of STEP seconds ending at T0; VALUES maps an epoch to fields to set."""
	out = []
	for i in range(count):
		h = T0 - (count - 1 - i) * step
		b = {"epoch": h, "hour": time.strftime("%H:%M", time.localtime(h)), "input": 0, "cache_creation": 0, "output": 0,
		     "cache_read": 0, "fresh": 0, "requests": 0}
		b.update((values or {}).get(h, {}))
		out.append(b)
	return out


class Bucketing(unittest.TestCase):
	"""_collect_hourly_tokens_24h with bucket_seconds."""

	def test_request_lands_in_its_quarter(self):
		"""The rolling 24h keeps both partial boundary buckets and puts 14:37 in the 14:30 bucket."""
		M = load("dashboard_metrics")
		row = {"start": "2026-12-14T14:37:00Z", "input": 100, "cache_creation": 0, "output": 50, "cache_read": 0, "requests": 2,
		       "provider": "claude", "file": ""}
		M._HOURLY_CACHE.clear()
		allq, _ = M._collect_hourly_tokens_24h([row], now=T0 + 600, bucket_seconds=900)
		self.assertEqual(len(allq), 97)
		hit = [b for b in allq if b["requests"]]
		self.assertEqual([b["hour"] for b in hit], ["14:30"])
		self.assertEqual(hit[0]["fresh"], 150)
		allh, _ = M._collect_hourly_tokens_24h([row], now=T0 + 600)
		self.assertEqual(len(allh), 24)
		self.assertEqual([b["hour"] for b in allh if b["requests"]], ["14:00"])


class Chart(unittest.TestCase):
	"""The 24 hours range of /api/v2/usage/tokens serves the 15-minute series when quarter data exists."""

	def usage(self, quarter):
		"""The 24h usage data of the provider `all` with optional quarter data."""
		A.D = types.SimpleNamespace(_rollup_token_buckets=R._rollup_token_buckets,
		                            P=types.SimpleNamespace(iter_providers=lambda: [types.SimpleNamespace(NAME="claude")]))
		snap = {"token_usage_30d_by_provider": {"all": buckets(3600, 30 * 24)}, "token_usage_24h_15min_by_provider": quarter}
		return A._usage(snap, ["24h", "all"])

	def test_24h_has_quarter_series(self):
		"""With quarter data the 24h range has 96 buckets of 15 minutes; the busy one carries its fresh tokens and label; longer ranges stay daily."""
		q = {"all": buckets(900, 96, {T0 - 900: {"input": 4000, "output": 1000, "requests": 3}})}
		d = self.usage(q)
		self.assertEqual((d["bucket"], len(d["series"])), ("15m", 96))
		busy = [b for b in d["series"] if b["requests"]]
		self.assertEqual([(b["label"], b["input"], b["output"]) for b in busy], [("14:45", 4000, 1000)])
		self.assertEqual(d["totals"]["requests"], 3)
		self.assertEqual(A._usage({"token_usage_30d_by_provider": {"all": buckets(3600, 30 * 24)}}, ["7d", "all"])["bucket"], "1d")

	def test_without_quarter_data_hourly_stays(self):
		"""Without quarter data the 24h range falls back to hourly buckets."""
		d = self.usage(None)
		self.assertEqual((d["bucket"], len(d["series"])), ("1h", 24))


if __name__ == "__main__":
	unittest.main()
