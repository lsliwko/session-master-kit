#!/usr/bin/env python3
"""Dashboard data correctness, Tasks panel: a fixture project with tasks in every state is read through `dashboard.py --json`
and `/api/v2`; ids, states, projects, categories, tokens, cost, ordering, the API entries and the task_progress rows are
asserted with exact values. T145 findings that are still wrong pin the CORRECT value and are listed as expected failures.
Usage: python3 test-kit-dash-data-tasks.py KIT_PROJECT_ROOT"""
import json
import os
import re
import sys

os.environ.setdefault("DASHFIX_PLUGINS", "task_progress")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
# after the import of the test helper, which starts a direct run with a clean environment
os.environ.setdefault("SESSION_MASTER_NO_TASK_LOOP", "1")	# a live loop would run the recurring entries these tests write for a moment
import dashfix as F  # noqa: E402

XFAIL = {}	# T145 #10 is fixed: its test is a regular check now


def _open(snap):
	"""Open tasks of SNAP by id."""
	return {t["id"]: t for t in snap["tasks_detail"]}


def test_open_task_ids_and_order():
	"""Open tasks: T1 T2 T7 (active) first, then the held ones T3 (paused) and T4 (pre-release); done ones are not open."""
	s = F.snapshot()
	assert [t["id"] for t in s["tasks_detail"]] == [1, 2, 7, 3, 4], [t["id"] for t in s["tasks_detail"]]
	assert s["open_tasks"] == ["T1 | Alpha open task", "T2 | Beta doing task", "T3 | Gamma paused task", "T4 | Delta prerelease task",
	                           "T7 | Eta open task with tokens"], s["open_tasks"]


def test_states():
	"""State per task: idle, in_progress (t-status doing), in_progress (agent linked with --task starts it), paused, prerelease."""
	t = _open(F.snapshot())
	got = {i: t[i]["state"] for i in t}
	assert got == {1: "idle", 2: "in_progress", 3: "paused", 4: "prerelease", 7: "in_progress"}, got
	assert t[3].get("paused") and t[4].get("paused") and not t[1].get("paused")


def test_projects_and_categories():
	"""Project field: default is the folder name, T2 carries its own; categories come from `--category`."""
	s = F.snapshot()
	t = _open(s)
	assert {i: t[i]["project"] for i in t} == {1: "fixproj", 2: "otherproj", 3: "fixproj", 4: "fixproj", 7: "fixproj"}
	assert t[2]["category"] == "board" and t[7]["category"] == "ui" and t[1]["category"] == ""
	assert s["project"] == "fixproj"


def test_titles_and_text():
	"""Title, text and Status of the cards come from the task blocks."""
	t = _open(F.snapshot())
	assert t[1]["title"] == "Alpha open task" and t[1]["task"] == "alpha text"
	assert t[2]["ledger_status"].startswith("doing: t2-beta-job")
	assert "doing: t2-beta-job" in t[2]["excerpt"]
	assert t[3]["ledger_status"].startswith("PAUSED")


def test_tokens_per_task():
	"""Task chips combine transcript totals with standalone charges and retain recorded seconds."""
	s = F.snapshot()
	t = _open(s)
	done = {d["id"]: d for d in s["recent_done_tasks"]}
	assert (t[2]["tokens_total"], t[2]["tokens_source"], t[2]["tokens_models"]) == (20000, "run", {"claude-opus-5-5": 20000})
	assert (t[7]["tokens_total"], t[7]["tokens_models"]) == (5000, {"claude-haiku-5-5": 2000, "claude-sonnet-5-5": 3000})
	assert (done[5]["tokens_total"], done[5]["tokens_models"]) == (10000, {"claude-sonnet-5-5": 10000})
	for i in (1, 3, 4):
		assert (t[i]["tokens_total"], t[i]["tokens_source"], t[i]["tokens_est_usd"]) == (0, "none", 0.0), t[i]["tokens_source"]
	assert done[6]["tokens_total"] == 0
	assert t[2]["tokens_agents"] == ["t2-beta-job"] and t[2]["tokens_seconds"] == 60 and done[5]["tokens_seconds"] == 120
	assert t[7]["tokens_seconds"] == 30


def test_cost_per_task():
	"""The per-task cost is priced from the tokens: more for opus than for haiku, zero without tokens."""
	s = F.snapshot()
	t = _open(s)
	assert t[2]["tokens_est_usd"] > t[7]["tokens_est_usd"] > 0, (t[2]["tokens_est_usd"], t[7]["tokens_est_usd"])
	assert t[1]["tokens_est_usd"] == 0.0


def test_completing_model_and_provider():
	"""The completing model is the sub-agent's model recorded with the tokens; the provider follows from it."""
	s = F.snapshot()
	t = _open(s)
	done = {d["id"]: d for d in s["recent_done_tasks"]}
	assert (t[2]["completed_model"], t[2]["completed_provider"], t[2]["completed_by"]) == ("claude-opus-5-5", "claude", "agent")
	assert done[5]["completed_model"] == "claude-sonnet-5-5" and done[5]["completed_by"] == "agent"
	assert done[6]["completed_by"] == "master" and done[6]["completed_model"] == ""


def test_recent_done():
	"""Recently completed: newest first, state done, 100 percent, result text kept."""
	s = F.snapshot()
	done = s["recent_done_tasks"]
	assert [d["id"] for d in done] == [6, 5], [d["id"] for d in done]
	assert all(d["state"] == "done" for d in done)
	assert done[1]["excerpt"] == "epsilon finished" and done[0]["excerpt"] == "zeta finished", [d["excerpt"] for d in done]
	assert {d["id"]: d["project"] for d in done} == {5: "fixproj", 6: "fixproj"}


def test_api_cards():
	"""/api/v2/panels/tasks: one entry per open task with its state and project, the done ones under recent_done, three tasks with tokens."""
	d = F.api("/panels/tasks")
	got = {r["id"]: (r["state"], r["project"]) for r in d["open"] + d["recent_done"]}
	assert got == {1: ("idle", "fixproj"), 2: ("in_progress", "otherproj"), 3: ("paused", "fixproj"), 4: ("prerelease", "fixproj"),
	               7: ("in_progress", "fixproj"), 5: ("done", "fixproj"), 6: ("done", "fixproj")}, got
	assert len(d["recent_done"]) == 2 and len(d["open"]) == 5
	assert sorted(r["id"] for r in d["open"] + d["recent_done"] if r["tokens_total"]) == [2, 5, 7]


def test_api_task_loop_status_and_hints():
	"""The dashboard displays no limit, a positive cap and the claimed path holding a task back."""
	assert F.snapshot()["task_loop"]["label"] == "no limit"
	config = os.path.join(F.KIT, "session-master-config.json")
	claims = os.path.join(F.STATE, "file-locks.json")
	ledger = F.ENV["MASTER_LEDGER_FILE"]
	with open(ledger, encoding="utf-8") as f:
		events = [json.loads(line) for line in f]
	next(e["put"]["T1/body"] for e in events if "T1/body" in e["put"])["text"] += "\nFiles: shared.py"
	tasks = "".join(json.dumps(e) + "\n" for e in events)
	for limit, label in ((0, "no limit"), (2, "2")):
		with F.changed_files({config: json.dumps(dict(F.CONFIG, task_loop={"max_parallel": limit, "require_quota": False})),
		                      claims: json.dumps({"shared.py": {"owner": "test-owner", "pid": os.getpid()}}), ledger: tasks}):
			status = F.api("/panels/tasks", fresh=True)["task_loop"]
			assert (status["max_parallel"], status["label"]) == (limit, label), status
			assert "Waiting: T1 — file conflict on shared.py held by test-owner" in status["hints"], status
	assert "recurring" not in F.api("/panels/tasks", fresh=True)["task_loop"]
	with F.changed_files({config: json.dumps(dict(F.CONFIG, task_loop={"recurring": [{"preset": "kit-enhancements"}, {"id": "off", "text": "t", "enabled": False}]}))}):
		rows = {r["id"]: r for r in F.api("/panels/tasks", fresh=True)["task_loop"]["recurring"]}
		assert (rows["kit-enhancements"]["state"], rows["kit-enhancements"]["task"], rows["off"]["state"]) == ("on", None, "off"), rows
		assert rows["kit-enhancements"]["next_text"] == "now" and rows["off"]["next_text"] == "", rows
		with open(os.path.join(F.STATE, "master.json"), encoding="utf-8") as f:
			fence = json.load(f)["fence_token"]
		recurring = os.path.join(F.STATE, "recurring-nudges.json")
		failure = json.dumps({"entries": {"kit-enhancements": {"last_attempt": 100, "attempt_fence": fence,
		                         "error": "BLOCKED (master lock)", "error_category": "master_lock", "failure_count": 2, "next_retry": 220}}})
		with F.changed_files({recurring: failure}):
			row = F.api("/panels/tasks", fresh=True)["task_loop"]["recurring"][0]
			assert (row["last"], row["last_attempt"], row["failure_count"], row["error_category"], row["next_retry"]) == (None, 100, 2, "master_lock", 220), row
			assert row["error"] == "BLOCKED (master lock)" and row["last_attempt_text"] and row["next_retry_text"] == "now", row
			assert open(recurring, encoding="utf-8").read() == failure
	with F.changed_files({config: json.dumps(dict(F.CONFIG, plugins={"disabled": ["task_progress"]}))}):
		status = F.api("/panels/tasks", fresh=True)["task_loop"]
		assert status["label"] == "no limit" and status["reason"] == "task loop disabled" and not status["hints"], status


def test_api_titles_states_and_projects():
	"""The API entries carry `title`, the state of every kind and the project list names both projects (task and question projects)."""
	d = F.api("/panels/tasks")
	titles = {r["id"]: r["title"] for r in d["open"]}
	for i, title in ((1, "Alpha open task"), (2, "Beta doing task"), (3, "Gamma paused task"), (7, "Eta open task with tokens")):
		assert titles[i] == title, i
	assert {r["state"] for r in d["open"] + d["recent_done"]} == {"idle", "in_progress", "paused", "prerelease", "done"}
	assert d["projects"] == ["fixproj", "otherproj"], d["projects"]


def test_t_list_matches_dashboard():
	"""`t-list` shows exactly the open tasks of the dashboard."""
	rc, out = F.cli("t-list", "--flat")
	ids = sorted(int(m) for m in re.findall(r"^T(\d+) ", out, flags=re.M))
	assert ids == [1, 2, 3, 4, 7], (ids, out[:300])


def test_zz_t145_10_prerelease_clears_task_progress_row():
	"""T145 #10: a task that got `t-prerelease` or `t-done` has no in_progress row left in the ledger."""
	F.cli("t-add", "--title", "Row check", "x", check=True)
	rc, out = F.cli("t-list")
	tid = max(int(m) for m in re.findall(r"^T(\d+) ", out, flags=re.M))
	F.cli("t-est", tid, "--state", "in_progress", check=True)
	F.cli("t-prerelease", tid, "waits", check=True)
	row = lf.values(F.ENV["MASTER_LEDGER_FILE"])[f"T{tid}/progress"]
	assert row["state"] == "done", row


def test_zz_t145_11_state_agrees_with_t_list():
	"""T145 #11: after `t-est --state in_progress` the dashboard state and the status text of t-list agree (not [open])."""
	F.cli("t-add", "--title", "State check", "x", check=True)
	rc, out = F.cli("t-list")
	tid = max(int(m) for m in re.findall(r"^T(\d+) ", out, flags=re.M))
	F.cli("t-est", tid, "--state", "in_progress", check=True)
	state = _open(F.fresh_snapshot())[tid]["state"]
	line = [l for l in F.cli("t-list")[1].splitlines() if l.startswith("T%d " % tid)][0]
	assert state == "in_progress" and not line.startswith("T%d [open" % tid), (state, line)


def test_zz_t145_2_agent_tokens_found_by_job_prefix():
	"""T145 #2: `agent-done t<id>-job` finds the tokens of the stats row "agent:T<id> ..." by the job's task prefix and the dashboard shows them for task <id>."""
	F.cli("t-add", "--title", "Prefix check", "x", check=True)
	rc, out = F.cli("t-list")
	tid = max(int(m) for m in re.findall(r"^T(\d+) ", out, flags=re.M))
	row = F.session_row("agent-pfx", "agent:T%d prefix check:sonnet" % tid, "claude-sonnet-5-5", -120, 4000, 4000, agent_id="pfx")
	with F.changed_files({os.path.join(F.STATE, "session-stats.jsonl"): F.jsonl_text(F.stats_rows() + [row])}):
		F.cli("agent-done", "t%d-prefix-job-20261214" % tid, "--task", tid, "--kind", "code", check=True)
		t = _open(F.fresh_snapshot())[tid]
	assert t["tokens_total"] == 4000, (t["tokens_total"], t["tokens_source"])


if __name__ == "__main__":
	sys.exit(F.run_tests(globals(), XFAIL))
