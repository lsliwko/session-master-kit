#!/usr/bin/env python3
"""The speed log of the dashboard (smk/upkeep/perf.py): lines, limits, faults, the warning and the report, and the refusals of
POST /api/v2/perf. No server, no timing: every time is given.
Usage: python3 test-kit-perf.py KIT_PROJECT_ROOT"""
import json
import os
import subprocess
import sys
import tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401
import dashfix as F  # noqa: E402

sys.path.insert(0, os.path.join(F.SRC, "session-master-kit"))
from smk.upkeep import perf  # noqa: E402

NOW = 1_800_000_000.0
NAMES = ("tasks", "locks", "usage")


def _state():
	folder = tempfile.mkdtemp(prefix="kitperf-", dir=F.TMP)
	return folder


def _log(state=None, **kw):
	posts = []
	kw.setdefault("names", NAMES)
	return perf.Log(state or _state(), "1.2.3", post=posts.append, **kw), posts


def _text(state):
	return "".join(open(p, encoding="utf-8").read() for _, p in perf._day_files(state))


def _bundle(**kw):
	return dict({"page": "0123abcd"}, **kw)


def test_settings():
	assert perf.settings({}) == (True, 5.0)
	assert perf.settings({"dashboard": {"perf_log": False, "perf_warn_seconds": 0}}) == (False, 0.0)
	assert perf.settings({"dashboard": {"perf_warn_seconds": 2}}) == (True, 2.0)
	for bad in (-1, "3", True, float("nan"), float("inf")):
		assert perf.settings({"dashboard": {"perf_warn_seconds": bad}}) == (True, 5.0), bad


def test_line_and_report():
	log, _ = _log()
	for i in range(1, 101):
		log.add("tasks", i / 1000, own=i / 2000, wait=i / 4000, size=3000, memory=i % 2 == 0, failed=i == 7)
	log.bundle(_bundle(first=[800], all=[2000], refresh=[100, 200, 900], age=[1000], timeouts={"usage": 2}, errors=[["TypeError", "app.js", 12]]))
	log.flush(NOW)
	rows = perf.read(log.state, NOW - 10, NOW + 10)
	assert len(rows) == 1 and rows[0]["v"] == "1.2.3", rows
	assert rows[0]["s"]["tasks"] == [100, 50, 95, 100, 48, 25, 3, 50, 1], rows[0]["s"]
	got = perf.report(log.state, 1, NOW)
	tasks = next(p for p in got["period"]["panels"] if p["name"] == "tasks")
	assert (tasks["count"], tasks["median"], tasks["p95"], tasks["longest"], tasks["failed"]) == (100, 50, 95, 100, 1), tasks
	assert got["period"]["page"]["refresh"] == {"count": 3, "median": 200, "p95": 900, "longest": 900}
	assert got["period"]["timeouts"] == 2 and got["period"]["errors"][0]["line"] == 12
	assert got["by_version"][0]["version"] == "1.2.3" and got["now"]["minutes"] == 1
	text = "\n".join(perf.lines(got))
	assert "Page refresh:     0.20 / 0.90 / 0.90 s (3)" in text and "app.js:12" in text and "1.2.3" in text, text
	view = perf.view(log.state, True, 5.0, NOW)
	assert view["minutes"] == 1 and view["timeouts"] == 2 and view["rows"][0]["name"] == "tasks", view


def test_versions_and_days_compared():
	state = _state()
	for days, version, ms in ((2, "1.0.0", 100), (0, "1.1.0", 4000)):
		log, _ = _log(state)
		log.version = version
		log.bundle(_bundle(refresh=[ms]))
		log.flush(NOW - days * 86400)
	got = perf.report(state, 1, NOW)
	assert [(r["version"], r["refresh"]["p95"]) for r in got["by_version"]] == [("1.0.0", 100), ("1.1.0", 4000)], got["by_version"]
	assert len(got["by_day"]) == 2 and got["period"]["page"]["refresh"]["count"] == 1


def test_no_contents_in_log():
	log, _ = _log()
	secret = "SECRET /Users/someone project"
	for bad in (_bundle(extra=secret), _bundle(timeouts={secret: 1}), _bundle(errors=[[secret, "app.js", 1]]),
	            _bundle(errors=[["Error", secret, 1]]), _bundle(errors=[["Error", "app.js", secret]]), _bundle(errors=[["Error", "app.js", 1, secret]]),
	            _bundle(refresh=[secret]), {"page": secret}, _bundle(refresh=[-1]), _bundle(refresh=[True]), _bundle(refresh=[10 ** 9]),
	            _bundle(refresh=[1] * (perf.PAGE_LIST_MAX + 1)), _bundle(errors=[["Error", "app.js", 1]] * (perf.ERRORS_MAX + 1)),
	            _bundle(timeouts=[1]), _bundle(first="1"), [], "x"):
		try:
			log.bundle(bad)
		except ValueError:
			continue
		raise AssertionError("taken: %r" % (bad,))
	log.flush(NOW)
	assert "SECRET" not in _text(log.state) and "p" not in perf.read(log.state, 0, NOW + 1)[0]


def test_size_of_a_day_and_retention():
	log, _ = _log()
	old, perf.DAY_BYTES = perf.DAY_BYTES, 600
	try:
		for i in range(50):
			log.add("tasks", 0.1)
			log.flush(NOW + i)
		assert 300 < len(_text(log.state)) <= 600, len(_text(log.state))
	finally:
		perf.DAY_BYTES = old
	state = _state()
	for days in (0, 13, 14, 40):
		log, _ = _log(state)
		log.add("tasks", 0.1)
		log.flush(NOW - days * 86400)
	assert len(perf.prune(state, NOW, dry=True)) == 2 and len(perf._day_files(state)) == 4
	perf.prune(state, NOW)
	assert len(perf._day_files(state)) == 2


def test_a_busy_day_fits():
	log, _ = _log(names=())
	for name in ["panel-name-%02d" % i for i in range(16)] + ["data-live", "data-stats", "get_meta", "get_task"]:
		for _ in range(12):
			log.add(name, 12.3, own=4.5, wait=1.2, size=90000)
	log.bundle(_bundle(first=[12000], all=[20000], refresh=[900] * 12, age=[9000] * 12))
	log.flush(NOW)
	assert len(_text(log.state)) * 1440 <= perf.DAY_BYTES, len(_text(log.state))


def test_faults_only_lose_lines():
	blocked = os.path.join(_state(), "file")
	with open(blocked, "w", encoding="utf-8") as f:
		f.write("x")
	log, _ = _log(blocked)
	log.add("tasks", 0.1)
	log.flush(NOW)	# the state folder cannot be made: nothing raises
	log, _ = _log(loop=lambda: 1 / 0)
	log.add("tasks", 0.1)
	log.flush(NOW)	# a fault inside the log stays inside
	log, _ = _log()
	log.add("tasks", 0.1)
	log.flush(NOW)
	path = perf._day_files(log.state)[0][1]
	with open(path, "a", encoding="utf-8") as f:
		f.write('{"t": 1\n[1]\n{"t":2,"v":"x","s":{},"sys":[1]}\n{"cut')
	log.add("tasks", 0.1)
	log.flush(NOW + 1)
	assert len(perf.read(log.state, 0, NOW + 10)) == 2


def test_off():
	log, _ = _log(on=False)
	log.add("tasks", 9)
	log.bundle(_bundle(refresh=[9000]))
	log.flush(NOW)
	log.start()
	log.stop()
	assert not os.path.exists(os.path.join(log.state, perf.FOLDER))
	assert perf.view(log.state, False, 5.0, NOW + 100)["on"] is False


def _minutes(log, first, count, refresh=None, timeouts=None, own=0.2):
	for i in range(first, first + count):
		log.add("tasks", 0.1)
		log.add("locks", own)
		data = {}
		if refresh is not None:
			data["refresh"] = [refresh]
		if timeouts:
			data["timeouts"] = {"usage": timeouts}
		if data:
			log.bundle(_bundle(**data))
		log.flush(NOW + 60 * i)


def test_warning():
	log, posts = _log()
	_minutes(log, 0, 9, refresh=7000, own=6)
	assert not posts, posts
	_minutes(log, 9, 30, refresh=7000, own=6)
	assert len(posts) == 1 and "over 5 s for 10 minutes" in posts[0] and "locks (95th percentile 6.0 s)" in posts[0], posts
	_minutes(log, 39, 9, refresh=100)
	assert len(posts) == 1, posts
	_minutes(log, 48, 20, refresh=100)
	assert posts[1:] == ["Dashboard speed is good again."], posts
	_minutes(log, 68, 60, refresh=7000)	# within six hours of the first post
	assert len(posts) == 2, posts
	_minutes(log, 400, 15, refresh=7000)
	assert len(posts) == 3, posts
	again, more = _log(log.state)	# a new server remembers the post
	_minutes(again, 415, 30, refresh=7000)
	assert not more, more


def test_warning_needs_it_to_stay():
	log, posts = _log()
	for start in range(0, 60, 10):
		_minutes(log, start, 8, refresh=7000)
		_minutes(log, start + 8, 2, refresh=100)
	_minutes(log, 100, 5, refresh=7000)
	_minutes(log, 130, 5, refresh=7000)	# nobody looked in between
	_minutes(log, 200, 30, refresh=4000)	# under the limit
	assert not posts, posts


def test_warning_timeouts_and_off():
	log, posts = _log()
	_minutes(log, 0, 1, timeouts=1)
	_minutes(log, 20, 1, timeouts=1)
	_minutes(log, 40, 1, timeouts=1)
	assert not posts, posts
	_minutes(log, 42, 2, timeouts=1)
	assert len(posts) == 1 and "timed out" in posts[0], posts
	log, posts = _log(limit=0)
	_minutes(log, 0, 30, refresh=9000, timeouts=5)
	assert not posts, posts


def test_no_good_again_without_refreshes():
	log, posts = _log()
	_minutes(log, 0, 12, refresh=8000)
	_minutes(log, 12, 1, refresh=100)
	_minutes(log, 13, 30)
	assert len(posts) == 1, posts
	_minutes(log, 43, 12, refresh=100)
	assert posts[1:] == ["Dashboard speed is good again."], posts
	log, posts = _log()
	_minutes(log, 0, 12, refresh=8000)
	_minutes(log, 12, 9, refresh=100)
	_minutes(log, 21, 1)	# the tenth minute has no refresh
	assert len(posts) == 1, posts


def test_warning_stays_while_a_time_out_is_recent():
	log, posts = _log()
	_minutes(log, 0, 12, refresh=8000)
	_minutes(log, 12, 9, refresh=100)
	_minutes(log, 21, 1, refresh=100, timeouts=1)
	_minutes(log, 22, 5, refresh=100)
	assert len(posts) == 1, posts
	_minutes(log, 27, 15, refresh=100)
	assert len(posts) == 2, posts


def test_slowest_is_the_longest_own_time():
	log, posts = _log()
	for i in range(12):
		log.add("locks", 9, own=6)
		log.add("tasks", 7, own=7)
		log.bundle(_bundle(refresh=[8000]))
		log.flush(NOW + 60 * i)
	assert "slowest: tasks" in posts[0], posts


def test_damaged_page_numbers_are_left_out():
	log, _ = _log()
	log.add("tasks", 0.1)
	log.bundle(_bundle(refresh=[700]))
	log.flush(NOW)
	for page in ({"refresh": [3]}, {"refresh": ["a", 1, 2, 3]}, {"to": [1]}, {"to": {"tasks": "x"}}, {"err": [[1, 2]]}, {"err": 5}, [1], {"tn": "3"}):
		with open(perf.day_path(log.state, NOW), "a", encoding="utf-8") as f:
			f.write(json.dumps({"t": int(NOW), "v": "x", "s": {}, "sys": [0] * 7, "p": page}) + "\n")
	got = perf.report(log.state, 1, NOW)
	assert got["period"]["page"]["refresh"]["count"] == 1 and got["period"]["timeouts"] == 0 and not got["period"]["errors"], got["period"]
	assert perf.lines(got) and perf.view(log.state, True, 5.0, NOW)["minutes"] == 9


def test_fractions_are_refused():
	log, _ = _log()
	for bad in (_bundle(timeouts={"tasks": 0.9}), _bundle(errors=[["Error", "app.js", 2.6]]), _bundle(timed_out=1.5), _bundle(timed_out=-1)):
		try:
			log.bundle(bad)
		except ValueError:
			continue
		raise AssertionError("taken: %r" % (bad,))


def test_one_request_counts_once():
	log, posts = _log()
	log.bundle(_bundle(timeouts={"tasks": 1, "locks": 1, "usage": 1}, timed_out=1))
	log.flush(NOW)
	assert not posts, posts
	got = perf.report(log.state, 1, NOW)["period"]
	assert got["timeouts"] == 1 and sorted(p["timeouts"] for p in got["panels"]) == [1, 1, 1], got
	for i in (1, 2):
		log.bundle(_bundle(timeouts={"tasks": 1}, timed_out=1))
		log.flush(NOW + 60 * i)
	assert len(posts) == 1, posts


def test_marks_reach_the_log():
	log, _ = _log()
	perf.LOG = log
	try:
		marks = perf.begin()
		perf.note("name", "get_panels")
		perf.note("status", 200)
		perf.waited(0.5)
		perf.panel("tasks", 0.2, 100)
		perf.panel("locks", 0.3, 0, True)
		perf.end()
		perf.request(marks, 1.0)
		marks = perf.begin()
		perf.note("name", "get_task")
		perf.note("status", 404)
		perf.note("size", 2000)
		with perf.collecting("data-live"):
			pass
		perf.end()
		perf.request(marks, 0.1)
		perf.request(perf.begin(), 0.1)	# no route: not logged
		perf.end()
	finally:
		perf.LOG = None
	log.flush(NOW)
	got = perf.read(log.state, 0, NOW + 1)[0]["s"]
	assert sorted(got) == ["data-live", "get_task", "locks", "tasks"], got
	assert got["tasks"][1] == 1000 and got["tasks"][4] == 200 and got["tasks"][5] == 500 and got["tasks"][7:] == [1, 0], got["tasks"]
	assert got["locks"][8] == 1 and got["get_task"][6:] == [2, 0, 1], got


_DRIVER = r"""
import json, sys, os
sys.path.insert(0, sys.argv[2])
from dash_request import Client
client = Client(sys.argv[1])
from smk.upkeep import perf

def call(method, path, body=None, origin="http://127.0.0.1:8000", size=None):
	data = b"" if body is None else json.dumps(body).encode()
	headers = {"Content-Type": "application/json", **({"Origin": origin} if origin else {})}
	status, _, raw = client.request(method, "/api/v2" + path, headers, data)
	return status, raw

meta = json.loads(call("GET", "/meta")[1])["data"]
server = meta["server_id"]
good = {"server_id": server, "page": "0123abcd", "refresh": [1234], "timeouts": {"usage": 1}}
generation = client.api.D.api_core._MEMO["writes"] if hasattr(client.api.D, "api_core") else None
out = {"meta": meta["perf_log"], "good": call("POST", "/perf", good)[0], "origin": call("POST", "/perf", good, origin=None)[0],
       "foreign": call("POST", "/perf", good, origin="http://example.com")[0], "server": call("POST", "/perf", dict(good, server_id="x"))[0],
       "bad": call("POST", "/perf", dict(good, text="secret words"))[0], "huge": call("POST", "/perf", dict(good, pad="x" * 20000))[0],
       "get": call("GET", "/perf")[0], "panels": call("GET", "/panels?ids=ledger,tasks,speed")[0]}
from smk.dashboard import api_core
before = api_core._MEMO["writes"]
call("POST", "/perf", good)
out["kept"] = api_core._MEMO["writes"] == before
perf.LOG.flush()
rows = perf.read(perf.LOG.state, 0)
out["names"] = sorted({n for r in rows for n in r["s"]})
out["refresh"] = sum(r["p"]["refresh"][0] for r in rows if "p" in r)
out["text"] = open(perf.day_path(perf.LOG.state, rows[-1]["t"])).read()
print(json.dumps(out))
"""


def test_post_and_reads_through_the_api():
	"""The route refuses what the page does not send; the reads of the page are logged, the route itself is not."""
	F.build()
	tests = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
	r = subprocess.run([sys.executable, "-I", "-c", _DRIVER, F.KIT, tests], capture_output=True, env=F.ENV, cwd=F.PROJ, timeout=600)
	assert r.returncode == 0, r.stderr.decode("utf-8", "replace")[-900:]
	out = json.loads(r.stdout.decode("utf-8").splitlines()[-1])
	text = out.pop("text")
	names = out.pop("names")
	assert out == {"meta": True, "good": 200, "origin": 403, "foreign": 403, "server": 409, "bad": 400, "huge": 413, "get": 405,
	               "panels": 200, "kept": True, "refresh": 2}, out
	assert {"get_meta", "ledger", "tasks", "speed", "data-live"} <= set(names) and "post_perf" not in names, names
	assert "secret" not in text and F.PROJ not in text and "fixproj" not in text, text


def test_report_of_nothing():
	state = _state()
	assert perf.lines(perf.report(state, 1, NOW))[0].startswith("No speed data yet")
	assert perf.view(state, True, 5.0, NOW + 500)["rows"] == []


if __name__ == "__main__":
	sys.exit(F.run_tests(globals()))
