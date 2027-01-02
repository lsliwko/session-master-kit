#!/usr/bin/env python3
"""Dashboard audit fixes D4-D8, D10, D14-D16, D19, D24, D25, D32-D37 in an isolated fixture project (any OS, Python 3.12+, stdlib only).

One check per finding; each check fails on the code before the fix. D4 runs in live-dashboard-concurrent-settings-and-progress, D5 uses two
processes that open an old database, D6 goes over HTTP. Usage: python3 test-kit-dash-settings-panel-errors-and-snapshots.py KIT_PROJECT_ROOT"""
import atexit
import importlib.util
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import redirect_stdout
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
from ledger_fixture import legacy
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

os.environ["DASHFIX_PLUGINS"] = "task_progress master_notes"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dashfix as F  # noqa: E402



ok = tkit.ok


def load(path, name):
	"""Load the module at PATH under NAME."""
	return tkit.load_path(name, path)


F.build()
os.environ.update(F.ENV)
ok(not os.path.exists(os.path.join(F.STATE, "plugins", "task_progress", "task-loop-spawned.json")),
   "no detached task loop runs beside the fixture: it writes state and ledger files every 60 s")
sys.path.insert(0, F.KIT)
PLUG = os.path.join(F.KIT, "plugins")
TMP = tempfile.mkdtemp(prefix="kitt255-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
D = load(F.DASH, "dash_t255")
TP = D.TP
def parallel(*fns):
	"""Run the callables FNS in threads, and wait for both results."""
	ts = [threading.Thread(target=fn) for fn in fns]
	for t in ts:
		t.start()
	for t in ts:
		t.join()


# D4 runs in live-dashboard-concurrent-settings-and-progress. D25 reads the progress history.
F.cli("t-est", "1", "--state", "in_progress", "--pct", "70", check=True)
ledger = F.ENV["MASTER_LEDGER_FILE"]

# ---- D5: two concurrent conversions read the same old database ----
worker = """import io, sqlite3, sys
sys.path.insert(0, sys.argv[2])
from smk.install.ledger_upgrade import Conversion
with sqlite3.connect(sys.argv[1], timeout=10, isolation_level=None) as db:
	db.execute('BEGIN IMMEDIATE')
	conversion = Conversion(io.BytesIO())
	conversion.put('add', 100, {'T1': {'title': 'First'}})
	conversion.progress(db)
	assert conversion.state.values['T1/progress']['state'] == 'idle'
	print('OK')
"""
bad = 0
for rnd in range(6):
	old = os.path.join(TMP, "old%d.db" % rnd)
	c = sqlite3.connect(old)
	c.execute("CREATE TABLE task_progress (task_id INTEGER PRIMARY KEY, state TEXT NOT NULL DEFAULT 'idle', progress_pct INTEGER, "
	          "est_seconds INTEGER, initial_est_seconds INTEGER, accumulated_seconds REAL NOT NULL DEFAULT 0.0, started_at REAL, "
	          "completed_at REAL, eta_epoch REAL, updated_at REAL NOT NULL, updated_by TEXT NOT NULL DEFAULT 'master', note TEXT NOT NULL DEFAULT '')")
	c.execute("CREATE TABLE task_progress_history (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER NOT NULL, ts REAL NOT NULL, "
	          "actor TEXT NOT NULL, state TEXT NOT NULL, progress_pct INTEGER, est_seconds INTEGER, remaining_seconds INTEGER, note TEXT NOT NULL DEFAULT '')")
	c.execute("INSERT INTO task_progress (task_id, updated_at) VALUES (1, 100)")
	c.commit()
	c.close()
	ps = [subprocess.Popen([sys.executable, "-I", "-c", worker, old, F.KIT], stdout=subprocess.PIPE, stderr=subprocess.STDOUT) for _ in range(2)]
	outs = [p.communicate()[0].decode() for p in ps]
	bad += sum(p.returncode != 0 or o.strip() != "OK" for p, o in zip(ps, outs))
ok(bad == 0, "D5 two processes upgrading an old database: no failure in 6 rounds (failures: %d)" % bad)

# ---- D6: wrong-typed state breaks the shared statistics snapshot ----
def panel_failed(entry):
	"""The aggregate exposes a failure reference instead of panel data."""
	return entry.get("version") == "error" and "reference" in entry.get("error", "") and "data" not in entry


for rel, txt in (("session-stats.jsonl", '{"provider": 5, "start": 5, "fresh": "x"}\n'),
                 ("general-settings.json", '{"enabled_providers": 5}')):
	with F.changed_files({os.path.join(F.STATE, rel): txt}):
		status, _, raw = F.request("/api/v2/panels?ids=usage,providers")
		body = json.loads(raw)
		panels = body["data"]["panels"]
		ok(status == 200 and body["ok"] is True and set(panels) == {"usage", "providers"}
		   and all(panel_failed(entry) for entry in panels.values()), "D6 %s: each requested panel reports the failure" % rel)
		# a panel is computed only from what it needs: usage does not read the settings
		status, _, raw = F.request("/api/v2/panels/" + ("providers" if rel == "general-settings.json" else "usage"))
		body = json.loads(raw)
		ok(status == 500 and body["ok"] is False and body["error"]["code"] == "internal_error",
		   "D6 %s: single panel returns HTTP 500 with a JSON error" % rel)
with F.changed_files({os.path.join(F.STATE, "context-limits.json"): '{"models": 5}'}):
	status, _, raw = F.request("/api/v2/panels/providers")
	ok(status == 200 and json.loads(raw)["ok"] is True, "D6 context-limits.json of an older kit or with wrong types: ignored")
F.api("/meta", fresh=True)

# ---- D7: general settings ----
gpath = D._general_settings_path()
os.makedirs(os.path.dirname(gpath), exist_ok=True)
with open(gpath, "w", encoding="utf-8") as f:
	f.write('{"delegation_instructions": "KEEP ME", "quota_thr')
good, payload = D._save_general_settings(delegation_instructions="new")
aside = [n for n in os.listdir(os.path.dirname(gpath)) if ".damaged-" in n]
ok(good and aside and "KEEP ME" in open(os.path.join(os.path.dirname(gpath), aside[0]), encoding="utf-8").read(),
   "D7 a damaged settings file is kept aside, not silently replaced (aside: %s)" % aside)
parallel(lambda: D._save_general_settings(delegation_instructions="from A"),
         lambda: D._save_general_settings(quota_thresholds={"warn_below_pct": 33}))
with open(gpath, encoding="utf-8") as f:
	saved = json.load(f)
ok(saved.get("delegation_instructions") == "from A" and (saved.get("quota_thresholds") or {}).get("warn_below_pct") == 33,
   "D7 two parallel settings saves keep both changes")

# ---- D8: priorities, model overrides, quota overrides ----
with F.changed_files({ledger: tkit.read(ledger)}):
	for field, values, key in (("--importance", ("high", "low"), "importance"), ("--pref-model", ("m1", "m2"), "pref_model")):
		def save(tid, value):
			"""Update the selected task field with the matching provider if needed."""
			args = ["--pref-provider", "claude" if tid == 1 else "gpt"] if field == "--pref-model" else []
			return F.cli("t-set", tid, field, value, *args)

		before = tkit.read(ledger)
		store = os.path.join(F.STATE, "ledger-store")
		for name in (os.listdir(store) if os.path.isdir(store) else []):
			if ".cut-" in name:
				os.remove(os.path.join(store, name))	# a cut file of an earlier round (its name has only seconds)
		with F.changed_files({ledger: before + '{"v":2'}):
			code, out = save(1, values[0])
			new = sorted(n for n in os.listdir(store) if ".cut-" in n)
			kept = [tkit.read(os.path.join(store, n)) for n in new]
			after = tkit.read(ledger)
			added = after[len(before):].splitlines() if after.startswith(before) and after.endswith("\n") else []
			good = (code == 0 and kept == ['{"v":2'] and len(added) == 1 and bool(json.loads(added[0]).get("n"))
			        and lf.values(ledger)["T1"].get(key) == values[0])
			ok(good, "D8 cut-off ledger line kept aside unchanged, the save goes on for " + key
			   + ("" if good else " (exit %s, cut files: %s, output: %s)" % (code, new, out[-300:])))
		tkit.drop_ledger_database(state=F.STATE)	# accept the restored file
		parallel(lambda: save(1, values[0]), lambda: save(2, values[1]))
		records = lf.values(ledger)
		ok(tuple(records[f"T{tid}"].get(key) for tid in (1, 2)) == values, "D8 two parallel saves retain both " + key + " values")
tkit.drop_ledger_database(state=F.STATE)	# accept the restored file

for label, path, save_a, save_b, check in (
	("quota overrides", os.path.join(F.STATE, "provider-quotas.json"), lambda: D.PQ.save_quota_override(F.STATE, "claude", remaining_pct=50),
	 lambda: D.PQ.save_quota_override(F.STATE, "gpt", remaining_pct=60), lambda d: "claude" in d and "gpt" in d),
):
	if os.path.exists(path):
		os.remove(path)
	with open(path, "w", encoding="utf-8") as f:
		f.write('{"1": "keep')
	save_a()
	names = [n for n in os.listdir(os.path.dirname(path)) if n.startswith(os.path.basename(path) + ".damaged-")]
	ok(bool(names), "D8 %s: a damaged file is kept aside" % label)
	os.remove(path)
	parallel(save_a, save_b)
	with open(path, encoding="utf-8") as f:
		ok(check(json.load(f)), "D8 %s: two parallel saves keep both entries" % label)

# ---- D10: unreadable resets_at ----
res_ok, res = D.PQ.save_quota_override(F.STATE, "claude", remaining_pct=40, resets_at="next tuesday")
ok(res_ok is False, "D10 an unreadable resets_at is rejected (%s)" % (res,))
res_ok, res = D.PQ.save_quota_override(F.STATE, "claude", remaining_pct=40, resets_at="2030-01-02 03:04")
ok(res_ok is True and res.get("resets_epoch"), "D10 a readable resets_at is accepted")

# ---- D15: torn line in the improvement ledger ----
led = os.path.join(TMP, "notes.jsonl")
with open(led, "w", encoding="utf-8") as f:
	f.write('{"note_id":"MI-0001","event":"add","status":"open","created_at":"1","title":"a"}\n{"note_id":"MI-0002","ev\n')
ok(len(D._collect_improvement_notes_detail(led)) == 1, "D15 a torn ledger line does not empty the improvement-notes panel")

# ---- D16: the real contention check lives in live_notes_lock.py ----
from unittest.mock import patch
import provider_self_test
with patch.object(provider_self_test, "evaluate", return_value={}) as evaluate:
	provider_self_test.run_throttled([], [], os.path.join(TMP, "n2.jsonl"), F.STATE, force=True)
	ok(evaluate.call_args[0][-1] == os.path.join(F.STATE, "plugins", "master_notes", "master-notes-ledgers.lock"),
	   "D16 the provider self-test uses the master_notes ledger lock")

# ---- D19, D36, D37: page script ----
js = open(os.path.join(F.KIT, "assets", "v2", "app.js"), encoding="utf-8").read()
ok("setTimeout(() => this.init()" in js, "D19 a failed /meta load is retried")
ok("this.error = e.message" in js and "x-text=\"error" in open(os.path.join(F.KIT, "assets", "v2", "index.html"), encoding="utf-8").read(),
   "D19 the page shows the API error message, not always 'server not reachable'")
ok("refresh: null" in js, "D36 the layout starts without a refresh interval, so the server's refresh_seconds applies")
ok("seq !== this.seq" in js, "D37 an older answer does not overwrite a newer one")

# ---- D6: one panel that raises gets its own error entry ----
V2 = D.api_v2 if hasattr(D, "api_v2") else load(os.path.join(F.KIT, "dashboard_api_v2.py"), "v2_t255")
if V2.D is None:
	V2.bind(D.__dict__)
real_live_snapshot = V2._live_snapshot
real_panel, real_locks, real_snapshot = V2._PANEL_BY_ID["tasks"], V2._PANEL_BY_ID["ledger"], V2._snapshot
V2._live_snapshot = V2._snapshot = lambda: {"generated_at": "x"}
V2._PANEL_BY_ID["tasks"] = lambda snap, args: 1 // 0
V2._PANEL_BY_ID["ledger"] = lambda snap, args: {"rows": []}
try:
	got = V2.get_panels({}, {"ids": ["tasks,ledger"]})["panels"]
	ok(panel_failed(got["tasks"]) and got["ledger"]["data"] == {"rows": []} and "error" not in got["ledger"],
	   "D6 a panel that raises gets an error entry, the other panel still answers")
except Exception as ex:
	ok(False, "D6 a panel that raises gets an error entry (%s)" % ex)
V2._PANEL_BY_ID["tasks"], V2._PANEL_BY_ID["ledger"], V2._snapshot = real_panel, real_locks, real_snapshot
V2._live_snapshot = real_live_snapshot

# ---- D24: a read that started before a write does not keep its old snapshot ----
real_snap = D.shared_snapshot
entered, release = threading.Event(), threading.Event()


def slow_snapshot():
	"""The next snapshot value after a pause."""
	entered.set()
	release.wait()
	return "old"


D.shared_snapshot = slow_snapshot
V2._invalidate()
t = threading.Thread(target=V2._snapshot)
t.start()
entered.wait()
V2._invalidate()	# the write
release.set()
t.join()
D.shared_snapshot = lambda: "new"
ok(V2._snapshot() == "new", "D24 the first read after a write shows the change")
D.shared_snapshot = real_snap

# ---- T274: tasks, questions and context answer without the statistics ----
real_stats, real_hourly, calls = D._maybe_refresh_stats, D._collect_hourly_tokens_24h, []


def counted(name, fn):
	"""FN that notes each call under NAME."""
	def run(*args, **kw):
		"""Count and pass on."""
		calls.append(name)
		return fn(*args, **kw)
	return run


D._maybe_refresh_stats, D._collect_hourly_tokens_24h = counted("stats", real_stats), counted("hourly", real_hourly)
real_live, real_table = D._collect_live, D.M.proc_table_snapshot
D._collect_live, D.M.proc_table_snapshot = counted("live", real_live), counted("ps", real_table)
V2._invalidate()
V2.SNAPSHOT_MAX_AGE_S = float("inf")
live = V2.get_panels({}, {"ids": [",".join(V2.LIVE_PANELS)]})["panels"]
ok(calls == ["ps", "live"] and all("data" in live[p] for p in V2.LIVE_PANELS), "T274 the live panels read no transcript and record no statistics (calls: %s)" % calls)
full = V2.get_panels({}, {"ids": [",".join(V2.LIVE_PANELS + ("usage", "providers"))]})["panels"]
ok(calls.count("live") == calls.count("ps") == 1 and calls.count("stats") == 1 and "data" in full["usage"], "T274 the statistics request reuses the live part just read (calls: %s)" % calls)
ok(all(full[p]["version"] == live[p]["version"] for p in ("tasks", "questions")), "T274 both requests show the same tasks and questions")
V2._invalidate()
V2.get_panels({}, {"ids": ["tasks"]})
ok(calls.count("live") == 2, "T274 a write drops the reused live part")
D._maybe_refresh_stats, D._collect_hourly_tokens_24h, D._collect_live, D.M.proc_table_snapshot = real_stats, real_hourly, real_live, real_table
ok("const LIVE = %s;" % json.dumps(list(V2.LIVE_PANELS)).replace('"', "'") in js, "T274 page and server name the same live panels")
refresh = js.partition("async refresh() {")[2].partition("async load(")[0]
ok("await Promise.all([" in refresh and "this.load(specs.filter(s => LIVE.includes(s) && s !== 'questions' || s === 'task-loop'), 'live', READ_TIMEOUT_MS)" in refresh
   and "this.load(specs.filter(s => s === 'questions'), 'questions', READ_TIMEOUT_MS)" in refresh
   and "this.load(specs.filter(s => s === 'sqlite'), 'sqlite', READ_TIMEOUT_MS)" in refresh
   and "this.load(specs.filter(s => s === 'context' ? shown.includes(s) : !LIVE.includes(s) && s !== 'sqlite' && s !== 'task-loop'), 'stats', STATS_TIMEOUT_MS)" in refresh,
   "T274 the page refreshes live panels, SQLite and statistics independently")
ok("this.online = e.status > 0" in js, "T274 only a missing answer means offline; a failed statistics request shows its error text")

# ---- D25: history of each task, not 200 rows over all tasks ----
_, revisions = lf.modules()
state = revisions.load(ledger)
base = time.time() - 5000
with open(ledger, "ab") as stream:
	for tid, count, note in ((1, 5, "old"), (7, 300, "new")):
		key = f"T{tid}/progress"
		for i in range(count):
			value = dict(state.values[key], updated_at=base + state.n, updated_by="x", state="idle", note=note, revision=state.n + 1)
			row = legacy(state, by="x", project="home", ts=str(value["updated_at"]), op="progress", put={key: value})
			state.apply(row)
			stream.write(revisions.encode(row))
_prog, hist = D._load_task_progress_db()
ok(len(hist.get(7, [])) == 20 and any(r["note"] == "old" for r in hist.get(1, [])), "D25 each task keeps its own newest history rows (T1: %d, T7: %d)" % (len(hist.get(1, [])), len(hist.get(7, []))))

# A dialog read must observe commits and resets even while the panel snapshot is warm.
from smk.dashboard import task_dialog
with patch.object(task_dialog.task_tokens, "_progress_history", side_effect=AssertionError("eager history")):
	first = V2.get_task({}, {"view": ["current"]}, 1)
ok(first["note"] == "old" and "trace" not in first and "history" not in first, "dialog opens from current progress")
with open(ledger, "rb") as stream:
	original = stream.read()
try:
	value = dict(state.values["T1/progress"], note="changed")
	revisions.append(ledger, by="worker", project="home", ts=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), op="progress", put={"T1/progress": value})
	with patch.object(revisions, "_restore", side_effect=AssertionError("unexpected reload")):
		changed = V2.get_task({}, {"view": ["current"]}, 1)
	ok(changed["note"] == "changed" and first["note"] == "old", "an appended revision leaves previous readers intact")
	with open(ledger, "wb") as stream:
		stream.write(original)
	ok(V2.get_task({}, {"view": ["history"]}, 1)["history"][0]["note"] == "old", "a reset discards later reports")
	with open(ledger, "wb") as stream:
		stream.write(original.replace(b'"note":"old"', b'"note":"alt"'))
	ok(V2.get_task({}, {"view": ["current"]}, 1)["note"] == "alt", "equal-length replacement at the same revision")
finally:
	with open(ledger, "wb") as stream:
		stream.write(original)
	tkit.drop_ledger_database(state=F.STATE)	# accept the restored file

# ---- D32: show prints the observation ----
buf = io.StringIO()
with redirect_stdout(buf):
	load(os.path.join(PLUG, "master_notes.py"), "mn_t255")._display_note({"note_id": "MI-1", "title": "t", "details": "d", "observation": "SEEN IT"})
ok("SEEN IT" in buf.getvalue(), "D32 `improvements show` prints the observation field")

# ---- D33, D34: failures of the steps are reported ----
real_run = subprocess.run


def failing(step):
	"""A subprocess.run that fails for master.py commands containing STEP."""
	def run(cmd, *a, **k):
		"""Fail the matching step, run the others."""
		if step in cmd:
			return subprocess.CompletedProcess(cmd, 1, "", "forced failure")
		return real_run(cmd, *a, **k)
	return run


rc, out = F.cli("t-add", "--title", "Start me", "start text")
nid = int(out.split("T")[1].split()[0].strip(":.,"))
subprocess.run = failing("t-status")
try:
	good, payload = D._start_task(nid)
finally:
	subprocess.run = real_run
ok(not good and "forced failure" in json.dumps(payload) and D._load_task_progress_db()[0][nid]["state"] == "idle",
   "D33 a failed t-status leaves progress idle")
subprocess.run = failing("t-est")
try:
	with patch.object(TP, "_smk_progress_commands", ("t-est",), create=True), patch.object(TP, "ledger_changes", None):
		good, payload = D._add_task("Added with failing t-est", est="10m")
finally:
	subprocess.run = real_run
ok(good and "forced failure" in json.dumps(payload), "D34 a failed t-est is reported in the add answer")

# ---- the "Use for reviews" tick of each provider ----
def catalog():
	"""The providers of the settings panel by id."""
	return {row["id"]: row for row in D._read_general_settings()["providers_catalog"]}


def tick(name, value):
	return D._save_general_settings(provider_rules={name: {"use_for_reviews": value}})


with F.changed_files({gpath: json.dumps({"enabled_providers": ["claude", "gpt"], "follow_master_only": False})}):
	rows = catalog()
	from smk.agents import reviewers
	from smk.dashboard import shared
	ok(any(row["role"] == "review" for row in rows["copilot"]["limits"]) == ("copilot" in reviewers.agent_providers(shared.P)),
	   "reviews: the Copilot context limit follows the reviewer pool")
	ok(rows["claude"]["use_for_reviews"] and rows["gpt"]["use_for_reviews"] and not rows["gpt"]["reviews_last"] and not rows["copilot"]["use_for_reviews"],
	   "reviews: Copilot stays out of automatic selection by default")
	good, payload = tick("claude", False)
	rows = catalog()
	ok(good and rows["claude"]["use_for_reviews"] is False and rows["gpt"]["reviews_last"], "reviews: a tick is saved; the other is the last one", str(payload))
	good, payload = D._save_general_settings(provider_rules={"claude": {"instructions": "x"}})
	ok(good and catalog()["claude"]["use_for_reviews"] is False, "reviews: another change of the rule keeps the tick", str(payload))
	good, payload = tick("gpt", False)
	ok(not good and "stays ticked" in payload["error"] and catalog()["gpt"]["use_for_reviews"], "reviews: the last tick stays", str(payload))
	good, payload = tick("gpt", "no")
	ok(not good and "boolean" in payload["error"], "reviews: the tick is a boolean", str(payload))
	for change in ({"enabled_providers": ["copilot"]}, {"enabled_providers": ["claude"]}, {"follow_master_only": True}, {"enabled_providers": ["claude"], "provider_rules": {"claude": {"instructions": "y"}}}):
		good, payload = D._save_general_settings(**change)
		ok(not good and "stays ticked" in payload["error"] and D._read_general_settings()["enabled_providers"] == ["claude", "gpt"],
		   "reviews: the last ticked provider is not switched off", str((change, payload)))
	good, payload = D._save_general_settings(enabled_providers=["claude"], provider_rules={"claude": {"use_for_reviews": True}})
	ok(good, "reviews: switched off together with a tick for another one", str(payload))

# ---- the safety-net size is checked against the hard limit of the same save ----
def sizes(hard, size):
	"""Save both; (whether it was saved, the hard limit and the size in use after it)."""
	good, payload = D._save_general_settings(provider_rules={"claude": {"master_context": hard}}, safety_net_compaction_tokens=size)
	doc = json.loads(open(gpath, encoding="utf-8").read())
	return good, doc.get("provider_rules", {}).get("claude", {}).get("master_context"), doc.get("safety_net_compaction_tokens")


with F.changed_files({gpath: json.dumps({"provider_rules": {"claude": {"master_context": 150000}}, "safety_net_compaction_tokens": 120000})}), \
		patch.dict(os.environ):
	os.environ.pop("MAIN_CONTEXT_HARD", None)
	ok(sizes(180000, 170000) == (True, 180000, 170000), "safety net: a limit raised in the same save counts", str(sizes(180000, 170000)))
	ok(sizes(150000, 160000) == (False, 180000, 170000), "safety net: a limit lowered in the same save counts")
	ok(sizes(150000, 150000) == (True, 150000, 150000), "safety net: the new limit itself is allowed")

# ---- no allowance left for reviews: the warning of the Context window panel ----
from smk.dashboard import review_allowance, shared  # noqa: E402
from smk.jobqueue import store as job_store  # noqa: E402

left = {"claude": {"status": "exhausted", "remaining_pct": 0, "resets_at": "2999-01-01T10:00:00Z"}, "gpt": {"status": "ok", "remaining_pct": 1}}
rows = {"jobs": [{"kind": "agent", "state": "waiting", "state_dir": shared.M.STATE, "start": {"options": {"kind": "review"}}},
                 {"kind": "agent", "state": "waiting", "state_dir": shared.M.STATE, "start": {"options": {}, "review": True}},
                 {"kind": "agent", "state": "waiting", "state_dir": shared.M.STATE, "start": {"options": {"kind": "code"}}},
                 {"kind": "agent", "state": "running", "state_dir": shared.M.STATE, "start": {"options": {"kind": "review"}}}]}
with F.changed_files({gpath: json.dumps({"enabled_providers": ["claude", "gpt"], "follow_master_only": False})}), \
		patch.object(shared.PQ, "probe_provider_quota", lambda name, *a, **k: left.get(name) or {"status": "ok", "remaining_pct": 50, "window": "weekly", "thresholds": {}, "detail": ""}), patch.object(job_store, "load", lambda: rows):
	found = review_allowance.warning()
	ok(found and [p["id"] for p in found["providers"]] == ["claude", "gpt"] and found["waiting"] == 2
	   and found["providers"][0]["resets_at"].startswith("2999") and found["providers"][1]["resets_at"] == "",
	   "no reviewer has allowance left: providers, waiting reviews and resets", str(found))
	from smk.jobqueue import starts
	kinds = ("code,Review", "REVIEW", "review", "preview", "", None)
	mixed = [{"kind": "agent", "state": "waiting", "state_dir": shared.M.STATE, "start": {"options": {"kind": kind}}} for kind in kinds]
	with patch.object(starts.reviewers, "reviewers", lambda **_: []), patch.object(starts.reviewers, "refusal", lambda *a: "no"):
		held = sum(starts.review_block(job["start"], "gpt") is not None for job in mixed)
	with patch.object(job_store, "load", lambda: {"jobs": mixed}):
		ok(review_allowance.warning()["waiting"] == held == 3, "a job recorded without the review mark counts as the queue counts it", str(held))
	for reset in (10 ** 30, "9" * 40, float("inf"), 10 ** 400, "soon"):
		for key in ("resets_epoch", "resets_at"):
			left["gpt"] = {"status": "exhausted", "remaining_pct": 0, key: reset}
			found = review_allowance.warning()
			ok(found and found["providers"][1]["resets_at"] == "", "a reset time that is no date is left out", str((key, found)))
	for percent, skip, empty in ((7, True, True), (7, False, False), (1, False, True)):
		left["gpt"] = {"status": "exhausted", "remaining_pct": percent, "thresholds": {"skip_exhausted": skip}}
		ok((review_allowance.warning() is not None) == empty, "Skip below counts only while it is switched on", str((percent, skip)))
	left["gpt"] = {"status": "ok", "remaining_pct": 50}
	ok(review_allowance.warning() is None, "one reviewer with allowance: no warning")
	with F.changed_files({gpath: json.dumps({"enabled_providers": ["claude", "gpt"], "follow_master_only": False,
	                                        "provider_rules": {"gpt": {"use_for_reviews": False}}})}):
		ok([p["id"] for p in (review_allowance.warning() or {}).get("providers", [])] == ["claude"], "only the ticked providers count")

print("FAILS: %d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
