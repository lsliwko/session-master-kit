#!/usr/bin/env python3
"""Work of the dashboard per refresh: unchanged telemetry files are parsed once, one refresh replays the tasks once, and the answers
stay equal to those of a fresh read, also after a file changed or a caller changed what it got.
Usage: python3 test-kit-dashboard-reuse.py KIT_PROJECT_ROOT"""
import contextlib
import json
import os
import sys
import types
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

os.environ.setdefault("DASHFIX_PLUGINS", "")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dashfix as F  # noqa: E402

_D = []


def dash():
	"""The dashboard module of the fixture project, loaded once in this process."""
	if not _D:
		F.build()
		os.environ.update(F.ENV)
		sys.path.insert(0, F.KIT)
		_D.append(tkit.load_path("dash_reuse_test", F.DASH))
	return _D[0]


def live():
	"""The live part, JSON-normalised, without the fields that differ between any two reads."""
	from smk.dashboard import snapshot_live
	out = json.loads(json.dumps(snapshot_live.live_snapshot(), default=str))
	return {k: out[k] for k in ("tasks_detail", "recent_done_tasks", "questions_detail", "other_questions")}


def counting(module, name, seen):
	"""Wrap MODULE.NAME so that every call adds its first argument to SEEN; return the undo function."""
	real = getattr(module, name)

	def wrapped(*args, **kw):
		seen.append(args[0] if args else None)
		return real(*args, **kw)
	setattr(module, name, wrapped)
	return lambda: setattr(module, name, real)


def test_unchanged_telemetry_is_parsed_once():
	"""Two refreshes over unchanged files: the second one parses no line of the stats and query-metrics files."""
	dash()
	from smk.base import platform_compat as PC
	live()
	seen = []
	undo = counting(PC.state_files(), "iter_rows", seen)
	try:
		live()
		live()
	finally:
		undo()
	parsed = [os.path.basename(p) for p in seen if os.path.basename(p) in ("session-stats.jsonl", "sqlite-metrics.jsonl")]
	assert not parsed, parsed


def test_one_refresh_replays_the_tasks_once():
	"""Several readers of the open tasks in one request, and requests that come at the same time, share one replay."""
	dash()
	from smk.base import once
	try:
		from smk.base import reuse
		on = reuse.on
	except ImportError:
		on = contextlib.nullcontext
	from smk.dashboard import shared
	live()
	t_load = shared.ledger.t_load	# the ledger is loaded through its host
	replay = t_load.__globals__["replay"]
	if on is not contextlib.nullcontext:
		reuse._KEPT.clear()
	seen = []
	undo = counting(replay, "ledger_replay", seen)
	try:
		results = []
		for _request in range(2):
			with once.reads(), on():
				results.append(t_load())
				t_load()
	finally:
		undo()
	assert len(seen) == 1, len(seen)
	results[0][1].clear()	# a caller that changes its copy leaves the kept one alone
	with once.reads(), on():
		assert t_load()[1] == results[1][1] and results[1][1]


def test_changed_file_is_read_again():
	"""A rewritten stats file shows on the next read; rows a caller changed are not handed out again."""
	dash()
	from smk.base import reuse
	from smk.usage import reporting
	if reporting.M is None:
		reporting.M = types.SimpleNamespace(LEDGER=None)	# the master module is bound only in master.py
	path = os.path.join(F.STATE, "session-stats.jsonl")
	with reuse.on():
		rows = reporting.jsonl(path)
		assert rows
		rows[0]["planted"] = True
		assert "planted" not in reporting.jsonl(path)[0]
		old = open(path, encoding="utf-8").read()
		try:
			with open(path, "a", encoding="utf-8") as f:
				f.write(json.dumps({"planted": 1}) + "\n")
			assert len(reporting.jsonl(path)) == len(rows) + 1
		finally:
			with open(path, "w", encoding="utf-8") as f:
				f.write(old)
		assert len(reporting.jsonl(path)) == len(rows)


def test_kept_only_inside_on():
	"""A command reads anew each time; inside `on` a result lasts while the state holds and, with a maximum age, that long."""
	dash()
	from smk.base import reuse
	calls = []

	def compute():
		calls.append(1)
		return len(calls)
	assert [reuse.kept("t", 1, compute), reuse.kept("t", 1, compute)] == [1, 2]
	with reuse.on():
		assert [reuse.kept("t", 1, compute), reuse.kept("t", 1, compute), reuse.kept("t", 2, compute)] == [3, 3, 4]
		assert reuse.kept("t", 2, compute, max_age=0) == 5


def test_answers_equal_those_of_a_fresh_read():
	"""The live part with kept results equals the one read with nothing kept."""
	dash()
	from smk.base import reuse
	kept = live()
	reuse._KEPT.clear()
	assert live() == kept


if __name__ == "__main__":
	sys.exit(F.run_tests(globals()))
