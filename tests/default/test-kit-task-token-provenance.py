#!/usr/bin/env python3
"""Offline test: the per-task token source separates real ledger charges, linked measured runs, mixed, session estimates and unavailable.
Usage: python3 test-kit-task-token-provenance.py [KIT_PROJECT_ROOT]"""
import os
import sys
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "session-master-kit"))
from smk.dashboard import task_tokens  # noqa: E402


def _epoch(value):
	"""Return VALUE as a float epoch, or None when it is not a number."""
	return float(value) if isinstance(value, (int, float)) else None


def _usage(events, stats_rows=None):
	"""Return task_tokens' per-task usage for synthetic EVENTS with the run matching replaced by identity."""
	fake_runs = SimpleNamespace(
		_run_links=lambda *a: {}, _match_token_runs=lambda *a: ({}, set()),
		_task_events_with_run_tokens=lambda evs, *a: evs, _task_events_with_run_seconds=lambda evs: evs)
	fake = SimpleNamespace(
		M=SimpleNamespace(CONFIG={}, STATE=os.devnull, LEDGER=os.devnull, PROJECT=os.devnull),
		P=SimpleNamespace(PROVIDERS={}, DEFAULT_PROVIDER="", estimate_usd=lambda *a: 0.0, unpriced=lambda *a: [], mark_unpriced=lambda *a: None, has_session_prefix=lambda s: False,
		                  infer_provider_from_model=lambda m: "", model_tiers=lambda *a: {}, premium_tier=lambda *a: "", family_tier=lambda m: ""),
		ledger=SimpleNamespace(ledger_events=lambda _all: events, epoch=_epoch, task_token_summary=lambda evs: {}),
		reporting=SimpleNamespace(jsonl=lambda path: []))
	with patch.object(task_tokens, "shared", fake), patch.object(task_tokens, "metrics_runs", fake_runs):
		return task_tokens._collect_task_usage_by_id(stats_rows or [])


def _tok(task, tokens="absent", **extra):
	"""One task `tokens` ledger event; TOKENS "absent" leaves the field out."""
	ev = {"kind": "t", "event": "tokens", "id": task, "agent": "job-%d" % task, "ts": 1000, "seconds": 5}
	if tokens != "absent":
		ev["tokens"] = tokens
	ev.update(extra)
	return ev


def test_every_source():
	"""Each evidence kind gets its own source, split amounts and known flag; sums stay exact."""
	events = [
		_tok(1, 500),									# real ledger amount
		_tok(2, 0, _run_replaced=True),						# ledger amount superseded by the run below
		_tok(2, 41290, _run_source="measured", _run_usd=1.5, _run_output=40),
		_tok(3, 100),									# ledger + measured
		_tok(3, 900, _run_source="measured", _run_usd=0.5, _run_output=10),
		_tok(4, 0),										# explicit zero
		_tok(5),										# seconds only: unknown
		_tok(6, 0, _run_replaced=True),						# superseded and nothing measured
		_tok(7, 0, _run_source="measured", _run_usd=0.0, _run_output=0),	# measured zero
		_tok(8, 300, _run_source="ledger"),					# unmatched ledger row
		{"kind": "t", "event": "done", "id": 9, "session": "abc12345", "ts": 1100},	# session estimate only
		_tok(10, 0),									# explicit zero with session evidence
		{"kind": "t", "event": "done", "id": 10, "session": "zzz98765", "ts": 1100},
		{"kind": "t", "event": "done", "id": 11, "session": "qrstuvwx", "ts": 1100},	# 8-char name reaches a longer id by its alias
	]
	rows = [{"session": "qrstuvwxyz01", "kind": "session", "total_in": 400, "fresh": 300, "output": 100},{"session": "abc12345", "kind": "session", "total_in": 1000, "fresh": 600, "output": 200},
	        {"session": "zzz98765", "kind": "session", "total_in": 7000, "fresh": 3000, "output": 900}]
	u = _usage(events, rows)
	got = {t: (v["tokens_source"], v["tokens_total"], v["tokens_known"], v["tokens_ledger"], v["tokens_measured"], v["tokens_runs"]) for t, v in u.items()}
	assert got[1] == ("ledger", 500, True, 500, 0, 0), got[1]
	assert got[2] == ("run", 41290, True, 0, 41290, 1), got[2]
	assert u[2]["tokens_fresh"] == 41290 and u[2]["tokens_output"] == 40
	assert got[3] == ("mixed", 1000, True, 100, 900, 1), got[3]
	assert u[3]["tokens_fresh"] is None
	assert got[4] == ("none", 0, True, 0, 0, 0), got[4]
	assert got[5] == ("none", 0, False, 0, 0, 0), got[5]
	assert got[6] == ("none", 0, False, 0, 0, 0), got[6]
	assert got[7] == ("run", 0, True, 0, 0, 1), got[7]
	assert got[8] == ("ledger", 300, True, 300, 0, 0), got[8]
	assert got[9][:3] == ("session", 1200, True), got[9]
	assert got[11][:3] == ("session", 500, True), got[11]	# the longer id keeps its 8-char alias, counted once
	assert got[10] == ("none", 0, True, 0, 0, 0), got[10]	# the explicit zero stands: no session estimate substituted
	assert u[10]["tokens_session_tasks"] == 0 and u[10]["tokens_fresh"] is None
	assert all(v["tokens_ledger"] + v["tokens_measured"] == v["tokens_total"] for t, v in u.items() if t not in (9, 11))


def test_apply_keeps_old_fields_and_adds_new():
	"""The task item keeps every old token field and gains the additive provenance fields."""
	item = {}
	task_tokens._apply_task_usage(item, {"tokens_total": 5, "tokens_source": "run", "tokens_known": True, "tokens_measured": 5, "tokens_runs": 1})
	assert (item["tokens_total"], item["tokens_source"], item["tokens_known"], item["tokens_measured"], item["tokens_runs"], item["tokens_ledger"]) == (5, "run", True, 5, 1, 0)
	item = {}
	task_tokens._apply_task_usage(item, None)
	assert (item["tokens_source"], item["tokens_known"], item["tokens_total"]) == ("none", False, 0)


if __name__ == "__main__":
	test_every_source()
	test_apply_keeps_old_fields_and_adds_new()
	print("PASS")
