#!/usr/bin/env python3
"""Offline test: a run present in both the token ledger and the session-stats agent rows is counted once."""

import atexit
import shutil
import datetime
import importlib.util
import json
import os
import sys
import tempfile
import time

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="smk-dashdc-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
for d in ("state", "home", "docs"):
	os.makedirs(os.path.join(TMP, d), exist_ok=True)
os.environ.update({
	"SESSION_MASTER_DIR": os.path.join(TMP, "state"), "CLAUDE_MASTER_DIR": os.path.join(TMP, "state"), "HOME": os.path.join(TMP, "home"),
	"MASTER_LEDGER_FILE": os.path.join(TMP, "docs", "ledger.jsonl"), "MASTER_TASKS_FILE": os.path.join(TMP, "docs", "open-tasks.md"),
	"MASTER_QUESTIONS_FILE": os.path.join(TMP, "docs", "open-questions.md"), "MASTER_NO_STATS": "1", "MASTER_NO_CAFFEINE": "1",
	"SESSION_MASTER_PROJECT_DIR": TMP,
})
sys.path.insert(0, os.path.join(ROOT, "session-master-kit"))


def _load(name, path):
	"""Import the kit module from its file and return it."""
	spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, path))
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


DM = _load("dashdc_dm", "session-master-kit/dashboard_metrics.py")
M = _load("dashdc_master", "session-master-kit/master.py")
DM.M = M
if hasattr(M, "bind_reporting"):
	M.bind_reporting()
PQ = _load("dashdc_pq", "session-master-kit/provider_quota.py")

NOW = time.time()
TS = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(NOW - 600))
START = time.strftime("%Y-%m-%dT%H:%M", time.gmtime(NOW - 900))


def _rows(ledger, stats):
	"""Write the ledger fixture and return the by_agent rows for the stats fixture."""
	with open(os.path.join(TMP, "state", "token-ledger.jsonl"), "w", encoding="utf-8") as f:
		f.write("".join(json.dumps(r) + "\n" for r in ledger))
	return DM._collect_window_breakdowns(stats)["by_agent"]


def _stats(kind, fresh, model="claude-opus-5-5"):
	"""Build one agent stats row of KIND with FRESH tokens."""
	return {"file": "agent-%s.jsonl" % kind.replace(" ", ""), "provider": "claude", "kind": kind, "model": model, "start": START, "duration_s": 300, "fresh": fresh}


def test_same_job_counted_once():
	"""A ledger row and a stats row with the same job id are one run: stats tokens, ledger name."""
	rows = _rows([{"time": TS, "agent": "t7-job-20261214", "tokens": 1000, "model": "opus", "kind": "?"}], [_stats("agent:T7 do the job:opus", 1100)])
	assert sum(r["weekly_tokens"] for r in rows) == 1100, rows
	assert [r["agent"] for r in rows] == ["t7-job-20261214"] and rows[0]["weekly_runs"] == 1, rows


def test_same_run_by_tokens_counted_once():
	"""Without a job id the run time and a close token count pair the rows."""
	rows = _rows([{"time": TS, "agent": "art-x", "tokens": 5000, "model": "opus", "kind": "art"}], [_stats("agent:Paint things:opus", 5200)])
	assert sum(r["weekly_tokens"] for r in rows) == 5200 and rows[0]["agent"] == "art", rows


def test_distinct_agents_both_counted():
	"""Different jobs, or a token count far apart, stay two rows."""
	rows = _rows([{"time": TS, "agent": "t7-job-20261214", "tokens": 1000, "model": "opus", "kind": "?"},
		{"time": TS, "agent": "lone", "tokens": 100, "model": "opus", "kind": "?"}], [_stats("agent:T8 other job:opus", 1100), _stats("agent:Big one:opus", 90000)])
	assert sum(r["weekly_tokens"] for r in rows) == 1000 + 100 + 1100 + 90000, rows
	assert sum(r["weekly_runs"] for r in rows) == 4, rows


def test_record_named_by_task_number_counted_once():
	"""A record whose tokens came from the statistics under the task number (``agent_id`` = ``t7``) is the transcript's own run."""
	rows = _rows([{"time": TS, "agent": "t7-job-20261214", "tokens": 1000, "model": "opus", "kind": "?", "from_stats": True, "agent_id": "t7", "transcript": "agent-t7"}],
		[_stats("agent:T7 do the job:opus", 1100)])
	assert sum(r["weekly_tokens"] for r in rows) == 1100 and rows[0]["weekly_runs"] == 1, rows


def test_resumed_agent_recorded_twice_counted_once():
	"""Two records of one transcript (the agent was resumed) count once; another agent of the same task keeps its own row."""
	one, two = _stats("agent:T7 do the job:opus", 1500), _stats("agent:T7 review:sonnet", 400, "claude-sonnet-5-5")
	one["file"], two["file"] = "x/subagents/agent-a1.jsonl", "x/subagents/agent-a2.jsonl"
	led = [{"time": TS, "agent": "t7-job-20261214", "tokens": n, "model": "claude-opus-5-5", "kind": "?", "from_stats": True, "agent_id": "a1", "transcript": "agent-a1"} for n in (1000, 1500)]
	rows = _rows(led, [one, two])
	assert sum(r["weekly_tokens"] for r in rows) == 1900 and sum(r["weekly_runs"] for r in rows) == 2, rows
	assert {r["agent"]: r["weekly_tokens"] for r in rows}["t7-job-20261214"] == 1500, rows


def test_running_session_counts_in_the_windows_it_overlaps():
	"""A session started 30 h ago and still running counts in the 24 h window; one that ended 30 h ago only in the 7 d window."""
	def row(kind, start_ago, duration):
		"""Build a session stats row that started START_AGO seconds ago and lasted DURATION seconds."""
		return {"file": "%s.jsonl" % kind, "provider": "claude", "kind": "session", "model": "claude-opus-5-5", "fresh": 7000, "requests": 3,
			"start": time.strftime("%Y-%m-%dT%H:%M", time.gmtime(NOW - start_ago)), "duration_s": duration}
	live, old = row("live", 30 * 3600, 29 * 3600), row("old", 60 * 3600, 20 * 3600)
	with open(os.path.join(M.STATE_DIR, "session-stats.jsonl"), "w", encoding="utf-8") as f:
		f.write(json.dumps(live) + "\n" + json.dumps(old) + "\n")
	out = DM._collect_window_breakdowns([live, old])
	agent = out["by_agent"][0]
	assert agent["weekly_tokens"] == 14000 and agent["daily_tokens"] == 7000 and agent["daily_runs"] == 1, out["by_agent"]
	assert out["windows"]["daily"]["sessions"] == 1 and out["windows"]["weekly"]["sessions"] == 2, out["windows"]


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
