#!/usr/bin/env python3
"""New limit recommendations on the provider row: `new_limits` / `new` in the providers panel, `POST /providers/{id}/context-limits-seen`,
the stored shown values, the change threshold, damaged state file, and the Origin guard.

Starts dashboard.py on a free port (never 8765) in a temporary copy of the kit with its own state folder and a fixture statistics
ledger. Run via integration/run.py --only live-limits-seen"""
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
T = tempfile.mkdtemp(prefix="kitlimseen-")
atexit.register(shutil.rmtree, T, ignore_errors=True)
P = os.path.join(T, "proj")
STATE = os.path.join(T, "state")


ok = tkit.ok


free_port = tkit.free_port


shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", "tests", "benchmark", "plugins", "session-master-config.json"))
with open(os.path.join(P, "session-master-kit", "session-master-config.json"), "w", encoding="utf-8") as f:
	json.dump({"main_context": {"hard": 300000}}, f)	# the project's own limit: the recommendations differ from it
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=P, SESSION_MASTER_PROJECT_DIR=P, CLAUDE_MASTER_DIR=STATE, SESSION_MASTER_DIR=STATE,
           CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", AGY_BIN="none", SMK_QUOTA_CACHE_ONLY="1",
           SESSION_MASTER_OLLAMA_MODELS="", PYTHONIOENCODING="utf-8", MASTER_QUESTIONS_FILE=os.path.join(T, "q.md"),
           MASTER_TASKS_FILE=os.path.join(T, "t.md"), MASTER_LEDGER_FILE=os.path.join(T, "l.jsonl"), SESSION_MASTER_KIT_LEDGER_OK="1")
MASTER = os.path.join(P, "session-master-kit", "master.py")
DASH = os.path.join(P, "session-master-kit", "dashboard.py")


def cli(*args):
	"""Run master.py ARGS in the isolated project; return (exit code, stdout + stderr)."""
	r = subprocess.run([sys.executable, "-I", MASTER] + list(args), capture_output=True, env=ENV, cwd=P, timeout=600)
	return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


def call(port, method, path, body=None, headers=None):
	"""Send one HTTP request with a JSON BODY; return (status, parsed JSON or text)."""
	data = json.dumps(body).encode() if body is not None else b""
	c = http.client.HTTPConnection("127.0.0.1", port, timeout=300)
	try:
		c.putrequest(method, path, skip_host=True)
		for k, v in dict({"Host": "127.0.0.1:%d" % port, "Content-Type": "application/json"}, **(headers or {})).items():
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


def row(model, base, peak, requests, kind="session"):
	"""Return one ledger row that ended about a day ago; the agent rows make their session s a master session."""
	return {"file": "%s-%d.jsonl" % (model, base), "session": "s", "kind": kind, "provider": "claude", "model": model, "requests": requests,
	        "base_context": base, "peak_context": peak, "total_in": 0, "output": 0, "tools": {}, "biggest": [],
	        "start": time.strftime("%Y-%m-%dT%H:%M", time.gmtime(time.time() - 86400)), "duration_s": 3600}


os.makedirs(STATE)
rows = ([row("claude-opus-5-5", 50000 + i * 2000, 50000 + i * 2000 + 1500 * 99, 100) for i in range(5)]
        + [row("claude-sonnet-5-5", 80000, 80000 + 1500 * 99, 100, kind="agent") for _ in range(3)])
with open(os.path.join(STATE, "session-stats.jsonl"), "w") as f:
	f.write("".join(json.dumps(r) + "\n" for r in rows))
cli("claim", "ctxapi")
ok(cli("context-tune")[0] == 0, "context-tune computes the recommendations")
PORT = free_port()
assert PORT != 8765
proc = subprocess.Popen([sys.executable, "-I", DASH, "--port", str(PORT)], env=ENV, cwd=P, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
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
	ORIGIN = {"Origin": "http://127.0.0.1:%d" % PORT}
	API = "/api/v2"
	LIMITS = API + "/providers/claude/context-limits"

	SEEN = os.path.join(STATE, "context-limits-seen.json")
	SEENAPI = API + "/providers/claude/context-limits-seen"

	def tuned():
		"""Return the saved tuning document."""
		with open(os.path.join(STATE, "context-limits.json"), encoding="utf-8") as f:
			return json.load(f)

	def set_rec(role, tokens):
		"""Overwrite the recommendation of ROLE in the tuning document (a later recompute would change it the same way)."""
		d = tuned()
		d["providers"]["claude"][role]["recommended"] = tokens
		with open(os.path.join(STATE, "context-limits.json"), "w", encoding="utf-8") as f:
			json.dump(d, f)

	def panel():
		"""Return (provider card of claude, {role: row}) from the providers panel (waits for the reused snapshot to expire)."""
		time.sleep(2.5)
		st, d = call(PORT, "GET", API + "/panels/providers")
		pc = [p for p in d["data"]["providers"] if p["id"] == "claude"][0]
		return pc, {r["role"]: r for r in pc["limits"]}

	def seen():
		"""Return the stored shown values."""
		with open(SEEN, encoding="utf-8") as f:
			return json.load(f)["roles"]

	pc, rws = panel()
	ok(not os.path.exists(SEEN), "no data: no shown-values file")
	ok(rws["master"]["new"] is True and rws["agent"]["new"] is True and rws["research"]["new"] is False,
	   "new recommendations differing from the limit in use are flagged; deep research has none")
	ok([(x["role"], x["recommended"]) for x in pc["new_limits"]] == [(k, rws[k]["recommended"]) for k in ("master", "agent")]
	   and all(x["label"] for x in pc["new_limits"]), "the provider card lists the new recommendations: %s" % pc["new_limits"])
	panel()
	ok(not os.path.exists(SEEN), "a GET never marks anything")
	master = rws["master"]["recommended"]
	other = [p for p in call(PORT, "GET", API + "/panels/providers")[1]["data"]["providers"] if p["id"] != "claude"]
	ok(all(p["new_limits"] == [] for p in other), "other providers have no new limits")
	# refused without the guards
	ok(call(PORT, "POST", SEENAPI, {}, {"Origin": "http://evil.example"})[0] == 403 and not os.path.exists(SEEN), "foreign Origin: 403, nothing written")
	ok(call(PORT, "GET", SEENAPI)[0] == 405, "GET on the route: 405")
	ok(call(PORT, "POST", API + "/providers/nope/context-limits-seen", {}, ORIGIN)[0] == 404, "unknown provider: 404")
	# mark as seen
	st, r = call(PORT, "POST", SEENAPI, {}, ORIGIN)
	ok(st == 200 and r["data"]["roles"] == ["agent", "master"], "POST marks both roles: %s" % r)
	s = seen()
	ok(s["claude/master"]["recommended"] == master and s["claude/master"]["time"] and sorted(s) == ["claude/agent", "claude/master"], "stored per provider and role: limit and time")
	pc, rws = panel()
	ok(pc["new_limits"] == [] and rws["master"]["new"] is False and rws["agent"]["new"] is False, "after marking: no badge, rows not new")
	ok(not [f for f in os.listdir(STATE) if "context-limits-seen" in f and f != "context-limits-seen.json"], "written atomically: no leftover temp file")
	# small change: below the threshold from the shown value
	set_rec("master", master + master // 20)
	pc, rws = panel()
	ok(rws["master"]["new"] is False and pc["new_limits"] == [], "small change (5 %) does not bring the badge back")
	# large change
	big = max((master + master // 4, master - master // 4), key=lambda v: abs(v - pc["master_context"]))	# the side that stays away from the limit in use
	set_rec("master", big)
	pc, rws = panel()
	ok(rws["master"]["new"] is True and [x["role"] for x in pc["new_limits"]] == ["master"], "large change (25 %) marks only that role new again")
	ok(rws["agent"]["new"] is False, "the other role stays seen")
	# a second reader sees the same state (stored on disk); mark again, then restart-like re-read
	ok(call(PORT, "POST", SEENAPI, {}, ORIGIN)[0] == 200 and panel()[0]["new_limits"] == [], "marking again clears the badge")
	ok(seen()["claude/master"]["recommended"] == big, "the new shown value is stored")
	# a recommendation equal to the limit in use is never new
	set_rec("agent", pc["agent_context"])
	os.remove(SEEN)
	pc, rws = panel()
	ok(rws["agent"]["new"] is False and rws["agent"]["matches"] is True, "no difference to the limit in use: not new")
	# damaged file: everything counts as new, POST replaces it with a backup
	with open(SEEN, "w") as f:
		f.write("{not json")
	pc, rws = panel()
	ok(rws["master"]["new"] is True, "damaged file: recommendations count as new")
	ok(call(PORT, "POST", SEENAPI, {}, ORIGIN)[0] == 200 and seen()["claude/master"]["recommended"] > 0, "POST replaces the damaged file")
	ok(any(".corrupt" in f for f in os.listdir(STATE)), "the damaged file was backed up")
	# the cache lifetime: listed beside the limits, cleared by the same call
	d = tuned()
	d["cache"] = {"claude": {"agent": {"recommended": "5m", "written_5m": 1, "written_1h": 0, "measured": 0}}}
	with open(os.path.join(STATE, "context-limits.json"), "w", encoding="utf-8") as f:
		json.dump(d, f)
	pc, rws = panel()
	ok(pc["new_lifetimes"] == [{"role": "agent", "label": "sub-agent", "recommended": "5m"}], "the card lists the new lifetime: %s" % pc["new_lifetimes"])
	ok(call(PORT, "POST", SEENAPI, {}, ORIGIN)[0] == 200 and panel()[0]["new_lifetimes"] == [], "marking clears it")
	tuning = call(PORT, "GET", API + "/panels/providers")[1]["data"]["settings"]["tuning"]
	ok(tuning["enabled"] is False and type(tuning["computed"]) is int and tuning["window_days"] == 7, "the panel says when it was computed: %s" % tuning)
	# the limits themselves never changed
	ok(not os.path.exists(os.path.join(STATE, "general-settings.json")) and pc["master_context"] == 300000, "no limit was applied by any of this")
	# static page: badge and hint are present
	st, page = call(PORT, "GET", "/v2/dashboard")
	ok(st == 200 and "New recommendations" in page and "context-limits-seen" in call(PORT, "GET", "/v2/assets/app.js")[1], "page has the badge and posts the seen call")
	call(PORT, "POST", API + "/server/shutdown", {"server_id": call(PORT, "GET", "/api/server-id")[1]["server_id"]}, ORIGIN)
	try:
		proc.wait(timeout=100)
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
