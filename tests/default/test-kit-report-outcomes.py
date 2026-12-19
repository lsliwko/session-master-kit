#!/usr/bin/env python3
"""Tests of the report outcome and decision lines: task outcomes, reopens, answers without a type, records without a time."""
import os
import sys
import types
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

REPO_ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
	sys.argv = [sys.argv[0]] + sys.argv[2:]
KIT = os.path.join(REPO_ROOT, "session-master-kit")
sys.path.insert(0, KIT)
import providers as P  # noqa: E402
from smk.base import timefmt  # noqa: E402

R = tkit.load_path("smk_reporting_outcomes_test", tkit.kit_path("reporting", folder=KIT))
LO, HI = timefmt.parse_utc("2026-12-07T00:00:00"), timefmt.parse_utc("2026-12-14T00:00:00")


def _stub():
	"""Return a stand-in for the master module with no files: an empty token ledger and the facts the report reads."""
	ledger = types.SimpleNamespace(read_jsonl=lambda path, valid: [], task_ids=lambda v: [] if v in (None, "", []) else [int(x) for x in (v if isinstance(v, list) else [v])])
	return types.SimpleNamespace(P=P, CONFIG={}, LEDGER="none", STATE_DIR="none", _num=lambda v, d=0: v if isinstance(v, (int, float)) else d,
	                             _submod=lambda name: ledger, agent_runs=lambda rows: rows, task_facts=lambda evs: {},
	                             fmt_tokens=lambda v: "%dk" % (v // 1000), fmt_dur=lambda s: "%ds" % s)


def _ev(kind, n, event, ts, **kw):
	"""Return a ledger event of KIND for item N at the UTC time TS."""
	return dict(kind=kind, id=n, event=event, ts=ts + "+00:00", **kw)


def _events():
	"""Synthetic events: five tasks and three questions, some inside the window 2026-12-07..2026-12-14."""
	w = "2026-12-10T10:00:00"
	evs = [_ev("t", n, "add", "2026-12-01T09:00:00", title="task %d" % n) for n in range(1, 7)]
	evs += [_ev("t", 1, "done", w), _ev("t", 2, "done", w, outcome="cancelled"), _ev("t", 3, "done", w, outcome="duplicate"),
	        _ev("t", 3, "reopen", "2026-12-10T11:00:00"), _ev("t", 4, "done", w), _ev("t", 4, "reopen", "2026-12-10T11:00:00"),
	        _ev("t", 4, "done", "2026-12-10T12:00:00", outcome="failed"), _ev("t", 5, "reopen", w), _ev("t", 6, "done", w, imported=True)]
	evs += [_ev("q", n, "add", "2026-12-01T09:00:00") for n in (1,)] + [_ev("q", n, "add", w) for n in (2, 3)]
	evs += [_ev("q", 1, "answer", w, answer_type="default-ok"), _ev("q", 1, "reply", "2026-12-10T13:00:00", ask=True, text="again?"),
	        _ev("q", 2, "answer", w), _ev("q", 2, "answer", "2026-12-10T10:05:00")]
	evs += [dict(kind="t", id=1, event="done"), dict(kind="q", id=9, event="answer", ts="not a time")]	# no readable time: in no window
	return evs


class ReportOutcomes(unittest.TestCase):
	"""report_data and the outcome lines on synthetic events."""

	def setUp(self):
		"""Bind the stand-in master and compute the rates of the fixed window once."""
		R.bind(_stub())
		self.rates = R.report_data(LO, HI, events=_events(), stats_rows=[])[1]

	def test_report_outcomes_split_closed_tasks_by_last_outcome(self):
		"""T1 done, T2 cancelled, T3 closed then reopened, T4 failed after its reopen; the imported close is not counted."""
		self.assertEqual(self.rates["closed"], 4)
		self.assertEqual(self.rates["outcomes"], {"done": 1, "cancelled": 1, "failed": 1})
		self.assertEqual(self.rates["closed_reopened"], 1)

	def test_report_outcomes_count_reopens_and_open_after_reopen(self):
		"""T3, T4 and T5 were reopened in the window; T3 and T5 are open after it, T4 was closed again."""
		self.assertEqual((self.rates["reopened"], self.rates["reopened_open"]), (3, 2))

	def test_report_outcomes_untyped_answer_counted_once_and_not_guessed(self):
		"""Q2 has two records of one answer without a type: one answer, not in the typed answers or the default-OK count."""
		self.assertEqual((self.rates["answered"], self.rates["answers"], self.rates["default_ok"], self.rates["answers_untyped"]), (2, 1, 1, 1))
		self.assertEqual(self.rates["answer_types"], {"default-ok": 1})

	def test_report_outcomes_reply_that_asks_again_reopens_question(self):
		"""Q1 was answered and then asked again by a reply: it is open again with Q3 (Q2 is answered)."""
		self.assertEqual((self.rates["q_asked"], self.rates["q_open"]), (2, 2))

	def test_report_outcomes_records_without_time_are_reported(self):
		"""The task record without `ts` and the answer with an unreadable time are named, never silently dropped."""
		self.assertEqual(self.rates["undated"], 2)
		self.assertIn("2 record(s) without a readable time", "\n".join(R._outcome_lines(self.rates)))

	def test_report_outcomes_lines_text(self):
		"""The task and question lines show every count; the parts can be asked for alone."""
		lines = R._outcome_lines(self.rates)
		self.assertEqual(lines[0], "task outcomes: 4 closed (1 cancelled, 1 done, 1 failed, 1 closed then reopened); 3 reopened, 2 of them still open after the reopen")
		self.assertIn("asked 2, answered 2 (default-ok 1, 1 without an answer type (not in the default-OK rate)), still open 2", lines[1])
		self.assertTrue(R._outcome_lines(self.rates, "task")[0].startswith("task outcomes"))
		self.assertTrue(R._outcome_lines(self.rates, "questions")[0].startswith("question decisions"))

	def test_report_outcomes_empty_window_says_zero(self):
		"""A window without records prints zeros, not an empty line."""
		rates = R.report_data(LO, HI, events=[], stats_rows=[])[1]
		self.assertEqual(R._outcome_lines(rates), ["task outcomes: 0 closed; 0 reopened, 0 of them still open after the reopen",
		                                           "question decisions (distinct questions, not events): asked 0, answered 0, still open 0"])


if __name__ == "__main__":
	unittest.main()
