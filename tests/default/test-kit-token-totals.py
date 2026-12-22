#!/usr/bin/env python3
"""Offline test: token totals split measured, estimated, unassigned and dropped duplicates; command line and dashboard agree."""

import atexit
import shutil
import datetime
import json
import os
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TMP = tempfile.mkdtemp(prefix="smk-tokentot-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
for d in ("state", "home", "docs"):
	os.makedirs(os.path.join(TMP, d), exist_ok=True)
os.environ.update({
	"SESSION_MASTER_DIR": os.path.join(TMP, "state"), "CLAUDE_MASTER_DIR": os.path.join(TMP, "state"), "HOME": os.path.join(TMP, "home"),
	"MASTER_LEDGER_FILE": os.path.join(TMP, "docs", "ledger.jsonl"), "MASTER_TASKS_FILE": os.path.join(TMP, "docs", "open-tasks.md"),
	"MASTER_QUESTIONS_FILE": os.path.join(TMP, "docs", "open-questions.md"), "MASTER_NO_STATS": "1", "MASTER_NO_CAFFEINE": "1",
	"SESSION_MASTER_PROJECT_DIR": TMP, "SMK_QUOTA_CACHE_ONLY": "1", "MASTER_NO_SELF_TEST": "1",
})
sys.path.insert(0, os.path.join(ROOT, "session-master-kit"))


def _load(name, path):
	"""Import the kit module from its file and return it."""
	return tkit.load_path(name, os.path.join(ROOT, path))


DM = _load("tokentot_dm", "session-master-kit/dashboard_metrics.py")
M = _load("tokentot_master", "session-master-kit/master.py")
DM.M = M
if hasattr(M, "bind_reporting"):
	M.bind_reporting()
PQ = _load("tokentot_pq", "session-master-kit/provider_quota.py")

NOW = time.time()
TS = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(NOW - 600))
START = time.strftime("%Y-%m-%dT%H:%M", time.gmtime(NOW - 900))


REPORTING = M._submod("reporting")


def _write(path, rows):
	"""Write synthetic JSONL state."""
	with open(path, "w", encoding="utf-8") as f:
		f.writelines(json.dumps(row) + "\n" for row in rows)


def _stats(kind, fresh, model="claude-opus-5-5", **extra):
	"""One agent stats row of KIND with FRESH tokens."""
	return dict({"file": "agent-%s.jsonl" % kind.replace(" ", ""), "provider": "claude", "kind": kind, "model": model, "start": START,
	             "duration_s": 300, "fresh": fresh}, **extra)


def _ledger(agent, tokens, **extra):
	"""One token-ledger row of AGENT."""
	return dict({"time": TS, "agent": agent, "tokens": tokens, "model": "opus", "kind": "?"}, **extra)


def _reset_ledger():
	"""Empty the ledger file and drop its database, so the next write accepts the emptied file."""
	tkit.write(M.ledger_path(), "")
	tkit.drop_ledger_database(state=M.STATE_DIR)


def _totals(ledger, stats, **kw):
	"""Write the fixture and return the shared function's result for the week."""
	_reset_ledger()
	lf.add_runs(M.ledger_path(), ledger)
	_write(os.path.join(M.STATE_DIR, "session-stats.jsonl"), stats)
	return DM.token_totals(stats, ledger, lo=NOW - 7 * 86400, hi=NOW + 60, **kw)


def _balanced(t):
	"""The parts add up: measured + estimated = total = assigned + unassigned."""
	assert t["measured"]["tokens"] + t["estimated"]["tokens"] == t["total"], t
	assert t["assigned"]["tokens"] + t["unassigned"]["tokens"] == t["total"], t


def test_overlapping_jobs_duplicate_and_resume_balance():
	"""Two jobs, one duplicate ledger row and a resumed run: each transcript counts once, the rest is listed with its reason."""
	one, two = _stats("agent:T7 do the job:opus", 1500), _stats("agent:T8 other job:sonnet", 400, "claude-sonnet-5-5")
	one["file"], two["file"] = "x/subagents/agent-a1.jsonl", "x/subagents/agent-a2.jsonl"
	led = [_ledger("t7-job-20261214", n, model="claude-opus-5-5", from_stats=True, agent_id="a1", transcript="agent-a1") for n in (1000, 1500)]
	led.append(_ledger("lone", 100, model="haiku"))
	t = _totals(led, [one, two])
	_balanced(t)
	assert t["measured"] == {"tokens": 1900, "runs": 2}, t
	assert t["estimated"] == {"tokens": 100, "rows": 1}, t
	assert t["duplicates"]["rows"] == 2 and t["duplicates"]["tokens"] == 2500, t
	assert list(t["duplicates"]["reasons"]) == ["same transcript, agent or session id"], t
	assert t["total"] == 2000 and t["unassigned"]["tokens"] >= 100, t


def test_distinct_runs_are_never_merged():
	"""Same model and time, different agents and no shared identity: both ledger rows stay, and both transcripts stay."""
	t = _totals([_ledger("alpha", 700), _ledger("beta", 300)], [])
	assert t["estimated"] == {"tokens": 1000, "rows": 2} and t["duplicates"]["rows"] == 0, t
	both = [_stats("agent:Big one:opus", 900, file="agent-big.jsonl"), _stats("agent:Other:opus", 800, file="agent-other.jsonl")]
	t = _totals([], both)
	assert t["measured"] == {"tokens": 1700, "runs": 2}, t
	_balanced(t)


def test_project_filter_is_shared():
	"""Rows of another project never enter the totals of the selected one."""
	led = [_ledger("mine", 100, project_id="a", model="haiku"), _ledger("theirs", 5000, project_id="b", model="haiku")]
	st = [_stats("agent:Mine:opus", 50, project_id="a", file="agent-m.jsonl"), _stats("agent:Theirs:opus", 9000, project_id="b", file="agent-t.jsonl")]
	t = _totals(led, st, project_id="a")
	assert t["measured"]["tokens"] == 50 and t["estimated"]["tokens"] == 100 and t["total"] == 150, t
	assert _totals(led, st)["total"] == 5000 + 9000 + 100 + 50
	assert DM._collect_window_breakdowns(st, "a", led, now=NOW)["token_totals"]["weekly"] == t


def test_time_filter_applies_to_both_kinds():
	"""A ledger row and a transcript outside the window are left out; a transcript running into the window counts."""
	old = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(NOW - 20 * 86400))
	old_start = time.strftime("%Y-%m-%dT%H:%M", time.gmtime(NOW - 20 * 86400))
	t = _totals([_ledger("old", 900, time=old), _ledger("new", 100)], [_stats("agent:Old:opus", 700, start=old_start, file="agent-o.jsonl")])
	assert t["total"] == 100 and t["measured"]["runs"] == 0, t


def test_dashboard_and_command_line_agree():
	"""The dashboard windows and the report lines come from the same numbers for the same filters."""
	led = [_ledger("t7-job-20261214", 1000, from_stats=True, agent_id="a1", transcript="agent-a1"), _ledger("lone", 100, model="haiku")]
	st = [_stats("agent:T7 do the job:opus", 1100, file="x/subagents/agent-a1.jsonl")]
	_reset_ledger()
	lf.add_runs(M.ledger_path(), led)
	_write(os.path.join(M.STATE_DIR, "session-stats.jsonl"), st)
	weekly = DM._collect_window_breakdowns(st, None, led, now=NOW)["token_totals"]["weekly"]
	assert REPORTING.token_totals_lines(NOW - 7 * 86400, NOW + 60, None) == DM.token_totals_lines(weekly)
	text = "\n".join(DM.token_totals_lines(weekly))
	assert "measured 1,100" in text and "estimated 100" in text and "same transcript" in text, text
	_balanced(weekly)


def test_tokens_and_report_commands_print_the_totals():
	"""`tokens` and `report` end with the same explained totals."""
	import contextlib
	import io
	led = [_ledger("t7-job-20261214", 1000, from_stats=True, agent_id="a1", transcript="agent-a1")]
	_reset_ledger()
	lf.add_runs(M.ledger_path(), led)
	_write(os.path.join(M.STATE_DIR, "session-stats.jsonl"), [_stats("agent:T7 do the job:opus", 1100, file="x/subagents/agent-a1.jsonl")])
	for call in (lambda: REPORTING.tokens_report(7), lambda: REPORTING.report(days=7)):
		buf = io.StringIO()
		with contextlib.redirect_stdout(buf):
			call()
		out = buf.getvalue()
		assert "token totals: 1,100 = measured 1,100" in out and "not counted again: 1 ledger rows" in out, out


if __name__ == "__main__":
	failed = 0
	for name, fn in sorted(globals().items()):
		if name.startswith("test_") and callable(fn):
			try:
				fn()
				print("PASS", name)
			except Exception as exc:
				failed += 1
				print("FAIL", name, repr(exc))
	sys.exit(1 if failed else 0)
