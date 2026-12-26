#!/usr/bin/env python3
"""Fallback progress bar of started tasks without an estimate: the median active time of similar finished tasks (reporting.similar_estimate),
the dashboard fields of started tasks (progress_source "similar", started, est_source, over_estimate), typed values that win, and
t-add / agent-add --est.
Usage: python3 -I tests/default/test-kit-task-similar.py [KIT_ROOT]"""
import os
from unittest.mock import patch
import sys
import tempfile
import types
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

os.environ.setdefault("DASHFIX_PLUGINS", "task_progress")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dashfix as F  # noqa: E402

KIT = os.path.join(F.SRC, "session-master-kit")


def load_reporting(rows_state=None):
	"""reporting.py with a stub master module."""
	m = types.ModuleType("stub_master")
	m.STATE = rows_state or tempfile.mkdtemp(prefix="smk-sim-")
	m.ledger_path = lambda: os.path.join(m.STATE, "ledger.jsonl")
	return tkit.load_path("smk_reporting_sim", tkit.kit_path("reporting", folder=KIT), attrs={'M': m})


R = load_reporting()


def test_scope_order():
	"""Project and category first, then the category, then all tasks; each needs three samples."""
	rows = [("p", "code", 600)] * 3 + [("q", "code", 1200)] * 3 + [("q", "docs", 3000)] * 3
	assert R.similar_estimate("p", "code", rows) == (600, "project and category")
	assert R.similar_estimate("p", "docs", rows) == (3000, "category")
	assert R.similar_estimate("p", "other", rows) == (1200, "all tasks")
	assert R.similar_estimate("p", "code", rows[:2]) == (R.SIMILAR_DEFAULT_SECONDS, "default")
	assert R.similar_estimate("p", "code", []) == (R.SIMILAR_DEFAULT_SECONDS, "default")
	assert R.similar_estimate("", "", rows)[1] == "all tasks"


def test_outlier_cap():
	"""A sample counts at most 4 hours; the estimate is the median of the capped samples, at least a minute."""
	rows = [("p", "c", 100000), ("p", "c", 100000), ("p", "c", 600)]
	assert R.similar_estimate("p", "c", rows) == (R.SIMILAR_MAX_SECONDS, "project and category")
	assert R.similar_estimate("p", "c", [("p", "c", 5)] * 3)[0] == 60


def test_active_rows_cached_and_read_only():
	"""active_rows reads finished tasks with active time from the ledger, caches per file time, and never writes."""
	state = tempfile.mkdtemp(prefix="smk-sim-")
	path = os.path.join(state, "ledger.jsonl")
	for tid, status, active in [(1, "done", 900), (2, "done", 0), (3, "in_progress", 50), (4, "done", 300)]:
		lf.append(path, dict(kind="t", id=tid, event="add"))
		lf.put(path, {f"T{tid}/progress": dict(state=status, accumulated_seconds=active)})
	with patch.dict(os.environ, MASTER_LEDGER_FILE=path):
		m = load_reporting(state)
		before = tkit.read(path)
		rows = m.active_rows()
		assert sorted(r[2] for r in rows) == [300.0, 900.0], rows
		assert m.active_rows() is rows
		assert tkit.read(path) == before


def _tasks():
	"""Open tasks of a fresh snapshot by id."""
	return {t["id"]: t for t in F.fresh_snapshot()["tasks_detail"]}


def _new(title, *opts):
	"""Add a task (t-add OPTS) and return its number."""
	F.build()
	rc, out = F.cli("t-add", "--title", title, *opts, "text of " + title)
	assert rc == 0, out
	return int(out.split("added T")[1].split(":")[0])


def _start(title, *est):
	"""Add a task and start it with t-est (no estimate unless EST is given)."""
	tid = _new(title)
	F.cli("t-est", tid, *est, "--state", "in_progress", check=True)
	return tid


def test_started_task_gets_fallback():
	"""A started task without an estimate has progress_source similar, a default estimate and started; a task not started has none."""
	a, b = _start("Fallback A"), _new("Not started")
	t = _tasks()
	assert t[a]["progress_source"] == "similar" and t[a]["est_source"] == "similar" and t[a]["started"] is True, t[a]
	assert t[a]["est_seconds"] == 1800 and t[a]["est_scope"] == "default" and 0 <= t[a]["progress_pct"] <= 99
	assert t[b]["started"] is False and t[b]["progress_source"] in ("none", "idle") and t[b]["est_seconds"] is None, t[b]
	assert t[b]["est_source"] == ""


def test_api_fields_and_view():
	"""/api/v2/tasks carries the same fields; the view shows the similar source, and 0 % text only for started tasks."""
	a, b = _start("Api A"), _new("Api idle")
	t = {a: F.api("/tasks/%d" % a), b: F.api("/tasks/%d" % b)}
	assert t[a]["progress_source"] == "similar" and t[a]["started"] is True, t[a]
	assert t[a]["view"]["progress"]["source"] == "similar" and t[a]["view"]["progress"]["text"].endswith("%")
	assert any("from similar tasks" in p for p in t[a]["view"]["parts"]), t[a]["view"]["parts"]
	assert t[b]["view"]["progress"]["text"] == "\u2014"


def test_typed_estimate_wins_and_nothing_written():
	"""A typed estimate or percentage keeps its source; the fallback writes nothing to the ledger."""
	a = _start("Typed A")
	led = F.ENV["MASTER_LEDGER_FILE"]
	before = tkit.read(led)
	assert _tasks()[a]["est_source"] == "similar"
	assert tkit.read(led) == before
	assert lf.values(led)[f"T{a}/progress"]["est_seconds"] is None
	F.cli("t-est", a, "--est", "2h", check=True)
	t = _tasks()[a]
	assert t["est_source"] == "typed" and t["progress_source"] == "time" and t["est_seconds"] == 7200, t
	F.cli("t-est", a, "--pct", "40", check=True)
	t = _tasks()[a]
	assert t["progress_source"] == "explicit" and t["progress_pct"] == 40 and t["est_source"] == "typed", t


def test_over_estimate_flag():
	"""A task whose elapsed time passed its estimate says so; the percentage stays at most 99."""
	a = _start("Over A", "--est", "1m")
	path = F.ENV["MASTER_LEDGER_FILE"]
	key = f"T{a}/progress"
	row = lf.values(path)[key]
	lf.put(path, {key: dict(row, accumulated_seconds=row["accumulated_seconds"] + 3600)})
	assert _tasks()[a]["over_estimate"] is True and _tasks()[a]["progress_pct"] <= 99
	assert F.api("/tasks/%d" % a)["view"]["progress"]["over"] is True


def test_t_add_est():
	"""t-add --est stores the estimate through the progress plugin; a bad value is refused."""
	tid = _new("Est check", "--est", "45m")
	assert _tasks()[tid]["est_seconds"] == 2700
	F.build()
	rc, out = F.cli("t-add", "--title", "Bad est", "--est", "-x", "text")
	assert rc != 0 and "--est" in out, out


def test_agent_add_est_and_hint():
	"""agent-add --est sets the estimate of linked tasks without one; without it a hint line names the tasks."""
	a, b = _new("Linked A"), _new("Linked B")
	rc, out = F.cli("agent-add", "--from", "me", "sim-a", "x", "--status", "docs/agent-status/sim-a.md", "--task", a, "--est", "20m")
	assert rc == 0 and "hint:" not in out, out
	rc, out = F.cli("agent-add", "--from", "me", "sim-b", "x", "--status", "docs/agent-status/sim-b.md", "--task", b)
	assert rc == 0 and "hint: T%d has no estimate" % b in out, out
	t = _tasks()
	assert t[a]["est_seconds"] == 1200 and t[a]["est_source"] == "typed" and t[a]["state"] == "idle", t[a]
	assert t[b]["state"] == "idle" and not t[b]["started"]
	rc, out = F.cli("agent-add", "--from", "me", "sim-c", "x", "--status", "docs/agent-status/sim-c.md", "--est", "zz!")
	assert rc != 0


def test_t_add_names_a_similar_task_at_the_boundary():
	"""Two shared title words, or three shared words of title and text, are enough for the hint; one word less is not."""
	F.build()

	def add(title, task):
		rc, out = F.cli("t-add", "--title", title, task)
		assert rc == 0, out
		return out

	first = int(add("Rotate kitchen logs", "alpha").split("added T")[1].split(":")[0])
	assert "similar task not started: T%d " % first in add("Rotate garden logs", "bravo")
	assert "similar task not started" not in add("Polish garden fence", "charlie")
	fruit = int(add("Delta", "mango papaya guava").split("added T")[1].split(":")[0])
	assert "similar task not started: T%d " % fruit in add("Echo", "mango papaya guava")
	assert "similar task not started" not in add("Foxtrot", "lychee papaya guava")


if __name__ == "__main__":
	sys.exit(F.run_tests(globals(), {}))
