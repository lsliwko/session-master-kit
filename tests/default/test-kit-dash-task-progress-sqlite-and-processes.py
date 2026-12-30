#!/usr/bin/env python3
"""Offline regression tests for dashboard fixes: task_progress rows follow t-prerelease/t-resume, SQLite totals count only listed
databases and skip agent working copies, the Processes panel caps finished rows and flags DONE without a STATUS line."""

import atexit
import shutil
import os
import sqlite3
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
TMP = tempfile.mkdtemp(prefix="smk-dashfixc-")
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
	"""Import the module from PATH below the kit root."""
	return tkit.load_path(name, os.path.join(ROOT, path))


M = _load("dashfixc_master", "session-master-kit/master.py")
DM = _load("dashfixc_dm", "session-master-kit/dashboard_metrics.py")
DM.M = M
if hasattr(M, "bind_reporting"):
	M.bind_reporting()
TP = _load("dashfixc_tp", "examples/plugins/task_progress.py")


def test_prerelease_marks_row_done_and_resume_reopens():
	"""The ledger events prerelease / resume move the progress row to done / idle."""
	path = os.environ["MASTER_LEDGER_FILE"]
	records, revisions = lf.modules()
	for event, expected in (("add", "idle"), ("status", "in_progress"), ("prerelease", "done"), ("resume", "idle")):
		state = revisions.load(path)
		changes = [dict(kind="t", id=7, event=event, text="doing")]
		row = records.command(state, changes, staged=True)
		TP.ledger_changes(state, changes, row["put"])
		revisions.publish(path, row)
		assert lf.values(path)["T7/progress"]["state"] == expected


def test_sqlite_panel_lists_only_sqlite_files():
	"""Listed: a file ending .sqlite with the SQLite header. Not: another ending, another content, an empty file, a work copy below copies/."""
	from smk.dashboard import metrics_sqlite
	made = []
	for rel, real in (("real.sqlite", True), ("database.db", True), ("database.sqlite3", True), (os.path.join("copies", "job", "copy.sqlite"), True),
	                  ("text.db", False), ("text.sqlite", False), ("empty.sqlite", None), ("upper.SQLITE", True), (os.path.join("deep", "copies", "kept.sqlite"), True)):
		path = os.path.join(M.STATE, rel)
		made.append(path)
		os.makedirs(os.path.dirname(path), exist_ok=True)
		if real:
			c = sqlite3.connect(path)
			c.execute("CREATE TABLE t(x)")
			c.commit()
			c.close()
		else:
			with open(path, "w", encoding="utf-8") as f:
				f.write("" if real is None else "not a database, only text")
	if os.name != "nt":	# a link to nowhere cannot be opened
		made.append(os.path.join(M.STATE, "gone-link.sqlite"))
		os.symlink(os.path.join(M.STATE, "nowhere"), made[-1])
	try:
		names = {name for name, _ in metrics_sqlite._walk_sqlite_dbs()}
		top = {name for name, _ in metrics_sqlite._walk_sqlite_dbs(shallow=True)}
	finally:
		for path in made:
			os.remove(path)
	wanted = {"real.sqlite", "upper.SQLITE", "deep/copies/kept.sqlite"}
	assert names & {os.path.relpath(p, M.STATE).replace(os.sep, "/") for p in made} == wanted, names
	assert "real.sqlite" in top and not top & {"text.sqlite", "database.db"}, top


def test_sqlite_index_on_another_drive():
	"""On Windows an index folder on another drive has no path relative to the state folder: its databases are listed by their own folder."""
	from smk.dashboard import metrics_sqlite
	folder = tempfile.mkdtemp(prefix="drive-")
	c = sqlite3.connect(os.path.join(folder, "docs.sqlite"))
	c.execute("CREATE TABLE t(x)")
	c.commit()
	c.close()
	real = os.path.relpath

	def relpath(path, start=os.curdir):
		if path.startswith(folder) and not start.startswith(folder):
			raise ValueError("path is on mount 'D:', start on mount 'C:'")
		return real(path, start)
	for projects, prefix, name in ((None, "", "docs.sqlite"), ({"b": 1}, "rag/projects/b/", "rag/projects/b/docs.sqlite")):
		with patch.object(metrics_sqlite, "shared", SimpleNamespace(M=SimpleNamespace(STATE=M.STATE, PROJECTS=projects), P=metrics_sqlite.shared.P)), patch.object(metrics_sqlite, "_index_folders", lambda: [(folder, prefix, "b")]), \
				patch.object(os.path, "relpath", relpath):
			found = {path: rel for rel, path in metrics_sqlite._walk_sqlite_dbs()}
		assert found[os.path.join(os.path.abspath(folder), "docs.sqlite")] == name, found


def test_sqlite_totals_skip_agent_copies_and_unlisted():
	"""agents/ working copies, .git folders and unused files of the ledger database folder are not listed (the ledger database in use is);
	totals use only the timings of listed databases."""
	state = M.STATE
	# only the ledger-store/ folder of the state folder itself is left out, not a folder of this name further down
	nested = os.path.join("other", "ledger-store", "nested.sqlite")
	for rel in ("live.sqlite", os.path.join("agents", "job", "copy.sqlite"), os.path.join("ledger-store", "left.sqlite"),
	            os.path.join(".git", "kept.sqlite"), nested):
		path = os.path.join(state, rel)
		os.makedirs(os.path.dirname(path), exist_ok=True)
		c = sqlite3.connect(path)
		c.execute("CREATE TABLE t(x)")
		c.commit()
		c.close()
	with open(os.path.join(state, "sqlite-metrics.jsonl"), "w", encoding="utf-8") as f:
		now = time.time()
		f.write('{"db": "live.sqlite", "ms": 10, "ts": %s}\n{"db": "live.sqlite", "ms": 20, "ts": %s}\n{"db": "gone.sqlite", "ms": 9000, "ts": %s}\n' % (now, now, now))
	from smk.dashboard import metrics_sqlite
	with patch.object(metrics_sqlite, "_DISCOVER_CACHE", {}) as cache:	# a full walk of its own, not an earlier test's
		stats = DM._collect_sqlite_stats()
		cached = [name for _at, found in cache.values() for name, _path in found]
	names = sorted(d["name"] for d in stats["dbs"])
	used = [n for n in names if n.startswith("ledger-store/")]
	assert len(used) == 1 and used != ["ledger-store/left.sqlite"], names
	assert names == used + ["live.sqlite", "other/ledger-store/nested.sqlite"], names
	assert "live.sqlite" in cached and "ledger-store/left.sqlite" not in cached, cached
	assert stats["max_query_ms"] == 20, stats["max_query_ms"]
	assert stats["total_queries"] == 2 and stats["avg_query_ms"] == 15, stats


def test_procs_capped_and_done_without_status_flagged():
	"""Finished rows are capped to the newest FINISHED_PROCS_MAX, running rows stay, a DONE agent without a STATUS line is flagged."""
	D = _load("dashfixc_dash", "session-master-kit/dashboard.py")
	D.M = M
	entries = []
	for i in range(D.FINISHED_PROCS_MAX + 20):
		entries.append({"kind": "proc", "pid": 900000 + i, "what": "old %d" % i, "done": True})
	entries.append({"kind": "agent", "agent": "live", "what": "live"})
	status = os.path.join(TMP, "nostatus.md")
	with open(status, "w", encoding="utf-8") as f:
		f.write("worked\n")
	entries.append({"kind": "agent", "agent": "ghost", "done": True, "status": status, "what": "x"})
	M.read_procs = lambda: entries
	snap = D.collect_snapshot()
	names = [(p["what"], p["state"]) for p in snap["procs"]]
	assert len(names) == D.FINISHED_PROCS_MAX + 1, (len(names), names[-4:])
	assert ("live", "UNKNOWN") in names, names[-5:]
	assert ("old 0", "DONE") not in names
	assert ("x", "DONE") in names and "missing-outcome" in snap["procs"][-1]["drift"], names[-3:]


def test_agent_reported_outcomes():
	"""The Processes data preserves report outcomes for completed agents and handoffs."""
	D = _load("dashfixc_dash", "session-master-kit/dashboard.py")
	D.M = M
	entries, expected = [], {}
	for outcome in ("FAILED", "BLOCKED", "HANDOFF", "PARTIAL", "DONE"):
		for index, form in enumerate(("STATUS: %s", "STATUS: %s: details", "**STATUS: %s**")):
			for run, fields in enumerate((dict(done=True), dict(worker_exit="now"), {})):
				name = "%s-%d-%d" % (outcome, index, run)
				status = os.path.join(TMP, name + ".md")
				with open(status, "wb") as f:
					f.write((form % outcome + "\r\nTOKENS: 9\r\n").encode())
				entries.append(dict(kind="agent", agent=name, status=status, **fields))
				expected[name] = outcome
	status = os.path.join(TMP, "restarted.md")
	with open(status, "w", encoding="utf-8") as f:
		f.write("STATUS: FAILED last run\nFollow-up started\nSTATUS: RUNNING\n")
	entries.append(dict(kind="agent", agent="restarted", status=status, worker_pid=123, worker_lstart="known-start"))
	expected["restarted"] = "RUNNING"
	with patch.object(M, "read_procs", return_value=entries), patch.object(M, "owner_state", return_value="alive"):
		live = D._collect_live()
	assert {row["name"]: row["state"] for row in live["procs"]} == expected, live["procs"]
	assert list(live["_agents"]) == ["restarted"], live["_agents"]


def test_worker_evidence_per_snapshot():
	"""Processes, task progress and loop hints share one observation. A new snapshot reads the status again."""
	from smk.agents import state
	from smk.dashboard import shared, snapshot_live
	path = os.path.join(TMP, "worker.md")
	entry = dict(kind="agent", agent="worker", status=path, worker_pid=123, worker_lstart="known-start")
	with patch.object(shared, "M", M), patch.object(shared, "TP", TP), patch.object(M, "read_procs", return_value=[entry]), \
	     patch.object(M, "read_lock", return_value=dict(provider="claude")), patch.object(M, "owner_state", return_value="alive"), \
	     patch.object(state, "resolve", wraps=state.resolve) as resolve, patch.object(TP, "project_progress", wraps=TP.project_progress) as project:
		for report, expected in (("RUNNING", "RUNNING"), ("DONE", "FINISHING")):
			with open(path, "w", encoding="utf-8") as f:
				f.write("STATUS: %s\n" % report)
			live = snapshot_live._collect_live()
			assert live["procs"][0]["state"] == expected, live["procs"]
			assert resolve.call_count == 1, resolve.call_count
			tasks, loop = [call.args[2][0].facts for call in project.call_args_list]
			assert tasks is loop and tasks["state"] == expected, (tasks, loop)
			resolve.reset_mock()
			project.reset_mock()


if __name__ == "__main__":
	fails = 0
	for name, fn in sorted(globals().items()):
		if name.startswith("test_") and callable(fn):
			try:
				fn()
				print("PASS", name)
			except Exception as ex:
				fails += 1
				print("FAIL", name, repr(ex))
	sys.exit(1 if fails else 0)
