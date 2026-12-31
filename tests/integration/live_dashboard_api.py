#!/usr/bin/env python3
"""Dashboard write API (`/api/v2`) over a real server in an isolated project copy (any OS, Python 3.12+, stdlib only).

Starts dashboard.py on a free port (never 8765) inside a temporary copy of the kit with its own state folder, then drives the
write routes (question answer/close, task add/edit/pause/resume/prioritize/close, settings, note comments, kit-upgrade guards,
shutdown) and the request guards (bad JSON, non-object JSON, oversize body, wrong Origin/Host, unknown route, stale
fence). Every state change is cross-checked against the CLI views (`q-list`, `t-list`). A second server on the same port must
fail to start. Run via integration/run.py --only live-dashboard-api"""
import atexit
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kitdashapi-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
P = os.path.join(T, "proj")


ok = tkit.ok


free_port = tkit.free_port


shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", "tests", "benchmark"))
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
	r = subprocess.run([sys.executable, "-I", MASTER] + list(args), capture_output=True, env=ENV, cwd=P, timeout=600)
	return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


def start(port):
	"""Start the dashboard server on PORT in the isolated project; return the process."""
	return subprocess.Popen([sys.executable, "-I", DASH, "--port", str(port)], env=ENV, cwd=P,
	                        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def call(port, method, path, body=None, headers=None, raw=None):
	"""Send one HTTP request with a JSON BODY (or RAW bytes); return (status, parsed JSON or text)."""
	h = {"Host": f"127.0.0.1:{port}", "Content-Type": "application/json"}
	h.update(headers or {})
	data = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
	c = http.client.HTTPConnection("127.0.0.1", port, timeout=300)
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
	for _ in range(750):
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
		"""Send the write action ROUTE (question/task/settings/... action name) with BODY to its /api/v2 resource, with the same-origin header
		unless ORIGIN is False; return (status, parsed JSON)."""
		b = dict(body)
		if route == "q-answer" and b["id"] in (1, 2):
			q = call(PORT, "GET", "/api/v2/questions/%s" % b["id"])[1]["data"]
			b.update(revision=q["revision"], prompt=q.get("prompt"))
		if route in ("q-answer", "q-close"):
			method, path = "POST", "/api/v2/questions/%s/%s" % (b.pop("id"), route[2:])
		elif route in ("t-pause", "t-resume", "t-prioritize", "t-close"):
			method, path = "POST", "/api/v2/tasks/%s/%s" % (b.pop("id"), route[2:])
		elif route == "t-edit":
			method, path = "PATCH", "/api/v2/tasks/%s" % b.pop("id")
		elif route == "t-add":
			method, path = "POST", "/api/v2/tasks"
		elif route == "general-settings":
			method, path = "PATCH", "/api/v2/settings"
		elif route == "provider-quota":
			method, path = "PUT", "/api/v2/providers/%s/quota" % b.pop("provider")
		elif route == "improvement-comment":
			method, path = "POST", "/api/v2/notes/%s/comments" % b.pop("id")
		elif route == "kit-upgrade":
			method, path = "POST", "/api/v2/kit/upgrade"
		else:
			method, path = "POST", "/api/v2/server/" + route
		return call(PORT, method, path, b, ORIGIN if origin else {})

	def good(res):
		"""True for a success answer (200 or 201) with the `ok` envelope."""
		return res[0] in (200, 201) and isinstance(res[1], dict) and res[1].get("ok") is True

	def rejected(res, *codes):
		"""True when the answer is an error envelope with one of CODES (any 4xx when none is given)."""
		return (res[0] in codes if codes else 400 <= res[0] < 500) and isinstance(res[1], dict) and res[1].get("ok") is False

	# --- GET routes
	st, meta = call(PORT, "GET", "/api/v2/meta")
	ok(st == 200 and meta.get("ok") and meta["data"]["server_id"] == SID, "GET /api/v2/meta carries the server id")
	st, snap = call(PORT, "GET", "/api/v2/panels/tasks")
	ok(st == 200 and isinstance(snap["data"], dict) and "open" in snap["data"], "GET /api/v2/panels/tasks is a JSON panel")
	ok(call(PORT, "GET", "/api/nothing")[0] == 404, "unknown GET route is 404")
	ok(call(PORT, "GET", "/api/snapshot")[0] == 404, "the removed v1 snapshot route is 404")
	ok(call(PORT, "GET", "/api/v2/nothing")[0] == 404, "unknown v2 GET route is 404")
	ok(call(PORT, "GET", "/api/v2/agents/no-such-agent/output")[0] == 404, "unknown agent output is 404")
	ok(call(PORT, "GET", "/")[0] == 302 and call(PORT, "GET", "/v2/dashboard")[0] == 200, "GET / redirects, GET /v2/dashboard serves the page")

	# --- request guards
	ok(call(PORT, "POST", "/api/nothing", {"a": 1}, ORIGIN)[0] == 404, "unknown POST route is 404")
	ok(call(PORT, "POST", "/api/t-add", {"title": "old route"}, ORIGIN)[0] == 404, "the removed v1 POST route is 404")
	ok(call(PORT, "POST", "/api/v2/tasks", raw=b"{not json", headers=ORIGIN)[0] == 400, "invalid JSON body is 400")
	ok(call(PORT, "POST", "/api/v2/tasks", raw=b"[1, 2]", headers=ORIGIN)[0] == 400, "JSON array body is 400")
	ok(call(PORT, "POST", "/api/v2/tasks", raw=b"\xff\xfe\x00", headers=ORIGIN)[0] == 400, "non-UTF-8 body is 400")
	ok(call(PORT, "POST", "/api/v2/tasks", raw=b"", headers=ORIGIN)[0] == 422, "empty body creates nothing (422: title required)")
	big = json.dumps({"title": "OversizeTask", "pad": "y" * 70000}).encode()
	ok(call(PORT, "POST", "/api/v2/tasks", raw=big, headers=ORIGIN)[0] == 413, "oversize body is 413")
	ok(post("t-add", {"title": "NoOriginTask"}, origin=False)[0] == 201, "no Origin header (curl style) is accepted on a non-sensitive route")
	ok(call(PORT, "POST", "/api/v2/tasks", {"title": "evil"}, {"Origin": "http://evil.example"})[0] == 403, "foreign Origin is 403")
	ok(call(PORT, "POST", "/api/v2/tasks", {"title": "evil"}, dict(ORIGIN, Host="evil.example"))[0] == 403, "foreign Host is 403")
	ok(call(PORT, "POST", "/api/v2/server/shutdown", {"server_id": SID})[0] == 403, "shutdown without Origin is 403")
	ok(proc.poll() is None, "server alive after refused requests")
	rc, out = cli("t-list")
	ok("evil" not in out and "OversizeTask" not in out and "NoOriginTask" in out, "refused requests (also the oversize one) created no task; the Origin-less one did")

	# --- questions
	st, r = post("q-answer", {"id": 1, "answer": "go with a"})
	ok(good((st, r)), f"q-answer ok: {st} {r}")
	rc, out = cli("q-list")
	queue, notice, answer = out.partition("\nANSWERED, NOT HANDLED: ")
	ok(rc == 0 and "Q1 " not in queue and any(line.startswith("Q2 [asked ") for line in queue.splitlines()),
	   "q-list open queue shows Q2 and excludes answered Q1")
	ok(notice and answer.strip() == "Q1 Ship it: go with a", "q-list reports Q1 only in the separate unhandled-answer notice")
	ok(rejected(post("q-answer", {"id": 1, "answer": "again"})), "answering an already answered question is rejected")
	ok(rejected(post("q-answer", {"id": "x", "answer": "a"}), 400, 404), "q-answer with a non-numeric id is rejected")
	ok(rejected(post("q-answer", {"id": 0, "answer": "a"}), 400, 404), "q-answer id 0 is rejected")
	ok(rejected(post("q-answer", {"id": 2, "answer": "   "}), 422), "q-answer with a blank answer is 422")
	ok(rejected(post("q-answer", {"id": 2, "answer": "z" * 4001}), 422), "q-answer over 4000 characters is 422")
	ok(rejected(post("q-answer", {"id": 99, "answer": "a"}), 404), "q-answer for an unknown question is 404")
	st, r = post("q-close", {"id": 2, "reason": "not needed"})
	ok(good((st, r)), f"q-close ok: {st} {r}")
	rc, out = cli("q-list")
	ok("Q2 " not in out, "q-list empty of open questions after q-close")
	ok(rejected(post("q-close", {"id": 2})), "q-close of a closed question is rejected")

	# --- tasks
	st, r = post("t-add", {"title": "From dashboard", "description": "via api", "importance": "high"})
	ok(good((st, r)), f"t-add ok: {st} {r}")
	rc, out = cli("t-list")
	ok("From dashboard" in out, "t-list shows the dashboard task")
	ok(rejected(post("t-add", {"title": ""}), 422), "t-add with an empty title is 422")
	ok(rejected(post("t-add", {"title": "x" * 201}), 422), "t-add title over 200 characters is 422")
	ok(rejected(post("t-add", {"title": "bad", "importance": "urgent"}), 422), "t-add with unknown importance is 422")
	ok(rejected(post("t-add", {"title": "bad", "description": "d" * 4001}), 422), "t-add description over 4000 characters is 422")
	ok(rejected(post("t-add", {"title": "bad", "provider": "no-such-provider"}), 422), "t-add with unknown provider is 422")
	ok(rejected(post("t-add", {"title": "bad", "category": "-x"}), 422), "t-add category starting with a dash is 422")
	st, r = post("t-add", {"title": "--title injected", "description": "-- starts with dash"})
	ok(st == 201, "t-add title or description starting with dashes is stored literally, not parsed as flags")
	rc, out = cli("t-list")
	ok("--title injected" in out, "dash-leading title is in t-list")

	st, r = post("t-pause", {"id": 1})
	ok(good((st, r)), f"t-pause ok: {st} {r}")
	rc, out = cli("t-list")
	ok("paused" in out.lower(), "t-list reflects the pause of T1: " + out[:120])
	st, r = post("t-resume", {"id": 1})
	ok(good((st, r)), f"t-resume ok: {st} {r}")
	ok(rejected(post("t-pause", {"id": "abc"}), 400), "t-pause with an invalid id is 400")
	ok(rejected(post("t-pause", {"id": 999}), 404), "t-pause of an unknown task is 404")

	st, r = post("t-prioritize", {"id": 2})
	ok(st == 200 and r["data"].get("importance") in ("high", "medium"), f"t-prioritize raises importance: {st} {r}")
	first = r["data"].get("importance")
	order = ["low", "medium", "high", "critical"]
	for _ in range(4):
		st, r = post("t-prioritize", {"id": 2})
	ok(st == 200 and r["data"].get("importance") == "critical" and r["data"].get("already_max"), f"t-prioritize stops at critical: {r}")
	ok(first in order, "first prioritize step is a valid importance")
	ok(rejected(post("t-prioritize", {"id": 999}), 404), "t-prioritize of an unknown task is 404")

	edit = {"id": 2, "title": "Second renamed", "description": "new text"}
	version = call(PORT, "GET", "/api/v2/tasks/2")[1]["data"]["edit_version"]
	ok(rejected(post("t-edit", edit), 400), "t-edit without a version is 400")
	st, r = post("t-edit", dict(edit, version=version))
	ok(good((st, r)), f"t-edit ok: {st} {r}")
	rc, out = cli("t-list")
	ok("Second renamed" in out, "t-list shows the edited title")
	current = call(PORT, "GET", "/api/v2/tasks/2")[1]["data"]["edit_version"]
	ok(current != version, "t-edit changes the edit version")
	ok(rejected(post("t-edit", dict(edit, version=current, title="")), 422), "t-edit with an empty title is 422")
	ok(rejected(post("t-edit", dict(edit, version=current, title="t" * 201)), 422), "t-edit title over 200 characters is 422")
	ok(rejected(post("t-edit", dict(edit, version=current, importance="urgent")), 422), "t-edit with invalid importance is 422")
	ok(rejected(post("t-edit", dict(edit, version=version, title="Stale edit")), 409), "t-edit with the previous version is 409")
	ok(rejected(post("t-edit", dict(edit, version="stale")), 409, 422), "t-edit with an invalid version is rejected")
	ok(rejected(post("t-edit", {"id": 999, "title": "ok", "description": "x"}), 404), "t-edit of an unknown task is 404")

	st, r = post("t-close", {"id": 1, "outcome": "done", "result": "finished by api"})
	ok(good((st, r)), f"t-close ok: {st} {r}")
	rc, out = cli("t-list")
	ok("Seed task" not in out, "closed task T1 is gone from t-list")
	ok(rejected(post("t-close", {"id": 1}), 409), "t-close of a closed task is 409")
	ok(rejected(post("t-close", {"id": 999}), 404), "t-close of an unknown task is 404")
	ok(rejected(post("t-close", {"id": 2, "outcome": "bogus"}), 400), "t-close with an unknown outcome is 400")

	# --- settings
	st, r = post("general-settings", {"enabled_providers": ["no-such-provider"]})
	ok(rejected((st, r), 422), "general-settings with an unknown provider is 422")
	ok(rejected(post("general-settings", {"enabled_providers": "claude"}), 422), "general-settings with a non-list is 422")
	ok(rejected(post("general-settings", {"enabled_providers": []}), 422), "general-settings with an empty provider list is 422")
	ok(rejected(post("general-settings", {"bogus": 1}), 400), "general-settings with an unknown key is 400")
	st, r = post("general-settings", {"follow_master_only": True})
	ok(st == 200, f"general-settings follow_master_only ok: {st}")
	ok(rejected(post("provider-quota", {"provider": "no-such-provider", "remaining_pct": 50}), 404), "provider-quota unknown provider is 404")

	# --- guarded same-origin routes
	ok(rejected(post("improvement-comment", {"id": "bad", "text": "x", "server_id": SID, "fence": 1}), 400), "improvement-comment with a bad id is 400")
	ok(rejected(post("improvement-comment", {"id": "MI-1", "text": " ", "server_id": SID, "fence": 1}), 400), "improvement-comment with blank text is 400")
	st, r = post("improvement-comment", {"id": "MI-1", "text": "note", "server_id": "stale", "fence": 1})
	ok(st == 409, f"improvement-comment with a stale server id is 409: {st}")
	st, r = post("improvement-comment", {"id": "MI-1", "text": "note", "server_id": SID, "fence": 987654})
	ok(st == 409, f"improvement-comment with a stale fence is 409: {st}")
	st, r = post("kit-upgrade", {"server_id": "stale"})
	ok(st == 409, f"kit-upgrade with a stale server id is 409: {st}")
	ok(call(PORT, "POST", "/api/v2/kit/upgrade", {"server_id": SID}, {"Origin": "http://evil.example"})[0] == 403, "kit-upgrade from a foreign Origin is 403")
	ok(call(PORT, "POST", "/api/v2/server/restart", {"server_id": SID}, {})[0] == 403, "restart without Origin is 403")
	ok(post("shutdown", {"server_id": "stale"})[0] == 409, "shutdown with a stale server id is 409")
	ok(proc.poll() is None, "server alive after all refused same-origin requests")

	# --- second server on the same port
	second = start(PORT)
	try:
		second.wait(timeout=100)
		ok(second.returncode not in (0, None), f"second server on the busy port fails to start (exit {second.returncode})")
	except subprocess.TimeoutExpired:
		second.kill()
		ok(False, "second server on the busy port exited")
	ok(proc.poll() is None and call(PORT, "GET", "/api/server-id")[0] == 200, "first server still serves after the failed second start")

	# --- clean shutdown
	st, r = post("shutdown", {"server_id": SID})
	ok(st == 202, f"shutdown with the right id and origin is 202: {st}")
	try:
		ok(proc.wait(timeout=100) == 0, "server exits 0 after shutdown")
	except subprocess.TimeoutExpired:
		ok(False, "server exits after shutdown")
finally:
	if proc.poll() is None:
		proc.terminate()
		try:
			proc.wait(timeout=50)
		except subprocess.TimeoutExpired:
			proc.kill()
			proc.wait()
	subprocess.run([sys.executable, "-I", MASTER, "release"], env=ENV, cwd=P, capture_output=True, timeout=300)
	shutil.rmtree(T, ignore_errors=True)
print("FAILS:", tkit.failures())
sys.exit(1 if tkit.failures() else 0)
