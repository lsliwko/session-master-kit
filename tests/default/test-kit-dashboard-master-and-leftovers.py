#!/usr/bin/env python3
"""Token usage by work (chart, totals, hour table, unknown runs) and the request of the SQLite panel to resolve
leftover databases (sent once until the post is handled, no file touched).
Usage: python3 test-kit-dashboard-master-and-leftovers.py [KIT_PROJECT_ROOT]"""
import calendar
import json
import os
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (first: private state folders)
import dashfix as F
from dash_request import Client

NOW = calendar.timegm((2026, 12, 14, 15, 10, 0))


def stamp(seconds_ago):
	"""ISO time SECONDS_AGO before NOW."""
	return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - seconds_ago))


class Panels(unittest.TestCase):
	"""One fixture project; the collector, the usage data and the HTTP routes."""

	@classmethod
	def setUpClass(cls):
		"""Build and claim the private fixture project."""
		F.CONFIG["kind_aliases"] = {"implementation": "code"}
		F.build()
		os.environ.update(F.ENV)
		cls.client = Client(F.KIT)
		cls.client.api.SNAPSHOT_MAX_AGE_S = float("inf")

	def call(self, method, path, body=None, expected=200):
		"""Check the status and return the data or the error."""
		headers = {"Content-Type": "application/json", "Origin": "http://127.0.0.1:8000"}
		status, _, raw = self.client.request(method, "/api/v2" + path, headers, json.dumps(body).encode() if body is not None else b"")
		self.assertEqual(status, expected, (path, raw[:300]))
		reply = json.loads(raw)
		return reply["data" if reply["ok"] else "error"]

	def collect(self):
		"""The 24 h series of a master session with a sub-agent file, an agent session and an unknown session."""
		from smk.dashboard import metrics_hourly, metrics_usage_rows, shared
		rows = lambda n: [(NOW - 600, n, 0, 0, 0, "claude-x", 0, None)]
		tokens = {"/t/M.jsonl": rows(100), "/t/M/subagents/agent-1.jsonl": rows(7), "/t/A.jsonl": rows(20), "/t/U.jsonl": rows(3)}
		sessions = [{"provider": "claude", "sid": "M", "files": [("/t/M.jsonl", "session"), ("/t/M/subagents/agent-1.jsonl", "agent:1")]},
		            {"provider": "claude", "sid": "A", "files": [("/t/A.jsonl", "session")]},
		            {"provider": "claude", "sid": "U", "files": [("/t/U.jsonl", "session")]}]
		F.write_jsonl(os.path.join(F.STATE, "agent-runs.jsonl"), [
			{"session": "A", "kind": "implementation-pass"},
			{"run_id": "review-run", "kind": "audit"}])
		roles = dict(metrics_hourly._roles([]), masters={"M", "G"})
		stats = [{"kind": "session", "session": "G", "provider": "gpt", "start": stamp(3600), "input": 1000, "file": "gone-G.jsonl"},
		         {"kind": "agent:job", "session": "G", "provider": "gpt", "start": stamp(3600), "input": 5, "file": "gone-J.jsonl", "run_id": "review-run"},
		         {"kind": "agent:job", "job_kind": "research", "session": "M", "provider": "claude",
		          "start": stamp(600), "input": 7, "file": "M/subagents/agent-1.jsonl"},
		         {"kind": "session", "session": "W", "provider": "gpt", "start": stamp(3600), "input": 9, "file": "gone-W.jsonl"}]
		unknown = {}
		metrics_usage_rows._HOURLY_CACHE.clear()
		with patch.object(shared.P, "discover_sessions", return_value=sessions), \
		     patch.object(shared.P, "has_usage_lines", return_value=True), \
		     patch.object(metrics_usage_rows, "_transcript_format", return_value="claude"), \
		     patch.object(metrics_usage_rows, "_claude_usage_rows", side_effect=lambda path, *_a: tokens[path]), \
		     patch.object(metrics_usage_rows, "_save_usage_rows"), patch.object(metrics_usage_rows, "_evict_usage_rows"), \
		     patch("smk.base.once.stat", return_value=types.SimpleNamespace(st_mtime=NOW, st_size=1)):
			_, by_provider = metrics_hourly._collect_hourly_tokens_24h(stats, now=NOW, usage_events=(), roles=roles, unknown=unknown)
		metrics_usage_rows._HOURLY_CACHE.clear()
		return metrics_hourly, by_provider, unknown

	def test_master_series_leave_out_agents_and_unknown_runs(self):
		"""Only the master's own file and the earlier master's record count; every provider has its own master key."""
		self.call("GET", "/meta")	# binds the dashboard modules to the fixture
		_, by_provider, unknown = self.collect()
		total = lambda key: sum(b["fresh"] for b in by_provider[key])
		self.assertEqual((total("all"), total("master:all")), (1144, 1100))
		self.assertEqual((total("master:claude"), total("master:gpt")), (100, 1000))
		self.assertEqual(sorted(sid for _p, sid in unknown), ["U", "W"])

	def test_usage_data_of_the_master_sessions(self):
		"""Work groups partition the series and hour table for each provider."""
		self.call("GET", "/meta")
		hourly, by_provider, unknown = self.collect()
		from smk.dashboard import api_panels
		found = hourly._unknown_runs(unknown, [{"start": stamp(60), "provider": "gpt"}, {"start": stamp(3 * 86400), "provider": "gpt"}])
		snap = {"token_usage_30d_by_provider": by_provider, "token_usage_unknown": found}
		with patch.object(api_panels.time, "time", return_value=NOW):
			both = api_panels._usage(snap, ["24h", "*"])
			plain = api_panels._usage(snap, ["24h", "all"])
		self.assertEqual([p for p in both["providers"] if ":" in p], [])
		groups = both["by_work"]["all"]
		self.assertEqual({k: v["totals"]["fresh"] for k, v in groups.items()},
		                 {"master": 1100, "tasks": 20, "reviews": 5, "research": 7, "unknown": 12})
		self.assertEqual(sum(cell[2] for group in groups.values() for cell in group["heatmap"]["cells"]), 1144)
		self.assertEqual(set(both["by_work"]["gpt"]), {"master", "reviews", "unknown"})
		self.assertEqual(plain["totals"]["fresh"], 1144)
		self.assertNotIn("unknown_runs", plain)

	def test_older_masters_of_the_lock_count(self):
		"""The sessions which the lock lists as older masters are masters."""
		from smk.usage import session_roles
		with tempfile.TemporaryDirectory() as state:
			with open(os.path.join(state, "master.json"), "w", encoding="utf-8") as f:
				json.dump({"session_id": "now", "previous": [{"session_id": "before"}, {"session_id": None}]}, f)
			index = session_roles.usage_index(state, [])
		self.assertEqual(index["masters"], {"now", "before"})

	def test_view_setting_is_remembered(self):
		"""The old saved switch migrates and the work choice is saved."""
		saved = self.call("PATCH", "/view-settings", {"layout": {"opts": {"usage-recent": {"masterOnly": True}}}})
		self.assertEqual(saved["dropped"], [])
		self.assertEqual(self.call("GET", "/view-settings")["layout"]["opts"]["usage-recent"]["work"], "master")
		self.call("PATCH", "/view-settings", {"layout": {"opts": {"usage-recent": {"work": "research"}}}})
		self.assertEqual(self.call("GET", "/view-settings")["layout"]["opts"]["usage-recent"]["work"], "research")

	def test_leftovers_are_asked_once_until_handled(self):
		"""The post names path and size; a second press is refused until the post is handled; the file stays."""
		from smk.dashboard import api_panels, metrics_sqlite
		body = {"server_id": self.call("GET", "/meta")["server_id"]}
		path = "/sqlite/leftovers/ask-master"
		with tempfile.TemporaryDirectory() as folder:
			old = os.path.join(folder, "old.sqlite")
			open(old, "w").close()
			dbs = [{"name": "old.sqlite", "path": old, "total_bytes": 4096, "leftover": True},
			       {"name": "code.sqlite", "path": "/x/code.sqlite", "total_bytes": 1, "leftover": False}]
			with patch.object(metrics_sqlite, "_collect_sqlite_stats", return_value={"dbs": dbs[1:]}):
				self.call("POST", path, body, 409)
			self.assertEqual(self.client.request("POST", "/api/v2" + path, {"Content-Type": "application/json"}, json.dumps(body).encode())[0], 403)
			with patch.object(metrics_sqlite, "_collect_sqlite_stats", return_value={"dbs": dbs}):
				number = self.call("POST", path, body, 201)["inbox_post"]
				self.call("POST", path, body, 409)
				with patch.object(api_panels.shared.M, "read_inbox", side_effect=OSError("cannot read")):
					self.call("POST", path, body, 503)
				text = next(p["text"] for p in self.call("GET", "/inbox?limit=20")["items"] if p["id"] == number)
				self.assertIn("%s (4096 bytes)" % old, text)
				self.assertNotIn("code.sqlite", text)
				self.assertEqual(api_panels._panel_sqlite({"sqlite": {"dbs": [dict(dbs[0])]}}, [])["leftover_request"], number)
				F.cli("ack", str(number), check=True)
				self.assertIsNone(api_panels._panel_sqlite({"sqlite": {"dbs": [dict(dbs[0])]}}, [])["leftover_request"])
				self.call("POST", path, body, 201)
			self.assertTrue(os.path.exists(old))


if __name__ == "__main__":
	if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]):
		del sys.argv[1]
	unittest.main()
