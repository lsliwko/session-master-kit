#!/usr/bin/env python3
"""Offline test: daily/weekly tokens by task group are attributed from agent job names, "doing:" status texts and titles."""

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
TMP = tempfile.mkdtemp(prefix="smk-taskgroups-")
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


DM = _load("task_groups_dm", "session-master-kit/dashboard_metrics.py")
M = _load("task_groups_master", "session-master-kit/master.py")
DM.M = M
if hasattr(M, "bind_reporting"):
	M.bind_reporting()

NOW = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
EVENTS = [
	{"ts": NOW, "kind": "t", "id": 1, "event": "add", "title": "Kit: loop handoff items"},
	{"ts": NOW, "kind": "t", "id": 2, "event": "add", "title": "Something plain"},
	{"ts": NOW, "kind": "t", "id": 3, "event": "add", "title": "Paint terrains", "category": "board"},
	{"ts": NOW, "kind": "t", "id": 2, "event": "status", "text": "doing: t2-portrait-redo-20261214"},
	{"ts": NOW, "kind": "t", "id": 1, "event": "tokens", "tokens": 1000, "seconds": 10, "agent": "t1-anything-20261214"},
	{"ts": NOW, "kind": "t", "id": 2, "event": "tokens", "tokens": 2000, "seconds": 10, "agent": "t2-portrait-redo-20261214"},
	{"ts": NOW, "kind": "t", "id": 3, "event": "tokens", "tokens": 4000, "seconds": 10, "agent": "t3-x"},
	{"ts": NOW, "kind": "t", "id": 4, "event": "add", "title": "Plain"},
	{"ts": NOW, "kind": "t", "id": 4, "event": "tokens", "tokens": 8000, "seconds": 10, "agent": "t4-nothing-20261214"},
]
with open(os.environ["MASTER_LEDGER_FILE"], "w", encoding="utf-8") as f:
	f.write("".join(json.dumps(e) + "\n" for e in EVENTS))


def test_groups_inferred():
	"""Tokens land in kit (title), art (agent name), board (recorded) and uncategorized (nothing to infer)."""
	rows = {r["group"]: r for r in DM._collect_window_breakdowns([])["by_task_group"]}
	assert rows["kit"]["daily_tokens"] == 1000, rows
	assert rows["art"]["daily_tokens"] == 2000, rows
	assert rows["board"]["daily_tokens"] == 4000, rows
	assert rows["uncategorized"]["daily_tokens"] == 8000, rows
	assert rows["kit"]["open"] == 1 and rows["uncategorized"]["open"] == 2, rows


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
