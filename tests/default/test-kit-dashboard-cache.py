#!/usr/bin/env python3
"""Dashboard snapshot cache: the expensive parts of collect_snapshot are reused while the files they read are unchanged.

Covered: a changed file gives new data on the next read (also the same size with a new mtime), a deleted file, a consumer that
mutates its result does not change the cache, the minute bucket of the 24 h / 7 d windows rolls over, two threads, a failing key
falls back to computing, and the snapshot with the cache equals the snapshot without it (fixture project, live fields excluded).
Usage: python3 test-kit-dashboard-cache.py KIT_PROJECT_ROOT"""
import json
import os
import sys
import tempfile
import threading
import time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

os.environ.setdefault("DASHFIX_PLUGINS", "")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dashfix as F  # noqa: E402

_D = []


def dash():
	"""The dashboard module of the fixture project, loaded once in this process (environment of the fixture, no stats recording)."""
	if not _D:
		F.build()
		os.environ.update(F.ENV)
		sys.path.insert(0, F.KIT)
		mod = tkit.load_path("dash_cache_test", F.DASH)
		_D.append(mod)
	return _D[0]


def snap(cache=True):
	"""A JSON-normalised snapshot, with the cache or with a pass-through in place of it."""
	d = dash()
	real = d.__dict__.setdefault("_real_cached_part", d._cached_part)
	d._cached_part = real if cache else (lambda name, key, compute: compute())
	try:
		return json.loads(json.dumps(d.collect_snapshot(), default=str))
	finally:
		d._cached_part = real


def paths(a, b, path=""):
	"""The paths (list items collapsed) at which A and B differ."""
	if isinstance(a, dict) and isinstance(b, dict):
		out = set()
		for k in set(a) | set(b):
			out |= paths(a.get(k), b.get(k), path + "/" + str(k))
		return out
	if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
		out = set()
		for x, y in zip(a, b):
			out |= paths(x, y, path + "[]")
		return out
	return set() if a == b else {path}


def test_snapshot_with_cache_equals_without():
	"""Cache vs no cache on the fixture: only the paths that also differ between two uncached calls (live fields) may differ."""
	snap(True)
	n1, n2 = snap(False), snap(False)
	c = snap(True)
	live = paths(n1, n2) | paths(n2, snap(False))
	extra = {p for p in paths(n2, c) - live if "probe_" not in p}
	assert not extra, sorted(extra)


def test_changed_file_gives_new_data_same_size_new_mtime():
	"""window_breakdowns reads session-stats.jsonl: a same-size edit with a new mtime shows on the next read; restoring it too."""
	stats = os.path.join(F.STATE, "session-stats.jsonl")
	before = snap(True)["tokens_by_agent"]
	old = open(stats, encoding="utf-8").read()
	st = os.stat(stats)
	assert '"fresh": 10000,' in old
	new = old.replace('"fresh": 10000,', '"fresh": 90000,')
	assert len(new) == len(old)
	try:
		with open(stats, "w", encoding="utf-8") as f:
			f.write(new)
		os.utime(stats, ns=(st.st_atime_ns, st.st_mtime_ns + 7_000_000_000))
		after = snap(True)["tokens_by_agent"]
		assert after != before, "same size + new mtime was not seen"
		assert after == snap(False)["tokens_by_agent"]
	finally:
		with open(stats, "w", encoding="utf-8") as f:
			f.write(old)
		os.utime(stats, ns=(st.st_atime_ns, st.st_mtime_ns + 9_000_000_000))
	assert snap(True)["tokens_by_agent"] == before


def test_deleted_file_changes_the_key():
	"""A missing file has its own signature (None, None): deleting a source recomputes, recreating it recomputes again."""
	d = dash()
	with tempfile.TemporaryDirectory() as tmp:
		p = os.path.join(tmp, "a.jsonl")
		open(p, "w").write("1\n")
		calls = []
		key = lambda: d._file_sig(p)
		d._cached_part("t-del", key(), lambda: calls.append(1) or "v1")
		assert d._cached_part("t-del", key(), lambda: calls.append(1) or "v2") == "v1" and len(calls) == 1
		os.remove(p)
		assert d._cached_part("t-del", key(), lambda: calls.append(1) or "gone") == "gone" and len(calls) == 2
		open(p, "w").write("12\n")
		assert d._cached_part("t-del", key(), lambda: calls.append(1) or "back") == "back" and len(calls) == 3


def test_consumer_mutation_does_not_leak():
	"""The caller changes the returned structure (on a hit and on the first call): the next read still returns the original."""
	d = dash()
	first = d._cached_part("t-mut", ("k",), lambda: {"rows": [{"n": 1}], "x": 1})
	first["rows"][0]["n"] = 99
	first["x"] = 2
	again = d._cached_part("t-mut", ("k",), lambda: {"rows": [{"n": 1000}], "x": 1000})
	assert again == {"rows": [{"n": 1}], "x": 1}, again
	again["rows"].append({"n": 5})
	assert d._cached_part("t-mut", ("k",), lambda: None) == {"rows": [{"n": 1}], "x": 1}


def test_minute_bucket_rollover():
	"""The report reuses its chart sample and moves the cutoffs when the chart sample refreshes."""
	d = dash()
	real_time, real_part = time.time, d._collect_window_breakdowns
	calls = []
	d._collect_window_breakdowns = lambda rows, **kwargs: calls.append(1) or real_part(rows, **kwargs)
	base = (int(real_time() // 60) + 5) * 60 + 10	# a fixed second inside a minute
	try:
		d.time.time = lambda: float(base)
		snap(True)
		n = len(calls)
		d.time.time = lambda: float(base + 10)
		snap(True)
		assert len(calls) == n, "recomputed within the lifetime of the chart sample"
		d.time.time = lambda: float(base + 30)
		snap(True)
		assert len(calls) == n + 1, "not recomputed when the chart sample expired"
	finally:
		d.time.time = real_time
		d._collect_window_breakdowns = real_part


def test_ledger_invalidates_both_snapshots():
	"""A write outside the server changes the next read even within the same clock tick."""
	from unittest import mock
	d = dash()
	api = d._load("dashboard_api_v2")
	api.bind(vars(d))
	from smk.dashboard import shared
	with tempfile.TemporaryDirectory() as tmp, mock.patch.object(api, "time") as clock, \
	     mock.patch.object(shared.ledger, "ledger_path", return_value=os.path.join(tmp, "ledger.jsonl")), \
	     mock.patch.object(d, "live_snapshot", side_effect=[{"id": 1}, {"id": 3}]) as live, \
	     mock.patch.object(d, "shared_snapshot", side_effect=[{"id": 2}, {"id": 4}]) as full:
		clock.time.return_value = 100
		assert api._live_snapshot() == api._live_snapshot() == {"id": 1}
		with open(shared.ledger.ledger_path(), "w") as f:
			f.write("{}\n")
		assert api._snapshot() == api._live_snapshot() == {"id": 2}
		with open(shared.ledger.ledger_path(), "a") as f:
			f.write("{}\n")
		assert api._live_snapshot() == {"id": 3}
		assert api._snapshot()["id"] == 3
		assert live.call_count == full.call_count == 2


def test_two_threads():
	"""Two threads asking at once get the same, complete result; a later read is served from the cache without computing."""
	d = dash()
	calls, out, errors = [], [], []
	gate = threading.Barrier(2)

	def work():
		"""One reader."""
		try:
			gate.wait()
			out.append(d._cached_part("t-thr", ("k",), lambda: (calls.append(1), {"v": [1, 2, 3]})[1]))
		except Exception as exc:
			errors.append(exc)

	ts = [threading.Thread(target=work) for _ in range(2)]
	for t in ts:
		t.start()
	for t in ts:
		t.join()
	assert not errors and out == [{"v": [1, 2, 3]}] * 2, (errors, out)
	n = len(calls)
	assert d._cached_part("t-thr", ("k",), lambda: calls.append(1)) == {"v": [1, 2, 3]} and len(calls) == n


def test_cache_error_recomputes():
	"""A part whose value cannot be copied (or a broken entry) is computed again; it never raises."""
	d = dash()
	lock = threading.Lock()	# a lock cannot be deep-copied
	assert d._cached_part("t-err", ("k",), lambda: lock) is lock
	d._SNAP_CACHE["t-err2"] = 5	# malformed entry
	assert d._cached_part("t-err2", ("k",), lambda: 7) == 7


if __name__ == "__main__":
	sys.exit(F.run_tests(globals()))
