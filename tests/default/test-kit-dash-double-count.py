#!/usr/bin/env python3
"""Offline test: a run present in both the token ledger and the session-stats agent rows is counted once."""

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
TMP = tempfile.mkdtemp(prefix="smk-dashdc-")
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
	_runs(ledger)
	_write(os.path.join(M.STATE_DIR, "session-stats.jsonl"), stats)
	return DM._collect_window_breakdowns(stats)["by_agent"]


def _runs(rows):
	"""Begin a fresh project ledger for each reporting scenario."""
	tkit.write(M.ledger_path(), "")
	tkit.drop_ledger_database(state=M.STATE_DIR)	# accept the emptied file
	lf.add_runs(M.ledger_path(), rows)


def _write(path, rows):
	"""Write synthetic JSONL state."""
	if path == M.ledger_path() and rows:
		lf.append(path, *rows)
		return
	with open(path, "w", encoding="utf-8") as f:
		f.writelines(json.dumps(row) + "\n" for row in rows)
	if path == M.ledger_path():
		tkit.drop_ledger_database(state=M.STATE_DIR)	# accept the emptied file


def _stats(kind, fresh, model="claude-opus-5-5"):
	"""Build one agent stats row of KIND with FRESH tokens."""
	return {"file": "agent-%s.jsonl" % kind.replace(" ", ""), "provider": "claude", "kind": kind, "model": model, "start": START, "duration_s": 300, "fresh": fresh}


def test_same_job_counted_once():
	"""A ledger row and a stats row with the same job id are one run: stats tokens, ledger name."""
	rows = _rows([{"time": TS, "agent": "t7-job-20261214", "tokens": 1000, "model": "opus", "kind": "?"}], [_stats("agent:T7 do the job:opus", 1100)])
	assert sum(r["weekly_tokens"] for r in rows) == 1100, rows
	assert [r["agent"] for r in rows] == ["t7-job-20261214"] and rows[0]["weekly_runs"] == 1, rows


def test_same_run_by_model_family_counted_once():
	"""The legacy Claude model alias and the full model ID match."""
	rows = _rows([{"time": TS, "agent": "art-x", "tokens": 5000, "model": "opus", "kind": "art"}], [_stats("agent:Paint things:opus", 5200)])
	assert sum(r["weekly_tokens"] for r in rows) == 5200 and rows[0]["agent"] == "art-x", rows


def test_distinct_agents_both_counted():
	"""Different task IDs and different models keep concurrent jobs distinct."""
	rows = _rows([{"time": TS, "agent": "t7-job-20261214", "tokens": 1000, "model": "opus", "kind": "?"},
		{"time": TS, "agent": "lone", "tokens": 100, "model": "sonnet", "kind": "?"}],
		[_stats("agent:T8 other job:opus", 1100), _stats("agent:Big one:haiku", 90000, "claude-haiku-5-5")])
	assert sum(r["weekly_tokens"] for r in rows) == 1000 + 100 + 1100 + 90000, rows
	assert sum(r["weekly_runs"] for r in rows) == 4, rows


def test_record_named_by_task_number_counted_once():
	"""A record whose tokens came from the statistics under the task number (``agent_id`` = ``t7``) is the transcript's own run."""
	rows = _rows([{"time": TS, "agent": "t7-job-20261214", "tokens": 1000, "model": "opus", "kind": "?", "from_stats": True, "agent_id": "t7", "transcript": "agent-t7"}],
		[_stats("agent:T7 do the job:opus", 1100)])
	assert sum(r["weekly_tokens"] for r in rows) == 1100 and rows[0]["weekly_runs"] == 1, rows


def test_task_alias_of_an_exact_record_counts_once():
	"""Legacy task-number aliases can duplicate a transcript already recorded by its host ID."""
	stats = [dict(_stats("agent:T7 build:opus", 1500), agent_id="worker")]
	ledger = [dict(time=TS, agent=name, tokens=1500, model="opus", from_stats=True, agent_id=aid)
	          for name, aid in (("t7-build", "worker"), ("another-job", "t7"))]
	rows = _rows(ledger, stats)
	assert [(r["agent"], r["weekly_tokens"]) for r in rows] == [("t7-build", 1500)], rows


def test_resumed_agent_recorded_twice_counted_once():
	"""Two records of one transcript (the agent was resumed) count once; another agent of the same task keeps its own row."""
	one, two = _stats("agent:T7 do the job:opus", 1500), _stats("agent:T7 review:sonnet", 400, "claude-sonnet-5-5")
	one["file"], two["file"] = "x/subagents/agent-a1.jsonl", "x/subagents/agent-a2.jsonl"
	led = [{"time": TS, "agent": "t7-job-20261214", "tokens": n, "model": "claude-opus-5-5", "kind": "?", "from_stats": True, "agent_id": "a1", "transcript": "agent-a1"} for n in (1000, 1500)]
	rows = _rows(led, [one, two])
	assert sum(r["weekly_tokens"] for r in rows) == 1900 and sum(r["weekly_runs"] for r in rows) == 2, rows
	assert {r["agent"]: r["weekly_tokens"] for r in rows}["t7-job-20261214"] == 1500, rows


def _codex(sid, fresh, start_ago=900, duration=300):
	"""Build a foreground Codex session row, as stored by session-stats."""
	return {"file": "sessions/%s.jsonl" % sid, "session": sid, "kind": "session", "provider": "gpt",
		"model": "gpt-6.3-astra", "start": time.strftime("%Y-%m-%dT%H:%M", time.gmtime(NOW - start_ago)),
		"duration_s": duration, "fresh": fresh, "total_in": fresh}


def test_codex_cli_count_reconciled_across_dashboard():
	"""Use session fresh tokens for a linked job and keep a job without a transcript."""
	main = _codex("main", 8000, start_ago=3000)
	old = _codex("old", 5000, start_ago=172800)
	job = _codex("worker", 30000)
	ledger = [
		{"time": TS, "agent": "compile-job", "provider": "codex", "model": "gpt-6.3-astra-2026-12-01",
		 "kind": "code", "tokens": 100000, "seconds": 300, "tasks": [7]},
		{"time": TS, "agent": "offline-job", "provider": "gpt", "model": "gpt-6.2-sol",
		 "kind": "?", "tokens": 12000, "seconds": 300, "tasks": [8]},
	]
	stats = [main, old, job]
	_runs(ledger)
	_write(os.path.join(M.STATE_DIR, "session-stats.jsonl"), stats)
	_write(M.ledger_path(), [
		{"ts": TS, "kind": "t", "id": tid, "event": "add", "title": "Build", "category": "code"}
		for tid in (7, 8)
	] + [
		{"ts": TS, "kind": "t", "id": r["tasks"][0], "event": "tokens", "agent": r["agent"],
		 "model": r["model"], "tokens": r["tokens"]} for r in ledger
	])
	try:
		out = DM._collect_window_breakdowns(stats)
		dashboard = _load("dashdc_dashboard", "session-master-kit/dashboard.py")
		tasks = dashboard._collect_task_usage_by_id(stats)
		windows = tuple(out["windows"][w]["fresh"] for w in ("daily", "weekly"))
		groups, agents = [
			tuple(sum(r[w + "_tokens"] for r in out[key]) for w in ("daily", "weekly"))
			for key in ("by_task_group", "by_agent")
		]
		task_tokens = tuple(tasks[n]["tokens_total"] for n in (7, 8))
		print(f"synthetic fresh tokens daily/weekly: usage {windows}, groups {groups}, agents {agents}; tasks {task_tokens}")
		assert windows == groups == agents == (50000, 55000)
		assert task_tokens == (30000, 12000)
		assert out["by_agent_over_window"] == {"daily": 0, "weekly": 0}
		named = {r["agent"]: (r["daily_tokens"], r["daily_runs"]) for r in out["by_agent"]}
		assert named["compile-job"] == (30000, 1) and named["offline-job"] == (12000, 1), named
		stats_path = os.path.join(M.STATE_DIR, "session-stats.jsonl")
		_write(stats_path, [main, old])
		live = dashboard.live_snapshot()
		assert {r["id"]: r["tokens_total"] for r in live["tasks_detail"]} == {7: 100000, 8: 12000}
		_write(stats_path, stats)
		snapshot = dashboard.collect_snapshot(live)
		refreshed_tasks = {r["id"]: r["tokens_total"] for r in snapshot["tasks_detail"]}
		assert snapshot["usage_windows"]["daily"]["fresh"] == 50000 and refreshed_tasks == {7: 30000, 8: 12000}, refreshed_tasks
	finally:
		_write(M.ledger_path(), [])


def test_exact_identity_has_priority_and_cannot_be_stolen():
	"""Reserve the exact session and path matches before matching overlapping jobs."""
	one, two, three = _codex("one", 3000), _codex("two", 4000), _codex("three", 5000)
	base = {"time": TS, "model": "gpt-6.3-astra", "provider": "gpt", "tokens": 1000, "seconds": 300}
	rows = _rows([
		{**base, "agent": "by-time"},
		{**base, "agent": "by-id", "session_id": "one"},
		{**base, "agent": "by-path", "transcript": os.path.join(TMP, two["file"])},
		{**base, "agent": "different-job", "session_id": "one"},
		{**base, "agent": "missing", "session_id": "absent"},
		{**base, "agent": "by-id", "session_id": "one", "run_id": "follow-up"},
	], [one, two, three])
	assert {r["agent"]: (r["weekly_tokens"], r["weekly_runs"]) for r in rows} == {
		"by-id": (3000, 1), "by-path": (4000, 1), "by-time": (5000, 1),
		"different-job": (1000, 1), "missing": (1000, 1),
	}, rows


def test_time_and_provider_limit_fallback():
	"""A close token count does not pair rows from another provider or another run."""
	stats = [_codex("early", 1100, start_ago=3600), {**_codex("foreign", 1100), "provider": "other"}]
	rows = _rows([{"time": TS, "agent": "offline-job", "model": "gpt-6.3-astra", "tokens": 1000, "seconds": 300}], stats)
	assert sum(r["weekly_tokens"] for r in rows) == 3200, rows
	assert sum(r["weekly_runs"] for r in rows) == 3, rows


def test_missing_foreground_session_cannot_claim_an_unrelated_rollout():
	"""A known but missing session and a shorter nested run both preclude a time-only match."""
	path = os.path.join(M.STATE, "agent-runs.jsonl")
	_write(path, [dict(job="t7-build", provider="gpt", session="missing")])
	ledger = [dict(time=TS, agent="t7-build", provider="gpt", model="gpt-6.3-astra", tokens=1000, seconds=300)]
	try:
		assert sum(r["weekly_tokens"] for r in _rows(ledger, [_codex("other", 25)])) == 1025
	finally:
		_write(path, [])
	assert sum(r["weekly_tokens"] for r in _rows(ledger, [_codex("child", 25, start_ago=750, duration=10)])) == 1025


def test_exact_match_uses_transcript_window_and_splits_task_tokens():
	"""A late ledger entry follows its transcript's window and retains its task split."""
	sid = "12345678-1234-1234-1234-123456789abc"
	stats = [_codex("rollout-2026-12-01T01-00-00-" + sid, 5001, start_ago=172800)]
	ledger = [{"time": TS, "agent": "split-job", "session_id": sid, "tokens": 20000, "tasks": [7, 8]}]
	_runs(ledger)
	events = [
		{"ts": TS, "kind": "t", "id": tid, "event": "add", "title": "Build", "category": category}
		for tid, category in ((7, "code"), (8, "test"))
	] + [
		{"ts": TS, "kind": "t", "id": tid, "event": "tokens", "agent": "split-job", "tokens": 10000}
		for tid in (7, 8)
	]
	_write(M.ledger_path(), events)
	try:
		out = DM._collect_window_breakdowns(stats)
		groups = {r["group"]: (r["daily_tokens"], r["weekly_tokens"]) for r in out["by_task_group"]}
		assert groups == {"code": (0, 2501), "test": (0, 2500)}, groups
		assert [(r["agent"], r["daily_tokens"], r["weekly_tokens"]) for r in out["by_agent"]] == [("split-job", 0, 5001)]
		assert out["windows"]["daily"]["fresh"] == 0 and out["windows"]["weekly"]["fresh"] == 5001
	finally:
		_write(M.ledger_path(), [])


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


def test_unnamed_charge_does_not_duplicate_a_description_match():
	"""A task event lacking an agent name and an equal transcript charge share a single credit."""
	_runs([])
	_write(M.ledger_path(), [dict(ts=TS, kind="t", event="add", id=7, category="code"),
	                         dict(ts=TS, kind="t", event="tokens", id=7, tokens=123)])
	try:
		report = DM._collect_window_breakdowns([_stats("agent:T7 build", 123)])
		assert sum(g["daily_tokens"] for g in report["by_task_group"]) == report["windows"]["daily"]["fresh"] == 123
	finally:
		_write(M.ledger_path(), [])


def test_registry_prefix_description_and_master():
	"""Direct host links beat descriptions. Embedded references and a parent's session ID cannot claim an agent."""
	registry = [dict(kind="agent", agent="t8-worker", agent_id="child", tasks=[7]),
	            dict(kind="agent", agent="t8-other", agent_id="other", project_id="elsewhere", tasks=[7])]
	events = [dict(ts=TS, kind="t", event="add", id=n, category=c) for n, c in ((7, "code"), (8, "ui"), (9, "master"))]
	stats = [dict(_stats("session", 500), session="main"), dict(_stats("agent:T8 ignored", 101), file="main/subagents/agent-child.jsonl", session="main"),
	         dict(_stats("agent:T8 design", 202), agent_id="other"), dict(_stats("agent:see T7", 33), session="main")]
	_runs([dict(time=TS, agent="t7-extra", tokens=55)])
	_write(M.ledger_path(), events)
	try:
		with patch.object(M, "read_procs", return_value=registry):
			report = DM._collect_window_breakdowns(stats)
		assert "master" in M.T_CATEGORIES
		groups = {g["group"]: g["daily_tokens"] for g in report["by_task_group"]}
		assert groups == {"code": 156, "ui": 202, "master": 500, "unattributed": 33}, groups
		assert sum(groups.values()) == report["windows"]["daily"]["fresh"]
	finally:
		_write(M.ledger_path(), [])


def test_foreground_history_without_task_charges():
	"""Repeated history entries name one rollout. A simultaneous master and an unlinked session stay separate."""
	path = os.path.join(M.STATE, "codex-runs.jsonl")
	_write(path, [dict(job="t7-build", session="worker")] * 2)
	_runs([dict(time=TS, agent="t7-build", provider="gpt", model="gpt-6.3-astra", seconds=300, tasks=[7])])
	_write(M.ledger_path(), [dict(ts=TS, kind="t", event="add", id=7, category="code")])
	try:
		with patch.object(M, "read_lock", return_value=dict(session_id="main")):
			report = DM._collect_window_breakdowns([_codex("main", 500), _codex("rollout-2026-12-01T01-00-00-worker", 321), _codex("unknown", 9)])
		groups = {g["group"]: g["weekly_tokens"] for g in report["by_task_group"]}
		assert groups == {"code": 321, "master": 500, "unattributed": 9}, groups
		assert report["windows"]["weekly"]["fresh"] == 830
	finally:
		_write(M.ledger_path(), [])
		_write(path, [])


def test_native_session_replaces_ledger_and_keeps_message_windows():
	"""A linked native session replaces the ledger estimate once. Only the unknown session is unattributed."""
	_runs([dict(time=TS, agent="worker", provider="opencode", tokens=999, tasks=[7])])
	_write(M.ledger_path(), [dict(ts=TS, kind="t", event="add", id=7, category="test"),
	                         dict(ts=TS, kind="t", event="tokens", id=7, agent="worker", tokens=999)])
	native = [("opencode", (i, NOW - ago, sid, TMP, "m", amount, 0, 0, 8, 0.1))
	          for i, (sid, ago, amount) in enumerate((("linked", 100, 50), ("linked", 120000, 60), ("unknown", 100, 5)))]
	try:
		with patch.object(M, "read_procs", return_value=[dict(kind="agent", agent="worker", agent_id="linked", tasks=[7])]):
			report = DM._collect_window_breakdowns(DM._native_runs(native, None))
		groups = {g["group"]: (g["daily_tokens"], g["weekly_tokens"], g["weekly_usd"]) for g in report["by_task_group"]}
		assert groups == {"test": (50, 110, 0.2), "unattributed": (5, 5, 0.1)}, groups
		for window, expected in (("daily", 55), ("weekly", 115)):
			assert report["windows"][window]["fresh"] == sum(r[window + "_tokens"] for r in report["by_agent"]) == expected
	finally:
		_write(M.ledger_path(), [])


def test_live_readonly_check_uses_candidate_dashboard():
	"""The live check must use the candidate even if the checked project has a dashboard installed."""
	data = _load("dashdc_integration_data", "tests/integration/check_dashboard_data.py")
	with tempfile.TemporaryDirectory(dir=TMP) as project:
		installed = os.path.join(project, "session-master-kit")
		os.makedirs(installed)
		with open(os.path.join(installed, "dashboard.py"), "w", encoding="utf-8") as f:
			f.write("# Installed dashboard\n")
		with patch.dict(sys.modules, {"itlib": SimpleNamespace(PROJECT=project, TMP=TMP)}), \
		     patch.object(data.subprocess, "run", return_value=SimpleNamespace(returncode=1, stderr=b"fixture")) as run:
			data.check_live_readonly()
		argv = run.call_args[0][0]
		kit = os.path.dirname(argv[2])
		assert os.path.basename(kit) == "kit" and os.path.dirname(os.path.dirname(kit)) == TMP, argv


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
