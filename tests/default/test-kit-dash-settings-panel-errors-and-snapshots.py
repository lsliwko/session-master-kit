#!/usr/bin/env python3
"""Dashboard audit fixes D4-D8, D10, D14-D16, D19, D24, D25, D32-D37 in an isolated fixture project (any OS, Python 3.8+, stdlib only).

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
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

os.environ["DASHFIX_PLUGINS"] = "task_progress master_notes activity_log fast_handover"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dashfix as F  # noqa: E402



ok = tkit.ok


def load(path, name):
	"""Load the module at PATH under NAME."""
	return tkit.load_path(name, path)


F.build()
os.environ.update(F.ENV)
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


for rel, txt in (("context-limits.json", '{"models": 5}'), ("session-stats.jsonl", '{"provider": 5, "start": 5, "fresh": "x"}\n'),
                 ("general-settings.json", '{"enabled_providers": 5}')):
	with F.changed_files({os.path.join(F.STATE, rel): txt}):
		status, _, raw = F.request("/api/v2/panels?ids=efficiency,providers")
		body = json.loads(raw)
		panels = body["data"]["panels"]
		ok(status == 200 and body["ok"] is True and set(panels) == {"efficiency", "providers"}
		   and all(panel_failed(entry) for entry in panels.values()), "D6 %s: each requested panel reports the failure" % rel)
		status, _, raw = F.request("/api/v2/panels/efficiency")
		body = json.loads(raw)
		ok(status == 500 and body["ok"] is False and body["error"]["code"] == "internal_error",
		   "D6 %s: single panel returns HTTP 500 with a JSON error" % rel)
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
		with F.changed_files({ledger: before + '{"v":2'}):
			ok(save(1, values[0])[0] != 0 and tkit.read(ledger) == before + '{"v":2', "D8 damaged ledger preserved for " + key)
		parallel(lambda: save(1, values[0]), lambda: save(2, values[1]))
		records = lf.values(ledger)
		ok(tuple(records[f"T{tid}"].get(key) for tid in (1, 2)) == values, "D8 two parallel saves retain both " + key + " values")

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

# ---- D14: torn line in the activity log ----
class FakeApi:
	"""Plugin api that records the command and returns real paths."""

	def __init__(self, name):
		"""Remember the plugin NAME."""
		self.name, self.cmds, self.project_dir = name, {}, TMP

	def config(self):
		"""No configuration."""
		return {}

	def state_path(self, n):
		"""A file in the temporary folder."""
		return os.path.join(TMP, self.name + "-" + n)

	def command(self, name, fn, *a, **kw):
		"""Remember the command."""
		self.cmds[name] = fn

	def __getattr__(self, name):
		"""Every other registration is ignored."""
		return lambda *a, **k: None


act = load(os.path.join(PLUG, "activity_log.py"), "act_t255")
api = FakeApi("act")
act.register(api)
with open(api.state_path("events.jsonl"), "w", encoding="utf-8") as f:
	f.write('{"time": "t1", "event": "t_add", "id": 1}\n{"time": "t2", "even\n{"time": "t3", "event": "t_done", "id": 2}\n')
buf = io.StringIO()
with redirect_stdout(buf):
	api.cmds["activity"]([])
ok("t1" in buf.getvalue() and "t3" in buf.getvalue() and "empty" not in buf.getvalue(), "D14 a torn line does not empty the activity log")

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
real_panel, real_locks, real_snapshot = V2._PANEL_BY_ID["tasks"], V2._PANEL_BY_ID["locks"], V2._snapshot
V2._live_snapshot = V2._snapshot = lambda: {"generated_at": "x"}
V2._PANEL_BY_ID["tasks"] = lambda snap, args: 1 // 0
V2._PANEL_BY_ID["locks"] = lambda snap, args: {"rows": []}
try:
	got = V2.get_panels({}, {"ids": ["tasks,locks"]})["panels"]
	ok(panel_failed(got["tasks"]) and got["locks"]["data"] == {"rows": []} and "error" not in got["locks"],
	   "D6 a panel that raises gets an error entry, the other panel still answers")
except Exception as ex:
	ok(False, "D6 a panel that raises gets an error entry (%s)" % ex)
V2._PANEL_BY_ID["tasks"], V2._PANEL_BY_ID["locks"], V2._snapshot = real_panel, real_locks, real_snapshot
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
full = V2.get_panels({}, {"ids": [",".join(V2.LIVE_PANELS + ("efficiency", "providers"))]})["panels"]
ok(calls.count("live") == calls.count("ps") == 1 and calls.count("stats") == 1 and "data" in full["efficiency"], "T274 the statistics request reuses the live part just read (calls: %s)" % calls)
ok(all(full[p]["version"] == live[p]["version"] for p in ("tasks", "questions", "locks")), "T274 both requests show the same tasks, questions and file locks")
V2._invalidate()
V2.get_panels({}, {"ids": ["tasks"]})
ok(calls.count("live") == 2, "T274 a write drops the reused live part")
D._maybe_refresh_stats, D._collect_hourly_tokens_24h, D._collect_live, D.M.proc_table_snapshot = real_stats, real_hourly, real_live, real_table
ok("const LIVE = %s;" % json.dumps(list(V2.LIVE_PANELS)).replace('"', "'") in js, "T274 page and server name the same live panels")
refresh = js.partition("async refresh() {")[2].partition("async load(")[0]
ok("await Promise.all([" in refresh and "this.load(specs.filter(s => LIVE.includes(s)), 'live', READ_TIMEOUT_MS)" in refresh
   and "this.load(specs.filter(s => s === 'sqlite'), 'sqlite', READ_TIMEOUT_MS)" in refresh
   and "this.load(specs.filter(s => s === 'context' || (!LIVE.includes(s) && s !== 'sqlite')), 'stats', STATS_TIMEOUT_MS)" in refresh,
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
			row = revisions.entry(state, by="x", project="home", ts=str(value["updated_at"]), op="progress", put={key: value})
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
	revisions.append(ledger, by="worker", project="home", ts="now", op="progress", put={"T1/progress": value})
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

# ---- D35: fast_handover works in the project folder ----
fh = load(os.path.join(PLUG, "fast_handover.py"), "fh_t255")
api = FakeApi("fast_handover")
fh.register(api)
fn = next(iter(api.cmds.values()), None) if api.cmds else None
if fn is None:
	fn = [v for v in api.cmds.values()][0] if api.cmds else None
cells = dict(zip(fn.__code__.co_freevars, [c.cell_contents for c in (fn.__closure__ or ())])) if fn else {}
ok(cells.get("project_root") == TMP, "D35 fast_handover uses api.project_dir as the project folder")

print("FAILS: %d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
