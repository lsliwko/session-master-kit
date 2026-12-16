#!/usr/bin/env python3
"""More dashboard `/api/v2` routes (task start/reopen, settings, provider quota, favicon, kit update, agent output) over a real server in an isolated
project copy (any OS, Python 3.8+, stdlib only).

Starts dashboard.py on a free port (never 8765) inside a temporary copy of the kit with its own state folder and drives the
routes that test-kit-dashboard-api.py does not cover: validation of the settings and quota bodies, task start and reopen, the
kit-update and agent-output reads and the shutdown. Run via integration/run.py --only live-dashboard-api-more"""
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

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kitdashapi-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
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
	r = subprocess.run([sys.executable, "-I", MASTER] + list(args), capture_output=True, env=ENV, cwd=P, timeout=120)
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
cli("t-add", "--title", "Start me", "first task")	# T1
cli("t-add", "--title", "Reset me", "second task")	# T2
cli("claim", "dashapi2")
cli("agent-add", "--from", "dashapi2", "job-one-20261214", "doing a thing", "--status", "docs/agent-status/job-one-20261214.md")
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

	def post(route, body):
		"""Send the write action ROUTE with BODY to its /api/v2 resource with the same-origin header; return (status, parsed JSON)."""
		b = dict(body)
		if route in ("t-start", "t-reset"):
			method, path = "POST", "/api/v2/tasks/%s/%s" % (b.pop("id"), "start" if route == "t-start" else "reopen")
		elif route == "general-settings":
			method, path = "PATCH", "/api/v2/settings"
		elif route == "provider-quota":
			prov = b.pop("provider")
			method, path = ("DELETE" if b.get("clear") else "PUT"), "/api/v2/providers/%s/quota" % prov
			b.pop("clear", None)
		elif route == "improvement-comment":
			method, path = "POST", "/api/v2/notes/MI-1/comments"
		elif route == "kit-upgrade":
			method, path = "POST", "/api/v2/kit/upgrade"
		else:
			method, path = "POST", "/api/v2/server/" + route
		return call(PORT, method, path, b, ORIGIN)

	def rej(res):
		"""True when the answer is a 4xx error envelope."""
		return 400 <= res[0] < 500 and isinstance(res[1], dict) and res[1].get("ok") is False

	ok(call(PORT, "GET", "/favicon.ico")[0] == 200, "GET /favicon.ico is 200")
	st, r = call(PORT, "GET", "/api/v2/kit/update")
	ok(st == 200 and isinstance(r["data"], dict), "GET /api/v2/kit/update is a JSON object")
	st, r = call(PORT, "GET", "/api/v2/agents/job-one-20261214/output")
	ok(st in (200, 404), "agent-output of a registered agent answers")
	ok(call(PORT, "GET", "/api/v2/agents//output")[0] == 404, "agent-output without a name is 404")

	st, r = post("t-start", {"id": 1})
	ok(st == 200 and r.get("ok"), f"t-start ok: {st}")
	rc, out = cli("t-list")
	ok("Start me" in out, "t-list still shows the started task")
	ok(rej(post("t-start", {"id": 999})), "t-start of an unknown task is 400")
	ok(rej(post("t-start", {"id": "x"})), "t-start with an invalid id is 400")
	st, r = post("t-reset", {"id": 1})
	ok(st in (200, 409), f"t-reset (reopen) of an open task answers: {st}")
	ok(rej(post("t-reset", {"id": 999})), "t-reset of an unknown task is 400")
	ok(rej(post("t-reset", {"id": "x"})), "t-reset with an invalid id is 400")

	st, r = post("general-settings", {"follow_master_only": True})
	ok(st == 200, f"general-settings follow_master_only: {st}")
	st, r = post("general-settings", {"quota_thresholds": {"warn": 20}, "model_tiers": {}, "apply_default_rules": True})
	ok(st in (200, 422), f"general-settings thresholds: {st}")
	st, r = post("general-settings", {"enabled_providers": ["claude"], "delegation_instructions": "Prefer small tasks.", "provider_rules": []})
	ok(st in (200, 422), f"general-settings providers/rules: {st}")
	ok(rej(post("general-settings", {"enabled_providers": ["no-such-provider"]})), "general-settings with an unknown provider is 400")
	ok(rej(post("general-settings", {"enabled_providers": "claude"})), "general-settings with a non-list provider field is 400")
	ok(rej(post("general-settings", {"quota_thresholds": "x"})), "general-settings with a non-object threshold field is 400")

	gs = lambda rules: post("general-settings", {"provider_rules": rules})
	ok(rej(gs("x")), "provider_rules that is not an object is 400")
	ok(rej(gs({"no-such-provider": {}})), "provider_rules for an unknown provider is 400")
	ok(rej(gs({"claude": "x"})), "provider_rules entry that is not an object is 400")
	ok(rej(gs({"claude": {"instructions": 5}})), "provider_rules instructions that is not a string is 400")
	ok(rej(gs({"claude": {"instructions": "i" * 20000}})), "provider_rules instructions that is too long is 400")
	ok(gs({"claude": {"instructions": "Use small tasks."}})[0] == 200, "provider_rules instructions are saved")
	ok(rej(gs({"claude": {"complexity": "weird"}})), "provider_rules with an unknown complexity is 400")
	ok(rej(gs({"claude": {"complexity": 5}})), "provider_rules complexity that is not a string is 400")
	ok(gs({"claude": {"complexity": "High"}})[0] == 200, "provider_rules complexity High is saved")
	ok(gs({"claude": {"complexity": None, "instructions": None}})[0] == 200, "provider_rules complexity/instructions can be cleared")
	ok(gs({"claude": None})[0] == 200, "provider_rules entry null removes the rule")
	ok(rej(post("general-settings", {"model_tiers": "x"})), "model_tiers that is not an object is 400")
	ok(rej(post("general-settings", {"model_tiers": {"no-such-provider": {"top": "m"}}})), "model_tiers for an unknown provider is 400")
	ok(post("general-settings", {"model_tiers": {"claude": {"top": "opus"}}})[0] in (200, 422), "model_tiers for claude answers")
	ok(post("general-settings", {"model_tiers": {"claude": None}})[0] in (200, 422), "model_tiers entry null answers")
	ok(rej(post("general-settings", {"delegation_instructions": 5})), "delegation_instructions that is not a string is 400")
	ok(rej(post("general-settings", {"delegation_instructions": "d" * 20000})), "delegation_instructions that is too long is 400")
	ok(rej(post("provider-quota", {"provider": "no-such-provider", "remaining_pct": 10})), "provider-quota with an unknown provider is 400")
	ok(rej(post("provider-quota", {"provider": "claude", "remaining_pct": "abc"})), "provider-quota with a non-numeric percent is 400")
	ok(rej(post("provider-quota", {"provider": "claude", "remaining_pct": 150})), "provider-quota over 100 percent is 400")
	st, r = post("provider-quota", {"provider": "claude", "remaining_pct": 42, "window": "weekly", "note": "api test"})
	ok(st == 200, f"provider-quota set: {st}")
	st, r = post("provider-quota", {"provider": "claude", "clear": True})
	ok(st == 200, f"provider-quota clear: {st}")
	ok(rej(post("improvement-comment", {"server_id": call(PORT, "GET", "/api/server-id")[1]["server_id"]})), "improvement-comment without text is 4xx")
	ok(rej(post("kit-upgrade", {"server_id": "wrong"})), "kit-upgrade with a wrong server id is refused")
	ok(proc.poll() is None, "server alive after all requests")
	_, sid = call(PORT, "GET", "/api/server-id")
	st, r = post("shutdown", {"server_id": sid["server_id"]})
	ok(st == 202, f"shutdown with the server id is accepted: {st}")
	try:
		proc.wait(20)
	except subprocess.TimeoutExpired:
		ok(False, "server stopped after shutdown")
finally:
	if proc.poll() is None:
		proc.terminate()
		try:
			proc.wait(10)
		except subprocess.TimeoutExpired:
			proc.kill()
	shutil.rmtree(T, ignore_errors=True)
print(f"{'ALL PASS' if not fails else str(fails) + ' FAILED'}")
sys.exit(1 if fails else 0)
