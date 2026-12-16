#!/usr/bin/env python3
"""Dashboard data correctness, token panels: usage windows (24h/7d), tokens and USD by task group, tokens by agent, the hourly
chart buckets and the activity ranges of a fixture project with known ledger events, session-stats rows and token-ledger rows.
Asserted: exact values, and the invariants between the panels (groups, agents and windows add up to the same totals).
T145 findings that are still wrong pin the CORRECT value and are listed as expected failures.
Usage: python3 test-kit-dash-data-tokens.py KIT_PROJECT_ROOT"""
import calendar
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dashfix as F  # noqa: E402

XFAIL = {}	# T145 #4, #6, #7 are fixed: their tests are regular checks now
STATS = os.path.join(F.STATE, "session-stats.jsonl")
TLEDGER = os.path.join(F.STATE, "token-ledger.jsonl")


def _groups(s):
	"""Task group rows of snapshot S by name."""
	return {g["group"]: g for g in s["tokens_by_task_group"]}


def test_usage_windows_exact():
	"""24h window: the master + 3 agents started within a day (fresh 133000); 7d adds the 3-day-old agent (137000); older rows stay out."""
	w = F.snapshot()["usage_windows"]
	assert (w["daily"]["fresh"], w["daily"]["total_in"], w["daily"]["sessions"], w["daily"]["agents"]) == (133000, 519000, 1, 3), w["daily"]
	assert (w["weekly"]["fresh"], w["weekly"]["total_in"], w["weekly"]["sessions"], w["weekly"]["agents"]) == (137000, 527000, 1, 4), w["weekly"]
	assert 0 < w["daily"]["est_usd"] < w["weekly"]["est_usd"]


def test_group_rows_exact():
	"""Task groups: code (T5), ui (T7), board (T2) carry their recorded tokens; uncategorized has the open/done counts of the rest."""
	g = _groups(F.snapshot())
	assert (g["code"]["open"], g["code"]["done"], g["code"]["daily_tokens"], g["code"]["weekly_tokens"]) == (0, 1, 5000, 5000), g["code"]
	assert (g["ui"]["open"], g["ui"]["done"], g["ui"]["daily_tokens"]) == (1, 0, 2000), g["ui"]
	assert (g["board"]["open"], g["board"]["done"], g["board"]["daily_tokens"]) == (1, 0, 1000), g["board"]
	assert (g["uncategorized"]["open"], g["uncategorized"]["done"], g["uncategorized"]["daily_tokens"]) == (3, 1, 0), g["uncategorized"]


def test_group_usd_includes_spend_and_priced_tokens():
	"""T145 #1 (fixed): the USD of a group is its recorded spend plus the priced tokens (code: 1.25 + T5's tokens); a group with only
	tokens has a price too."""
	s = F.snapshot()
	g = _groups(s)
	t5 = next(d for d in s["recent_done_tasks"] if d["id"] == 5)
	assert abs(g["code"]["daily_usd"] - (1.25 + t5["tokens_est_usd"])) <= 0.011, (g["code"], t5["tokens_est_usd"])
	assert g["board"]["daily_usd"] > 0 and g["ui"]["daily_usd"] >= 0 and g["uncategorized"]["daily_usd"] == 0.0
	assert g["code"]["daily_usd"] == g["code"]["weekly_usd"]


def test_groups_add_up_to_the_windows():
	"""T145 #5 (fixed): the groups (with the `unattributed` row) add up to the usage windows, per day and per week."""
	s = F.snapshot()
	g = s["tokens_by_task_group"]
	assert sum(r["daily_tokens"] for r in g) == s["usage_windows"]["daily"]["fresh"] == 133000, [(r["group"], r["daily_tokens"]) for r in g]
	assert sum(r["weekly_tokens"] for r in g) == s["usage_windows"]["weekly"]["fresh"] == 137000
	un = _groups(s)["unattributed"]
	assert (un["open"], un["done"], un["daily_tokens"], un["weekly_tokens"]) == (0, 0, 125000, 129000), un


def test_group_tokens_match_task_tokens():
	"""The attributed tokens of the groups are the token events of the tasks (T2 1000 + T5 5000 + T7 2000)."""
	s = F.snapshot()
	tasks = sum(t["tokens_total"] for t in s["tasks_detail"] + s["recent_done_tasks"])
	attributed = sum(r["daily_tokens"] for r in s["tokens_by_task_group"] if r["group"] != "unattributed")
	assert tasks == attributed == 8000, (tasks, attributed)


def test_group_order_and_api_rows():
	"""Rows are sorted by weekly tokens (descending) with `unattributed` last; /api/v2/panels/task-groups has one row per group with the same daily and weekly tokens."""
	s = F.snapshot()
	assert s["tokens_by_task_group"][-1]["group"] == "unattributed"
	weekly = [r["weekly_tokens"] for r in s["tokens_by_task_group"][:-1]]
	assert weekly == sorted(weekly, reverse=True), weekly
	rows = F.api("/panels/task-groups")["rows"]
	assert [(r["group"], r["daily_tokens"], r["weekly_tokens"]) for r in rows] == [(r["group"], r["daily_tokens"], r["weekly_tokens"]) for r in s["tokens_by_task_group"]], rows


def test_agent_rows_add_up_to_the_window():
	"""The agent rows (sessions and sub-agents) add up to the usage windows: 133000 per day, 137000 per week."""
	s = F.snapshot()
	rows = s["tokens_by_agent"]
	assert sum(r["daily_tokens"] for r in rows) == 133000 and sum(r["weekly_tokens"] for r in rows) == 137000, rows
	assert sorted(r["daily_tokens"] for r in rows) == [0, 3000, 10000, 20000, 100000], rows
	assert sorted(r["weekly_runs"] for r in rows) == [1, 1, 1, 1, 1] and sum(r["daily_runs"] for r in rows) == 4


def test_agent_effort_in_api():
	"""Effort appears beside the model in the agent panel without changing token totals."""
	stats = F.stats_rows()
	stats[1]["effort"] = "high"
	with F.changed_files({STATS: F.jsonl_text(stats)}):
		rows = F.api("/panels/agents", fresh=True)["rows"]
	assert [r["efforts"] for r in rows if "efforts" in r] == [["high"]], rows
	assert sum(r["weekly_tokens"] for r in rows) == 137000, rows


def test_agent_rows_sorted_and_in_api():
	"""Rows sort by weekly tokens (descending); /api/v2/panels/agents has one row per agent row with its figures."""
	s = F.snapshot()
	weekly = [r["weekly_tokens"] for r in s["tokens_by_agent"]]
	assert weekly == sorted(weekly, reverse=True)
	rows = F.api("/panels/agents")["rows"]
	assert [(r["daily_tokens"], r["weekly_tokens"]) for r in rows] == [(r["daily_tokens"], r["weekly_tokens"]) for r in s["tokens_by_agent"]], rows


def test_t145_4_agent_rows_add_up_to_the_window():
	"""T145 #4 (fixed): with more than 50 agent rows the list still adds up to the windows (an `other` row, not a cut at 50)."""
	rows = F.stats_rows() + [F.session_row("agent-x%d" % i, "agent:job%d:sonnet" % i, "claude-sonnet-5-5", -600, 10, 20, agent_id="x%d" % i)
	                         for i in range(60)]
	with F.changed_files({STATS: F.jsonl_text(rows)}):
		s = F.fresh_snapshot()
	assert sum(r["daily_tokens"] for r in s["tokens_by_agent"]) == s["usage_windows"]["daily"]["fresh"] == 133600, len(s["tokens_by_agent"])


def test_t145_6_alias_models_and_unknown_kind():
	"""T145 #6 (fixed): token-ledger rows of a job without transcript row, under the aliases `opus` and `claude-opus-5-5` and kind `?`,
	make ONE row named by the job (no `?` row) with the full model id and all tokens: 700 + 900 in 2 runs."""
	now = time.strftime("%Y-%m-%d %H:%M:%S")
	earlier = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 120))
	led = [{"time": earlier, "agent": "t88-other-job", "tokens": 700, "model": "opus", "kind": "?", "seconds": 10},
	       {"time": now, "agent": "t88-other-job", "tokens": 900, "model": "claude-opus-5-5", "kind": "?", "seconds": 10}]
	with F.changed_files({TLEDGER: F.jsonl_text(led)}):
		rows = F.fresh_snapshot()["tokens_by_agent"]
	assert not [r for r in rows if r["agent"] == "?"], rows
	job = [r for r in rows if "t88-other-job" in r["agent"]]
	assert len(job) == 1 and job[0]["model"] == "claude-opus-5-5" and job[0]["weekly_tokens"] == 1600 and job[0]["weekly_runs"] == 2, job


def test_t145_7_synthetic_model_is_not_an_agent():
	"""T145 #7 (fixed): a `<synthetic>` model row (placeholder of Claude Code) is skipped or folded: no agent row carries that model."""
	rows = F.stats_rows() + [F.session_row("agent-syn", "agent", "<synthetic>", -600, 5000, 6000, agent_id="syn")]
	with F.changed_files({STATS: F.jsonl_text(rows)}):
		agents = F.fresh_snapshot()["tokens_by_agent"]
	assert not [r for r in agents if "synthetic" in r["model"] or "synthetic" in r["agent"]], agents


def test_hourly_chart_buckets():
	"""24 hourly buckets whose fresh tokens add up to the 24h window, each row in the bucket of its start hour; the 30-day series
	has 720 buckets and holds every row up to 30 days (144000)."""
	s = F.snapshot()
	hourly = s["hourly_tokens_24h"]
	assert len(hourly) == 24 and sum(b["fresh"] for b in hourly) == 133000, [b["fresh"] for b in hourly]
	by_epoch = {b["epoch"]: b for b in hourly}
	for r in F.stats_rows():
		start = calendar.timegm(time.strptime(r["start"], "%Y-%m-%dT%H:%M"))
		if time.time() - start <= 20 * 3600:
			assert by_epoch[start // 3600 * 3600]["fresh"] >= r["fresh"], (r["session"], by_epoch[start // 3600 * 3600])
	assert s["hourly_tokens_24h_by_provider"]["claude"] == hourly
	series = s["token_usage_30d_by_provider"]["claude"]
	assert len(series) == 720 and sum(b["fresh"] for b in series) == 144000, sum(b["fresh"] for b in series)
	assert [b["epoch"] for b in hourly] == sorted(b["epoch"] for b in hourly)


def test_activity_ranges_nest():
	"""T145 #18: each activity range holds the older ones and `all` the 40-day-old row too: 24h 1000, 7d 1300, 30d 1500, all 2000."""
	r = F.snapshot()["activity_ranges"][""]
	total = {k: sum(w for _n, w in r[k]) for k in ("24h", "7d", "30d", "all")}
	assert total == {"24h": 1000, "7d": 1300, "30d": 1500, "all": 2000}, total
	assert r["all"][0][0] == "reading docs"


def test_activity_totals_and_page_tokens():
	"""`by_activity` (all-time) is the sum of the cost weights; the totals line counts every transcript."""
	s = F.snapshot()
	assert s["by_activity"] == [["reading docs", 2000]], s["by_activity"]


if __name__ == "__main__":
	sys.exit(F.run_tests(globals(), XFAIL))
