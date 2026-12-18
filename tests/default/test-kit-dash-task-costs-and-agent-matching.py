#!/usr/bin/env python3
"""Offline test (T149 wave A): group USD from tokens events, unattributed row, running sub-agent matching, agent-done token lookup by task prefix."""

import atexit
import shutil
import datetime
import json
import os
import sys
import tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TMP = tempfile.mkdtemp(prefix="smk-dashfixa-")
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
	return tkit.load_path(name, os.path.join(ROOT, path))


DM = _load("dashfixa_dm", "session-master-kit/dashboard_metrics.py")
M = _load("dashfixa_master", "session-master-kit/master.py")
DM.M = M
if hasattr(M, "bind_reporting"):
	M.bind_reporting()

DASH = _load("dashfixa_dash", "session-master-kit/dashboard.py")
NOW = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
EVENTS = [
	{"ts": NOW, "kind": "t", "id": 1, "event": "add", "title": "Kit: loop handoff items"},
	{"ts": NOW, "kind": "t", "id": 1, "event": "tokens", "tokens": 1000000, "seconds": 10, "agent": "t1-x", "model": "claude-sonnet-5-5"},
]
with open(os.environ["MASTER_LEDGER_FILE"], "w", encoding="utf-8") as f:
	f.write("".join(json.dumps(e) + "\n" for e in EVENTS))


def test_group_usd_from_tokens_events():
	"""T145 #1: a tokens event with a priced model gives the group USD (1M Sonnet 5.5 input tokens = $2)."""
	rows = {r["group"]: r for r in DM._collect_window_breakdowns([])["by_task_group"]}
	assert rows["kit"]["daily_usd"] == 2.0 and rows["kit"]["weekly_usd"] == 2.0, rows


def test_unattributed_row_adds_up():
	"""T145 #5: stats usage that no task owns shows as one "unattributed" row, so rows add up to the window totals."""
	row = {"provider": "claude", "kind": "session", "model": "claude-sonnet-5-5", "start": NOW[:16], "fresh": 5000000, "input": 5000000,
	       "total_in": 5000000, "output": 0, "cache_read": 0, "cache_creation": 0, "requests": 1}
	with open(os.path.join(M.STATE_DIR, "session-stats.jsonl"), "w", encoding="utf-8") as f:
		f.write(json.dumps(row) + "\n")
	rep = DM._collect_window_breakdowns([row])
	rows = {r["group"]: r for r in rep["by_task_group"]}
	assert rows["unattributed"]["daily_tokens"] == 5000000 - 1000000, rows
	assert sum(r["daily_tokens"] for r in rep["by_task_group"]) == rep["windows"]["daily"]["fresh"], rep


def test_running_subagent_matches_description_row():
	"""T145 #3: a stats row "agent:T149 dashboard fix wave A:sonnet" binds to the registered job t149-dash-fix-a-... (no agent id)."""
	agents = {"t149-dash-fix-a-20261214": {"added": "2000-01-01 00:00:00"}, "t1490-other": {"added": "2000-01-01 00:00:00"},
	          "t133a-kit-crash": {"added": "2000-01-01 00:00:00"}, "t133b-kit-dash": {"added": "2000-01-01 00:00:00"}}
	rows = [{"kind": "agent:T149 dashboard fix wave A:sonnet", "file": "x/agent-abc.jsonl", "start": NOW[:16], "last_context": 4242, "requests": 7},
	        {"kind": "agent:T133 kit dash installer:sonnet", "file": "x/agent-def.jsonl", "start": NOW[:16], "last_context": 11, "requests": 1}]
	got = DASH._active_agent_stats(agents, rows)
	assert got["t149-dash-fix-a-20261214"]["last_context"] == 4242, got
	assert "t1490-other" not in got, got
	assert got["t133b-kit-dash"]["last_context"] == 11, got


def test_agent_done_finds_tokens_by_task_prefix():
	"""T145 #2: agent-done of job t136-... asks the stats ledger for "t136" too, because transcript rows are named "agent:T136 ...";
	no registered agent id needed."""
	asked = []

	def fake_stats(args, quiet=False):
		"""Answer only the key t136 (as a ledger row 'agent:T136 ...' would)."""
		if args[0] == "agent-tokens":
			asked.append(args[1])
			return "777 claude-sonnet-5-5" if args[1] == "t136" else ""
		return ""
	M.run_stats = fake_stats
	M.agent_done("t136-dash-providers-20261214", kind="code")
	assert asked[-1] == "t136", asked
	rows = [json.loads(l) for l in open(M.LEDGER, encoding="utf-8")]
	assert rows[-1]["tokens"] == 777 and rows[-1]["agent"] == "t136-dash-providers-20261214", rows


if __name__ == "__main__":
	failed = 0
	for name, fn in sorted(globals().items()):
		if name.startswith("test_") and callable(fn):
			try:
				fn()
				print("PASS", name)
			except Exception as exc:
				failed += 1
				print("FAIL", name, repr(exc)[:800])
	print("ALL PASS" if not failed else f"{failed} FAILED")
	sys.exit(1 if failed else 0)
