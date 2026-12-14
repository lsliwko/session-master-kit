#!/usr/bin/env python3
"""Dashboard HTTP API over a real server in an isolated project copy (any OS, Python 3.8+, stdlib only).

Starts dashboard.py on a free port (never 8765) inside a temporary copy of the kit with its own state folder, then drives the
POST routes (q-answer, q-close, t-add, t-edit, t-pause, t-resume, t-prioritize, t-close, general-settings, improvement-comment,
kit-upgrade guards) and the request guards (bad JSON, non-object JSON, oversize body, wrong Origin/Host, unknown route, stale
fence). Every state change is cross-checked against the CLI views (`q-list`, `t-list`). A second server on the same port must
fail to start. Usage: python3 test-kit-dashboard-api.py KIT_PROJECT_ROOT"""
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
T = tempfile.mkdtemp(prefix="kitdashapi-")
P = os.path.join(T, "proj")
fails = 0


def ok(cond, what):
	"""Print PASS/FAIL for one check and count failures."""
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	if not cond:
		fails += 1


def free_port():
	"""Return a free TCP port on 127.0.0.1."""
	with socket.socket() as s:
		s.bind(("127.0.0.1", 0))
		return s.getsockname()[1]


shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", "tests", "bench"))
D = os.path.join(T, "docs")
os.makedirs(D)
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=P, SESSION_MASTER_PROJECT_DIR=P, CLAUDE_MASTER_DIR=os.path.join(T, "state"),
           SESSION_MASTER_DIR=os.path.join(T, "state"), CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1",
           MASTER_NO_STATS="1", MASTER_QUESTIONS_FILE=os.path.join(D, "q.md"), MASTER_TASKS_FILE=os.path.join(D, "t.md"),
           MASTER_LEDGER_FILE=os.path.join(D, "l.jsonl"), SESSION_MASTER_KIT_LEDGER_OK="1", AGY_BIN="none",
           SMK_QUOTA_CACHE_ONLY="1", PYTHONIOENCODING="utf-8")
ENV.pop("MASTER_TASK_PROJECT", None)
MASTER = os.path.join(P, "session-master-kit", "master.py")
DASH = os.path.join(P, "session-master-kit", "dashboard.py")


def cli(*args):
	"""Run master.py ARGS in the isolated project; return (exit code, stdout + stderr)."""
	r = subprocess.run([sys.executable, "-I", MASTER] + list(args), capture_output=True, env=ENV, cwd=P, timeout=120)
	return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


def start(port):
	"""Start the dashboard server on PORT in the isolated project; return the process."""
	return subprocess.Popen([sys.executable, "-I", DASH, "--port", str(port)], env=ENV, cwd=P,
	                        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def call(port, method, path, body=None, headers=None, raw=None):
	"""Send one HTTP request with a JSON BODY (or RAW bytes); return (status, parsed JSON or text)."""
	h = {"Host": f"127.0.0.1:{port}"}
	h.update(headers or {})
	data = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
	c = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
	try:
		c.putrequest(method, path, skip_host=True)
		for k, v in h.items():
			c.putheader(k, v)
		c.putheader("Content-Length", str(len(data)))
		c.endheaders(data or None)
		r = c.getresponse()
		text = r.read().decode("utf-8", "replace")
	finally:
		c.close()
	try:
		return r.status, json.loads(text)
	except ValueError:
		return r.status, text


PORT = free_port()
assert PORT != 8765
cli("ledger-import")
cli("q-add", "--title", "Ship it", "--default", "a", "Ship? (a) yes (b) no")	# Q1
cli("q-add", "--title", "Close me", "--default", "a", "Close? (a) yes (b) no")	# Q2
cli("t-add", "--title", "Seed task", "first seed task")	# T1
cli("t-add", "--title", "Second task", "second seed task")	# T2
cli("claim", "dashapi")
proc = start(PORT)
try:
	for _ in range(150):
		try:
			if call(PORT, "GET", "/api/server-id")[0] == 200:
				break
		except OSError:
			time.sleep(0.2)
	else:
		ok(False, "dashboard started")
		raise SystemExit(1)
	ORIGIN = {"Origin": f"http://127.0.0.1:{PORT}"}
	_, sid = call(PORT, "GET", "/api/server-id")
	SID = sid["server_id"]

	def post(route, body, origin=True):
		"""POST BODY to ROUTE with the same-origin header unless ORIGIN is False."""
		return call(PORT, "POST", "/api/" + route, body, ORIGIN if origin else {})

	# --- GET routes
	st, snap = call(PORT, "GET", "/api/snapshot")
	ok(st == 200 and isinstance(snap, dict) and "open_tasks" in snap, "GET /api/snapshot is a JSON snapshot")
	ok(call(PORT, "GET", "/api/nothing")[0] == 404, "unknown GET route is 404")
	ok(call(PORT, "GET", "/api/agent-output?name=no-such-agent")[0] == 404, "unknown agent output is 404")
	ok(call(PORT, "GET", "/")[0] == 200, "GET / renders the page")

	# --- request guards
	ok(post("nothing", {"a": 1})[0] == 404, "unknown POST route is 404")
	ok(call(PORT, "POST", "/api/t-add", raw=b"{not json", headers=ORIGIN)[0] == 400, "invalid JSON body is 400")
	ok(call(PORT, "POST", "/api/t-add", raw=b"[1, 2]", headers=ORIGIN)[0] == 400, "JSON array body is 400")
	ok(call(PORT, "POST", "/api/t-add", raw=b"\xff\xfe\x00", headers=ORIGIN)[0] == 400, "non-UTF-8 body is 400")
	ok(call(PORT, "POST", "/api/t-add", raw=b"", headers=ORIGIN)[0] == 400, "empty body is 400")
	big = json.dumps({"title": "OversizeTask", "pad": "y" * 20000}).encode()
	ok(call(PORT, "POST", "/api/t-add", raw=big, headers=ORIGIN)[0] == 400, "oversize body (> 16384 bytes) is 400")
	ok(post("t-add", {"title": "NoOriginTask"}, origin=False)[0] == 200, "no Origin header (curl style) is accepted on a non-sensitive route")
	ok(call(PORT, "POST", "/api/t-add", {"title": "evil"}, {"Origin": "http://evil.example"})[0] == 403, "foreign Origin is 403")
	ok(call(PORT, "POST", "/api/t-add", {"title": "evil"}, dict(ORIGIN, Host="evil.example"))[0] == 403, "foreign Host is 403")
	ok(call(PORT, "POST", "/api/shutdown", {"server_id": SID})[0] == 403, "shutdown without Origin is 403")
	ok(proc.poll() is None, "server alive after refused requests")
	rc, out = cli("t-list")
	ok("evil" not in out and "OversizeTask" not in out and "NoOriginTask" in out, "refused requests (also the oversize one) created no task; the Origin-less one did")

	# --- questions
	st, r = post("q-answer", {"id": 1, "answer": "go with a"})
	ok(st == 200 and r.get("ok"), f"q-answer ok: {st} {r}")
	rc, out = cli("q-list")
	ok("Q1 " not in out and "Q2 " in out, "q-list no longer shows answered Q1 but still Q2")
	ok(post("q-answer", {"id": 1, "answer": "again"})[0] == 400, "answering an already answered question is 400")
	ok(post("q-answer", {"id": "x", "answer": "a"})[0] == 400, "q-answer with a non-numeric id is 400")
	ok(post("q-answer", {"id": 0, "answer": "a"})[0] == 400, "q-answer id 0 is 400")
	ok(post("q-answer", {"id": 2, "answer": "   "})[0] == 400, "q-answer with a blank answer is 400")
	ok(post("q-answer", {"id": 2, "answer": "z" * 4001})[0] == 400, "q-answer over 4000 characters is 400")
	ok(post("q-answer", {"id": 99, "answer": "a"})[0] == 400, "q-answer for an unknown question is 400")
	st, r = post("q-close", {"id": 2, "reason": "not needed"})
	ok(st == 200 and r.get("ok"), f"q-close ok: {st} {r}")
	rc, out = cli("q-list")
	ok("Q2 " not in out, "q-list empty of open questions after q-close")
	ok(post("q-close", {"id": 2})[0] == 400, "q-close of a closed question is 400")

	# --- tasks
	st, r = post("t-add", {"title": "From dashboard", "description": "via api", "importance": "high"})
	ok(st == 200 and r.get("ok"), f"t-add ok: {st} {r}")
	rc, out = cli("t-list")
	ok("From dashboard" in out, "t-list shows the dashboard task")
	ok(post("t-add", {"title": ""})[0] == 400, "t-add with an empty title is 400")
	ok(post("t-add", {"title": "x" * 201})[0] == 400, "t-add title over 200 characters is 400")
	ok(post("t-add", {"title": "bad", "importance": "urgent"})[0] == 400, "t-add with unknown importance is 400")
	ok(post("t-add", {"title": "bad", "description": "d" * 4001})[0] == 400, "t-add description over 4000 characters is 400")
	ok(post("t-add", {"title": "bad", "provider": "no-such-provider"})[0] == 400, "t-add with unknown provider is 400")
	ok(post("t-add", {"title": "bad", "category": "-x"})[0] == 400, "t-add category starting with a dash is 400")
	st, r = post("t-add", {"title": "--title injected", "description": "-- starts with dash"})
	ok(st == 200, "t-add title or description starting with dashes is stored literally, not parsed as flags")
	rc, out = cli("t-list")
	ok("--title injected" in out, "dash-leading title is in t-list")

	st, r = post("t-pause", {"id": 1})
	ok(st == 200 and r.get("ok"), f"t-pause ok: {st} {r}")
	rc, out = cli("t-list")
	ok("paused" in out.lower(), "t-list reflects the pause of T1: " + out[:120])
	st, r = post("t-resume", {"id": 1})
	ok(st == 200 and r.get("ok"), f"t-resume ok: {st} {r}")
	ok(post("t-pause", {"id": "abc"})[0] == 400, "t-pause with an invalid id is 400")
	ok(post("t-pause", {"id": 999})[0] == 400, "t-pause of an unknown task is 400")

	st, r = post("t-prioritize", {"id": 2})
	ok(st == 200 and r.get("importance") in ("high", "medium"), f"t-prioritize raises importance: {st} {r}")
	first = r.get("importance")
	order = ["low", "medium", "high", "critical"]
	for _ in range(4):
		st, r = post("t-prioritize", {"id": 2})
	ok(st == 200 and r.get("importance") == "critical" and r.get("already_max"), f"t-prioritize stops at critical: {r}")
	ok(first in order, "first prioritize step is a valid importance")
	ok(post("t-prioritize", {"id": 999})[0] == 400, "t-prioritize of an unknown task is 400")

	st, r = post("t-edit", {"id": 2, "title": "Second renamed", "description": "new text"})
	ok(st == 200 and r.get("ok"), f"t-edit ok: {st} {r}")
	rc, out = cli("t-list")
	ok("Second renamed" in out, "t-list shows the edited title")
	ok(post("t-edit", {"id": 2, "title": "", "description": "x"})[0] == 400, "t-edit with an empty title is 400")
	ok(post("t-edit", {"id": 2, "title": "t" * 201, "description": "x"})[0] == 400, "t-edit title over 200 characters is 400")
	ok(post("t-edit", {"id": 2, "title": "ok", "description": "x", "importance": "urgent"})[0] == 400, "t-edit with invalid importance is 400")
	ok(post("t-edit", {"id": 2, "title": "ok", "description": "x", "version": "stale"})[0] == 400, "t-edit with a stale version is 400")
	ok(post("t-edit", {"id": 999, "title": "ok", "description": "x"})[0] == 400, "t-edit of an unknown task is 400")

	st, r = post("t-close", {"id": 1, "outcome": "done", "result": "finished by api"})
	ok(st == 200 and r.get("ok"), f"t-close ok: {st} {r}")
	rc, out = cli("t-list")
	ok("Seed task" not in out, "closed task T1 is gone from t-list")
	ok(post("t-close", {"id": 1})[0] == 400, "t-close of a closed task is 400")
	ok(post("t-close", {"id": 999})[0] == 400, "t-close of an unknown task is 400")

	# --- settings
	st, r = post("general-settings", {"enabled_providers": ["no-such-provider"]})
	ok(st == 400, "general-settings with an unknown provider is 400")
	ok(post("general-settings", {"enabled_providers": "claude"})[0] == 400, "general-settings with a non-list is 400")
	ok(post("general-settings", {"enabled_providers": []})[0] == 400, "general-settings with an empty provider list is 400")
	st, r = post("general-settings", {"follow_master_only": True})
	ok(st == 200, f"general-settings follow_master_only ok: {st}")
	ok(post("provider-quota", {"provider": "no-such-provider", "remaining_pct": 50})[0] == 400, "provider-quota unknown provider is 400")

	# --- guarded same-origin routes
	ok(post("improvement-comment", {"id": "bad", "text": "x"})[0] == 400, "improvement-comment with a bad id is 400")
	ok(post("improvement-comment", {"id": "MI-1", "text": " "})[0] == 400, "improvement-comment with blank text is 400")
	st, r = post("improvement-comment", {"id": "MI-1", "text": "note", "server_id": "stale", "fence": 1})
	ok(st == 409, f"improvement-comment with a stale server id/fence is 409: {st}")
	st, r = post("kit-upgrade", {"server_id": "stale"})
	ok(st == 409, f"kit-upgrade with a stale server id is 409: {st}")
	ok(call(PORT, "POST", "/api/kit-upgrade", {"server_id": SID}, {"Origin": "http://evil.example"})[0] == 403, "kit-upgrade from a foreign Origin is 403")
	ok(call(PORT, "POST", "/api/restart", {"server_id": SID}, {})[0] == 403, "restart without Origin is 403")
	ok(post("shutdown", {"server_id": "stale"})[0] == 409, "shutdown with a stale server id is 409")
	ok(proc.poll() is None, "server alive after all refused same-origin requests")

	# --- second server on the same port
	second = start(PORT)
	try:
		second.wait(timeout=20)
		ok(second.returncode not in (0, None), f"second server on the busy port fails to start (exit {second.returncode})")
	except subprocess.TimeoutExpired:
		second.kill()
		ok(False, "second server on the busy port exited")
	ok(proc.poll() is None and call(PORT, "GET", "/api/server-id")[0] == 200, "first server still serves after the failed second start")

	# --- clean shutdown
	st, r = post("shutdown", {"server_id": SID})
	ok(st == 202, f"shutdown with the right id and origin is 202: {st}")
	try:
		ok(proc.wait(timeout=20) == 0, "server exits 0 after shutdown")
	except subprocess.TimeoutExpired:
		ok(False, "server exits after shutdown")
finally:
	if proc.poll() is None:
		proc.terminate()
		try:
			proc.wait(timeout=10)
		except subprocess.TimeoutExpired:
			proc.kill()
			proc.wait()
	subprocess.run([sys.executable, "-I", MASTER, "release"], env=ENV, cwd=P, capture_output=True, timeout=60)
	shutil.rmtree(T, ignore_errors=True)
print("FAILS:", fails)
sys.exit(1 if fails else 0)
