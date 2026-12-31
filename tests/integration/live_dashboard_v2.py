#!/usr/bin/env python3
"""Dashboard v2 page and REST API v2 contract tests over a real server in an isolated project copy (stdlib only).

Static checks: every CDN file of the v2 page is pinned to an exact version with a sha384 SRI hash and crossorigin; every API
call of the page names an existing v2 route; no provider id is hard-coded in the v2 page, client or API module.
Server checks (free port, never 8765, temporary state): the page and assets, the envelope, ETag/304, the aggregate panel read
with `known` versions, every read endpoint (shape, 400/404), every write endpoint (status codes, request guards: Origin,
Content-Type, JSON, size, method), server-control guards and a final shutdown through the API.
Run via integration/run.py --only live-dashboard-v2"""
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
import types
import urllib.parse
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
KIT = os.path.join(SRC, "session-master-kit")
T = tempfile.mkdtemp(prefix="kitdashv2-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
P = os.path.join(T, "proj")


ok = tkit.ok


free_port = tkit.free_port


def read(*parts):
	"""Text of a kit file."""
	with open(os.path.join(KIT, *parts), encoding="utf-8") as f:
		return f.read()


PAGE, APP, API_MOD = read("assets", "v2", "index.html"), read("assets", "v2", "app.js"), read("dashboard_api_v2.py")
shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", "tests", "benchmark"))
DOCS = os.path.join(T, "docs")
os.makedirs(DOCS)
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=P, SESSION_MASTER_PROJECT_DIR=P, CLAUDE_MASTER_DIR=os.path.join(T, "state"),
           SESSION_MASTER_DIR=os.path.join(T, "state"), CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1",
           MASTER_NO_STATS="1", MASTER_QUESTIONS_FILE=os.path.join(DOCS, "q.md"), MASTER_TASKS_FILE=os.path.join(DOCS, "t.md"),
           MASTER_LEDGER_FILE=os.path.join(DOCS, "l.jsonl"), SESSION_MASTER_KIT_LEDGER_OK="1", AGY_BIN="none",
           SMK_QUOTA_CACHE_ONLY="1", PYTHONIOENCODING="utf-8")
ENV.pop("MASTER_TASK_PROJECT", None)
ENV["SESSION_MASTER_DASHBOARD_AUTO_RESTART"] = "0"
MASTER = os.path.join(P, "session-master-kit", "master.py")
DASH = os.path.join(P, "session-master-kit", "dashboard.py")
with open(os.path.join(P, "session-master-kit", "session-master-config.json"), "w", encoding="utf-8") as f:
	# Keep the unassigned default when claim would otherwise infer a project name.
	json.dump({"project_name": None, "model_tiers": {"claude": {"mid": "sonnet, medium"}}}, f)
ENV["CODEX_HOME"] = os.path.join(T, "codex")
os.makedirs(ENV["CODEX_HOME"])
with open(os.path.join(ENV["CODEX_HOME"], "models_cache.json"), "w", encoding="utf-8") as f:
	json.dump({"models": [{"slug": "gpt-example", "supported_reasoning_levels": [{"effort": "low"}]}]}, f)


def cli(*args):
	"""Run master.py ARGS in the isolated project; return (exit code, output)."""
	r = subprocess.run([sys.executable, "-I", MASTER] + list(args), capture_output=True, env=ENV, cwd=P, timeout=600)
	return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


def worker_process():
	"""Return a live worker and registration flags for its exact process lifetime."""
	pc = tkit.load_path("dashboard_platform", tkit.kit_path("platform_compat", root=SRC))
	child = subprocess.Popen([sys.executable, "-I", "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
	atexit.register(child.wait)
	atexit.register(child.stdin.close)
	return child, ("--worker-pid", str(child.pid), "--worker-start", pc.process_row(child.pid)["start"])


def call(method, path, body=None, headers=None, raw=None, json_type=True):
	"""One HTTP request; return (status, parsed JSON or text, response headers)."""
	if method == "POST" and path.endswith("/answer"):
		q = call("GET", path.removesuffix("/answer"))[1]["data"]
		body = dict(body, revision=q["revision"], prompt=q["prompt"])
	h = {"Host": f"127.0.0.1:{PORT}"}
	data = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
	if data and json_type:
		h["Content-Type"] = "application/json"
	h.update(headers or {})
	c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=300)
	try:
		c.putrequest(method, path, skip_host=True)
		for k, v in h.items():
			c.putheader(k, v)
		c.putheader("Content-Length", str(len(data)))
		c.endheaders(data or None)
		r = c.getresponse()
		text = r.read().decode("utf-8", "replace")
		hdrs = {k.lower(): v for k, v in r.getheaders()}
	finally:
		c.close()
	try:
		return r.status, json.loads(text), hdrs
	except ValueError:
		return r.status, text, hdrs


def err_ok(res, status, code=None):
	"""True when RES is an error envelope with STATUS (and CODE)."""
	st, body, _h = res
	return st == status and isinstance(body, dict) and body.get("ok") is False and isinstance(body.get("error"), dict) \
		and (code is None or body["error"].get("code") == code) and bool(body["error"].get("message"))


PORT = free_port()
assert PORT != 8765
cli("ledger-import")
cli("q-add", "--title", "Ship it", "--default", "a", "Ship? (a) yes (b) no")	# Q1
cli("q-add", "--title", "Close me", "--default", "a", "Close? (a) yes (b) no")	# Q2
cli("t-add", "--title", "Seed task", "first seed task")	# T1
cli("t-add", "--title", "Second task", "second seed task")	# T2
cli("claim", "dashv2")
proc = subprocess.Popen([sys.executable, "-I", DASH, "--port", str(PORT)], env=ENV, cwd=P, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
try:
	for _ in range(750):
		try:
			if call("GET", "/api/server-id")[0] == 200:
				break
		except OSError:
			time.sleep(0.2)
	else:
		ok(False, "dashboard started")
		raise SystemExit(1)
	ORIGIN = {"Origin": f"http://127.0.0.1:{PORT}"}

	# --- page and assets
	st, body, h = call("GET", "/v2/dashboard")
	ok(st == 200 and h.get("content-type", "").startswith("text/html") and 'x-data="dash"' in body, "GET /v2/dashboard serves the page")
	ok(call("GET", "/v2/assets/app.js")[0] == 200 and call("GET", "/v2/assets/app.css")[0] == 200, "v2 assets served")
	ok(err_ok(call("GET", "/v2/assets/../dashboard.py"), 404) and err_ok(call("GET", "/v2/assets/x.js"), 404), "unknown or traversal asset is 404")
	ok(err_ok(call("POST", "/v2", {}, ORIGIN), 405, "method_not_allowed"), "POST /v2 is 405")
	moved = [call("GET", path) for path in ("/", "/index.html", "/v2", "/v2/")]
	ok(all(m[0] == 302 and m[2].get("location") == "/v2/dashboard" for m in moved), "/, /index.html and /v2 redirect to /v2/dashboard")
	ok(call("GET", "/api/snapshot")[0] == 404, "the removed v1 snapshot route is 404")
	ok(call("GET", "/api/v2/meta", headers={"Host": "evil.example"})[0] == 403, "foreign Host header is 403")

	# --- envelope, ETag, 304
	st, meta, h = call("GET", "/api/v2/meta")
	ok(st == 200 and meta.get("ok") is True and meta.get("version") == h.get("etag"), "meta: envelope with version = ETag")
	m = meta["data"]
	ok(all(k in m for k in ("project", "project_key", "kit_version", "server_id", "refresh_seconds", "providers", "panels",
	                        "usage_ranges", "task_categories", "task_priorities", "task_outcomes", "quota_windows", "has_task_progress")),
	   "meta carries every bootstrap field")
	ok(len(m["providers"]) >= 1 and all(set(p) == {"id", "label"} for p in m["providers"]), "meta.providers lists the registry")
	ok(call("GET", "/api/v2/meta", headers={"If-None-Match": h["etag"]})[0] == 304, "If-None-Match with the current ETag is 304")
	SID = m["server_id"]
	with open(os.path.join(KIT, "assets", "v2", "index.html"), encoding="utf-8") as f:
		tags = re.findall(r'<[a-zA-Z][^<>"]*(?:"[^"]*"[^<>"]*)*>', f.read())
	stuck = [t[:120] for t in tags if re.search(r'\sx-show="', t) and re.search(r'(?<![:\w-])class="(?:[^"]*\s)?d-(?:inline-)?(?:flex|block|grid|inline|table)\b', t)]
	ok(not stuck, "x-show on an element with a d-* display class uses x-show.important (the class is !important): %s" % stuck)
	page_version = m.get("page_version")
	ok(bool(page_version) and ('name="smk-page-version" content="%s"' % page_version) in call("GET", "/v2/dashboard")[1],
	   "page and meta share the page version")
	for path in ("/v2/dashboard", "/v2/assets/app.js", "/v2/assets/app.css"):
		ok(call("GET", path)[2].get("cache-control") == "no-store", path + " is never cached")
	install_marker = Path(tkit.kit_state(Path(DASH).parent, ENV)) / "install.pending"
	asset = Path(DASH).parent / "assets/v2/app.js"
	asset_before = asset.read_bytes()
	try:
		install_marker.write_text("upgrade", encoding="utf-8")
		asset.write_bytes(asset_before + b" ")
		ok(call("GET", "/api/v2/meta")[1]["data"].get("page_version") == page_version
		   and call("GET", "/v2/assets/app.js")[1] == asset_before.decode("utf-8"), "pending install retains the last complete page and assets")
	finally:
		asset.write_bytes(asset_before)
		install_marker.unlink()
	for rel in ("assets/v2/index.html", "assets/v2/app.js", "assets/v2/app.css", "VERSION"):
		file = Path(DASH).parent / rel
		original = file.read_bytes()
		try:
			file.write_bytes(original + b" " if rel != "VERSION" else original.rstrip() + b"-test-version\n")
			changed = call("GET", "/api/v2/meta")[1]["data"]
			panels = call("GET", "/api/v2/panels?ids=tasks")[1]["data"]
			ok(bool(changed.get("page_version")) and changed.get("page_version") != page_version and changed["server_id"] == SID
			   and panels.get("page_version") == changed.get("page_version"), rel + " changes the page version without a restart")
		finally:
			file.write_bytes(original)
		ok(call("GET", "/api/v2/meta")[1]["data"].get("page_version") == page_version, rel + " restores the original page version")
	pids = [p["id"] for p in m["providers"]]

	# --- no hard-coded provider ids in the v2 files
	for name, text in (("index.html", PAGE), ("app.js", APP), ("dashboard_api_v2.py", API_MOD)):
		found = [pid for pid in pids if re.search(r"""['"]%s['"]""" % re.escape(pid), text)]
		ok(not found, "no hard-coded provider id in %s %s" % (name, found or ""))

	# --- aggregate panel read
	st, res, _h = call("GET", "/api/v2/panels")
	panel_ids = [p["id"] for p in m["panels"] if p["id"] != "usage"]
	ok(st == 200 and sorted(res["data"]["panels"]) == sorted(panel_ids), "GET /panels returns every panel by default")
	ok(all("version" in v and "data" in v for v in res["data"]["panels"].values()), "each panel has version and data")
	ok(res["data"]["server_id"] == SID, "GET /panels names the server process (the page reloads when it changes)")
	known = ",".join("%s=%s" % (k, v["version"]) for k, v in res["data"]["panels"].items())
	st, res2, _h = call("GET", "/api/v2/panels?ids=" + ",".join(panel_ids) + "&known=" + urllib.parse.quote(known, safe=""))
	ok(st == 200 and all(v.get("unchanged") for v in res2["data"]["panels"].values()), "known versions -> unchanged panels without data")
	st, res, _h = call("GET", "/api/v2/panels?ids=tasks,usage:7d:all")
	ok(st == 200 and set(res["data"]["panels"]) == {"tasks", "usage:7d:all"}, "selected panels incl. a parametrised usage panel")
	tasks = res["data"]["panels"]["tasks"]["data"]
	ok({"open", "recent_done", "projects"} <= set(tasks) and all("history" not in t for t in tasks["open"]), "tasks list omits long fields")
	ok(err_ok(call("GET", "/api/v2/panels?ids=nope"), 404, "not_found"), "unknown panel id is 404")
	ok(err_ok(call("GET", "/api/v2/panels/usage:9y:all"), 400, "bad_request"), "bad usage range is 400")
	st, one, _h = call("GET", "/api/v2/panels/providers")
	ok(st == 200 and [p["id"] for p in one["data"]["providers"]] == pids and "settings" in one["data"], "GET /panels/providers")
	rows = one["data"]["providers"]
	ok(all({"label", "enabled", "models", "models_note", "quota_view"} <= set(r) for r in rows) and "providers_catalog" not in one["data"]["settings"],
	   "provider rows carry settings, model and quota views")
	reg = subprocess.run([sys.executable, "-I", "-c", "import json, sys; sys.path.insert(0, sys.argv[1]); import providers; "
	                      "print(json.dumps([str(p.NAME) for p in providers.iter_providers()]))", os.path.join(P, "session-master-kit")],
	                     capture_output=True, text=True, encoding="utf-8", errors="replace", env=ENV, cwd=P, timeout=300)
	ok(reg.returncode == 0 and json.loads(reg.stdout.strip().splitlines()[-1]) == pids == [r["id"] for r in rows],
	   "provider order = registry iterator order (meta and providers panel)")
	ok(all(isinstance(t.get("view"), dict) and {"progress", "parts", "models", "tokens", "chips"} <= set(t["view"]) for t in tasks["open"] + tasks["recent_done"]),
	   "every listed task carries its display view")

	st, sq, _h = call("GET", "/api/v2/panels?ids=sqlite")
	dbs = sq["data"]["panels"]["sqlite"]["data"].get("dbs") or []
	ok(all("avg_query_ms" in db for db in dbs), "sqlite panel rows carry avg_query_ms (%d databases)" % len(dbs))
	if dbs:
		st, one_db, _h = call("GET", "/api/v2/sqlite/databases/" + urllib.parse.quote(dbs[0]["name"], safe=""))
		ok(st == 200 and {"size_bytes", "wal_bytes", "shm_bytes", "freelist_count", "probe_ms", "tables"} <= set(one_db["data"]), "sqlite dialog data: WAL/SHM split, freelist, probe")

	# --- usage
	st, u, _h = call("GET", "/api/v2/usage/tokens?range=30d&provider=all")
	ok(st == 200 and {"series", "totals", "heatmap", "providers", "bucket"} <= set(u["data"]) and len(u["data"]["series"]) <= 30,
	   "usage 30d: daily series, totals, heatmap")
	ok(err_ok(call("GET", "/api/v2/usage/tokens?provider=no-such-provider"), 404), "usage of an unknown provider is 404")

	# --- single resources
	st, t1, _h = call("GET", "/api/v2/tasks/1")
	ok(st == 200 and t1["data"]["id"] == 1 and "history" in t1["data"] and t1["data"]["open"] is True and "t-est 1" in t1["data"]["cli"], "GET /tasks/1")
	ok({"state", "importance", "est_seconds", "elapsed_seconds", "editable", "history", "fields"} <= set(t1["data"]), "task dialog data: state, estimate, elapsed, editable, history, fields")
	ok({"project", "started", "completed", "total"} <= set(t1["data"].get("times") or {}), "task detail carries times (project, started, completed, total)")
	ok(call("GET", "/api/v2/tasks/T1")[0] == 200, "task id with T prefix")
	ok(err_ok(call("GET", "/api/v2/tasks/999"), 404) and err_ok(call("GET", "/api/v2/tasks/abc"), 400), "task 404 and 400")
	st, q1, _h = call("GET", "/api/v2/questions/1")
	ok(st == 200 and q1["data"]["options"] == ["(a) yes", "(b) no"] and "q-answer 1" in q1["data"]["cli"], "GET /questions/1 with quick options")
	ok(isinstance(q1["data"].get("tasks"), list) and "project" in q1["data"], "question dialog data: linked tasks list and project")
	ok(err_ok(call("GET", "/api/v2/questions/99"), 404), "unknown question is 404")
	ok(err_ok(call("GET", "/api/v2/agents/no-such-agent/output"), 404), "unknown agent output is 404")
	ok(err_ok(call("GET", "/api/v2/sqlite/databases/no.sqlite"), 404), "unknown database is 404")
	st, ku, _h = call("GET", "/api/v2/kit/update")
	ok(st == 200 and "installed" in ku["data"], "GET /kit/update")
	ok(err_ok(call("GET", "/api/v2/nothing"), 404, "not_found"), "unknown v2 resource is 404")
	st, body, h = call("DELETE", "/api/v2/tasks")
	ok(err_ok((st, body, h), 405, "method_not_allowed") and "GET" in h.get("allow", ""), "wrong method is 405 with Allow")
	ok(err_ok(call("PUT", "/api/nothing", {}), 404), "PUT outside v2 is 404")

	# --- write guards
	ok(err_ok(call("POST", "/api/v2/tasks", {"title": "x"}, ORIGIN, json_type=False), 415, "unsupported_media_type"),"write without JSON Content-Type is 415")
	ok(err_ok(call("POST", "/api/v2/tasks", {"title": "x"}, {"Origin": "http://evil.example"}), 403, "forbidden"), "foreign Origin is 403")
	ok(err_ok(call("POST", "/api/v2/tasks", raw=b"{bad", headers=ORIGIN), 400), "invalid JSON is 400")
	ok(err_ok(call("POST", "/api/v2/tasks", raw=b"[1]", headers=ORIGIN), 400), "JSON array is 400")
	ok(err_ok(call("POST", "/api/v2/tasks", raw=json.dumps({"pad": "y" * 20000}).encode(), headers=ORIGIN), 413, "too_large"),"oversize body is 413")

	# --- project view preferences
	view_path = "/api/v2/view-settings"
	layout = {"order": ["tasks", "context"], "hidden": ["models"], "refresh": 0,
	          "opts": {"tasks": {"height": "large", "wide": True, "limit": 10}, "usage-recent": {"range": "7d", "mode": "all"}}}
	view = {"theme": "dark", "layout": layout}
	ok(call("GET", view_path)[1].get("data") == {}, "view settings start empty")
	ok(call("PATCH", view_path, {"layout": layout}, ORIGIN)[0] == 200 and call("PATCH", view_path, {"theme": "dark"}, ORIGIN)[0] == 200,
	   "layout and theme can be updated independently")
	ok(call("GET", view_path)[1].get("data") == view, "view settings round trip")
	view_file = os.path.join(ENV["SESSION_MASTER_DIR"], "dashboard-view-settings.json")
	ok(os.path.isfile(view_file) and json.loads(Path(view_file).read_text(encoding="utf-8")) == dict(view, schema=1), "project state contains the saved view")
	ok(err_ok(call("PATCH", view_path, {"unknown": True}, ORIGIN), 400), "unknown view key is rejected")
	ok(err_ok(call("PATCH", view_path, {"layout": {"opts": {"tasks": {"note": "text"}}}}, ORIGIN), 400), "unknown panel option is rejected")
	ok(err_ok(call("PATCH", view_path, {"layout": {"opts": {"tasks": {"project": "text"}}}}, ORIGIN), 400), "raw project label is rejected")
	ok(err_ok(call("PATCH", view_path, {"layout": {"opts": {"questions": {"topic": "text"}}}}, ORIGIN), 400), "raw topic name is rejected")
	ok(err_ok(call("PATCH", view_path, {"theme": "x" * 20000}, ORIGIN), 413), "oversize view settings are rejected")
	ok(err_ok(call("PATCH", view_path, {"theme": "light"}, {"Origin": "http://evil.example"}), 403), "foreign Origin cannot change the view")
	page = call("GET", "/v2/dashboard")[1]
	bootstrap = re.search(r'<script type="application/json" id="view-settings">([^<]*)</script>', page)
	ok(bootstrap is not None and json.loads(bootstrap.group(1)) == view, "initial HTML carries the saved settings in the page head")
	ok(call("PATCH", view_path, {"layout": {}}, ORIGIN)[0] == 200 and call("GET", view_path)[1].get("data") == {"theme": "dark", "layout": {}},
	   "reset restores default layout and preserves theme")

	# --- tasks
	st, created, _h = call("POST", "/api/v2/tasks", {"title": "Created over v2", "description": "d", "importance": "low"}, ORIGIN)
	ok(st == 201 and created["ok"] and created["data"].get("task_id"), "POST /tasks is 201 with task_id")
	new_id = created["data"]["task_id"]
	ok("(master decides)" in cli("t-show", str(new_id))[1] and "master.py t-project %s NAME" % new_id in cli("inbox")[1],
	   "a task added without a project is stored as (master decides) and the inbox post asks the master to set it")
	ok(err_ok(call("POST", "/api/v2/tasks", {"title": ""}, ORIGIN), 422, "unprocessable"), "empty title is 422")
	st, tnew, _h = call("GET", "/api/v2/tasks/%s" % new_id)
	ver = tnew["data"].get("edit_version")
	detail = "/api/v2/tasks/T%s?view=" % new_id
	initial = call("GET", detail + "current")[1]["data"]
	ok(initial["edit_version"] == ver and not {"history", "trace"}.intersection(initial), "task dialog opens without history")
	ok(err_ok(call("PATCH", "/api/v2/tasks/%s" % new_id, {"title": "x", "version": "stale"}, ORIGIN), 409, "conflict"), "PATCH with a stale version is 409")
	st, _b, _h = call("PATCH", "/api/v2/tasks/%s" % new_id, {"title": "Renamed over v2", "description": "d2", "version": ver}, ORIGIN)
	ok(st == 200 and "Renamed over v2" in cli("t-list")[1], "PATCH /tasks/{id} edits the task")
	ok(call("GET", detail + "current")[1]["data"]["title"] == "Renamed over v2", "dialog sees a dashboard edit")
	cli("t-prerelease", str(new_id), "ready")
	current = call("GET", detail + "current")[1]["data"]
	expanded = call("GET", detail + "history")[1]["data"]
	ok(current["state"] == expanded["state"] == "prerelease" and current["actions"] == ["resume", "close"],
	   "dialog sees a separate CLI commit before the next panel refresh")
	ok("history" in expanded and expanded["trace"]["timeline"], "dialog expands history on request")
	st, pres, _h = call("GET", "/api/v2/panels?ids=tasks")
	pre = [t for t in pres["data"]["panels"]["tasks"]["data"]["open"] if t["id"] == new_id]
	ok(bool(pre) and pre[0]["state"] == "prerelease", "pre-release task is listed open with state prerelease")
	ok(bool(pre) and pre[0]["view"]["progress"]["text"] == "100%" and pre[0]["view"]["progress"]["color"] == "success", "pre-release task without a progress report shows a full green bar")
	ok(pre and pre[0]["actions"] == ["resume", "close"], "pre-release task allows resume and close only")
	ok(err_ok(call("POST", "/api/v2/tasks/%s/start" % new_id, {}, ORIGIN), 409, "conflict") and "PRE-RELEASE" in cli("t-show", str(new_id))[1],
	   "start of a pre-release task is 409 and changes nothing")
	ok(call("POST", "/api/v2/tasks/%s/resume" % new_id, {}, ORIGIN)[0] == 200, "resume of a pre-release task")
	cli("t-postrelease", str(new_id))
	ok(call("GET", "/api/v2/tasks/%s" % new_id)[1]["data"]["actions"] == ["resume", "prioritize", "close", "block-on-question"], "post-release task has no start")
	ok(call("POST", "/api/v2/tasks/%s/resume" % new_id, {}, ORIGIN)[0] == 200 and "T%s resumed from dashboard" % new_id in cli("inbox")[1], "resume is posted to the inbox")
	st, pres, _h = call("GET", "/api/v2/panels?ids=tasks")
	ok([t["state"] for t in pres["data"]["panels"]["tasks"]["data"]["open"] if t["id"] == new_id] != ["prerelease"], "resumed task is no longer pre-release")
	ok(call("POST", "/api/v2/tasks/2/pause", {}, ORIGIN)[0] == 200 and call("POST", "/api/v2/tasks/2/resume", {}, ORIGIN)[0] == 200, "pause and resume")
	st, pr, _h = call("POST", "/api/v2/tasks/2/prioritize", None, ORIGIN)
	ok(st == 200 and pr["data"].get("importance") in ("high", "critical", "medium"), "prioritize with an empty body")
	ok(err_ok(call("POST", "/api/v2/tasks/2/close", {"outcome": "nope"}, ORIGIN), 400), "bad close outcome is 400")
	ok(call("POST", "/api/v2/tasks/2/close", {"outcome": "done", "result": "closed by test"}, ORIGIN)[0] == 200, "close task")
	ok(call("GET", "/api/v2/tasks/2")[1]["data"]["open"] is False, "closed task is no longer open")
	ok(err_ok(call("POST", "/api/v2/tasks/2/start", {}, ORIGIN), 409), "starting a closed task is 409")
	ok(call("POST", "/api/v2/tasks/2/reopen", {}, ORIGIN)[0] == 200 and call("GET", "/api/v2/tasks/2")[1]["data"]["open"], "reopen task")
	ok(err_ok(call("POST", "/api/v2/tasks/999/start", {}, ORIGIN), 404), "action on an unknown task is 404")
	ok(err_ok(call("POST", "/api/v2/tasks/1/explode", {}, ORIGIN), 404), "unknown task action is 404")

	# --- questions
	ok(call("POST", "/api/v2/questions/1/answer", {"answer": "a"}, ORIGIN)[0] == 200, "answer question")
	st, answered, _h = call("GET", "/api/v2/questions/1")
	ok(st == 200 and answered["data"]["open"] is False and answered["data"]["options"] == [] and not answered["data"]["cli"], "answered question detail stays readable")
	ok(err_ok(call("POST", "/api/v2/questions/2/answer", {"answer": ""}, ORIGIN), 422), "empty answer is 422")
	ok(call("POST", "/api/v2/questions/2/close", {"reason": "not needed"}, ORIGIN)[0] == 200, "close question")

	# Both directions share numbers and one history, including after closing and resuming.
	st, created, _ = call("POST", "/api/v2/questions", {"text": "How many?"}, ORIGIN)
	ok(st == 201, "create author question")
	n = str(created["data"]["question_id"])
	path = "/api/v2/questions/" + n
	ok("q-reply " + n in cli("inbox")[1], "inbox gives the exact reply command")
	cli("q-show", n)	# q-reply is refused until the author's message was shown
	ok(cli("q-reply", n, "--project", "First", "Two")[0] == 0 and call("GET", path)[1]["data"]["turn"] == "answered", "master reply")
	ok(call("POST", path + "/project", {"project": "Second", "revision": 2}, ORIGIN)[0] == 200
	   and call("GET", path)[1]["data"]["project"] == "Second", "change project while following up")
	ok(call("POST", path + "/followup", {"text": "Why?"}, ORIGIN)[0] == 200, "author follows up")
	cli("q-show", n)	# q-reply is refused until the author's message was shown
	ok(cli("q-reply", n, "Two rows")[0] == 0, "master replies again")
	ok(call("POST", path + "/close", {"revision": 2}, ORIGIN)[0] == 409, "stale close rejected")
	ok(call("POST", path + "/close", {"revision": 5}, ORIGIN)[0] == 200, "close current reply")
	ok(call("POST", path + "/followup", {"text": "When?"}, ORIGIN)[0] == 200, "resume by writing")
	q = call("GET", path)[1]["data"]
	ok(q["turn"] == "master" and len(q["messages"]) == 5, "five ordered messages after resuming")
	ok(cli("q-reopen", "1", "Which day?")[0] == 0, "master requests more detail")
	ok(call("POST", "/api/v2/questions/1/answer", {"answer": "Friday"}, ORIGIN)[0] == 200 and
	   len(call("GET", "/api/v2/questions/1")[1]["data"]["messages"]) == 4, "second author answer in the same thread")

	# --- a real dashboard queue, resolved only by the master CLI
	job = "long-worker-" + "x" * 50
	path = "/api/v2/agents/" + job + "/messages"
	ok(err_ok(call("GET", path), 404), "unknown message target")
	worker, identity = worker_process()
	ok(cli("agent-add", "--from", "dashv2", job, "worker", "--status", "worker.md", "--run-id", "first", *identity)[0] == 0, "register worker")
	info = call("GET", path)[1]["data"]
	ok(info["running"] and info["master_online"] and info["mode"] == "followup", "no native address means follow-up only")
	body = dict(run_id=info["run_id"], mode=info["mode"], text="<b>Reminder</b>\n$(echo ignored)")
	ok(err_ok(call("POST", path, body, {"Origin": "http://example.invalid"}), 403), "message origin guard")
	ok(err_ok(call("POST", path, dict(body, state="forwarded"), ORIGIN), 400), "dashboard cannot send a receipt")
	ok(err_ok(call("POST", path, dict(body, run_id="old"), ORIGIN), 409), "stale run refused")
	ok(err_ok(call("POST", path, dict(body, text=" "), ORIGIN), 422), "empty message refused")
	st, resp, _ = call("POST", path, body, ORIGIN)
	ok(st == 201 and resp["data"]["messages"][0]["state"] == "waiting", "send queues a message")
	n = str(resp["data"]["message_id"])
	notice = cli("inbox")[1]
	ok("agent-message forward " + n in notice and "agent-message forwarded " + n in notice and "echo ignored" not in notice,
	   "inbox contains commands without the body")
	ok(cli("agent-message", "forwarded", n)[0] != 0, "no premature follow-up receipt")
	Path(P, "worker.md").write_text("STATUS: DONE\n", encoding="utf-8")
	worker.stdin.close()
	worker.wait(timeout=50)
	ok(err_ok(call("POST", path, body, ORIGIN), 409), "finished worker rejects further messages")
	ok(cli("agent-message", "forward", n)[0] == 0 and cli("agent-message", "forwarded", n)[0] == 0, "explicit master receipt")
	row = call("GET", path)[1]["data"]["messages"][0]
	ok(row["state"] == "forwarded" and row["text"] == body["text"], "forwarded history keeps literal text")
	worker, identity = worker_process()
	ok(cli("agent-add", "--from", "dashv2", "worker2", "worker", "--status", "second.md", "--run-id", "second", *identity)[0] == 0, "register second worker")
	path = "/api/v2/agents/worker2/messages"
	lock = Path(ENV["SESSION_MASTER_DIR"], "master.json")
	original = lock.read_bytes()
	try:
		lock.write_text(json.dumps(dict(json.loads(original), pid=2147483646)), encoding="utf-8")
		info = call("GET", path)[1]["data"]
		ok(info["running"] and not info["master_online"], "dead master detected before Send")
		st, res, _ = call("POST", path, dict(body, run_id=info["run_id"], mode=info["mode"]), ORIGIN)
		ok(st == 201 and res["data"]["messages"][0]["state"] == "waiting", "offline dashboard queue")
	finally:
		lock.write_bytes(original)
	n = str(res["data"]["message_id"])
	ok("agent-message forward " + n in cli("agent-message", "list")[1], "master recovers offline queue")
	ok(cli("agent-message", "failed", n, "No session")[0] == 0 and
	   call("GET", path)[1]["data"]["messages"][0]["reason"] == "No session", "rejected message keeps the reason")

	# --- settings and quota
	ok(err_ok(call("PATCH", "/api/v2/settings", {}, ORIGIN), 400) and err_ok(call("PATCH", "/api/v2/settings", {"bogus": 1}, ORIGIN), 400), "settings: empty or unknown keys are 400")
	st, s, _h = call("PATCH", "/api/v2/settings", {"quota_thresholds": {"warn_below_pct": 30, "block_below_pct": 5, "skip_exhausted": True}}, ORIGIN)
	ok(st == 200 and s["data"].get("quota_thresholds", {}).get("warn_below_pct") == 30, "PATCH /settings returns the new settings")
	st, s, _h = call("PATCH", "/api/v2/settings", {"model_tiers": {"claude": {"mid": "sonnet, high"}}}, ORIGIN)
	ok(st == 200 and s["data"]["model_tiers"]["claude"]["mid"] == "sonnet" and s["data"]["model_tier_efforts"]["claude"]["mid"] == "high",
	   "tier settings store effort separately from the model in API responses")
	bad_effort = call("PATCH", "/api/v2/settings", {"model_tiers": {"claude": {"mid": "sonnet, changed"}}}, ORIGIN)
	ok(err_ok(bad_effort, 422) and "Unknown effort" in bad_effort[1]["error"]["message"], "unknown tier effort returns a specific 422")
	st, s, _h = call("PATCH", "/api/v2/settings", {"model_tiers": {"claude": {"mid": "sonnet, auto"}}}, ORIGIN)
	ok(st == 200 and s["data"]["model_tier_efforts"]["claude"]["mid"] == "", "Auto clears the saved effort")
	pc = next(row for row in s["data"]["providers_catalog"] if row["id"] == "windsurf")
	ok(pc["effort_levels"] == [] and pc["offered_models"] == [], "unsupported CLI supplies Auto only and no availability list")
	st, s, _h = call("PATCH", "/api/v2/settings", {"model_tiers": {"claude": {"mid": "sonnet, medium"}}}, ORIGIN)
	with open(os.path.join(ENV["SESSION_MASTER_DIR"], "general-settings.json"), encoding="utf-8") as f:
		doc = json.load(f)
	ok(st == 200 and s["data"]["default_model_tier_efforts"]["claude"]["mid"] == "medium" and "claude" not in doc["model_tiers"],
	   "reset to project defaults restores configured effort and removes the tier override")
	pc = next(row for row in s["data"]["providers_catalog"] if row["id"] == "gpt")
	ok(pc["offered_models"] == ["gpt-example"] and pc["effort_levels_by_model"] == {"gpt-example": ["low"]},
	   "provider catalog exposes offline availability and model-specific effort levels")
	bad_model_effort = call("PATCH", "/api/v2/settings", {"model_tiers": {"gpt": {"mid": "gpt-example, high"}}}, ORIGIN)
	ok(err_ok(bad_model_effort, 422) and "Choose Auto, low" in bad_model_effort[1]["error"]["message"],
	   "tier validation uses the selected Codex model's levels")
	st, _b, _h = call("PUT", "/api/v2/providers/%s/quota" % pids[0], {"remaining_pct": 50, "window": "weekly"}, ORIGIN)
	ok(st == 200, "PUT /providers/{id}/quota")
	ok(call("DELETE", "/api/v2/providers/%s/quota" % pids[0], None, ORIGIN)[0] == 200, "DELETE /providers/{id}/quota")
	ok(err_ok(call("PUT", "/api/v2/providers/no-such-provider/quota", {"remaining_pct": 1}, ORIGIN), 404), "quota of an unknown provider is 404")

	# --- server-control guards
	ok(err_ok(call("POST", "/api/v2/notes/MI-1/comments", {"text": "x", "server_id": SID}), 403), "comment without Origin is 403")
	ok(err_ok(call("POST", "/api/v2/notes/MI-1/comments", {"text": "x", "server_id": "old"}, ORIGIN), 409), "comment with a stale server id is 409")
	ok(err_ok(call("POST", "/api/v2/server/restart", {"server_id": "old"}, ORIGIN), 409), "restart with a stale server id is 409")
	ok(err_ok(call("POST", "/api/v2/kit/upgrade", {"server_id": SID}), 403), "kit upgrade without Origin is 403")
	st, _b, _h = call("POST", "/api/v2/server/shutdown", {"server_id": SID}, ORIGIN)
	ok(st == 202, "POST /server/shutdown is 202")
	try:
		proc.wait(timeout=100)
		ok(True, "server stopped after shutdown")
	except subprocess.TimeoutExpired:
		ok(False, "server stopped after shutdown")
finally:
	if proc.poll() is None:
		proc.terminate()
		try:
			proc.wait(timeout=50)
		except subprocess.TimeoutExpired:
			proc.kill()
	shutil.rmtree(T, ignore_errors=True)

print("dashboard v2: %s" % ("OK" if not tkit.failures() else "%d FAIL" % tkit.failures()))
sys.exit(1 if tkit.failures() else 0)
