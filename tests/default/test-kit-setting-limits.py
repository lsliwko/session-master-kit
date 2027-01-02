#!/usr/bin/env python3
"""The limits of user settings: dashboard, command line and configuration refuse the same values and say what is allowed."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["DASHFIX_PLUGINS"] = "task_progress"
import kit  # noqa: F401  private state, project and index folders for a direct run
import dashfix as F
from dash_request import Client


class Limits(unittest.TestCase):
	"""The API dispatcher, the fixture CLI and the resolvers on one private project."""

	@classmethod
	def setUpClass(cls):
		"""Build and claim the private fixture project."""
		F.build()
		os.environ.update(F.ENV)
		cls.client = Client(F.KIT)
		cls.client.api.SNAPSHOT_MAX_AGE_S = float("inf")
		from smk.base import bounds
		from smk.providers import limits
		from smk.upkeep import ignored_values, nudges, recurring_nudges
		from smk.usage import provider_quota
		cls.B, cls.L, cls.I, cls.N, cls.R, cls.Q = bounds, limits, ignored_values, nudges, recurring_nudges, provider_quota
		cls.cfg = cls.client.api.D.M.CONFIG

	def setUp(self):
		"""Restore the saved settings and quota records after each test."""
		for name in ("general-settings.json", "provider-quotas.json"):
			path = Path(F.STATE, name)
			if path.exists():
				self.addCleanup(path.write_bytes, path.read_bytes())
			else:
				self.addCleanup(path.unlink, missing_ok=True)

	def call(self, method, path, body=None, expected=200):
		"""Return the data or the error of one request."""
		headers = {"Content-Type": "application/json", "Origin": "http://127.0.0.1:8000"}
		status, _, raw = self.client.request(method, "/api/v2" + path, headers, json.dumps(body).encode() if body is not None else b"")
		self.assertEqual(status, expected, (path, raw[:300]))
		reply = json.loads(raw)
		return reply["data" if reply["ok"] else "error"]

	def refused(self, path, body, word, method="PATCH", status=422):
		"""The request is refused and the message holds WORD."""
		self.assertIn(word, self.call(method, path, body, status)["message"])

	def saved(self):
		"""The saved general settings."""
		path = Path(F.STATE, "general-settings.json")
		return json.loads(path.read_bytes()) if path.exists() else {}

	def rows(self):
		"""The reminder rows."""
		return self.call("GET", "/task-loop/nudges")

	def reminders(self, count, size):
		"""COUNT new reminders of SIZE characters."""
		return [dict(id="custom_big%d" % i, kind="reminder", enabled=True, text="\u0001" * (size - 1) + "x", seconds=60) for i in range(count)]

	def test_page_limits_come_from_the_server(self):
		"""P05, P17, P18: the page reads the ranges of its number fields from the server."""
		ranges = self.call("PATCH", "/settings", {"delegation_instructions": ""})["value_limits"]
		self.assertEqual(ranges, self.B.VALUE_LIMITS)
		self.assertEqual(self.rows()["max_seconds"], self.B.SECONDS_MAX)

	def test_low_below_needs_an_effect(self):
		"""P12, P13: a Low below value without instructions is refused; a saved one stays visible and can be cleared."""
		rule = lambda **v: {"provider_rules": {"gpt": v}}
		self.refused("/settings", rule(low_below_pct=30), "no effect without low-reserve instructions")
		self.call("PATCH", "/settings", rule(low_below_pct=30, low_instructions="only: art"))
		self.refused("/settings", rule(low_instructions=""), "no effect without low-reserve instructions")
		path = Path(F.STATE, "general-settings.json")
		doc = self.saved()
		del doc["provider_rules"]["gpt"]["low_instructions"]
		path.write_text(json.dumps(doc), encoding="utf-8")
		self.call("PATCH", "/settings", rule(instructions="other"))
		answer = self.call("PATCH", "/settings", rule(low_below_pct=None))
		self.assertNotIn("low_below_pct", self.saved()["provider_rules"]["gpt"])
		self.assertIn("low_below_saved", next(c for c in answer["providers_catalog"] if c["id"] == "gpt"))

	def test_past_reset_time_is_refused(self):
		"""P22: a reset time in the past is refused in plain words."""
		self.refused("/providers/claude/quota", {"remaining_pct": 100, "resets_at": "2020-01-01T10:00:00+00:00"}, "in the past", method="PUT")
		self.call("PUT", "/providers/claude/quota", {"remaining_pct": 100, "resets_at": "2099-01-01T10:00:00+00:00"})

	def test_refusal_has_no_backticks(self):
		"""P21: the refusal of a deep research limit is plain text."""
		with self.assertRaises(ValueError) as caught:
			from smk.usage import context_tuning
			context_tuning.check_role_limit(__import__("providers"), F.STATE, self.cfg, "claude", "research", 0)
		self.assertIn("must be max or a whole number", str(caught.exception))

	def test_reminder_list_body_limit(self):
		"""F01: every list the rows allow saves; other routes keep their limit; the row count is bounded."""
		rows = self.rows()["rows"]
		big = rows + self.reminders(self.B.REMINDER_ROWS_MAX - len(rows), self.B.REMINDER_MAX)
		self.assertEqual(len(self.call("PATCH", "/task-loop/nudges", {"rows": big})["rows"]), self.B.REMINDER_ROWS_MAX)
		self.refused("/task-loop/nudges", {"rows": big + self.reminders(201, 1)[-1:]}, "At most 200 reminders")
		self.refused("/settings", {"delegation_instructions": "x" * 20000}, "at most 16384 bytes", status=413)

	def test_reminder_list_longer_than_the_limit_stays_editable(self):
		"""F01: a list that is already longer than the bound can still be saved."""
		rows = self.rows()["rows"]
		with patch.object(self.B, "REMINDER_ROWS_MAX", 1):
			self.call("PATCH", "/task-loop/nudges", {"rows": rows})

	def test_context_limits(self):
		"""F03 F04 F24: 20,000 to the model window on both routes; null resets on both."""
		low, high = self.L.context_bounds("claude", self.cfg)
		self.assertEqual((low, high), (20000, 1000000))
		post = "/providers/claude/context-limits"
		for role in ("master", "agent"):
			for value in (1, low - 1, high + 1, 10 ** 30):
				self.refused(post, {"limits": {role: value}}, "from 20,000 to 1,000,000", "POST")
				self.refused("/settings", {"provider_rules": {"claude": {role + "_context": value}}}, "from 20,000 to 1,000,000")
			for value in (low, high):
				self.call("POST", post, {"limits": {role: value}})
				self.call("PATCH", "/settings", {"provider_rules": {"claude": {role + "_context": value}}})
			self.call("PATCH", "/settings", {"provider_rules": {"claude": {role + "_context": None}}})
			self.assertNotIn(role + "_context", self.saved()["provider_rules"]["claude"])
		self.refused(post, {"limits": {"research": 10 ** 30}}, "max or a whole number", "POST")
		with patch.dict(self.cfg, context_tuning={"model_windows": {"mine": 3000000}}):
			self.assertEqual(self.L.context_bounds("claude", self.cfg)[1], 3000000)

	def test_saved_context_limit_outside_is_not_used(self):
		"""F03 F18: a saved or configured limit outside the bounds falls back and is named."""
		for value in (1, -5, 10 ** 30, "200000"):
			settings = {"provider_rules": {"claude": {"agent_context": value, "master_context": value}}}
			for role in ("agent", "master"):
				got = self.L.role_limit("claude", role, {}, settings, "claude-opus-5-5")
				self.assertEqual((got["tokens"], got["source"]), (150000, "default"), value)
			self.assertEqual(len(self.L.ignored_limits({}, settings)), 2)
		config = {"main_context": {"hard": 5}, "context_cap": {"tokens": 200000, "by_provider": {"claude": {"tokens": 7}}}}
		self.assertEqual(self.L.role_limit("claude", "master", config, {})["source"], "default")
		self.assertEqual(self.L.role_limit("claude", "agent", config, {})["source"], "default")
		lines = self.L.ignored_limits(config, {})
		self.assertEqual([line.split(" is not used")[0] for line in lines], ["main_context.hard 5", "context_cap.by_provider.claude.tokens 7"])
		self.assertEqual(self.L.ignored_limits({"context_cap": {"tokens": 200000}}, {"provider_rules": {"claude": {"agent_context": 20000}}}), [])

	def test_quota_record(self):
		"""F02 F05 F12 F13 F14: command line and API share the check of a quota record."""
		bad = [(dict(remaining_pct=v), "from 0 to 100") for v in ("nan", "inf", -1, 101, 10 ** 400, True, "x")]
		bad += [(dict(remaining_pct=5, window="yearly"), "one of 5h"), (dict(remaining_pct=5, note="n" * 301), "at most 300"),
		        (dict(remaining_pct=5, resets_at="9" * 400), "year 9999"), (dict(remaining_pct=5, resets_at=10 ** 13), "year 9999")]
		for args, word in bad:
			ok, message = self.Q.save_quota_override(F.STATE, "claude", **args)
			self.assertFalse(ok, args)
			self.assertIn(word, message)
		self.assertTrue(self.Q.save_quota_override(F.STATE, "claude", 100, window="", note="n" * 300, resets_at=str(self.Q.EPOCH_MAX))[0])
		self.refused("/providers/claude/quota", {"remaining_pct": 10 ** 400}, "from 0 to 100", "PUT")
		with contextlib.redirect_stderr(io.StringIO()) as err:
			self.assertEqual(self.Q.main(["set", "claude", "--remaining-pct", "nan"]), 1)
		self.assertIn("from 0 to 100", err.getvalue())

	def test_saved_quota_record_outside_is_not_used(self):
		"""F02 F05: a saved NaN or Infinity is dropped and named."""
		path = Path(F.STATE, "provider-quotas.json")
		path.write_text('{"claude": {"remaining_pct": NaN}, "gpt": {"remaining_pct": 5.0, "resets_epoch": Infinity}, '
		                '"kimi": {"remaining_pct": 5.0, "resets_at": "%s"}, "ollama": {"remaining_pct": 5.0, "resets_epoch": null}}' % ("9" * 400), encoding="utf-8")
		self.assertEqual(list(self.Q.load_quota_overrides(F.STATE)), ["ollama"])
		self.assertEqual([line.split()[3] for line in self.Q.ignored_quotas(F.STATE)], ["claude", "gpt", "kimi"])

	def test_thresholds(self):
		"""F09 F10 F11: numbers and a switch only, block not above warn."""
		for key in ("warn_below_pct", "block_below_pct"):
			for value in (True, " 50 ", "5_0", 0.04, -1, 101, None):
				self.refused("/settings", {"quota_thresholds": {key: value}}, "from 0 to 100")
		for value in ("false", "no", None, [], 0):
			self.refused("/settings", {"quota_thresholds": {"skip_exhausted": value}}, "true or false")
		self.refused("/settings", {"quota_thresholds": {"warn": 1}}, "unknown fields: warn")
		self.call("PATCH", "/settings", {"quota_thresholds": {"warn_below_pct": 50, "block_below_pct": 10.5, "skip_exhausted": False}})
		self.refused("/settings", {"quota_thresholds": {"block_below_pct": 90}}, "must not be above")
		self.refused("/settings", {"quota_thresholds": {"warn_below_pct": 5}}, "must not be above")
		self.call("PATCH", "/settings", {"quota_thresholds": {"warn_below_pct": 10.5}})
		self.assertEqual(self.saved()["quota_thresholds"], {"warn_below_pct": 10.5, "block_below_pct": 10.5, "skip_exhausted": False})

	def test_saved_thresholds_outside_are_not_used(self):
		"""F18: invalid configured thresholds fall back to the default and are named."""
		config = {"provider_quotas": {"warn_below_pct": 500, "block_below_pct": -5, "skip_exhausted": "false"}}
		got = self.Q.resolve_thresholds(config)
		self.assertEqual(got, self.Q.resolve_thresholds())
		self.assertEqual(len(self.Q.ignored_thresholds(config)), 3)
		config = {"provider_quotas": {"warn_below_pct": 10, "block_below_pct": 90}}
		self.assertIn("raised", self.Q.ignored_thresholds(config)[0])
		self.assertEqual(self.Q.resolve_thresholds(config)["warn_below_pct"], 90)
		self.assertEqual(self.Q.ignored_thresholds({}, {}), [])

	def test_two_pages_one_row(self):
		"""F07: two pages that change different fields of one row both win."""
		self.call("PATCH", "/task-loop/nudges", {"changes": [{"id": "task_review", "text": "mine"}], "deleted": []})
		self.call("PATCH", "/task-loop/nudges", {"changes": [{"id": "task_review", "seconds": 111}]})
		reply = self.call("PATCH", "/task-loop/nudges", {"changes": [{"id": "task_review", "enabled": False}]})
		row = next(r for r in reply["rows"] if r["id"] == "task_review")
		self.assertEqual([row["text"], row["seconds"], row["enabled"]], ["mine", 111, False])

	def test_changes_add_delete_and_refuse(self):
		"""A new row is sent whole, a deleted one by id; a change of a row that is gone is refused and nothing is written."""
		route = "/task-loop/nudges"
		new = dict(id="custom_new", kind="reminder", enabled=True, text="t", seconds=60)
		self.assertIn("custom_new", [r["id"] for r in self.call("PATCH", route, {"changes": [new]})["rows"]])
		self.assertNotIn("custom_new", [r["id"] for r in self.call("PATCH", route, {"deleted": ["custom_new"]})["rows"]])
		before = self.saved()
		self.refused(route, {"changes": [{"id": "custom_new", "text": "x"}]}, "custom_new no longer exists")
		for body in ({"changes": "x"}, {"deleted": "x"}, {"deleted": [[]]}):
			self.refused(route, body, "changes must be a list of rows and deleted a list of ids")
		for body in ({"changes": [1]}, {"changes": [{"id": []}]}):
			self.refused(route, body, "valid, unique id")
		for body in ({}, {"rows": [], "changes": []}, {"changes": [], "other": 1}, {"max_seconds": 1}):
			self.refused(route, body, "Expected rows, or changes and deleted", status=400)
		self.assertEqual(self.saved(), before)

	def test_page_sends_what_it_changed(self):
		"""F07: the page sends one threshold at a time."""
		assets = Path(F.KIT, "assets", "v2")
		script, page = (assets / "app.js").read_text(encoding="utf-8"), (assets / "index.html").read_text(encoding="utf-8")
		for key in ("warn_below_pct", "block_below_pct"):
			self.assertIn("@change=\"saveThreshold('%s', $el)\"" % key, page)
		self.assertIn("{ quota_thresholds: { [key]: value } }", script)
		self.assertIn("settings({ quota_thresholds: { skip_exhausted: $event.target.checked } })", page)

	def test_interval_messages(self):
		"""F08: the refusal of an interval names the reminder and the range."""
		rows = self.rows()["rows"]
		rows.append(dict(id="custom_a", kind="reminder", enabled=True, text="t", seconds=60))
		for value in (0, -1, 1.5, 2 ** 53):
			rows[-1]["seconds"] = value
			self.refused("/task-loop/nudges", {"rows": rows}, "custom_a: the interval must be a whole number of seconds from 1 to 9007199254740991")
		rows = self.rows()["rows"]
		next(r for r in rows if r["id"] == "watchdog")["seconds"] = 5
		self.refused("/task-loop/nudges", {"rows": rows}, "fixed trigger")

	def test_configured_intervals(self):
		"""F17: the project configuration follows the limits of the dashboard."""
		loop = {"repeat_seconds": 1.5, "stall_seconds": 2 ** 60, "completion_quiet_seconds": 0, "task_review_seconds": "60",
		        "unhandled_answer_seconds": 1, "nudges": {"ready": {"seconds": 0}, "task:x": {"seconds": 299}}}
		rows = {r["id"]: r["seconds"] for r in self.N.rows({"task_loop": loop}, {})}
		self.assertEqual([rows[k] for k in ("ready", "stalled", "completion", "task_review", "unhandled_answer")], [1800, 1200, 300, 3600, 1])
		lines = self.N.ignored_seconds({"task_loop": loop}, {"task_loop_nudges": {"stalled": {"seconds": True}, "ready": {"seconds": None}}})
		self.assertEqual(len(lines), 7, lines)
		self.assertIn("from 300 to", " ".join(lines))
		self.assertEqual(self.N.ignored_seconds({"task_loop": {"repeat_seconds": 5}}, {}), [])

	def test_recurring_hours(self):
		"""F15: a period beyond the longest interval is refused like one that is too short."""
		for hours, count in ((1e300, 0), (self.B.SECONDS_MAX // 3600, 1), (self.B.SECONDS_MAX // 3600 + 1, 0), (10 ** 400, 0)):
			entries, warnings = self.R.settings({"task_loop": {"recurring": [{"id": "a", "text": "t", "every_hours": hours}]}})
			self.assertEqual((len(entries), len(warnings)), (count, 1 - count), hours)

	def test_window_over_midnight(self):
		"""F16: a window that ends on the next day runs once between its start and end."""
		self.assertEqual(self.R.parse_window("22:00-02:00"), (1320, 120))
		self.assertIsNone(self.R.parse_window("09:00-09:00"))
		entry = {"enabled": True, "window": (1320, 120)}
		def at(day, hour):
			"""Return the local timestamp of an hour on a fixed month's day."""
			return time.mktime((2026, 3, day, hour, 0, 0, 0, 0, -1))
		for now, last, due, nxt in (
				(at(10, 12), None, False, at(10, 22)), (at(10, 23), None, True, at(10, 23)), (at(11, 1), None, True, at(11, 1)),
				(at(11, 2), None, True, at(11, 2)), (at(11, 3), None, False, at(11, 22)),
				(at(11, 1), at(10, 23), False, at(11, 22)), (at(10, 23), at(10, 22), False, at(11, 22)),
				(at(11, 23), at(10, 23), True, at(11, 23)), (at(11, 1), at(10, 1), True, at(11, 1))):
			got = self.R.decide(entry, last, None, now)
			self.assertEqual((got[0], got[2]), (due, nxt), (time.ctime(now), last))
		day = {"enabled": True, "window": (540, 600)}
		self.assertEqual(self.R.decide(day, None, None, at(10, 11))[2], at(11, 9))
		_, warnings = self.R.settings({"task_loop": {"recurring": [{"id": "a", "text": "t", "window": "09:00-09:00"}]}})
		self.assertIn("must differ", warnings[0])

	def cli(self, *args):
		"""Run the fixture command line and return (exit code, output)."""
		return F.cli(*args)

	def test_command_line_lengths(self):
		"""F19 F20: the command line has the text limits of the dashboard."""
		for args, word in ((("t-add", "--title", "a" * 201, "x"), "title must be at most 200"),
		                   (("t-add", "--title", "a", "x" * 4001), "task text must be at most 4000"),
		                   (("t-reg", "--title", "a" * 201, "--est", "1h", "x"), "title must be at most 200"),
		                   (("t-reg", "--title", "a", "--est", "1h", "x" * 4001), "task text must be at most 4000"),
		                   (("q-add", "--title", "a" * 121, "x"), "question title must be at most 120"),
		                   (("q-add", "--title", "a", "x" * 4001), "question text must be at most 4000"),
		                   (("t-set", "1", "--title", "a" * 201), "title must be 1 to 200"),
		                   (("t-set", "1", "--text", "x" * 4001), "text must be 1 to 4000")):
			code, out = self.cli(*args)
			self.assertNotEqual(code, 0, args[:3])
			self.assertIn(word, out)
		for args in (("t-add", "--title", "a" * 200, "x" * 4000), ("q-add", "--title", "a" * 120, "x" * 4000)):
			self.assertEqual(self.cli(*args)[0], 0, args[:3])

	def cli_long(self, *args):
		"""Run the command line with higher limits, to save texts as an older kit did."""
		code = ("import os, runpy, sys; sys.path.insert(0, sys.argv[1]); from smk.base import bounds; "
		        "bounds.TITLE_MAX, bounds.TEXT_MAX, bounds.QUESTION_TITLE_MAX = 900, 9000, 900; script = os.path.join(sys.argv[1], 'master.py'); "
		        "sys.argv = [script] + sys.argv[2:]; runpy.run_path(script, run_name='__main__')")
		done = subprocess.run([sys.executable, "-I", "-c", code, F.KIT, *args], cwd=F.PROJ, env=dict(os.environ, **F.ENV),
		                      capture_output=True, text=True)
		return done.returncode, done.stdout + done.stderr

	def test_question_edit_lengths(self):
		"""F20: q-edit has the limits of q-add."""
		code, out = self.cli("q-add", "--title", "edit me", "short?")
		self.assertEqual(code, 0, out)
		qid = max(q["id"] for q in self.call("GET", "/questions")["open"])
		for args, word in ((("--title", "a" * 121), "question title must be at most 120"), (("--text", "x" * 4001), "question text must be at most 4000")):
			code, out = self.cli("q-edit", str(qid), *args)
			self.assertNotEqual(code, 0, args[0])
			self.assertIn(word, out)
		self.assertEqual(self.cli("q-edit", str(qid), "--title", "a" * 120, "--text", "x" * 4000)[0], 0)
		code, out = self.cli_long("q-edit", str(qid), "--title", "a" * 200, "--text", "x" * 5000)
		self.assertEqual(code, 0, out)
		self.assertEqual(self.cli("q-edit", str(qid), "--title", "b" * 199, "--text", "y" * 4999)[0], 0)
		self.assertNotEqual(self.cli("q-edit", str(qid), "--text", "y" * 5001)[0], 0)

	def test_existing_longer_texts_stay_editable(self):
		"""F19: a longer text already in the ledger may be kept or shortened, not extended."""
		from smk.ledger import field_cmds
		long_text = "line\n" * 1000
		tid = self.call("POST", "/tasks", {"title": "Old long"}, 201)["task_id"]
		code, out = self.cli("t-set", str(tid), "--text", "short\nsecond")
		self.assertEqual(code, 0, out)
		# a longer text as an older kit saved it
		code, out = self.cli_long("t-set", str(tid), "--title", "t" * 300, "--text", long_text)
		self.assertEqual(code, 0, out)
		task = self.call("GET", "/tasks/%s" % tid)
		self.assertGreater(len(task["task"]), 4000)
		self.assertEqual(field_cmds._saved_text("t", tid, "title"), "t" * 300)
		self.assertEqual(field_cmds._saved_text("t", tid, "text"), long_text.strip())
		self.assertEqual((field_cmds._saved_text("q", tid, "text"), field_cmds._saved_text("t", 99999, "text")), ("", ""))
		path = "/tasks/%s" % tid
		body = {"title": task["title"], "description": task["task"], "version": task["edit_version"], "importance": "high"}
		self.call("PATCH", path, body)
		task = self.call("GET", path)
		body = {"title": task["title"], "description": task["task"] + "y" * 10, "version": task["edit_version"]}
		self.refused(path, body, "description must be at most")
		self.refused(path, dict(body, title="t" * 301, description="d"), "title must be at most 300")
		code, out = self.cli("t-set", str(tid), "--title", "t" * 299)
		self.assertEqual(code, 0, out)
		code, out = self.cli("t-set", str(tid), "--text", long_text[:-10])
		self.assertEqual(code, 0, out)

	def test_estimates(self):
		"""F21: more than 0 and at most 365 days, on add, registration, estimate, set and edit."""
		tid = self.call("POST", "/tasks", {"title": "Estimate"}, 201)["task_id"]
		for est in ("0", "366d", "99999999999999999999h", "9" * 400 + "h"):
			for args in (("t-add", "--title", "e", "--est", est, "x"), ("t-reg", "--title", "e", "--est", est, "x"),
			             ("t-est", str(tid), "--est", est), ("t-set", str(tid), "--est", est)):
				code, out = self.cli(*args)
				self.assertNotEqual(code, 0, (args[0], est[:12]))
				self.assertIn("at most 365 days", out)
		self.assertEqual(self.cli("t-est", str(tid), "--est", "365d")[0], 0)
		task = self.call("GET", "/tasks/%s" % tid)
		body = {"title": task["title"], "description": task["task"], "version": task["edit_version"], "est": "0"}
		self.refused("/tasks/%s" % tid, body, "at most 365 days")
		self.refused("/tasks", {"title": "e", "est": "0"}, "at most 365 days", "POST")

	def test_refusal_texts(self):
		"""F22: refusals say what is allowed."""
		self.refused("/settings", {"ollama_embed_model": "a b"}, "at most 120 letters")
		self.refused("/settings", {"model_tiers": {"claude": {"top": "a b"}}}, "use 1 to 120 letters")
		self.refused("/tasks", {"title": "c", "category": "-x"}, "at most 40 characters", "POST")
		self.refused("/tasks", {"title": "c", "est": "-1"}, "such as 30m", "POST")
		tid = self.call("POST", "/tasks", {"title": "Category"}, 201)["task_id"]
		task = self.call("GET", "/tasks/%s" % tid)
		body = {"title": task["title"], "description": task["task"], "version": task["edit_version"], "category": "zz"}
		self.refused("/tasks/%s" % tid, body, "allowed: ")
		self.refused("/tasks/%s/block-on-question" % tid, {"title": "t" * 121, "text": "x"}, "120 and 4000", "POST", 400)

	def test_switches_and_unknown_keys(self):
		"""F23: non-booleans and unknown keys are refused, nothing is written."""
		before = self.saved()
		self.refused("/settings", {"follow_master_only": "false"}, "true or false")
		for value in ("x", ["nobody"], [1]):
			self.refused("/settings", {"apply_default_rules": value}, "list of provider ids")
		self.refused("/settings", {"provider_rules": {"claude": {"bogus": 1}}}, "unknown fields: bogus")
		self.assertEqual(self.saved(), before)
		self.call("PATCH", "/settings", {"apply_default_rules": ["claude"], "follow_master_only": False, "enabled_providers": ["claude", "gpt"]})

	def test_task_texts_must_be_texts(self):
		"""F25: a number is no title and no description."""
		for body in ({"title": 5}, {"title": "a", "description": 7}):
			self.refused("/tasks", body, "must be texts", "POST")

	def settings_file(self, doc):
		"""Write the saved general settings as they are."""
		Path(F.STATE, "general-settings.json").write_text(json.dumps(doc), encoding="utf-8")

	def test_saved_invalid_threshold_counts_as_not_saved(self):
		"""The block/warn check compares the values in use."""
		for block in ("90", None, 500, -1):
			self.settings_file({"quota_thresholds": {"block_below_pct": block, "warn_below_pct": 95}})
			self.call("PATCH", "/settings", {"quota_thresholds": {"warn_below_pct": 50}})
		self.settings_file({"quota_thresholds": {"warn_below_pct": "1"}})
		self.call("PATCH", "/settings", {"quota_thresholds": {"block_below_pct": 5}})

	def test_saved_low_below_outside_does_not_block_other_saves(self):
		"""An invalid saved Low below counts as not saved."""
		self.settings_file({"provider_rules": {"claude": {"low_below_pct": 500, "low_instructions": "art"}}})
		self.call("PATCH", "/settings", {"provider_rules": {"claude": {"instructions": "code"}}})
		rule = self.saved()["provider_rules"]["claude"]
		self.assertEqual((rule.get("low_below_pct"), rule["low_instructions"], rule["instructions"]), (None, "art", "code"))
		self.refused("/settings", {"provider_rules": {"claude": {"low_below_pct": 500}}}, "between 0 and 100")

	def test_low_below_saved_is_the_saved_value(self):
		"""The page gets the value of a saved Low below that has no effect."""
		self.settings_file({"provider_rules": {"claude": {"low_below_pct": 37}}})
		with patch.object(self.client.api, "SNAPSHOT_MAX_AGE_S", 0):
			reply = self.call("GET", "/panels?ids=providers")["panels"]["providers"]["data"]
		self.assertEqual(next(p for p in reply["providers"] if p["id"] == "claude")["low_below_saved"], 37)

	def test_research_limit_without_a_known_window_has_an_upper_bound(self):
		"""A deep model of unknown window: the provider's highest limit applies."""
		self.settings_file({"model_tiers": {"claude": {"deep": "zzz-unknown-1"}}})
		self.refused("/providers/claude/context-limits", {"limits": {"research": 10 ** 30}}, "to 1,000,000", "POST")

	def test_quota_record_of_another_type_is_not_used(self):
		"""Integers out of range, booleans and texts are refused and named like floats."""
		path = Path(F.STATE, "provider-quotas.json")
		for value in (500, 101, 100.5, -1, 10 ** 400, True, "5"):
			for record in ({"remaining_pct": value}, {"remaining_pct": 5.0, "resets_epoch": -1 if value == 500 else value}):
				if record.get("resets_epoch") in (500, 101, 100.5):
					continue
				path.write_text(json.dumps({"claude": record}), encoding="utf-8")
				self.assertEqual(self.Q.load_quota_overrides(F.STATE), {}, record)
				self.assertEqual(len(self.Q.ignored_quotas(F.STATE)), 1, record)
		path.write_text('{"claude": {"remaining_pct": 0, "resets_epoch": 5}, "gpt": {"remaining_pct": 100}}', encoding="utf-8")
		self.assertEqual(list(self.Q.load_quota_overrides(F.STATE)), ["claude", "gpt"])

	def test_long_texts_of_answered_questions_and_done_tasks(self):
		"""A text no longer than the saved one is allowed in any state."""
		self.assertEqual(self.cli("q-add", "--title", "to be answered", "short?")[0], 0)
		qid = str(max(q["id"] for q in self.call("GET", "/questions")["open"]))
		tid = str(self.call("POST", "/tasks", {"title": "to be done"}, 201)["task_id"])
		for args in (("q-edit", qid, "--title", "a" * 150, "--text", "x" * 5000), ("t-set", tid, "--title", "t" * 250, "--text", "y" * 4100)):
			code, out = self.cli_long(*args)
			self.assertEqual(code, 0, out)
		for args in (("q-answer", qid, "yes"), ("t-done", tid, "done")):
			code, out = self.cli(*args)
			self.assertEqual(code, 0, out)
		for cmd, n, title, text in (("q-edit", qid, "a" * 150, "x" * 5000), ("t-set", tid, "t" * 250, "y" * 4100)):
			for flag, value in (("--title", title), ("--title", title[:-1]), ("--text", text), ("--text", text[:-50])):
				code, out = self.cli(cmd, n, flag, value)
				self.assertNotEqual(code, 0, (cmd, flag))	# neither is edited any more: the length is not the reason
				self.assertIn("is not open" if cmd == "q-edit" else "never started", out)
			for flag, value in (("--title", title + "z"), ("--text", text + "z")):
				code, out = self.cli(cmd, n, flag, value)
				self.assertNotEqual(code, 0, (cmd, flag))
				self.assertIn("at most" if cmd == "q-edit" else "1 to", out)

	def test_dashboard_edit_with_a_refused_estimate_saves_nothing(self):
		"""The estimate is checked before any field of an edit is written."""
		tid = self.call("POST", "/tasks", {"title": "Keep me"}, 201)["task_id"]
		path = "/tasks/%s" % tid
		task = self.call("GET", path)
		for est in ("0", "400d"):
			body = {"title": "Changed", "description": task["task"], "version": task["edit_version"], "est": est}
			self.refused(path, body, "at most 365 days")
			self.assertEqual(self.call("GET", path)["title"], "Keep me")

	def test_dashboard_start_names_ignored_values(self):
		"""The server prints what it does not use."""
		self.settings_file({"provider_rules": {"claude": {"agent_context": 1}}})
		code = ("import contextlib, sys\n"
		        "sys.path.insert(0, %r)\n"
		        "import master, dashboard\n"
		        "from smk.dashboard import embedding_queue, server\n"
		        "class Server:\n"
		        "\tserver_port = 18999\n"
		        "\tserve_forever = server_close = drain = lambda self, timeout=5: None\n"
		        "server._bind_server = lambda *a, **k: Server()\n"	# no listener: tests/integration/live_setting_limits_start.py has the real one
		        "embedding_queue.running = contextlib.nullcontext\n"
		        "server.serve(18999)\n") % F.KIT
		out = subprocess.run([sys.executable, "-I", "-c", code], cwd=F.PROJ, env=dict(os.environ, **F.ENV, SESSION_MASTER_DASHBOARD_AUTO_RESTART="0"),
		                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=300).stdout
		self.assertIn("IGNORED: ", out)
		self.assertIn("agent_context 1 is not used", out)

	def test_ignored_values_are_named_at_claim(self):
		"""F18: the claim lists what is not used; a broken report never stops it."""
		Path(F.STATE, "general-settings.json").write_text(json.dumps({"provider_rules": {"claude": {"agent_context": 1}},
		        "quota_thresholds": {"warn_below_pct": 500}, "task_loop_nudges": {"ready": {"seconds": 0}}}), encoding="utf-8")
		Path(F.STATE, "provider-quotas.json").write_text('{"claude": {"remaining_pct": NaN}}', encoding="utf-8")
		self.assertEqual(len(self.I.lines({}, F.STATE)), 4)
		self.assertIn("agent_context 1 is not used", self.cli("context-tune", "--dry-run")[1])
		code, out = self.cli("claim", "master")
		self.assertEqual(out.count("IGNORED: "), 4, out)
		with patch.object(self.I.limits, "ignored_limits", side_effect=ValueError("broken")):
			self.assertIn("could not be checked: broken", self.I.lines({}, F.STATE)[0])


if __name__ == "__main__":
	try:
		unittest.main()
	finally:
		F.cleanup()
