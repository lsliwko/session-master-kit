#!/usr/bin/env python3
"""Tokens-per-hour table below the dashboard token charts: rows and cells from hourly buckets, empty hours, provider filter,
fresh/all series, day boundaries, range rows, panel markup (the chart toggles apply to the table) and the static export.
Usage: python3 test-kit-hour-table.py [KIT_PROJECT_ROOT]"""
import calendar
import importlib.util
import html
import os
import re
import sys
import time
import unittest

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]) else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]):
	del sys.argv[1]
os.environ["TZ"] = "UTC"	# local time = UTC so day boundaries are exact
if hasattr(time, "tzset"):
	time.tzset()
_spec = importlib.util.spec_from_file_location("smk_dashboard_render", os.path.join(ROOT, "session-master-kit", "dashboard_render.py"))
R = importlib.util.module_from_spec(_spec)
sys.dont_write_bytecode = True
_spec.loader.exec_module(R)
E = html.escape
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


def rows_of(table):
	"""Return [(row label, [24 cell texts], total text)] of a table HTML."""
	res = []
	for tr in re.findall(r"<tr><th scope='row'>(.*?)</tr>", table, re.S):
		label, rest = tr.split("</th>", 1)
		cells = re.findall(r"<td[^>]*>(.*?)</td>", rest, re.S)
		res.append((label, cells[:24], cells[24]))
	return res


class HourTable(unittest.TestCase):
	"""_hour_table(): one table per series."""

	def test_cells_from_hourly_buckets(self):
		"""A cell shows the hour's tokens (fresh = input + cache create + output); the day total adds the cells."""
		h = T0 - 2 * 3600	# 13:00
		b = make_buckets(1, {h: {"input": 1500, "cache_creation": 500, "output": 1000, "cache_read": 40000, "requests": 3}})
		fresh = rows_of(R._hour_table(b, 1, False, E))
		self.assertEqual(len(fresh), 1)
		label, cells, total = fresh[0]
		self.assertEqual(label, "last 24 h")
		self.assertEqual(cells[13], "3k")
		self.assertEqual(total, "3k")
		self.assertEqual(sum(1 for c in cells if c), 1)
		allrow = rows_of(R._hour_table(b, 1, True, E))[0]
		self.assertEqual(allrow[1][13], "43k")	# + cache read
		self.assertEqual(allrow[2], "43k")

	def test_empty_hours_and_empty_table(self):
		"""Hours without tokens are empty cells; no buckets give no table."""
		self.assertEqual(R._hour_table([], 7, False, E), "")
		t = R._hour_table(make_buckets(2), 7, False, E)
		for _label, cells, total in rows_of(t):
			self.assertEqual([c for c in cells if c], [])
			self.assertEqual(total, "")

	def test_tooltip_has_requests_and_split(self):
		"""The title of a cell holds date, hour, requests and the token split."""
		h = T0 - 3600
		t = R._hour_table(make_buckets(1, {h: {"input": 2000, "cache_creation": 1000, "output": 3000, "cache_read": 9000, "requests": 4}}), 1, True, E)
		m = re.search(r"title='([^']*)'", t)
		tip = html.unescape(m.group(1))
		self.assertIn("2026-12-14 14:00 (4 reqs)", tip)
		for part in ("Input: 2k", "Cache create: 1k", "Output: 3k", "Cache read: 9k"):
			self.assertIn(part, tip)

	def test_day_boundaries_and_row_count(self):
		"""Longer ranges give one row per local calendar day, newest first, exactly DAYS rows; hours land in the right day and column."""
		last_midnight = calendar.timegm((2026, 12, 14, 0, 0, 0))
		vals = {last_midnight - 3600: {"input": 7000, "requests": 1}, last_midnight: {"input": 9000, "requests": 1}}
		b = make_buckets(30, vals)
		t = R._hour_table(b, 7, False, E)
		rows = rows_of(t)
		self.assertEqual(len(rows), 7)
		self.assertEqual([r[0] for r in rows][:3], ["Dec 14", "Dec 13", "Dec 12"])
		self.assertEqual(rows[0][1][0], "9k")	# 00:00 today
		self.assertEqual(rows[1][1][23], "7k")	# 23:00 yesterday
		self.assertEqual(rows[0][2], "9k")
		self.assertEqual(rows[1][2], "7k")
		self.assertEqual(len(rows_of(R._hour_table(b, 30, False, E))), 30)
		self.assertEqual(len(rows_of(R._hour_table(b, 14, False, E))), 14)

	def test_today_future_hours_empty_and_partial_first_day(self):
		"""Hours after the last bucket stay empty; the oldest day is partial when the data starts mid-day."""
		b = make_buckets(2, {T0: {"input": 100, "requests": 1}})	# window starts 2026-12-12 16:00
		rows = rows_of(R._hour_table(b, 7, False, E))
		self.assertEqual(len(rows), 3)
		self.assertEqual(rows[0][1][15], "100")
		self.assertEqual(rows[0][1][16:], [""] * 8)
		self.assertEqual(rows[2][1][:16], [""] * 16)

	def test_last_24h_row_covers_the_window(self):
		"""The 24 hours row has one cell per hour of day taken from the last 24 buckets, across midnight."""
		yesterday_20 = T0 - 19 * 3600
		b = make_buckets(30, {yesterday_20: {"output": 5000, "requests": 1}, T0: {"output": 6000, "requests": 1}})
		rows = rows_of(R._hour_table(b, 1, False, E))
		self.assertEqual(rows[0][1][20], "5k")
		self.assertEqual(rows[0][1][15], "6k")
		self.assertEqual(rows[0][2], "11k")

	def test_heat_levels(self):
		"""The busiest cell gets heat-5, a tiny one heat-1."""
		b = make_buckets(1, {T0: {"input": 100000}, T0 - 3600: {"input": 10}})
		t = R._hour_table(b, 1, False, E)
		self.assertIn("class='heat-5'", t)
		self.assertIn("class='heat-1'", t)

	def test_dst_repeat_hour_is_added(self):
		"""Two buckets with the same local hour (daylight saving fall-back) add up into one cell."""
		if not hasattr(time, "tzset"):
			self.skipTest("no tzset")
		os.environ["TZ"] = "Europe/London"
		time.tzset()
		try:
			a = calendar.timegm((2026, 10, 25, 0, 0, 0))	# 01:00 BST
			b = [{"epoch": a + i * 3600, "input": 1000, "cache_creation": 0, "output": 0, "cache_read": 0, "requests": 1} for i in range(3)]
			rows = rows_of(R._hour_table(b, 7, False, E))
			self.assertEqual(rows[0][1][1], "2k")	# 01:00 BST and 01:00 GMT
		finally:
			os.environ["TZ"] = "UTC"
			time.tzset()


class ChartPanel(unittest.TestCase):
	"""_render_token_chart_ranges(): the tables sit inside the chart's provider, range and series containers."""

	def setUp(self):
		"""Hourly buckets for two providers."""
		self.by_prov = {
			"all": make_buckets(30, {T0: {"input": 4000, "requests": 2}, T0 - 3600: {"input": 1000, "requests": 1}}),
			"claude": make_buckets(30, {T0: {"input": 1000, "requests": 1}}),
			"gpt": make_buckets(30, {T0: {"input": 3000, "requests": 1}, T0 - 3600: {"input": 1000, "requests": 1}}),
		}

	def render(self, by_prov=None):
		"""Return the HTML of the upper chart group."""
		_sel, _range, body = R._render_token_chart_ranges(by_prov or self.by_prov, E, "upper", "24h", include_provider_select=True)
		return body

	def views(self, body, prov, rng):
		"""Return the HTML of one range view, cut to one provider view."""
		rv = re.search(r"<div class='chart-range-view' data-chart-range='%s'.*?(?=<div class='chart-range-view'|$)" % rng, body, re.S).group(0)
		pv = re.search(r"<div class='chart-prov-view' data-chart-prov='%s'.*?(?=<div class='chart-prov-view'|$)" % prov, rv, re.S).group(0)
		return pv

	def test_tables_per_range_provider_and_series(self):
		"""Every range and provider view holds a fresh and an all-series table inside the matching mode container."""
		body = self.render()
		for rng, rows in (("24h", 1), ("weekly", 7), ("2weeks", 14), ("monthly", 30)):
			for prov in ("all", "claude", "gpt"):
				pv = self.views(body, prov, rng)
				fresh = re.search(r"<div class='chart-mode-fresh'.*?(?=<div class='chart-mode-all')", pv, re.S).group(0)
				self.assertEqual(fresh.count("<table class='hour-table'"), 1, (rng, prov))
				self.assertEqual(len(rows_of(fresh)), rows, (rng, prov))
				self.assertEqual(pv.count("<table class='hour-table'"), 2, (rng, prov))

	def test_provider_filter(self):
		"""The gpt view's cells hold gpt tokens only; the all view holds the sum."""
		body = self.render()
		self.assertEqual(rows_of(self.views(body, "gpt", "24h"))[0][1][15], "3k")
		self.assertEqual(rows_of(self.views(body, "claude", "24h"))[0][1][15], "1k")
		self.assertEqual(rows_of(self.views(body, "all", "24h"))[0][1][15], "4k")

	def test_table_uses_hourly_buckets_not_rollup(self):
		"""The weekly table has 24 hour columns per row (the chart rollup has one bar per day)."""
		body = self.render()
		pv = self.views(body, "all", "weekly")
		self.assertEqual(pv.count("<th>00</th>"), 2)
		self.assertEqual(len(rows_of(pv)[0][1]), 24)

	def test_empty_usage_has_no_table(self):
		"""Without any usage the panel shows its note and no table."""
		body = self.render({"all": []})
		self.assertNotIn("hour-table", body)

	def test_assets_style_the_table(self):
		"""The stylesheet scrolls the table inside its own box and defines the five heat levels."""
		with open(os.path.join(ROOT, "session-master-kit", "assets", "dashboard.css"), encoding="utf-8") as f:
			css = f.read()
		self.assertIn(".hour-table-wrap", css)
		self.assertIn("overflow:auto", css.split(".hour-table-wrap")[1].split("}")[0])
		for n in range(1, 6):
			self.assertIn(".hour-table td.heat-%d" % n, css)


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])
