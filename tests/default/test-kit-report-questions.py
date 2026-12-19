#!/usr/bin/env python3
"""Tests of the questions table (distinct total, shares, trends, markdown) and of the master closures in the report."""
import contextlib
import glob
import io
import os
import re
import sys
import tempfile
import types
import unittest
from unittest import mock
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

R = tkit.load_path("smk_reporting_questions_test", tkit.kit_path("reporting", folder=KIT))
LO, HI = timefmt.parse_utc("2026-12-07T00:00:00"), timefmt.parse_utc("2026-12-14T00:00:00")


def _stub(events, tmp):
	"""Return a stand-in for the master module that serves EVENTS and writes markdown reports into the folder TMP."""
	ledger = types.SimpleNamespace(read_jsonl=lambda path, valid: [], task_ids=lambda v: [] if v in (None, "", []) else [int(x) for x in (v if isinstance(v, list) else [v])])
	return types.SimpleNamespace(P=P, CONFIG={"report_dir": tmp}, LEDGER="none", STATE_DIR=tmp, REPO=tmp, PROJECTS=None, _num=lambda v, d=0: v if isinstance(v, (int, float)) else d,
	                             _submod=lambda name: ledger, agent_runs=lambda rows: rows, task_facts=lambda evs: {}, ledger_events=lambda warn=True: events,
	                             ledger_path=lambda: tmp, kit_version=lambda: "test", fmt_tokens=lambda v: "%dk" % (v // 1000), fmt_dur=lambda s: "%ds" % s)


def _ev(n, event, ts, **kw):
	"""Return a question event for question N at the UTC time TS."""
	return dict(kind="q", id=n, event=event, ts=ts + "+00:00", **kw)


CUR, PREV = "2026-12-08T09:00:00", "2026-12-02T09:00:00"


def _events():
	"""Synthetic questions: four asked in the window 2026-12-07..2026-12-14 (one added twice), two in the week before."""
	evs = [_ev(1, "add", CUR, task=1, source="chat"), _ev(1, "add", CUR, task=1, source="chat"), _ev(2, "add", CUR, task=[1, 2], source="demo"),
	       _ev(3, "add", CUR, task=2, source="chat"), _ev(4, "add", CUR), _ev(10, "add", PREV, task=1, source="chat"), _ev(11, "add", PREV)]
	evs += [_ev(1, "answer", "2026-12-10T10:00:00", answer_type="default-ok", closure="user"), _ev(1, "answer", "2026-12-10T10:05:00", answer_type="default-ok", closure="user"),
	        _ev(2, "answer", "2026-12-10T11:00:00", answer_type="default-ok", closure="master"), _ev(3, "close", "2026-12-10T12:00:00", closure="master"),
	        _ev(4, "answer", "2026-12-10T13:00:00", answer_type="option")]
	return evs


def _report(by="questions", md=False):
	"""Run report(days=7) on the synthetic events at a fixed clock; return (printed text, markdown text or None)."""
	with tempfile.TemporaryDirectory() as tmp:
		R.bind(_stub(_events(), tmp))
		out = io.StringIO()
		with mock.patch.dict(os.environ, {"MASTER_NO_STATS": "1"}), mock.patch.object(R.time, "time", return_value=HI), contextlib.redirect_stdout(out):
			R.report(days=7, by=by, md=md)
		files = glob.glob(os.path.join(tmp, "report-*.md"))
		text = None
		if files:
			with open(files[0], encoding="utf-8") as f:
				text = f.read()
		return out.getvalue(), text


def _rates(events):
	"""Return the rates of the window for EVENTS."""
	R.bind(_stub(events, "none"))
	return R.report_data(LO, HI, events=events, stats_rows=[])[1]


class ReportQuestions(unittest.TestCase):
	"""The questions table counts distinct questions; master closures are kept apart from answers."""

	def test_report_questions_total_is_the_distinct_questions_asked(self):
		"""Four questions with overlapping rows: total 4, `all` 100 %, task and source rows share of 4, no 33 % rows."""
		text = _report()[0]
		self.assertIn("## questions by count (total 4)", text)
		self.assertRegex(text, r"(?m)^\s+all\s+4\s+100%\s+\+100%$")
		self.assertRegex(text, r"(?m)^\s+task T1\s+2\s+50%\s+\+100%$")
		self.assertRegex(text, r"(?m)^\s+task T2\s+2\s+50%\s+new$")
		self.assertRegex(text, r"(?m)^\s+source demo\s+1\s+25%\s+new$")
		self.assertNotIn("33%", text)

	def test_report_questions_markdown_matches_text_totals(self):
		"""The markdown file carries the same total, shares and trends as the printed table."""
		md = _report(md=True)[1]
		self.assertIn("Total: 4", md)
		self.assertIn("| all | 4 | 100% | +100% |", md)
		self.assertIn("| task T1 | 2 | 50% | +100% |", md)
		self.assertNotIn("33%", md)

	def test_report_questions_by_task_unchanged_distinct_per_task(self):
		"""The per-task rows count each question once per task: Q2 counts for T1 and for T2, the repeated add of Q1 not twice."""
		R.bind(_stub(_events(), "none"))
		sec = R.report_data(LO, HI, events=_events(), stats_rows=[])[0]["questions"]["count"]
		self.assertEqual((sec["all"], sec["task T1"], sec["task T2"], sec["source chat"], sec["source demo"]), (4, 2, 2, 2, 1))

	def test_report_questions_master_closures_are_not_answers(self):
		"""Q2 (answer) and Q3 (close) closed by the master: counted apart, not in answers, default-OK or the waits; Q1 and Q4 are answers."""
		r = _rates(_events())
		self.assertEqual((r["master_closed"], r["answered"], r["answers"], r["default_ok"]), (2, 2, 2, 1))
		self.assertEqual(r["answer_types"], {"default-ok": 1, "option": 1})
		self.assertEqual(len(r["q_waits"]), 2)
		self.assertEqual(r["q_open"], 2)	# Q10 and Q11 of the earlier week are still open

	def test_report_questions_legacy_rows_without_marker_stay_uncertain(self):
		"""Q4 has no closure marker: it is counted as an answer and named as closer unknown once markers exist in the window."""
		r = _rates(_events())
		self.assertEqual((r["answers_unmarked"], r["closure_marked"]), (1, True))
		line = R._outcome_lines(r, "questions")[0]
		self.assertEqual(line, "question decisions (distinct questions, not events): asked 4, answered 2 (default-ok 1, option 1, 1 without a closure marker, closer unknown), "
		                       "closed by the master 2 (not answers, not default approvals), still open 2")

	def test_report_questions_only_legacy_rows_print_no_marker_note(self):
		"""Without any closure marker in the window the line shows no marker text and no master closures."""
		evs = [_ev(1, "add", CUR), _ev(1, "answer", "2026-12-10T10:00:00", answer_type="option")]
		r = _rates(evs)
		self.assertEqual((r["master_closed"], r["answered"], r["closure_marked"]), (0, 1, False))
		self.assertEqual(R._outcome_lines(r, "questions")[0], "question decisions (distinct questions, not events): asked 1, answered 1 (option 1), still open 0")

	def test_report_questions_answer_of_the_author_beats_master_closure_in_any_order(self):
		"""A master closure before or after the author's answer never replaces the answer."""
		evs = [_ev(5, "add", CUR), _ev(5, "answer", "2026-12-10T10:00:00", closure="master"), _ev(5, "answer", "2026-12-10T11:00:00", answer_type="free-text", closure="user"),
		       _ev(6, "add", CUR), _ev(6, "answer", "2026-12-10T10:00:00", answer_type="free-text", closure="user"), _ev(6, "close", "2026-12-10T11:00:00", closure="master")]
		r = _rates(evs)
		self.assertEqual((r["master_closed"], r["answered"], r["answer_types"], r["q_open"], len(r["q_waits"])), (0, 2, {"free-text": 2}, 0, 2))

	def test_report_questions_reopen_after_master_closure_is_open_again(self):
		"""A question the master closed and the author reopened is open and has no answer wait."""
		evs = [_ev(7, "add", CUR), _ev(7, "answer", "2026-12-09T10:00:00", closure="master"), _ev(7, "reopen", "2026-12-10T10:00:00")]
		r = _rates(evs)
		self.assertEqual((r["q_open"], r["q_waits"]), (1, []))

	def test_report_reopened_question_keeps_the_answer_but_resets_the_wait(self):
		"""An earlier user answer still counts as a decision when the current revision has no wait time."""
		evs = [_ev(1, "add", CUR), _ev(1, "answer", "2026-12-09T10:00:00", closure="user", answer_type="default-ok"),
		       _ev(1, "reopen", "2026-12-10T10:00:00"), _ev(2, "add", "2026-12-10T11:00:00")]
		r = _rates(evs)
		self.assertEqual((r["answered"], r["q_open"], r["q_waits"]), (1, 2, []))
		self.assertIn("answered 1 (default-ok 1)", R._outcome_lines(r, "questions")[0])
		self.assertEqual(R._waiting_line(r), "question wait (latest revision only): no wait times recorded in the window, 2 still open")

	def test_report_questions_superseded_and_duplicate_records_count_per_question(self):
		"""Two superseded records of Q8 and one answer of Q9: two decided questions, `superseded` once; unmarked, no marker note."""
		evs = [_ev(8, "add", CUR), _ev(9, "add", CUR), _ev(8, "superseded", "2026-12-10T10:00:00", by=9), _ev(8, "superseded", "2026-12-10T10:30:00", by=9),
		       _ev(9, "answer", "2026-12-10T11:00:00", answer_type="default-ok")]
		r = _rates(evs)
		self.assertEqual((r["answered"], r["answers"], r["answer_types"], r["default_ok"], r["master_closed"]), (2, 2, {"superseded": 1, "default-ok": 1}, 1, 0))
		self.assertNotIn("closure marker", R._outcome_lines(r, "questions")[0])

	def test_report_questions_close_without_marker_is_not_a_closure(self):
		"""A `close` event without closure "master" changes nothing: the question stays open and nothing is counted."""
		evs = [_ev(12, "add", CUR), _ev(12, "close", "2026-12-10T10:00:00")]
		r = _rates(evs)
		self.assertEqual((r["q_open"], r["answered"], r["master_closed"]), (1, 0, 0))


if __name__ == "__main__":
	unittest.main()
