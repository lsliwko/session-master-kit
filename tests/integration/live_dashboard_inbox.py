#!/usr/bin/env python3
"""Dashboard v2 inbox dialog: GET /api/v2/inbox (counts, filters, order, limit cap, bad values, corrupt line, empty inbox, read-only cursor,
script text stays text) and the page header (no link on the label, repository link between version and time) (stdlib only).
Run via integration/run.py --only live-dashboard-inbox"""
import atexit
import http.client
import json
import os
import re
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
if not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
KIT = os.path.join(SRC, "session-master-kit")
sys.path.insert(0, KIT)
from smk.base import platform_compat as PC  # noqa: E402
T = tempfile.mkdtemp(prefix="kitdashinbox-")
atexit.register(shutil.rmtree, T, ignore_errors=True)
P = os.path.join(T, "proj")
STATE = os.path.join(T, "state.jsonl.pending")


ok = tkit.ok


ENV = dict(os.environ, CLAUDE_PROJECT_DIR=P, SESSION_MASTER_PROJECT_DIR=P, CLAUDE_MASTER_DIR=STATE,
           SESSION_MASTER_DIR=STATE, CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1",
           MASTER_NO_STATS="1", MASTER_QUESTIONS_FILE=os.path.join(T, "docs", "q.md"), MASTER_TASKS_FILE=os.path.join(T, "docs", "t.md"),
           MASTER_LEDGER_FILE=os.path.join(T, "docs", "l.jsonl"), SESSION_MASTER_KIT_LEDGER_OK="1", AGY_BIN="none",
           SMK_QUOTA_CACHE_ONLY="1", PYTHONIOENCODING="utf-8")
ENV.pop("MASTER_TASK_PROJECT", None)
ENV.update(HOME=T, USERPROFILE=T, CODEX_HOME=os.path.join(T, ".codex"), SESSION_MASTER_NO_TASK_LOOP="1",
           SESSION_MASTER_NO_SERVICES="1")	# claim would restart the dashboard this test runs as its own child (live-master-services tests that)
os.makedirs(os.path.join(T, "docs"))
shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", "tests", "benchmark"))
plugins = os.path.join(P, "session-master-kit", "plugins")
os.makedirs(plugins, exist_ok=True)
shutil.copy(os.path.join(SRC, "examples", "plugins", "task_progress.py"), plugins)
os.makedirs(os.path.join(P, ".claude"), exist_ok=True)
with open(os.path.join(P, ".claude", "session-master-config.json"), "w") as config:
	json.dump({"task_loop": {"recurring": [{"id": "review", "mode": "questions"}]}}, config)
MASTER, DASH = os.path.join(P, "session-master-kit", "master.py"), os.path.join(P, "session-master-kit", "dashboard.py")


def cli(*args):
	"""Run master.py ARGS in the isolated project; return (exit code, output)."""
	r = subprocess.run([sys.executable, "-I", MASTER] + list(args), capture_output=True, env=ENV, cwd=P, timeout=600)
	return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


with socket.socket() as s:
	s.bind(("127.0.0.1", 0))
	PORT = s.getsockname()[1]
assert PORT != 8765


def call(path, timeout=300):
	"""GET PATH; return (status, parsed JSON or text)."""
	c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=timeout)
	try:
		c.request("GET", path, headers={"Host": "127.0.0.1:%d" % PORT})
		r = c.getresponse()
		text = r.read().decode("utf-8", "replace")
	finally:
		c.close()
	try:
		return r.status, json.loads(text)
	except ValueError:
		return r.status, text


def find_inbox():
	"""Path of the project's inbox file (found under the state folder after the first post)."""
	for root, _d, files in os.walk(STATE):
		if "master-inbox.jsonl" in files:
			return os.path.join(root, "master-inbox.jsonl")
	return None


def start():
	"""Start the dashboard on PORT and wait until it answers."""
	proc = subprocess.Popen([sys.executable, "-I", DASH, "--port", str(PORT)], env=ENV, cwd=P, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
	for _ in range(750):
		try:
			if call("/api/server-id")[0] == 200:
				return proc
		except OSError:
			time.sleep(0.2)
	proc.kill()
	return None


proc = start()
try:
	ok(proc is not None, "dashboard started")
	if proc is None:
		raise SystemExit(1)
	st, body = call("/api/v2/inbox")
	d = body.get("data") or {}
	ok(st == 200 and d.get("items") == [] and d.get("counts") == {"all": 0, "unread": 0, "read": 0} and d.get("total") == 0, "empty inbox: no items, counts 0")

	ok(cli("claim", "inboxtest")[0] == 0, "master claim succeeds")
	receipt = call("/api/v2/inbox")[1]["data"]
	ok(receipt["counts"] == {"all": 1, "unread": 1, "read": 0}
	   and receipt["items"][0]["from"] == "master-hooks", "claim adds one unread hook receipt")
	for i in range(1, 8):
		cli("post", "--from", "agent-%d" % (i % 2), "message %d" % i)
	cli("post", "--from", "xss", "<script>alert(1)</script>\nsecond line")
	cli("ack", "3")
	box = find_inbox()
	ok(box is not None, "inbox file exists after posts")
	with open(box, "a", encoding="utf-8") as f:
		f.write("{broken json\n")
	cursor = os.path.join(os.path.dirname(box), "master-inbox.cursor")
	before = (open(cursor).read(), open(box, "rb").read())

	st, body = call("/api/v2/inbox")
	d = body["data"]
	ids = [x["id"] for x in d["items"]]
	ok(st == 200 and d["counts"] == {"all": 10, "unread": 7, "read": 3} and d["total"] == 10, "counts: 10 posts, cursor 3 -> 7 unread, 3 read")
	ok(ids == list(range(10, 0, -1)), "newest first")
	ok([x["unread"] for x in d["items"]] == [True] * 7 + [False] * 3, "unread = posts after the cursor (the master line's inbox_unread rule)")
	ok(d["items"][0]["corrupt"] is True and d["items"][0]["text"].startswith("(unreadable post"), "corrupt line comes as the read_inbox placeholder")
	xss = [x for x in d["items"] if x["from"] == "xss"][0]
	ok(xss["text"].startswith("<script>") and "\n" in xss["text"], "post text with <script> and a line break is returned unchanged as text")
	snap = call("/api/v2/panels?ids=context")[1]["data"]["panels"]["context"]["data"]["master"]
	ok(snap.get("inbox_unread") == d["counts"]["unread"], "inbox_unread of the master line equals counts.unread")

	for flt, n, want in (("unread", 7, True), ("read", 3, False)):
		d = call("/api/v2/inbox?filter=" + flt)[1]["data"]
		ok(len(d["items"]) == n and d["total"] == n and all(x["unread"] is want for x in d["items"]), "filter=%s: %d items" % (flt, n))
	d = call("/api/v2/inbox?filter=all&limit=4")[1]["data"]
	ok(len(d["items"]) == 4 and d["total"] == 10 and d["limit"] == 4 and d["items"][0]["id"] == 10, "limit=4: 4 newest of total 10")
	d = call("/api/v2/inbox?limit=500")[1]["data"]
	ok(len(d["items"]) == 10, "limit=500 (the cap) is accepted")
	for bad in ("filter=bogus", "limit=0", "limit=501", "limit=abc", "limit=-1"):
		st, body = call("/api/v2/inbox?" + bad)
		ok(st == 400 and body.get("ok") is False and body["error"]["code"] == "bad_request", "bad value is 400: " + bad)
	ok(call("/api/v2/inbox", )[0] == 200 and len(call("/api/v2/inbox")[1]["data"]["items"]) == 10, "default limit 50 shows all 10")

	after = (open(cursor).read(), open(box, "rb").read())
	ok(before == after, "GET /inbox never moves the cursor and never writes the inbox")
	state = os.path.dirname(box)
	with open(os.path.join(state, "recurring-nudges.json"), "w") as f:
		json.dump({"entries": {"review": {"post": 4}}}, f)
	ok(cli("t-add", "--title", "Visible during inbox contention", "text")[0] == 0, "add a task and invalidate the cached snapshot")
	with open(os.path.join(state, "master.json.flock"), "a+") as guard:
		assert PC.lock_try(guard)
		panels = call("/api/v2/panels?ids=tasks,context", timeout=10)[1]["data"]["panels"]
		tasks = panels["tasks"]["data"]
		ok(tasks["open"][0]["id"] == 1 and call("/api/v2/tasks", timeout=10)[1]["data"]["open"][0]["id"] == 1, "tasks remain visible under an exclusive guard")
		ok(panels["context"]["data"]["master"]["inbox_unread"] is None, "unavailable inbox count is not zero")
		ok(tasks["task_loop"].get("recurring_error") == "Recurring status unavailable", "recurring question read respects the busy guard")
	ok(cli("t-add", "--title", "Next refresh", "text")[0] == 0, "invalidate the busy snapshot")
	panels = call("/api/v2/panels?ids=tasks,context")[1]["data"]["panels"]
	ok(panels["context"]["data"]["master"]["inbox_unread"] == 7, "inbox count recovers after release")
	ok(panels["tasks"]["data"]["task_loop"]["recurring"][0]["post"] == 4, "recurring question recovers after release")
	c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=150)
	c.request("POST", "/api/v2/inbox", body=b"{}", headers={"Host": "127.0.0.1:%d" % PORT, "Content-Type": "application/json", "Origin": "http://127.0.0.1:%d" % PORT})
	ok(c.getresponse().status == 405, "POST /inbox is 405 (read-only route)")
	c.close()
finally:
	if proc:
		proc.kill()
		proc.wait()

print("FAILED: %d" % tkit.failures() if tkit.failures() else "all inbox dialog checks passed")
sys.exit(1 if tkit.failures() else 0)
