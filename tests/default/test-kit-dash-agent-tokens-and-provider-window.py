#!/usr/bin/env python3
"""Offline test: tokens-by-agent rows (other row, model alias merge, job names, no <synthetic>) and the provider 7d window."""

import atexit
import shutil
import datetime
import json
import os
import sys
import tempfile
import time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TMP = tempfile.mkdtemp(prefix="smk-dashfixb-")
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


DM = _load("dashfixb_dm", "session-master-kit/dashboard_metrics.py")
M = _load("dashfixb_master", "session-master-kit/master.py")
DM.M = M
if hasattr(M, "bind_reporting"):
	M.bind_reporting()
PQ = _load("dashfixb_pq", "session-master-kit/provider_quota.py")

NOW = time.time()
TS = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(NOW - 600))
LEDGER = [{"time": TS, "agent": "t1-job-a-20261214", "tokens": 100, "model": "opus", "kind": "?", "seconds": 5},
          {"time": TS, "agent": "t2-job-b-20261214", "tokens": 200, "model": "claude-opus-5-5", "kind": "?", "seconds": 5}]
LEDGER += [{"time": TS, "agent": f"x{i}", "tokens": 10 + i, "model": "sonnet", "kind": f"k{i}", "seconds": 1} for i in range(55)]
with open(os.path.join(TMP, "state", "token-ledger.jsonl"), "w", encoding="utf-8") as f:
	f.write("".join(json.dumps(r) + "\n" for r in LEDGER))
START = time.strftime("%Y-%m-%dT%H:%M", time.gmtime(NOW - 300))
STATS = [{"file": "agent-a.jsonl", "provider": "claude", "kind": "agent:Do thing:opus", "model": "claude-opus-5-5", "start": START, "fresh": 500},
         {"file": "s.jsonl", "provider": "claude", "kind": "session", "model": "<synthetic>", "start": START, "fresh": 999}]
ROWS = DM._collect_window_breakdowns(STATS)["by_agent"]


def test_other_row_and_job_names():
	"""Rows beyond the top 50 are summed in an "other" row; kind "?" is replaced by the job name."""
	assert len(ROWS) == 51 and ROWS[-1]["agent"].startswith("other"), ROWS[-1]
	assert not any(r["agent"] == "?" for r in ROWS), ROWS
	assert any(r["agent"] == "t1-job-a-20261214" for r in ROWS) or ROWS[-1]["weekly_tokens"] > 0
	total = sum(r["weekly_tokens"] for r in ROWS)
	assert total == sum(r["tokens"] for r in LEDGER) + 500, total


def test_model_alias_merged_and_synthetic_skipped():
	"""One model id per agent row (alias opus folded into claude-opus-5-5); <synthetic> and the model suffix of the label are gone."""
	assert not any(r["model"] == "<synthetic>" for r in ROWS), ROWS
	assert not any(r["model"] == "opus" for r in ROWS), ROWS
	assert any(r["agent"] == "claude (agent:Do thing)" for r in ROWS), [r["agent"] for r in ROWS][:5]


def test_provider_window_uses_row_start():
	"""A row that started 8 days ago but ended an hour ago is not in the provider 7d window (the usage windows use the start)."""
	old = time.strftime("%Y-%m-%dT%H:%M", time.gmtime(NOW - 8 * 86400))
	row = {"file": "old.jsonl", "provider": "claude", "kind": "session", "start": old, "duration_s": 8 * 86400 - 3600, "fresh": 1000, "model": "claude-opus-5-5"}
	with open(os.path.join(TMP, "state", "session-stats.jsonl"), "w", encoding="utf-8") as f:
		f.write(json.dumps(row) + "\n")
	assert PQ._collect_local_stats_usage(os.path.join(TMP, "state"), {}, now=NOW)["claude"]["tokens_7d"] == 0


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
