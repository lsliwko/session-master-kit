#!/usr/bin/env python3
"""Tokens-per-hour heatmap of the dashboard usage API (`/api/v2/usage/tokens`): rows and cells from hourly buckets, empty hours,
provider filter, fresh/all series, day boundaries, range rows and the daylight-saving repeat hour.
Usage: python3 test-kit-hour-table.py [KIT_PROJECT_ROOT]"""
import calendar
import importlib.util
import os
import sys
import time
import types
import unittest

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]) else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]):
	del sys.argv[1]
os.environ["TZ"] = "UTC"	# local time = UTC so day boundaries are exact
if hasattr(time, "tzset"):
	time.tzset()
sys.dont_write_bytecode = True
_spec = importlib.util.spec_from_file_location("smk_dashboard_render", os.path.join(ROOT, "session-master-kit", "dashboard_render.py"))
R = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(R)
_spec = importlib.util.spec_from_file_location("smk_dashboard_api_v2", os.path.join(ROOT, "session-master-kit", "dashboard_api_v2.py"))
A = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(A)
A.D = types.SimpleNamespace(_rollup_token_buckets=R._rollup_token_buckets,
                            P=types.SimpleNamespace(iter_providers=lambda: [types.SimpleNamespace(NAME="claude"), types.SimpleNamespace(NAME="gpt")]))
T0 = calendar.timegm((2026, 12, 14, 15, 0, 0))	# the last hour of every fixture: Mon 2026-12-14 15:00


def make_buckets(days, values=None):
	"""Return hourly buckets for DAYS*24 hours ending at T0; VALUES maps an epoch to a dict of fields to set (all others 0)."""
	out = []
	for i in range(days * 24):
		h = T0 - (days * 24 - 1 - i) * 3600
		b = {"epoch": h, "hour": time.strftime("%H:00", time.localtime(h)), "input": 0, "cache_creation": 0, "output": 0, "cache_read": 0,
		     "fresh": 0, "requests": 0}
		b.update((values or {}).get(h, {}))
		out.append(b)
	return out


def cells(buckets, days):
	"""Return ({(row label, hour): (fresh, all, requests)}, [row labels]) of the heatmap of BUCKETS for DAYS days."""
	hm = A._heatmap(buckets, days)
	return {(hm["rows"][row], hour): (fresh, everything, reqs) for hour, row, fresh, everything, reqs in hm["cells"]}, hm["rows"]


class HourTable(unittest.TestCase):
	"""_heatmap(): one hour-of-day table per range."""

	def test_cells_from_hourly_buckets(self):
		"""A cell holds the hour's tokens (fresh = input + cache create + output, all adds cache read) and its requests."""
		h = T0 - 2 * 3600	# 13:00
		b = make_buckets(1, {h: {"input": 1500, "cache_creation": 500, "output": 1000, "cache_read": 40000, "requests": 3}})
		got, rows = cells(b, 1)
		self.assertEqual(rows, ["last 24 h"])
		self.assertEqual(got, {("last 24 h", 13): (3000, 43000, 3)})

	def test_empty_hours_and_empty_table(self):
		"""Hours without tokens give no cell; no buckets give no rows."""
		self.assertEqual(A._heatmap([], 7), {"rows": [], "cells": []})
		self.assertEqual(A._heatmap(make_buckets(2), 7)["cells"], [])

	def test_day_boundaries_and_row_count(self):
		"""Longer ranges give one row per local calendar day, newest first, exactly DAYS rows; hours land in the right day and column."""
		last_midnight = calendar.timegm((2026, 12, 14, 0, 0, 0))
		vals = {last_midnight - 3600: {"input": 7000, "requests": 1}, last_midnight: {"input": 9000, "requests": 1}}
		b = make_buckets(30, vals)
		got, rows = cells(b, 7)
		self.assertEqual(len(rows), 7)
		self.assertEqual(rows[:3], ["Dec 14", "Dec 13", "Dec 12"])
		self.assertEqual(got[("Dec 14", 0)][0], 9000)	# 00:00 today
		self.assertEqual(got[("Dec 13", 23)][0], 7000)	# 23:00 yesterday
		self.assertEqual(len(cells(b, 30)[1]), 30)
		self.assertEqual(len(cells(b, 14)[1]), 14)

	def test_today_future_hours_empty_and_partial_first_day(self):
		"""Hours after the last bucket stay empty; the oldest day is partial when the data starts mid-day."""
		b = make_buckets(2, {T0: {"input": 100, "requests": 1}})	# window starts 2026-12-12 16:00
		got, rows = cells(b, 7)
		self.assertEqual(len(rows), 3)
		self.assertEqual(got[(rows[0], 15)][0], 100)
		self.assertEqual([h for (label, h) in got if label == rows[0]], [15])

	def test_last_24h_row_covers_the_window(self):
		"""The 24 hours row has one cell per hour of day taken from the last 24 buckets, across midnight."""
		yesterday_20 = T0 - 19 * 3600
		b = make_buckets(30, {yesterday_20: {"output": 5000, "requests": 1}, T0: {"output": 6000, "requests": 1}})
		got, rows = cells(b, 1)
		self.assertEqual((got[("last 24 h", 20)][0], got[("last 24 h", 15)][0]), (5000, 6000))
		self.assertEqual(sum(v[0] for v in got.values()), 11000)

	def test_dst_repeat_hour_is_added(self):
		"""Two buckets with the same local hour (daylight saving fall-back) add up into one cell."""
		if not hasattr(time, "tzset"):
			self.skipTest("no tzset")
		os.environ["TZ"] = "Europe/London"
		time.tzset()
		try:
			a = calendar.timegm((2026, 10, 25, 0, 0, 0))	# 01:00 BST
			b = [{"epoch": a + i * 3600, "input": 1000, "cache_creation": 0, "output": 0, "cache_read": 0, "requests": 1} for i in range(3)]
			got, rows = cells(b, 7)
			self.assertEqual(got[(rows[0], 1)][0], 2000)	# 01:00 BST and 01:00 GMT
		finally:
			os.environ["TZ"] = "UTC"
			time.tzset()


class UsageProviders(unittest.TestCase):
	"""_usage(): the heatmap follows the provider filter and the range."""

	def setUp(self):
		"""Hourly buckets for three providers."""
		self.snap = {"token_usage_30d_by_provider": {
			"all": make_buckets(30, {T0: {"input": 4000, "requests": 2}, T0 - 3600: {"input": 1000, "requests": 1}}),
			"claude": make_buckets(30, {T0: {"input": 1000, "requests": 1}}),
			"gpt": make_buckets(30, {T0: {"input": 3000, "requests": 1}, T0 - 3600: {"input": 1000, "requests": 1}}),
		}}

	def fresh15(self, prov, rng="24h"):
		"""Fresh tokens of the 15:00 cell in the first heatmap row of provider PROV."""
		hm = A._usage(self.snap, [rng, prov])["heatmap"]
		return next(c[2] for c in hm["cells"] if c[0] == 15 and c[1] == 0)

	def test_provider_filter(self):
		"""The gpt view's cells hold gpt tokens only; the all view holds the sum."""
		self.assertEqual((self.fresh15("gpt"), self.fresh15("claude"), self.fresh15("all")), (3000, 1000, 4000))

	def test_table_uses_hourly_buckets_not_rollup(self):
		"""The weekly heatmap has hour-of-day cells (0-23) in day rows, not one bar per day like the chart series."""
		d = A._usage(self.snap, ["7d", "all"])
		self.assertEqual(len(d["heatmap"]["rows"]), 7)
		self.assertEqual({c[0] for c in d["heatmap"]["cells"]}, {14, 15})
		self.assertEqual(d["bucket"], "1d")

	def test_range_rows(self):
		"""Every range gives its number of heatmap rows."""
		for rng, rows in (("24h", 1), ("7d", 7), ("14d", 14), ("30d", 30)):
			self.assertEqual(len(A._usage(self.snap, [rng, "all"])["heatmap"]["rows"]), rows, rng)

	def test_empty_usage_has_no_cells(self):
		"""Without any usage the heatmap has no cells."""
		self.assertEqual(A._usage({"token_usage_30d_by_provider": {"all": []}}, ["24h", "all"])["heatmap"]["cells"], [])


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]], verbosity=2)
