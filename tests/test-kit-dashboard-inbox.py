#!/usr/bin/env python3
"""Dashboard v2 inbox dialog: GET /api/v2/inbox (counts, filters, order, limit cap, bad values, corrupt line, empty inbox, read-only cursor,
script text stays text) and the page header (no link on the label, repository link between version and time) (stdlib only).
Usage: python3 test-kit-dashboard-inbox.py KIT_PROJECT_ROOT"""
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

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
KIT = os.path.join(SRC, "session-master-kit")
T = tempfile.mkdtemp(prefix="kitdashinbox-")
atexit.register(shutil.rmtree, T, ignore_errors=True)
P = os.path.join(T, "proj")
fails = 0


def ok(cond, what):
	"""Print PASS/FAIL for one check and count failures."""
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	if not cond:
		fails += 1


def read(*parts):
	"""Text of a kit file."""
	with open(os.path.join(KIT, *parts), encoding="utf-8") as f:
		return f.read()


PAGE, APP = read("assets", "v2", "index.html"), read("assets", "v2", "app.js")

# --- static: header and dialog
brand = re.search(r'<[^>]*navbar-brand[^>]*>', PAGE).group(0)
ok(brand.startswith("<span") and "href" not in brand, "header label 'Session Master Kit - project' is plain text, no link")
badge = PAGE[PAGE.index('id="kit-badge"'):]
badge = badge[:badge.index("</span></span>") + 14] if "</span></span>" in badge else badge[:600]
pos = [badge.find(x) for x in ("meta.kit_version", "meta.repository_url", "generatedAt")]
ok(all(p >= 0 for p in pos) and pos == sorted(pos), "header badge order: kit version, repository link, time")
ok('x-text="meta.repository_url"' in badge and 'target="_blank"' in badge and 'rel="noopener"' in badge, "repository link: label = address, new tab, noopener")
ok("id: 'usage-recent', title: 'Token Usage 1'" in APP and "id: 'usage-history', title: 'Token Usage 2'" in APP, "panel titles Token Usage 1 and Token Usage 2")
ok("this.opt('context', 'inboxLimit', 50)" in APP and "setOpt('context','inboxLimit'" in PAGE and "setInboxLimit(" in PAGE,
   "number of messages shown: saved setting in the panel options and in the dialog, default 50")
ok('class="btn btn-link btn-sm p-0 align-baseline text-decoration-underline inbox-link"' in PAGE and "openInbox()" in PAGE and "'inbox unread '" in PAGE,
   "'inbox unread N' is an underlined button that opens the inbox dialog")
ok('"\'Inbox: \' + (o().inbox ?? \'—\') + \' unread\'"' in PAGE, "header button names the inbox")
ok("modal.kind === 'inbox'" in PAGE and "No unread messages" in PAGE and "'No messages'" in PAGE and "Show more" in PAGE and "'Showing '" in PAGE,
   "inbox dialog: filter, empty states, Showing N of M, Show more")
ok("p.text" in PAGE and "x-html" not in PAGE[PAGE.index("modal.kind === 'inbox'"):PAGE.index("modal.kind === 'agent'")], "message text is shown as text (x-text), never HTML")

ENV = dict(os.environ, CLAUDE_PROJECT_DIR=P, SESSION_MASTER_PROJECT_DIR=P, CLAUDE_MASTER_DIR=os.path.join(T, "state"),
           SESSION_MASTER_DIR=os.path.join(T, "state"), CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1",
           MASTER_NO_STATS="1", MASTER_QUESTIONS_FILE=os.path.join(T, "docs", "q.md"), MASTER_TASKS_FILE=os.path.join(T, "docs", "t.md"),
           MASTER_LEDGER_FILE=os.path.join(T, "docs", "l.jsonl"), SESSION_MASTER_KIT_LEDGER_OK="1", AGY_BIN="none",
           SMK_QUOTA_CACHE_ONLY="1", PYTHONIOENCODING="utf-8")
ENV.pop("MASTER_TASK_PROJECT", None)
os.makedirs(os.path.join(T, "docs"))
shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", "tests", "benchmark"))
MASTER, DASH = os.path.join(P, "session-master-kit", "master.py"), os.path.join(P, "session-master-kit", "dashboard.py")


def cli(*args):
	"""Run master.py ARGS in the isolated project; return (exit code, output)."""
	r = subprocess.run([sys.executable, "-I", MASTER] + list(args), capture_output=True, env=ENV, cwd=P, timeout=120)
	return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


with socket.socket() as s:
	s.bind(("127.0.0.1", 0))
	PORT = s.getsockname()[1]
assert PORT != 8765


def call(path):
	"""GET PATH; return (status, parsed JSON or text)."""
	c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=60)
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
	for root, _d, files in os.walk(os.path.join(T, "state")):
		if "master-inbox.jsonl" in files:
			return os.path.join(root, "master-inbox.jsonl")
	return None


def start():
	"""Start the dashboard on PORT and wait until it answers."""
	proc = subprocess.Popen([sys.executable, "-I", DASH, "--port", str(PORT)], env=ENV, cwd=P, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
	for _ in range(150):
		try:
			if call("/api/server-id")[0] == 200:
				return proc
		except OSError:
			time.sleep(0.2)
	proc.kill()
	return None


cli("claim", "inboxtest")
proc = start()
try:
	ok(proc is not None, "dashboard started")
	if proc is None:
		raise SystemExit(1)
	st, body = call("/api/v2/inbox")
	d = body.get("data") or {}
	ok(st == 200 and d.get("items") == [] and d.get("counts") == {"all": 0, "unread": 0, "read": 0} and d.get("total") == 0, "empty inbox: no items, counts 0")

	for i in range(1, 8):
		cli("post", "--from", "agent-%d" % (i % 2), "message %d" % i)
	cli("post", "--from", "xss", "<script>alert(1)</script>\nsecond line")
	cli("ack", "3")
	box = find_inbox()
	ok(box is not None, "inbox file exists after posts")
	with open(box, "a", encoding="utf-8") as f:
		f.write("{broken json\n")
	cursor = box.replace(".jsonl", ".cursor")
	before = (open(cursor).read(), open(box, "rb").read())

	st, body = call("/api/v2/inbox")
	d = body["data"]
	ids = [x["id"] for x in d["items"]]
	ok(st == 200 and d["counts"] == {"all": 9, "unread": 6, "read": 3} and d["total"] == 9, "counts: 9 posts, cursor 3 -> 6 unread, 3 read")
	ok(ids == sorted(ids, reverse=True) and ids[0] == 9, "newest first")
	ok([x["unread"] for x in d["items"]] == [True] * 6 + [False] * 3, "unread = posts after the cursor (the master line's inbox_unread rule)")
	ok(d["items"][0]["corrupt"] is True and d["items"][0]["text"].startswith("(unreadable post"), "corrupt line comes as the read_inbox placeholder")
	xss = [x for x in d["items"] if x["from"] == "xss"][0]
	ok(xss["text"].startswith("<script>") and "\n" in xss["text"], "post text with <script> and a line break is returned unchanged as text")
	snap = call("/api/v2/panels?ids=context")[1]["data"]["panels"]["context"]["data"]["master"]
	ok(snap.get("inbox_unread") == d["counts"]["unread"], "inbox_unread of the master line equals counts.unread")

	for flt, n, want in (("unread", 6, True), ("read", 3, False)):
		d = call("/api/v2/inbox?filter=" + flt)[1]["data"]
		ok(len(d["items"]) == n and d["total"] == n and all(x["unread"] is want for x in d["items"]), "filter=%s: %d items" % (flt, n))
	d = call("/api/v2/inbox?filter=all&limit=4")[1]["data"]
	ok(len(d["items"]) == 4 and d["total"] == 9 and d["limit"] == 4 and d["items"][0]["id"] == 9, "limit=4: 4 newest of total 9")
	d = call("/api/v2/inbox?limit=500")[1]["data"]
	ok(len(d["items"]) == 9, "limit=500 (the cap) is accepted")
	for bad in ("filter=bogus", "limit=0", "limit=501", "limit=abc", "limit=-1"):
		st, body = call("/api/v2/inbox?" + bad)
		ok(st == 400 and body.get("ok") is False and body["error"]["code"] == "bad_request", "bad value is 400: " + bad)
	ok(call("/api/v2/inbox", )[0] == 200 and len(call("/api/v2/inbox")[1]["data"]["items"]) == 9, "default limit 50 shows all 9")

	after = (open(cursor).read(), open(box, "rb").read())
	ok(before == after, "GET /inbox never moves the cursor and never writes the inbox")
	c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=30)
	c.request("POST", "/api/v2/inbox", body=b"{}", headers={"Host": "127.0.0.1:%d" % PORT, "Content-Type": "application/json", "Origin": "http://127.0.0.1:%d" % PORT})
	ok(c.getresponse().status == 405, "POST /inbox is 405 (read-only route)")
	c.close()
finally:
	if proc:
		proc.kill()
		proc.wait()

print("FAILED: %d" % fails if fails else "all inbox dialog checks passed")
sys.exit(1 if fails else 0)
