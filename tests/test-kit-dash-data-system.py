#!/usr/bin/env python3
"""Dashboard data correctness, Processes, SQLite and Guard savings panels: a fixture project with a known process registry, a SQLite
database with recorded query metrics and a guard-savings ledger is read through `dashboard.py --json` and `--once`. Exact
values for states, row counts, sizes, timings and RAG yield/reuse, and the invariants between the summary and the per-database rows.
T145 findings that are still wrong pin the CORRECT value and are listed as expected failures.
Usage: python3 test-kit-dash-data-system.py KIT_PROJECT_ROOT"""
import json
import os
import re
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dashfix as F  # noqa: E402

XFAIL = {}	# T145 #12, #13, #14 are fixed: their tests are regular checks now
PROCS = os.path.join(F.STATE, "procs.json")
METRICS = os.path.join(F.STATE, "sqlite-metrics.jsonl")
STATUS_DIR = os.path.join(F.PROJ, "docs", "agent-status")


def _agent(name, pid, status_file, added="2026-12-14 10:00:00"):
	"""A registry entry of an agent."""
	return {"kind": "agent", "agent": name, "pid": pid, "lstart": "x", "owner": "datafix", "what": "w " + name,
	        "status": "docs/agent-status/" + status_file, "added": added}


def _dead_pid():
	"""PID of a process that has exited."""
	p = subprocess.Popen([sys.executable, "-c", "pass"])
	p.wait()
	return p.pid


def _status_files(files):
	"""changed_files entries for status files NAME -> last text."""
	return {os.path.join(STATUS_DIR, n): t for n, t in files.items()}


def _procs_fixture():
	"""Registry text with: the RUNNING agent of the fixture, a DONE agent (final STATUS line), an ORPHANED agent (dead owner, no final
	STATUS line), a live process (sleep) and a finished process. Returns (text, sleeper)."""
	sleeper = subprocess.Popen(["sleep", "120"])
	F.cli("proc-add", "--from", "datafix", sleeper.pid, "sleeping helper", check=True)
	entries = json.load(open(PROCS, encoding="utf-8"))
	entries.append(_agent("t20-done-job", os.getpid(), "t20-done-job.md"))
	entries.append(_agent("t21-orphan-job", _dead_pid(), "t21-orphan-job.md"))
	entries.append({"pid": _dead_pid(), "lstart": "x", "owner": "datafix", "what": "finished helper", "cmd": "x", "added": "2026-12-14 10:00:00"})
	return entries, sleeper


def test_procs_states():
	"""Registry rows: the RUNNING agent, a DONE agent (final STATUS line), an ORPHANED agent, a live process and a finished one."""
	entries, sleeper = _procs_fixture()
	try:
		with F.changed_files(dict(_status_files({"t20-done-job.md": "- x\nSTATUS: DONE\n", "t21-orphan-job.md": "- x\n"}),
		                          **{PROCS: json.dumps(entries)})):
			s = F.fresh_snapshot()
			html = F.fresh_page()
	finally:
		sleeper.kill()
		sleeper.wait()
	got = {(p["kind"], p["name"]): p["state"] for p in s["procs"]}
	assert got[("agent", "t9-running-job")] == "RUNNING" and got[("agent", "t20-done-job")] == "DONE", got
	assert got[("agent", "t21-orphan-job")] == "ORPHANED", got
	procs = {p["name"]: p["state"] for p in s["procs"] if p["kind"] == "proc"}
	assert sorted(procs.values()) == ["DONE", "RUNNING"] and procs[str(sleeper.pid)] == "RUNNING", procs
	assert len(s["procs"]) == 5
	assert html.count("<tr class='data-row' data-state='RUNNING'>") == 2 and html.count("data-state='DONE'") == 2
	assert html.count("data-state='ORPHANED'") == 1


def test_procs_page_empty_text():
	"""An empty registry shows `No active processes or agents`."""
	with F.changed_files({PROCS: "[]"}):
		html = F.fresh_page()
	assert "No active processes or agents" in html


def test_t145_12_finished_agent_rows_are_capped():
	"""T145 #12 (fixed): 120 finished agents do not flood the list: at most 50 finished rows are shown, the RUNNING agent always is."""
	entries = json.load(open(PROCS, encoding="utf-8"))
	files = {}
	for i in range(120):
		entries.append(_agent("t3%03d-old-job" % i, os.getpid(), "old%03d.md" % i))
		files["old%03d.md" % i] = "STATUS: DONE\n"
	with F.changed_files(dict(_status_files(files), **{PROCS: json.dumps(entries)})):
		procs = F.fresh_snapshot()["procs"]
	assert [p["name"] for p in procs if p["state"] == "RUNNING"] == ["t9-running-job"]
	assert len([p for p in procs if p["state"] == "DONE"]) <= 50, len(procs)


def test_sqlite_database_facts():
	"""One database: size in pages, two tables with 7 + 3 rows, no indexes, rollback journal, status warn (one recorded query failed)."""
	sq = F.snapshot()["sqlite"]
	assert sq["db_count"] == 1 and [d["name"] for d in sq["dbs"]] == ["rag/code.sqlite"], sq["dbs"]
	d = sq["dbs"][0]
	assert (d["total_rows"], d["table_count"], d["index_count"], d["journal_mode"], d["status"]) == (10, 2, 0, "delete", "warn"), d
	assert sorted((t["name"], t["rows"]) for t in d["tables"]) == [("chunks", 3), ("files", 7)]
	assert d["size_bytes"] == d["page_size"] * d["page_count"] == d["total_bytes"] and d["wasted_bytes"] == 0
	assert (sq["total_rows"], sq["total_tables"], sq["total_bytes"]) == (10, 2, d["total_bytes"])


def test_sqlite_recorded_timings():
	"""Recorded queries of the database: 10, 30, 50 (failed), 20 ms -> avg 27.5, p95 50, min 10, max 50, last 20, 1 error."""
	sq = F.snapshot()["sqlite"]
	d = sq["dbs"][0]
	assert (d["query_count"], d["error_count"], d["avg_query_ms"], d["p95_query_ms"], d["min_query_ms"], d["max_query_ms"],
	        d["last_query_ms"], d["query_source"]) == (4, 1, 27.5, 50.0, 10.0, 50.0, 20.0, "recorded"), d
	assert (sq["total_queries"], sq["total_errors"], sq["avg_query_ms"], sq["p95_query_ms"], sq["max_query_ms"], sq["recorded_metric_rows"]) == (
		4, 1, 27.5, 50.0, 50.0, 4), sq
	assert [r["ms"] for r in d["recent_queries"]] == [20.0, 50.0, 30.0, 10.0]


def test_sqlite_probe_only_database():
	"""A database without recorded queries is shown with the read probe and no query figures."""
	other = os.path.join(F.STATE, "plain.db")
	import sqlite3
	con = sqlite3.connect(other)
	con.execute("create table t(x)")
	con.commit()
	con.close()
	try:
		s = F.fresh_snapshot()
		html = F.fresh_page()
	finally:
		os.remove(other)
	d = next(x for x in s["sqlite"]["dbs"] if x["name"] == "plain.db")
	assert (d["query_count"], d["avg_query_ms"], d["query_source"], d["total_rows"]) == (0, None, "probe", 0), d
	assert s["sqlite"]["db_count"] == 2 and "data-db='plain.db'" in html and "<span class='muted'>probe</span>" in html


def test_rag_reads():
	"""RAG yield: code-search 2 reads (1 with results, 1 empty), 2 rows, reuse 18 of 20 files = 90 %; the failed query is no read."""
	r = F.snapshot()["sqlite"]["rag_reads"]
	c = r["code-search"]
	assert (c["read_count"], c["matched_reads"], c["empty_reads"], c["result_rows"], c["checks"], c["reused"], c["changed"], c["removed"]) == (
		2, 1, 1, 2, 2, 18, 2, 0), c
	assert (c["reuse_pct"], c["yield_pct"], c["avg_command_ms"], c["p95_command_ms"]) == (90.0, 50.0, 20.0, 30.0), c
	m = r["doc-search via MCP"]
	assert (m["read_count"], m["matched_reads"], m["result_rows"], m["checks"], m["yield_pct"]) == (1, 1, 4, 0, 100.0), m
	assert "doc-search" not in r


def test_t145_15_mcp_without_index_info_shows_a_dash():
	"""T145 #15: MCP reads carry no index check, so the reuse is unknown (None) and the page shows a dash, never `None` or 0 %."""
	assert F.snapshot()["sqlite"]["rag_reads"]["doc-search via MCP"]["reuse_pct"] is None
	html = F.page()
	row = html[html.index("<tr><td>Docs RAG (MCP)</td><td>0</td>"):]
	assert "<td>—</td>" in row[:row.index("</tr>")] and "None" not in row[:row.index("</tr>")], row[:300]


def test_page_sqlite_rows_and_rag_tables():
	"""The page lists the database with its sort data, the error count and the RAG rows of the four indexes."""
	html = F.page()
	assert "data-db='rag/code.sqlite'" in html and "data-queries='4'" in html and "data-rows='10'" in html
	assert "Errors: <b>1</b>" in html and "Tables: <b>2</b>" in html
	assert re.search(r"<tr><td>Code RAG \(CLI\)</td><td>2</td><td>1</td><td>1</td><td>50\.0%</td><td>2</td>", html)
	assert re.search(r"<tr><td>Code RAG \(CLI\)</td><td>2</td><td>18</td><td>2</td><td>0</td><td>90\.0%</td>", html)
	assert "<tr><td>Docs RAG (CLI)</td><td>0</td>" in html and "<tr><td>Code RAG (MCP)</td><td>0</td>" in html


def test_t145_13_agent_copies_are_not_counted():
	"""T145 #13 (fixed): database copies of agent runs under agents/ are not part of the SQLite total."""
	copy = os.path.join(F.STATE, "agents", "t1", "rag", "code.sqlite")
	os.makedirs(os.path.dirname(copy))
	shutil.copy(os.path.join(F.STATE, "rag", "code.sqlite"), copy)
	try:
		sq = F.fresh_snapshot()["sqlite"]
	finally:
		shutil.rmtree(os.path.join(F.STATE, "agents"))
	assert sq["db_count"] == 1 and [d["name"] for d in sq["dbs"]] == ["rag/code.sqlite"], [d["name"] for d in sq["dbs"]]


def test_t145_14_summary_timing_matches_database_rows():
	"""T145 #14 (fixed): the summary timings come from the same rows as the database rows: metric rows of a database that no longer exists
	do not set the maximum (summary max = largest per-database max)."""
	rows = [json.loads(l) for l in open(METRICS, encoding="utf-8")] + [{"ts": F.NOW - 5, "db": "rag/gone.sqlite", "tool": "code-search", "op": "index",
	                                                                    "ms": 900.0, "ok": True}]
	with F.changed_files({METRICS: F.jsonl_text(rows)}):
		sq = F.fresh_snapshot()["sqlite"]
	assert sq["max_query_ms"] == max(d["max_query_ms"] for d in sq["dbs"] if d["max_query_ms"] is not None), (sq["max_query_ms"], len(sq["dbs"]))
	assert sq["total_queries"] == sum(d["query_count"] for d in sq["dbs"]), sq["total_queries"]


def test_guard_savings_totals():
	"""T145 #17: advisories count once per event id (reread 2, tip 1, context 1); verified savings stay 0; the potential adds up
	(1700 tokens, $0.017) and the page names it `Potential` next to `Verified savings 0`."""
	rows = [{"guard": "reread", "event_id": "e1", "tokens_saved": 0, "potential_tokens": 1000, "potential_usd": 0.01},
	        {"guard": "reread", "event_id": "e1", "tokens_saved": 0, "potential_tokens": 1000, "potential_usd": 0.01},
	        {"guard": "reread", "event_id": "e2", "tokens_saved": 0, "potential_tokens": 500, "potential_usd": 0.005},
	        {"guard": "tip", "event_id": "e3", "tokens_saved": 0, "potential_tokens": 200, "potential_usd": 0.002},
	        {"guard": "context", "event_id": "e4"}, {"guard": "other", "event_id": "e5", "potential_tokens": 99}]
	with F.changed_files({os.path.join(F.STATE, "guard-savings.jsonl"): F.jsonl_text(rows)}):
		g = F.fresh_snapshot()["guard_savings"]
		html = F.fresh_page()
	assert (g["reread"], g["tip"], g["context"], g["tokens_saved"], g["potential_tokens"], g["ledger_present"]) == (2, 1, 1, 0, 1700, True), g
	assert abs(g["potential_usd"] - 0.017) < 1e-9 and g["estimated"] == 3 and g["priced"] == 3, g
	assert "Verified savings <b>0 tokens" in html and "Potential reread savings <b>2k tokens · $0.017000</b>" in html
	assert "cannot verify savings" in html


def test_guard_savings_without_ledger_is_explained():
	"""Without guard-savings.jsonl the page says so instead of showing silent zeros."""
	g = F.snapshot()["guard_savings"]
	assert g["ledger_present"] is False and (g["reread"], g["tip"], g["context"], g["tokens_saved"]) == (0, 0, 0, 0)
	assert "guard-savings.jsonl does not exist" in F.page()


if __name__ == "__main__":
	sys.exit(F.run_tests(globals(), XFAIL))
