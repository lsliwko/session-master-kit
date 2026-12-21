#!/usr/bin/env python3
"""Per-model context limits over the dashboard API: the providers panel rows, `POST /providers/{id}/context-limits`, the provider-wide
rule fields (hard, soft, only changed keys stored), validation errors, the native Claude window, and the Origin guard.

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
	json.dump({"main_context": {"soft": 200000, "hard": 300000}}, f)	# one project limit for every model (no tier defaults): the card and the rows agree
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=P, SESSION_MASTER_PROJECT_DIR=P, CLAUDE_MASTER_DIR=STATE, SESSION_MASTER_DIR=STATE,
           CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", AGY_BIN="none", SMK_QUOTA_CACHE_ONLY="1",
           SESSION_MASTER_OLLAMA_MODELS="", PYTHONIOENCODING="utf-8", MASTER_QUESTIONS_FILE=os.path.join(T, "q.md"),
           MASTER_TASKS_FILE=os.path.join(T, "t.md"), MASTER_LEDGER_FILE=os.path.join(T, "l.jsonl"), SESSION_MASTER_KIT_LEDGER_OK="1")
MASTER = os.path.join(P, "session-master-kit", "master.py")
DASH = os.path.join(P, "session-master-kit", "dashboard.py")


def cli(*args):
	"""Run master.py ARGS in the isolated project; return (exit code, stdout + stderr)."""
	r = subprocess.run([sys.executable, "-I", MASTER] + list(args), capture_output=True, env=ENV, cwd=P, timeout=120)
	return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


def call(port, method, path, body=None, headers=None):
	"""Send one HTTP request with a JSON BODY; return (status, parsed JSON or text)."""
	data = json.dumps(body).encode() if body is not None else b""
	c = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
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


def row(model, base, peak, requests):
	"""Return one main-session ledger row that ended about a day ago."""
	return {"file": "%s-%d.jsonl" % (model, base), "kind": "session", "provider": "claude", "model": model, "requests": requests,
	        "base_context": base, "peak_context": peak, "total_in": 0, "output": 0, "tools": {}, "biggest": [],
	        "start": time.strftime("%Y-%m-%dT%H:%M", time.gmtime(time.time() - 86400)), "duration_s": 3600}


os.makedirs(STATE)
rows = ([row("claude-opus-5-5", 50000 + i * 2000, 50000 + i * 2000 + 1500 * 99, 100) for i in range(5)]
        + [row("claude-sonnet-5-5", 40000, 40000 + 1500 * 99, 100) for _ in range(3)]
        + [row("claude-haiku-5", 40000, 140000, 50) for _ in range(2)])	# too few sessions: no recommendation
with open(os.path.join(STATE, "session-stats.jsonl"), "w") as f:
	f.write("".join(json.dumps(r) + "\n" for r in rows))
cli("claim", "ctxapi")
ok(cli("context-tune")[0] == 0, "context-tune computes the recommendations")
PORT = free_port()
assert PORT != 8765
proc = subprocess.Popen([sys.executable, "-I", DASH, "--port", str(PORT)], env=ENV, cwd=P, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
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
	ORIGIN = {"Origin": "http://127.0.0.1:%d" % PORT}
	API = "/api/v2"
	LIMITS = API + "/providers/claude/context-limits"

	def claude_rows():
		"""Return {model: row} of the model_limits of the claude provider (providers panel)."""
		st, d = call(PORT, "GET", API + "/panels/providers")
		pc = [p for p in d["data"]["providers"] if p["id"] == "claude"][0]
		return {r["model"]: r for r in pc["model_limits"]}, pc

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

	rws, pc = claude_rows()
	opus, sonnet, haiku = rws["claude-opus-5-5"], rws["claude-sonnet-5-5"], rws["claude-haiku-5"]
	ok(sorted(rws) == ["claude-haiku-5", "claude-opus-5-5", "claude-sonnet-5-5"], "one model_limits row per model with a tuning entry")
	ok(opus["source"] == "configured" and opus["hard"] == pc["master_context"] and opus["soft"] == pc["master_soft"],
	   "no limit applied: the row shows the configured (effective) limits")
	ok(opus["recommended"] % 10000 == 0 and opus["recommended_soft"] < opus["recommended"] and opus["matches"] is False,
	   "the recommendation holds hard and soft and does not match the configured limits")
	ok(opus["recommendation"].startswith("Recommended: ") and " hard / " in opus["recommendation"] and "cost per request " in opus["recommendation"]
	   and opus["recommendation"].endswith(" %"), "the sentence names hard, soft and the cost change: " + opus["recommendation"])
	ok(isinstance(opus["cost_change_pct"], int), "the cost change is a whole percent")
	ok("recommended" not in haiku and "session(s) in the window" in haiku["reason"] and haiku["recommendation"] == haiku["reason"][:1].upper() + haiku["reason"][1:],
	   "a model without a recommendation shows the reason: " + haiku["recommendation"])
	ok(tuned()["models"]["claude-opus-5-5"].get("hard") is None, "reading the panel changed no limit")

	# --- apply the recommendation
	st, r = call(PORT, "POST", LIMITS, {"models": {"claude-opus-5-5": {"recommended": True}}}, ORIGIN)
	ok(st == 200 and r["ok"] and "Limits applied" in r["data"]["message"], "apply recommended: 200 with a message")
	new = {x["model"]: x for x in r["data"]["models"]}["claude-opus-5-5"]
	ok(new["hard"] == opus["recommended"] and new["soft"] == opus["recommended_soft"] and new["source"] == "applied" and new["matches"] is True
	   and new["recommendation"] == "Matches the recommendation", "the new row matches the recommendation and says so")
	rws, pc = claude_rows()
	ok(rws["claude-opus-5-5"]["hard"] == opus["recommended"] and rws["claude-sonnet-5-5"]["source"] == "configured",
	   "the panel shows the applied limit; the other model keeps the configured one")
	ok(pc["master_context"] == opus["hard"], "the provider-wide limit did not change")
	e = tuned()["models"]["claude-opus-5-5"]
	ok(e["applied"] is True and e["hard"] == opus["recommended"], "context-limits.json holds hard, soft and applied")
	ok(cli("context-tune")[0] == 0 and tuned()["models"]["claude-opus-5-5"]["hard"] == opus["recommended"], "a recompute keeps the applied limit")

	# --- typed values for two models of one provider
	st, r = call(PORT, "POST", LIMITS, {"models": {"claude-opus-5-5": {"hard": 230000, "soft": 170000}, "claude-sonnet-5-5": {"hard": 160000, "soft": 120000}}}, ORIGIN)
	ok(st == 200, "typed limits of two models: 200")
	rws, _ = claude_rows()
	ok((rws["claude-opus-5-5"]["hard"], rws["claude-opus-5-5"]["soft"], rws["claude-sonnet-5-5"]["hard"], rws["claude-sonnet-5-5"]["soft"])
	   == (230000, 170000, 160000, 120000) and rws["claude-sonnet-5-5"]["source"] == "applied", "two models of one provider keep different limits")

	# --- validation: nothing is written on an error
	before = json.dumps(tuned(), sort_keys=True)
	bad = [({"claude-opus-5-5": {"hard": 100000, "soft": 150000}}, "soft"), ({"claude-opus-5-5": {"hard": 0, "soft": 0}}, "positive"),
	       ({"claude-opus-5-5": {"hard": "2e5", "soft": 100}}, "positive"), ({"claude-opus-5-5": {"hard": 2000000, "soft": 100}}, "window"),
	       ({"claude-opus-5-5": {"hard": 200000}}, "positive"), ({"claude-haiku-5": {"recommended": True}}, "no recommendation"),
	       ({"claude-opus-5-5": {"hard": 200000, "soft": 100000}, "claude-sonnet-5-5": {"hard": 1, "soft": 2}}, "soft"),
	       ({"bad model!": {"hard": 200000, "soft": 100000}}, "Invalid"), ({}, "models"), ("x", "models")]
	for body, word in bad:
		st, r = call(PORT, "POST", LIMITS, {"models": body}, ORIGIN)
		ok(st == 422 and r["ok"] is False and word in r["error"]["message"], "rejected (%s): %s" % (word, r["error"]["message"] if isinstance(r, dict) else r))
	ok(json.dumps(tuned(), sort_keys=True) == before, "no rejected request wrote anything (also not the valid first model of a mixed request)")
	ok(call(PORT, "POST", API + "/providers/nope/context-limits", {"models": {}}, ORIGIN)[0] == 404, "unknown provider: 404")
	ok(call(PORT, "POST", LIMITS, {"models": {"claude-opus-5-5": {"recommended": True}}}, {"Origin": "http://evil.example"})[0] == 403, "foreign Origin: 403")
	ok(call(PORT, "GET", LIMITS)[0] == 405, "GET on the route: 405")

	# --- native window: only when the settings file already holds one for the model
	sfile = os.path.join(P, ".claude", "settings.local.json")
	if os.path.exists(sfile):
		os.remove(sfile)
	st, r = call(PORT, "POST", LIMITS, {"models": {"claude-opus-5-5": {"hard": 240000, "soft": 180000}}}, ORIGIN)
	ok(st == 200 and r["data"]["windows"] == [] and not os.path.exists(sfile) and "window" not in r["data"]["message"],
	   "no settings file: nothing created, no window message")
	os.makedirs(os.path.dirname(sfile), exist_ok=True)
	with open(sfile, "w") as f:
		json.dump({"modelSettings": {"claude-opus-5-5": {"autoCompactWindow": 300000}}}, f)
	st, r = call(PORT, "POST", LIMITS, {"models": {"claude-opus-5-5": {"hard": 240000, "soft": 180000}, "claude-sonnet-5-5": {"hard": 150000, "soft": 100000}}}, ORIGIN)
	with open(sfile, encoding="utf-8") as f:
		win = json.load(f)["modelSettings"]
	ok(st == 200 and win["claude-opus-5-5"]["autoCompactWindow"] == 285000 and "claude-sonnet-5-5" not in win, "the window moves for the model that had one only: %s" % win)
	ok(len(r["data"]["windows"]) == 1 and r["data"]["windows"][0]["old"] == 300000 and "open sessions may need a restart" in r["data"]["message"],
	   "the answer names the window and the restart")

	# --- provider-wide fields: only the sent keys are stored
	def patch(rule):
		"""PATCH the claude provider rule; return (status, JSON)."""
		return call(PORT, "PATCH", API + "/settings", {"provider_rules": {"claude": rule}}, ORIGIN)
	st, r = patch({"master_soft": 120000})
	ok(st == 200, "PATCH master_soft only: 200")
	ok("master_context" not in stored() and "agent_context" not in stored() and stored()["master_soft"] == 120000,
	   "only the changed field is stored, unchanged defaults are not: %s" % stored())
	_, pc = claude_rows()
	ok(pc["master_soft"] == 120000, "the provider-wide soft limit shows in the card")
	st, r = patch({"master_context": 100000})
	ok(st == 422 and "soft" in r["error"]["message"], "master_context below the stored soft limit is rejected")
	st, r = patch({"master_context": 400000, "master_soft": 500000})
	ok(st == 422, "soft above hard in one request is rejected")
	st, r = patch({"master_context": 350000})
	ok(st == 200 and stored()["master_context"] == 350000 and stored()["master_soft"] == 120000, "master_context alone keeps the soft limit")
	st, r = patch({"master_soft": None})
	ok(st == 200 and "master_soft" not in stored() and stored()["master_context"] == 350000, "master_soft null removes it")
	ok(patch({"master_soft": 0})[0] == 422, "master_soft 0 is rejected")
	rws, _ = claude_rows()
	ok(rws["claude-opus-5-5"]["hard"] == 240000 and rws["claude-opus-5-5"]["source"] == "applied", "an applied model limit wins over the provider-wide one")
	ok(call(PORT, "POST", API + "/server/shutdown", {"server_id": call(PORT, "GET", "/api/server-id")[1]["server_id"]}, ORIGIN)[0] == 202, "shutdown")
	try:
		proc.wait(timeout=20)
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
print("FAILS:", tkit.failures())
sys.exit(1 if tkit.failures() else 0)
