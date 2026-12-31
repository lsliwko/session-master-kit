#!/usr/bin/env python3
"""Statistics panels of the dashboard: slow statistics are served from the last computation while one background computation runs.

Covered: quick statistics are computed by the request, parallel requests build the project views once, requests during a computation answer at
once from the last result and start no second one, no computation before the gap has passed, the next result equals a full new count
(after appended and after replaced, shorter statistics), a write of the page drops the kept result and a running computation does not
publish, a failed computation is not hidden, the newer live part is laid over the kept result, and prepared project views are used.
Usage: python3 test-kit-dashboard-stats-background.py KIT_PROJECT_ROOT"""
import json
import os
import sys
import threading
import time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

os.environ.setdefault("DASHFIX_PLUGINS", "")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dashfix as F  # noqa: E402

_D = []


def mods():
	"""(api_core, api_views, snapshot) of the fixture project, loaded once."""
	if not _D:
		F.build()
		os.environ.update(F.ENV)
		sys.path.insert(0, F.KIT)
		tkit.load_path("dash_stats_test", F.DASH)
		from smk.dashboard import api_core, api_views, snapshot
		_D.extend((api_core, api_views, snapshot))
	return _D


class Counted:
	"""Stands in for api_core._snapshot: counts the computations, can hold them until `go` or make them fail."""

	def __init__(self, core, hold=False):
		self.core, self.real, self.calls, self.fail = core, core._snapshot, 0, False
		self.go, self.started = threading.Event(), threading.Event()
		if not hold:
			self.go.set()

	def __call__(self):
		self.calls += 1
		number = self.calls
		self.started.set()
		assert self.go.wait(150), "held computation never released"
		if self.fail:
			raise ValueError("planted")
		return {"number": number, "context": {}, "generated_at": "then %d" % number}


class Setup:
	"""A clean statistics state with the given thresholds; restored afterwards."""

	def __init__(self, slow=0.0, gap=0.0, **kw):
		self.values, self.kw = (slow, gap), kw

	def __enter__(self):
		core = mods()[0]
		self.saved = core.STATS_SLOW_S, core.STATS_GAP_FACTOR, core._snapshot
		core.STATS_SLOW_S, core.STATS_GAP_FACTOR = self.values
		core._invalidate()
		core._stats_snapshot()	# the check of the ledger files has happened: a later one drops nothing
		core._invalidate()
		self.stub = core._snapshot = Counted(core, **self.kw)
		return core, self.stub

	def __exit__(self, *_):
		core = mods()[0]
		self.stub.go.set()
		idle(core)
		core.STATS_SLOW_S, core.STATS_GAP_FACTOR, core._snapshot = self.saved
		core._invalidate()


def idle(core):
	"""Wait for the background computation to end."""
	assert core._STATS["busy"].acquire(timeout=150)
	core._STATS["busy"].release()


def parallel(fn, n=8):
	"""The results of N calls of FN at the same time."""
	out = []
	threads = [threading.Thread(target=lambda: out.append(fn())) for _ in range(n)]
	for t in threads:
		t.start()
	for t in threads:
		t.join(150)
	assert len(out) == n, out
	return out


def check_quick_statistics_are_computed_by_the_request():
	with Setup(slow=3600.0) as (core, stub):
		assert [core._stats_snapshot()["number"] for _ in range(3)] == [1, 2, 3]


def check_parallel_requests_build_the_views_once():
	core, _views, snapshot = mods()
	real, rows, calls = snapshot.project_views, core.shared.M.PROJECTS, []

	class One:
		rows = {"home": {}}

	def fake(snap, keys):
		calls.append(keys)
		return {"home": {"of": len(calls)}}

	with Setup(gap=3600.0) as (core, stub):
		together = threading.Barrier(8, timeout=150)

		def collected():
			together.wait()	# all eight have the collection before the first builds views
			return {"generated_at": "same", "context": {}}

		core._snapshot = collected
		try:
			snapshot.project_views, core.shared.M.PROJECTS = fake, One()
			assert [s["_views"] for s in parallel(core._stats_snapshot)] == [{"home": {"of": 1}}] * 8 and len(calls) == 1, calls
			core._invalidate()
			core._snapshot = lambda: {"generated_at": "same", "context": {}}
			assert core._stats_snapshot()["_views"] == {"home": {"of": 2}}, "views from before the write were used"
		finally:
			snapshot.project_views, core.shared.M.PROJECTS = real, rows


def check_a_running_computation_serves_the_last_result_and_starts_no_second():
	with Setup() as (core, stub):
		core._stats_snapshot()
		stub.go.clear()
		stub.started.clear()
		began = time.time()
		assert {s["number"] for s in parallel(core._stats_snapshot)} == {1}
		assert stub.started.wait(50) and time.time() - began < 45
		assert core._stats_snapshot()["number"] == 1 and stub.calls == 2, stub.calls
		stub.go.set()
		idle(core)
		core.STATS_GAP_FACTOR = 1e12
		assert core._stats_snapshot()["number"] == 2


def check_no_computation_before_the_gap():
	with Setup(gap=1e12) as (core, stub):
		core._stats_snapshot()
		core._STATS["last"] = core._STATS["last"][:2] + (1.0,)
		for _ in range(3):
			assert core._stats_snapshot()["number"] == 1
		idle(core)
		assert stub.calls == 1, stub.calls
		core.STATS_GAP_FACTOR = 5.0
		core._STATS["last"] = core._STATS["last"][0], time.time() - 6.0, 1.0
		core._stats_snapshot()
		idle(core)
		assert stub.calls == 2, stub.calls


def check_a_page_write_drops_the_result_and_a_running_computation():
	with Setup() as (core, stub):
		core._stats_snapshot()
		stub.go.clear()
		stub.started.clear()
		core._stats_snapshot()
		assert stub.started.wait(50)
		core._invalidate()
		stub.go.set()
		idle(core)
		assert core._STATS["last"] is None, "a computation from before the write was published"
		assert core._stats_snapshot()["number"] == 3


def check_a_failed_computation_is_not_hidden():
	with Setup() as (core, stub):
		core._stats_snapshot()
		stub.fail = True
		assert core._stats_snapshot()["number"] == 1
		idle(core)
		try:
			core._stats_snapshot()
			raise AssertionError("the fault was not reported")
		except ValueError:
			pass
		stub.fail = False
		assert core._stats_snapshot()["number"] > 1


def check_the_next_result_equals_a_full_new_count():
	core, _views, snapshot = mods()
	saved = core.STATS_SLOW_S, core.STATS_GAP_FACTOR, core.SNAPSHOT_MAX_AGE_S
	path = os.path.join(core.shared.M.STATE, "session-stats.jsonl")
	with open(path, "rb") as f:
		before = f.read()
	rows = before.splitlines(True)
	keys = ("by_provider", "usage_windows")

	def full():
		core._invalidate()
		return {k: json.dumps(snapshot.collect_snapshot()[k], sort_keys=True, default=str) for k in keys}

	def served():
		got = core._stats_snapshot()
		return {k: json.dumps(got[k], sort_keys=True, default=str) for k in keys}

	try:
		core.STATS_SLOW_S, core.STATS_GAP_FACTOR, core.SNAPSHOT_MAX_AGE_S = 0.0, 0.0, 0.0
		extra = dict(json.loads(rows[-1]), session="appended-session", fresh=123456, total_in=234567)
		for text in (before + json.dumps(extra).encode() + b"\n", rows[0]):	# appended, then replaced by a shorter file
			core._invalidate()
			old = served()
			idle(core)
			with open(path, "wb") as f:
				f.write(text)
			served()	# the last result; the computation of the new one starts
			idle(core)
			core.STATS_GAP_FACTOR = 1e12
			core._STATS["last"] = core._STATS["last"][:2] + (1.0,)
			new = served()
			core.STATS_GAP_FACTOR = 0.0
			assert new == full() and new["by_provider"] != old["by_provider"], (old["by_provider"], new["by_provider"])
	finally:
		with open(path, "wb") as f:
			f.write(before)
		core.STATS_SLOW_S, core.STATS_GAP_FACTOR, core.SNAPSHOT_MAX_AGE_S = saved
		idle(core)
		core._invalidate()


def check_the_newer_live_part_is_laid_over_the_kept_result():
	core, _views, snapshot = mods()
	kept = {"generated_at": "old", "procs": [1], "totals": {"a": 1}, "_unread": {"home": 9},
	        "context": {"used": 1, "extra": "e", "subagents": [{"name": "a", "pct": 1, "folder_size": "5 MB"}, {"name": "gone"}]}}
	live = {"generated_at": "new", "procs": [2], "_inbox": ([], 0), "_lock": {}, "context": {"used": 2, "subagents": [{"name": "a", "pct": 7, "folder_size": ""}, {"name": "b"}]}}
	got = snapshot.with_live(kept, live)
	assert got["procs"] == [2] and got["totals"] == {"a": 1} and got["generated_at"] == "old", got
	assert got["_inbox"] == ([], 0) and "_unread" not in got and "_lock" not in got, got
	assert got["context"] == {"used": 2, "extra": "e", "subagents": [{"name": "a", "pct": 7, "folder_size": "5 MB"}, {"name": "b"}]}, got["context"]
	assert snapshot.with_live(kept, None) is kept and kept["procs"] == [1] and kept["context"]["used"] == 1


def check_prepared_project_views_are_used():
	_core, views, snapshot = mods()
	real, rows = snapshot.project_snapshot, views.shared.M.PROJECTS
	calls = []
	used = {"input": 7, "output": 1, "cache_creation": 0, "cache_read": 0, "fresh": 8, "total_in": 7, "est_usd": 0.0}
	home = {"totals": {"of": "home"}, "usage_windows": {}, "token_usage_30d_by_provider": {"all": [dict(used, hour="2026-01-01T01:00:00Z")]}}

	class Two:
		rows = {"home": {}, "bad": {}}

	def fake(snap, key, panels=None, name=None):
		calls.append((key, panels))
		if key == "bad":
			raise ValueError("planted")
		return home

	try:
		snapshot.project_snapshot, views.shared.M.PROJECTS = fake, Two()
		made = snapshot.project_views({}, ("home", "bad"))
		assert list(made) == ["home"] and "sqlite" not in calls[0][1] and "usage" in calls[0][1], (made, calls)
		del calls[:]
		found = views.project_data({"_views": made, "_sources": "prepared-test"}, ["usage"], {})
		assert [c[0] for c in calls] == ["bad"], (found, calls)
		assert found == {"usage": {"home": views.panel_data(home, "usage")}} and found["usage"]["home"], found
	finally:
		snapshot.project_snapshot, views.shared.M.PROJECTS = real, rows


def held_live(core):
	"""A live read that waits for `go`, with task 1 as its answer."""
	from unittest.mock import patch
	started, release = threading.Event(), threading.Event()

	def slow():
		started.set()
		release.wait(150)
		return {"tasks_detail": [{"id": 1}], "context": {}, "generated_at": "old"}
	return patch.object(core.snapshot_live, "live_snapshot", slow), started, release


def kept(core, task):
	"""A slow statistics result that shows task TASK."""
	core._STATS["last"] = {"tasks_detail": [{"id": task}], "context": {}, "generated_at": "kept"}, time.time(), 1.0


def check_a_live_read_from_before_a_write_is_not_laid_over():
	core = mods()[0]
	stub, started, release = held_live(core)
	with Setup(slow=0.5, gap=1e12):
		with stub:
			reader = threading.Thread(target=core._live_snapshot)
			reader.start()
			assert started.wait(50)
			core._invalidate()
			release.set()
			reader.join(150)
		assert core._STATS["live"] is None, "a read from before the write was published"
		kept(core, 2)
		assert core._stats_snapshot()["tasks_detail"] != [{"id": 1}]


def check_a_write_drops_the_live_part_too():
	core = mods()[0]
	stub, _started, release = held_live(core)
	release.set()
	with Setup(slow=0.5, gap=1e12):
		with stub:
			core._live_snapshot()
		core._invalidate()
		kept(core, 2)	# rebuilt after the write
		assert core._stats_snapshot()["tasks_detail"] != [{"id": 1}], "old live part over newer statistics"


def check_a_write_by_the_command_line_brings_no_old_data_back():
	from unittest.mock import patch
	core = mods()[0]
	stub, _started, release = held_live(core)
	release.set()
	with Setup(slow=0.5, gap=1e12):
		with stub:
			core._live_snapshot()
		kept(core, 0)
		now = {"tasks_detail": [{"id": 2}], "context": {}, "generated_at": "now"}
		core._MEMO["ledger"] = "changed outside"
		with patch.object(core.snapshot_live, "live_snapshot", lambda: now):
			assert core._stats_snapshot()["tasks_detail"] == [{"id": 2}]


def check_cheap_changes_appear_at_once_with_the_usual_limits():
	core = mods()[0]
	with Setup(slow=core.STATS_SLOW_S, gap=core.STATS_GAP_FACTOR) as (core, stub):
		assert [core._stats_snapshot()["number"] for _ in range(3)] == [1, 2, 3]


def check_the_stored_cost_is_the_processor_time():
	from unittest.mock import patch
	import types
	with Setup(slow=3600.0) as (core, stub):
		clock = [10.0]

		def collected():
			clock[0] += 0.01
			return {"context": {}, "generated_at": "cheap"}
		core._snapshot = collected
		with patch.object(core, "time", types.SimpleNamespace(thread_time=lambda: clock[0], time=time.time, monotonic=time.monotonic)):
			core._stats_snapshot()
		assert abs(core._STATS["last"][2] - 0.01) < 1e-6, core._STATS["last"][2]


def check_project_views_are_built_for_the_parts_of_the_tab():
	core, _views, snapshot = mods()
	real, rows = snapshot.project_views, core.shared.M.PROJECTS

	class One:
		rows = {"home": {}}

	def fake(snap, keys, parts=None):
		return {"home": sorted(parts)}

	try:
		snapshot.project_views, core.shared.M.PROJECTS = fake, One()
		for part in ("models", "agents"):
			snap = {"generated_at": "same", "_sources": "same", "_parts": frozenset({part})}
			assert core._project_views(snap, core._STATS["epoch"]) == {"home": [part]}
	finally:
		snapshot.project_views, core.shared.M.PROJECTS = real, rows


if __name__ == "__main__":
	for name, fn in list(globals().items()):
		if name.startswith("check_"):
			fn()
			print("ok", name[6:])
