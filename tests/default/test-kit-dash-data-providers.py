#!/usr/bin/env python3
"""Dashboard data correctness, Providers and Context panels: a fixture project with known session-stats rows, a weekly token budget,
a stored model limit and a RUNNING sub-agent is read through `dashboard.py --json` and `/api/v2`. Asserted with exact values: the
provider catalog (models, tiers, enabled/master flags), usage (24h, 7d tokens and USD) and its agreement with the usage windows,
the allowance states of the budget (ok, low, exhausted), the self-test, the Context gauge limits (default, rule override, tuning off)
and the sub-agent gauges. T145 findings that are still wrong pin the CORRECT value and are listed as expected failures.
Usage: python3 test-kit-dash-data-providers.py KIT_PROJECT_ROOT"""
import json
import os
import re
import sys
import time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dashfix as F  # noqa: E402

XFAIL = {}
CFG = os.path.join(F.KIT, "session-master-config.json")
EXPECTED_PROVIDERS = ["claude", "ollama", "gemini", "opencode", "copilot", "gpt", "cursor", "windsurf", "cline", "aider", "kiro", "kimi"]


def _row(snap, pid="claude"):
	"""Catalog row of provider PID."""
	return next(r for r in snap["general_settings"]["providers_catalog"] if r["id"] == pid)


def _with_budget(budget):
	"""Context manager: the fixture config with a weekly Claude token BUDGET (None = no budget)."""
	cfg = dict(F.CONFIG)
	if budget is None:
		cfg.pop("provider_quotas")
	else:
		cfg["provider_quotas"] = {"budgets": {"claude": {"weekly_token_budget": budget}}}
	return F.changed_files({CFG: json.dumps(cfg)})


def test_catalog_providers_and_flags():
	"""All twelve providers are listed (the master first); only Claude is enabled and the master; the settings follow the master provider."""
	s = F.snapshot()
	gs = s["general_settings"]
	assert sorted(r["id"] for r in gs["providers_catalog"]) == sorted(EXPECTED_PROVIDERS), [r["id"] for r in gs["providers_catalog"]]
	assert gs["providers_catalog"][0]["id"] == "claude"	# the master provider comes first
	assert gs["master_provider"] == "claude" and gs["enabled_providers"] == ["claude"] and gs["follow_master_only"] is True
	assert [r["id"] for r in gs["providers_catalog"] if r["is_master"]] == ["claude"]
	assert [r["id"] for r in gs["providers_catalog"] if r["enabled"]] == ["claude"]
	assert s["master"]["provider"] == "claude" and s["master"]["name"] == "datafix" and s["master"]["alive"] is True
	assert _row(s, "kimi")["label"] == "Kimi Code" and _row(s, "kimi")["model_tiers"]["mid"] == "default"


def test_claude_models_and_tiers():
	"""Claude lists its six known models (flagged as not live-verified) and the tier map opus/sonnet/haiku/fable."""
	r = _row(F.snapshot())
	assert r["models"] == ["claude-opus-5-6", "claude-opus-5-5", "claude-sonnet-5-6", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2"], r["models"]
	assert r["model_discovery"] == "known" and [d["name"] for d in r["models_detail"]] == r["models"]
	assert r["model_tiers"] == {"top": "opus", "mid": "sonnet", "light": "haiku", "deep": "fable"}, r["model_tiers"]


def test_claude_usage_numbers():
	"""Local usage of Claude: 24h = master 100000 + agents 20000 + 10000 + 3000; 7d adds the 3-day-old agent (4000); the 9-day row is out."""
	q = _row(F.snapshot())["quota"]
	assert (q["used_24h_tokens"], q["used_7d_tokens"]) == (133000, 137000), (q["used_24h_tokens"], q["used_7d_tokens"])
	assert q["used_7d_usd"] > q["used_24h_usd"] > 0
	assert q["thresholds"] == {"warn_below_pct": 20.0, "block_below_pct": 5.0, "skip_exhausted": True}


def test_claude_allowance_from_budget():
	"""A 10M weekly token budget leaves 98.6 % after 137000 tokens: status ok, source local-budget, window weekly."""
	q = _row(F.snapshot())["quota"]
	assert (q["remaining_pct"], q["status"], q["source"], q["window"]) == (98.6, "ok", "local-budget", "weekly"), q
	assert q["detail"] == "Budget (7d tokens: 137,000/10,000,000)", q["detail"]


def test_usage_windows_agree_with_provider_usage():
	"""T145 #8 (fixed): the provider's 24h/7d tokens and USD are the figures of the usage windows."""
	s = F.snapshot()
	q = _row(s)["quota"]
	w = s["usage_windows"]
	assert q["used_24h_tokens"] == w["daily"]["fresh"] == 133000 and q["used_7d_tokens"] == w["weekly"]["fresh"] == 137000, (q, w)
	assert round(q["used_24h_usd"], 2) == w["daily"]["est_usd"] and round(q["used_7d_usd"], 2) == w["weekly"]["est_usd"], (q, w)


def test_by_provider_totals():
	"""Per-provider session table and totals count every row (also older than 7 days): 7 transcripts, 145000 fresh tokens."""
	s = F.snapshot()
	rows = F.stats_rows()
	assert s["by_provider"]["claude"]["sessions"] == len(rows) == 7
	assert s["by_provider"]["claude"]["fresh"] == sum(r["fresh"] for r in rows) == 145000
	assert s["by_provider"]["claude"]["total_in"] == sum(r["total_in"] for r in rows)
	assert s["totals"]["transcripts"] == 7 and s["totals"]["total_in"] == sum(r["total_in"] for r in rows)
	assert s["totals"]["cache_read"] == sum(r["cache_read"] for r in rows)
	assert s["totals"]["cache_hit_pct"] == round(s["totals"]["cache_read"] * 100.0 / s["totals"]["total_in"], 1)
	assert round(s["by_provider"]["claude"]["est_usd"], 2) == s["totals"]["est_usd"]


def test_other_providers_have_no_usage():
	"""Providers without sessions show zero usage and no allowance, and are neither enabled nor master."""
	s = F.snapshot()
	for pid in EXPECTED_PROVIDERS[1:]:
		q = _row(s, pid)["quota"]
		assert (q["used_24h_tokens"], q["used_7d_tokens"], q["remaining_pct"]) == (0, 0, None), (pid, q)
		assert not _row(s, pid)["enabled"] and not _row(s, pid)["is_master"], pid


def test_api_provider_row():
	"""The Claude row of /api/v2/panels/providers: master, usage line, source, USD and model list; the other rows say `no limit set`."""
	rows = {r["id"]: r for r in F.api("/panels/providers")["providers"]}
	row = rows["claude"]
	assert row["is_master"] and row["quota_view"]["label"] == "1% used \u00b7 99% left", row["quota_view"]
	assert row["quota_view"]["details"] == ["Window: weekly", "7d: 137k ($2.65)", "local-budget"], row["quota_view"]
	assert "claude-opus-5-5" in row["models"]
	assert rows["gemini"]["quota_view"]["label"] == "no limit set", rows["gemini"]["quota_view"]


def test_api_provider_row_exhausted():
	"""An exhausted allowance shows the used percentage and the status `exhausted` in the API row."""
	with _with_budget(140000):
		row = next(r for r in F.api("/panels/providers", fresh=True)["providers"] if r["id"] == "claude")
	assert row["quota"]["status"] == "exhausted" and row["quota_view"]["label"].startswith("EXHAUSTED \u00b7 98% used"), row["quota_view"]


def test_api_kimi_quota_windows():
	"""The Kimi row displays the most restrictive plan limit and all cached allowance windows."""
	windows = [{"window": w, "remaining_pct": pct, "used_pct": 100 - pct, "detail": f"{w}: {pct}% left"}
	           for w, pct in (("5h", 80), ("weekly", 4), ("monthly", 60))]
	probe = dict(windows[1], source="kimi-code-usage", resets_at="", windows=windows)
	path = os.path.join(F.STATE, "kimi-quota-cache.json")
	with F.changed_files({path: json.dumps({"fetched_at": F.NOW, "reset_epochs": [], "probe": probe})}):
		row = next(r for r in F.api("/panels/providers", fresh=True)["providers"] if r["id"] == "kimi")
	assert row["quota"]["status"] == "exhausted", row
	view = row["quota_view"]
	assert view["left_pct"] == 4 and view["color"] == "danger" and view["show_details"], view
	assert view["details"] == [w["detail"] for w in windows] + ["kimi-code-usage"], view


# a gap is noted at its second bad reading: the first one is in the self-test state
EARLIER_GAP = json.dumps({"ts": 0, "bad": {"claude:allowance": time.time() - 3600}})


def test_self_test_ok_with_budget():
	"""With a budget the self-test finds models and allowance for Claude: status OK, no gaps."""
	r = F.fresh_snapshot({"MASTER_NO_SELF_TEST": ""})["provider_self_test"]
	assert [(p["id"], p["status"], p["gaps"]) for p in r["providers"]] == [("claude", "OK", [])], r


def test_self_test_gap_without_budget_and_api_line():
	"""Without a budget the allowance gap is reported (with a note id) and /api/v2/panels/notes carries the self-test result."""
	ledger = os.path.join(F.PROJ, "docs", "master-improvement-ledger.jsonl")
	with _with_budget(None), F.changed_files({os.path.join(F.STATE, "provider-self-test.json"): EARLIER_GAP, ledger: None}):
		env = {"MASTER_NO_SELF_TEST": ""}
		r = F.fresh_snapshot(env)["provider_self_test"]
		assert [(p["id"], p["status"], p["gaps"]) for p in r["providers"]] == [("claude", "GAP", ["allowance"])], r
		assert re.match(r"MI-\d+", r["providers"][0]["notes"]["allowance"]), r
		F.set_server_env(env)
		try:
			st = F.api("/panels/notes", fresh=True)["self_test"]
		finally:
			F.set_server_env(None)
		assert [(p["id"], p["status"]) for p in st["providers"]] == [("claude", "GAP")], st


def test_self_test_notes_in_the_folder_of_the_table():
	"""Another folder for tasks: the self-test writes its note there and the notes panel reads it from there."""
	old, new = (os.path.join(F.PROJ, "docs", *place, "master-improvement-ledger.jsonl") for place in ((), ("tasks",)))
	config = {k: v for k, v in F.CONFIG.items() if k != "provider_quotas"}	# no budget: one gap to note
	with F.changed_files({CFG: json.dumps(dict(config, folders={"tasks": "docs/tasks"})), old: None, new: None,
	                      os.path.join(F.STATE, "provider-self-test.json"): EARLIER_GAP}):
		notes = F.fresh_snapshot({"MASTER_NO_SELF_TEST": ""})["improvement_notes_detail"]
		assert os.path.isfile(new) and not os.path.exists(old)
		assert "allowance" in json.dumps(notes), notes


def test_context_limits_ignore_a_stored_model_limit():
	"""Context gauge: the default master limit of 150000 also with the tuning on and a limit stored for the model."""
	c = F.snapshot()["context"]
	assert (c["hard"], c["model"], c["provider"], c["last_tokens"]) == (150000, "claude-opus-5-5", "claude", 40000), c


def test_context_limits_agree_with_provider_catalog():
	"""T145 #9 (fixed): the provider catalog shows the same master limit as the Context gauge."""
	s = F.snapshot()
	assert _row(s)["master_context"] == s["context"]["hard"] == 150000, _row(s)


def test_context_limits_defaults_without_tuning():
	"""Tuning off: the same default applies and the catalog agrees."""
	cfg = dict(F.CONFIG, context_tuning={"enabled": False})
	with F.changed_files({CFG: json.dumps(cfg)}):
		s = F.fresh_snapshot()
	assert s["context"]["hard"] == _row(s)["master_context"] == 150000, s["context"]


def test_context_limits_rule_overrides():
	"""A dashboard rule (provider_rules.claude master_context / agent_context) wins over the default limits."""
	rules = {"provider_rules": {"claude": {"master_context": 250000, "agent_context": 100000}}}
	with F.changed_files({os.path.join(F.STATE, "general-settings.json"): json.dumps(rules)}):
		s = F.fresh_snapshot()
	assert s["context"]["hard"] == 250000, s["context"]
	assert _row(s)["master_context"] == 250000 and _row(s)["agent_context"] == 100000
	sub = s["context"]["subagents"][0]
	assert sub["cap"] == 100000 and sub["pct"] == 75, sub


def test_subagent_gauge():
	"""The RUNNING sub-agent: 75000 of the Claude default 150000 cap = 50 %, peak 80000, 12 requests, model from its transcript row."""
	subs = F.snapshot()["context"]["subagents"]
	assert [s["name"] for s in subs] == ["t9-running-job"], subs
	s = subs[0]
	assert (s["state"], s["provider"], s["model"], s["last_tokens"], s["peak_tokens"], s["cap"], s["pct"], s["requests"]) == (
		"RUNNING", "claude", "claude-sonnet-5-5", 75000, 80000, 150000, 50, 12), s
	assert s["start"] and s["duration_s"] == 600


def test_api_context_and_subagent_rows():
	"""/api/v2/panels/context lists the one sub-agent with its RUNNING state, model and usage (75000 of 150000)."""
	c = F.api("/panels/context")["context"]
	assert len(c["subagents"]) == 1
	sub = c["subagents"][0]
	assert (sub["name"], sub["state"], sub["model"], sub["last_tokens"], sub["cap"]) == ("t9-running-job", "RUNNING", "claude-sonnet-5-5", 75000, 150000), sub
	assert [t["id"] for t in sub["tasks"]] == [7] and sub["tasks"][0]["title"], sub	# the task it was registered for, with its title


def test_procs_registry_row():
	"""The registry row of the running agent: kind agent, owner, state RUNNING, what and status path; the page lists it."""
	s = F.snapshot()
	row, = s["procs"]
	assert row["run_id"] and row["worker_pid"] and row["source"] == "worker" and row["tasks"] == [7]
	assert [{k: row[k] for k in ("kind", "name", "owner", "state", "what", "status")}] == [{"kind": "agent", "name": "t9-running-job", "owner": "datafix", "state": "RUNNING", "what": "runs for the test",
	                       "status": "docs/agent-status/t9-running-job.md"}], s["procs"]
	assert F.api("/panels/processes")["rows"] == s["procs"]


def test_selected_agent_effort():
	"""The agent context and process views show the selected effort before a transcript records it."""
	path = os.path.join(F.STATE, "procs.json")
	with open(path, encoding="utf-8") as handle:
		entries = json.load(handle)
	entries[0]["brief_effort"] = "high"
	with F.changed_files({path: json.dumps(entries)}):
		snapshot = F.fresh_snapshot()
	assert snapshot["context"]["subagents"][0]["effort"] == "high"
	assert snapshot["procs"][0]["effort"] == "high"


def test_t145_3_running_agent_without_label_matches_its_transcript():
	"""T145 #3: a RUNNING agent whose transcript row has no job label (kind plain `agent`, new since its registration, no agent_id
	in the registry) still gets its figures from that transcript (assumption: the only unclaimed transcript started after the
	registration belongs to it)."""
	procs_path = os.path.join(F.STATE, "procs.json")
	entries = json.load(open(procs_path, encoding="utf-8"))
	entries.append({"kind": "agent", "agent": "t10-unlabelled-job", "pid": entries[0]["pid"], "lstart": entries[0]["lstart"], "worker_pid": entries[0]["worker_pid"], "worker_lstart": entries[0]["worker_lstart"], "owner": "datafix",
	                "what": "unlabelled", "status": "docs/agent-status/t9-running-job.md", "added": "2026-01-01 00:00:00"})
	rows = F.stats_rows() + [F.session_row("agent-unl", "agent", "claude-sonnet-5-5", -120, 2000, 5000, agent_id="unl", last_context=33000,
	                                       peak_context=34000, requests=7)]
	with F.changed_files({procs_path: json.dumps(entries), os.path.join(F.STATE, "session-stats.jsonl"): F.jsonl_text(rows)}):
		subs = {s["name"]: s for s in F.fresh_snapshot()["context"]["subagents"]}
	assert subs["t10-unlabelled-job"]["last_tokens"] == 33000 and subs["t10-unlabelled-job"]["requests"] == 7, subs


def test_subagent_work_folder_in_context_panel():
	"""T170: the sub-agent row shows its registry work_dir (path + size) and `Work folder: —` when the entry has none."""
	assert F.api("/panels/context")["context"]["subagents"][0]["work_dir"] == ""
	procs_path = os.path.join(F.STATE, "procs.json")
	entries = json.load(open(procs_path, encoding="utf-8"))
	wd = os.path.join(F.PROJ, "docs", "agent-status")
	entries[0]["work_dir"] = wd
	with F.changed_files({procs_path: json.dumps(entries)}):
		sub = F.fresh_snapshot()["context"]["subagents"][0]
		live = F.api("/panels/context", fresh=True)["context"]["subagents"][0]
		full = F.api("/panels?ids=context,providers", fresh=True)["panels"]["context"]["data"]
		api_sub = full["context"]["subagents"][0]
	# A cold live request returns the path without scanning the work folder.
	assert live["work_dir"] == wd and live["work_dir_size"] == "", live
	assert sub["work_dir"] == wd and "files" in sub["work_dir_size"], sub
	assert api_sub["work_dir"] == wd and api_sub["work_dir_size"] == sub["work_dir_size"], api_sub


if __name__ == "__main__":
	sys.exit(F.run_tests(globals(), XFAIL))
