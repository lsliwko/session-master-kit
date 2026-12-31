#!/usr/bin/env python3
"""Context limits per role over the dashboard API: the providers panel rows, `POST /providers/{id}/context-limits`, the rule fields of
`PATCH /settings` (only changed keys stored), validation errors, the native Claude window, and the Origin guard.

Starts dashboard.py on a free port (never 8765) in a temporary copy of the kit with its own state folder and a fixture statistics
ledger. Run via integration/run.py --only live-context-limits-api"""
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
T = tempfile.mkdtemp(prefix="kitctxapi-")
atexit.register(shutil.rmtree, T, ignore_errors=True)
P = os.path.join(T, "proj")
STATE = os.path.join(T, "state")


ok = tkit.ok


free_port = tkit.free_port


shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", "tests", "benchmark", "plugins", "session-master-config.json"))
with open(os.path.join(P, "session-master-kit", "session-master-config.json"), "w", encoding="utf-8") as f:
	json.dump({"main_context": {"hard": 300000}}, f)	# the project's own master limit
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
        + [row("claude-sonnet-5-5", 40000, 140000, 50, kind="agent") for _ in range(2)])	# too few sub-agent sessions: no recommendation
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

	def claude_rows():
		"""Return {role: row} of the limits of the claude provider, and its card (providers panel)."""
		st, d = call(PORT, "GET", API + "/panels/providers")
		pc = [p for p in d["data"]["providers"] if p["id"] == "claude"][0]
		return {r["role"]: r for r in pc["limits"]}, pc

	def stored():
		"""Return the saved provider rules of claude from general-settings.json."""
		try:
			with open(os.path.join(STATE, "general-settings.json"), encoding="utf-8") as f:
				return json.load(f).get("provider_rules", {}).get("claude", {})
		except OSError:
			return {}

	def tuned():
		"""Return the saved tuning document."""
		with open(os.path.join(STATE, "context-limits.json"), encoding="utf-8") as f:
			return json.load(f)

	def window():
		"""Return the top-level compaction window of the project's Claude settings."""
		with open(sfile, encoding="utf-8") as f:
			return json.load(f).get("autoCompactWindow")

	rws, pc = claude_rows()
	master, agent, research = rws["master"], rws["agent"], rws["research"]
	ok([r["role"] for r in pc["limits"]] == ["master", "agent", "research", "review"] and "model_limits" not in pc and "master_soft" not in pc,
	   "one row per role, no per-model rows and no soft limit")
	flags = {p["id"]: p["moves_compact_window"] for p in call(PORT, "GET", API + "/panels/providers")[1]["data"]["providers"]}
	ok(flags["claude"] is True and not any(v for k, v in flags.items() if k != "claude"), "only a provider whose settings hold a window says that the master limit moves it: %s" % flags)
	ok((master["limit"], master["value"]) == (300000, 300000) and pc["master_context"] == 300000, "nothing set: the row and the card show the project's limit")
	ok(master["recommended"] % 10000 == 0 and master["recommended"] != 300000 and master["matches"] is False and isinstance(master["cost_change_pct"], int),
	   "the master recommendation differs from the limit in use")
	ok("Recommended: " in master["recommendation"] and " \u00b7 cost per request " in master["recommendation"], "the sentence names the limit and the cost change: " + master["recommendation"])
	ok(agent["recommended"] is None and "No recommendation: 2 sub-agent session(s)" in agent["recommendation"], "a role with too few sessions says so: " + agent["recommendation"])
	ok(research["value"] == "max" and research["limit"] == 966000 and "model maximum" in research["recommendation"], "deep research starts at the model maximum")
	ok(stored() == {}, "reading the panel set no limit")

	# --- apply the recommendation
	st, r = call(PORT, "POST", LIMITS, {"limits": {"master": "recommended"}}, ORIGIN)
	ok(st == 200 and r["ok"] and "Limits saved: master " in r["data"]["message"], "apply recommended: 200 with a message")
	new = {x["role"]: x for x in r["data"]["limits"]}["master"]
	ok(new["limit"] == master["recommended"] and new["matches"] is True and "Matches the recommendation" in new["recommendation"], "the new row matches the recommendation and says so")
	rws, pc = claude_rows()
	ok(pc["master_context"] == rws["master"]["limit"] == master["recommended"] and rws["agent"]["limit"] == agent["limit"], "the panel shows the new master limit; the sub-agent limit stays")
	ok(stored() == {"master_context": master["recommended"]}, "only the master limit is stored: %s" % stored())
	ok(cli("context-tune")[0] == 0 and stored() == {"master_context": master["recommended"]}, "a recompute changes no limit")

	# --- typed values of all roles
	st, r = call(PORT, "POST", LIMITS, {"limits": {"master": 230000, "agent": 180000, "research": 400000}}, ORIGIN)
	ok(st == 200, "typed limits of three roles: 200")
	rws, pc = claude_rows()
	ok([rws[k]["limit"] for k in ("master", "agent", "research")] == [230000, 180000, 400000] == [pc[k + "_context"] for k in ("master", "agent", "research")],
	   "the three limits are independent")
	ok(call(PORT, "POST", LIMITS, {"limits": {"research": "max"}}, ORIGIN)[0] == 200 and claude_rows()[0]["research"]["limit"] == 966000, "max gives the model maximum back")

	kept = stored()
	ok(call(PORT, "POST", LIMITS, {"limits": {"master": 2000000}}, ORIGIN)[0] == 422 and stored() == kept, "a limit above the model window is refused, nothing stored")
	ok(call(PORT, "POST", LIMITS, {"limits": {"master": 1000000}}, ORIGIN)[0] == 200, "a limit at the model window is stored")
	master = claude_rows()[0]["master"]
	ok((master["limit"], master["value"]) == (966000, 1000000) and "allows 966,000" in master["recommendation"], "and capped, the sentence says so: " + master["recommendation"])

	# --- validation: nothing is written on an error
	before = stored()
	bad = [({"master": 0}, "tokens"), ({"master": "2e5"}, "tokens"), ({"master": True}, "tokens"), ({"agent": "max"}, "tokens"),
	       ({"agent": "recommended"}, "no recommendation"), ({"research": "recommended"}, "no recommendation"), ({"research": 5}, "max"),
	       ({"master": 200000, "agent": 0}, "tokens"), ({"soft": 200000}, "soft"), ({}, "limits"), ("x", "limits")]
	for body, word in bad:
		st, r = call(PORT, "POST", LIMITS, {"limits": body}, ORIGIN)
		ok(st == 422 and r["ok"] is False and word in r["error"]["message"], "rejected %s (%s): %s" % (body, word, r["error"]["message"] if isinstance(r, dict) else r))
	ok(stored() == before, "no rejected request wrote anything (also not the valid first role of a mixed request)")
	ok(call(PORT, "POST", API + "/providers/nope/context-limits", {"limits": {}}, ORIGIN)[0] == 404, "unknown provider: 404")
	ok(call(PORT, "POST", LIMITS, {"limits": {"master": "recommended"}}, {"Origin": "http://evil.example"})[0] == 403, "foreign Origin: 403")
	ok(call(PORT, "GET", LIMITS)[0] == 405, "GET on the route: 405")

	# --- native window: only when the settings file already holds one
	sfile = os.path.join(P, ".claude", "settings.local.json")
	if os.path.exists(sfile):
		os.remove(sfile)
	st, r = call(PORT, "POST", LIMITS, {"limits": {"master": 240000}}, ORIGIN)
	ok(st == 200 and r["data"]["window"] is None and not os.path.exists(sfile) and "window" not in r["data"]["message"], "no settings file: nothing created, no window message")
	os.makedirs(os.path.dirname(sfile), exist_ok=True)
	with open(sfile, "w") as f:
		json.dump({"autoCompactWindow": 300000}, f)
	st, r = call(PORT, "POST", LIMITS, {"limits": {"agent": 200000}}, ORIGIN)
	ok(st == 200 and window() == 300000 and r["data"]["window"] is None, "the sub-agent limit never moves the window")
	st, r = call(PORT, "POST", LIMITS, {"limits": {"master": 250000}}, ORIGIN)
	ok(st == 200 and window() == 284000 and r["data"]["window"]["old"] == 300000 and "open sessions need a restart" in r["data"]["message"],
	   "the master limit moves the window it finds; the answer names the restart")

	# --- the rule fields of the settings: only the sent keys are stored
	def patch(rule):
		"""PATCH the claude provider rule; return (status, JSON)."""
		return call(PORT, "PATCH", API + "/settings", {"provider_rules": {"claude": rule}}, ORIGIN)
	ok(call(PORT, "POST", LIMITS, {"limits": {"master": None, "agent": None, "research": None}}, ORIGIN)[0] == 200
	   and not [k for k in stored() if k.endswith("_context")], "null goes back to the defaults: %s" % stored())
	ok(patch({"master_context": 210000})[0] == 200 and {k: v for k, v in stored().items() if k.endswith("_context")} == {"master_context": 210000},
	   "only the changed field is stored: %s" % stored())
	ok(patch({"research_context": "max", "agent_context": 160000})[0] == 200 and (stored()["master_context"], stored()["agent_context"], stored()["research_context"])
	   == (210000, 160000, "max"), "the other limits stay")
	ok([patch(rule)[0] for rule in ({"master_context": 0}, {"agent_context": "max"}, {"agent_context": None})] == [422, 422, 200], "0 and a text are rejected; null is the default")
	ok(claude_rows()[0]["master"]["limit"] == 210000, "the row shows the limit of the settings")
	ok(call(PORT, "POST", API + "/server/shutdown", {"server_id": call(PORT, "GET", "/api/server-id")[1]["server_id"]}, ORIGIN)[0] == 202, "shutdown")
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
