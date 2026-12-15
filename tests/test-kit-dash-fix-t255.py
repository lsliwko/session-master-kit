#!/usr/bin/env python3
"""Dashboard audit fixes D4-D8, D10, D14-D16, D19, D24, D25, D32-D37 in an isolated fixture project (any OS, Python 3.8+, stdlib only).

One check per finding; each check fails on the code before the fix. D4 runs real `master.py t-est` processes in parallel, D5 two
processes that open an old database, D6 goes over HTTP. Usage: python3 test-kit-dash-fix-t255.py KIT_PROJECT_ROOT"""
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

os.environ["DASHFIX_PLUGINS"] = "task_progress master_notes activity_log fast_handover"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dashfix as F  # noqa: E402

fails = 0


def ok(cond, what):
	"""Print PASS/FAIL for one check and count failures."""
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	if not cond:
		fails += 1


def load(path, name):
	"""Load the module at PATH under NAME."""
	spec = importlib.util.spec_from_file_location(name, path)
	mod = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(mod)
	return mod


F.build()
os.environ.update(F.ENV)
sys.path.insert(0, F.KIT)
PLUG = os.path.join(F.KIT, "plugins")
TPPATH = os.path.join(PLUG, "task_progress.py")
TMP = tempfile.mkdtemp(prefix="kitt255-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
D = load(F.DASH, "dash_t255")
TP = D.TP
SLOW = 0.4


def slow_write(mod, attr="write_atomic"):
	"""Make mod.write_atomic (or ATTR) slow (both parallel writers have read the old file before either has written)."""
	real = getattr(mod, attr)

	def slow(*a, **k):
		"""write_atomic after a pause."""
		time.sleep(SLOW)
		return real(*a, **k)
	setattr(mod, attr, slow)
	return real


def parallel(*fns):
	"""Run the callables FNS in threads, the second one a little later than the first."""
	ts = [threading.Thread(target=fn) for fn in fns]
	for t in ts:
		t.start()
		time.sleep(0.1)
	for t in ts:
		t.join()


# ---- D4: lost update of the progress row (real t-est processes) ----
tids = [1, 7]
for i in range(14):
	rc, out = F.cli("t-add", "--title", "Race task %d" % i, "race text")
	tids.append(int(out.split("T")[1].split()[0].strip(":.,")) if rc == 0 and "T" in out else 0)
tids = [t for t in tids if t]
procs = []
for t in tids:
	for extra in (["--pct", "70", "--by", "agent"], ["--importance", "high", "--by", "master"]):
		procs.append(subprocess.Popen([sys.executable, "-I", F.MASTER, "t-est", str(t), "--state", "in_progress"] + extra,
		                              env=F.ENV, cwd=F.PROJ, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
for p in procs:
	p.wait()
db = os.path.join(F.STATE, "plugins", "task_progress", "task_progress.db")
con = sqlite3.connect(db)
rows = {r[0]: (r[1], r[2]) for r in con.execute("SELECT task_id, progress_pct, importance FROM task_progress")}
con.close()
lost = [t for t in tids if rows.get(t) != (70, "high")]
ok(len(tids) >= 12 and not lost, "D4 %d pairs of parallel t-est keep both changes (lost: %s)" % (len(tids), lost))

# deterministic variant: both writers read the row slowly, so without the read inside the transaction one change is lost
TPM = load(TPPATH, "tp_t255")
c0 = sqlite3.connect(os.path.join(TMP, "det.db"), timeout=10, isolation_level=None)
TPM._init_db(c0)
TPM.upsert_task_progress(c0, 1, state="in_progress", est_seconds=3600, progress_pct=10)
real_get = TPM._get_row


def slow_get(conn, tid):
	"""_get_row after a pause."""
	r = real_get(conn, tid)
	time.sleep(SLOW)
	return r


TPM._get_row = slow_get
parallel(lambda: TPM.upsert_task_progress(sqlite3.connect(os.path.join(TMP, "det.db"), timeout=10, isolation_level=None), 1, progress_pct=70),
         lambda: TPM.upsert_task_progress(sqlite3.connect(os.path.join(TMP, "det.db"), timeout=10, isolation_level=None), 1, importance="high"))
TPM._get_row = real_get
row = real_get(c0, 1)
ok(row["progress_pct"] == 70 and row["importance"] == "high", "D4 two writers with a slow read keep both changes (pct %s, importance %s)" % (row["progress_pct"], row["importance"]))

# ---- D5: schema upgrade of an old database by two processes ----
worker = ("import sys,time,sqlite3,importlib.util\n"
          "s=importlib.util.spec_from_file_location('tp',%r);m=importlib.util.module_from_spec(s);s.loader.exec_module(m)\n"
          "c=sqlite3.connect(sys.argv[1],timeout=10,isolation_level=None)\n"
          "while time.time()<float(sys.argv[2]): pass\n"
          "try:\n m._init_db(c);print('OK')\nexcept Exception as e:\n print('ERR',e)\n") % TPPATH
bad = 0
for rnd in range(6):
	old = os.path.join(TMP, "old%d.db" % rnd)
	c = sqlite3.connect(old)
	c.execute("CREATE TABLE task_progress (task_id INTEGER PRIMARY KEY, state TEXT NOT NULL DEFAULT 'idle', progress_pct INTEGER, "
	          "est_seconds INTEGER, initial_est_seconds INTEGER, accumulated_seconds REAL NOT NULL DEFAULT 0.0, started_at REAL, "
	          "completed_at REAL, eta_epoch REAL, updated_at REAL NOT NULL, updated_by TEXT NOT NULL DEFAULT 'master', note TEXT NOT NULL DEFAULT '')")
	c.execute("CREATE TABLE task_progress_history (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER NOT NULL, ts REAL NOT NULL, "
	          "actor TEXT NOT NULL, state TEXT NOT NULL, progress_pct INTEGER, est_seconds INTEGER, remaining_seconds INTEGER, note TEXT NOT NULL DEFAULT '')")
	c.commit()
	c.close()
	t0 = str(time.time() + 1.5)
	ps = [subprocess.Popen([sys.executable, "-I", "-c", worker, old, t0], stdout=subprocess.PIPE, stderr=subprocess.STDOUT) for _ in range(2)]
	outs = [p.communicate()[0].decode() for p in ps]
	bad += sum("ERR" in o for o in outs)
ok(bad == 0, "D5 two processes upgrading an old database: no failure in 6 rounds (failures: %d)" % bad)

# ---- D6: wrong-typed state over HTTP, one broken panel ----
import urllib.error
for rel, txt in (("context-limits.json", '{"models": 5}'), ("session-stats.jsonl", '{"provider": 5, "start": 5, "fresh": "x"}\n'),
                 ("general-settings.json", '{"enabled_providers": 5}')):
	with F.changed_files({os.path.join(F.STATE, rel): txt}):
		try:
			F.api("/panels", fresh=True)
			ok(False, "D6 %s: expected an error answer" % rel)
		except urllib.error.HTTPError as ex:
			body = json.loads(ex.read().decode("utf-8"))
			ok(ex.code == 500 and body.get("ok") is False and body["error"]["code"] == "internal_error", "D6 %s: HTTP 500 with a JSON error" % rel)
		except Exception as ex:
			ok(False, "D6 %s: the server gave no HTTP answer (%s)" % (rel, type(ex).__name__))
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
real = slow_write(D.P)
try:
	parallel(lambda: D._save_general_settings(delegation_instructions="from A"),
	         lambda: D._save_general_settings(quota_thresholds={"warn_below_pct": 33}))
finally:
	D.P.write_atomic = real
with open(gpath, encoding="utf-8") as f:
	saved = json.load(f)
ok(saved.get("delegation_instructions") == "from A" and (saved.get("quota_thresholds") or {}).get("warn_below_pct") == 33,
   "D7 two parallel settings saves keep both changes")

# ---- D8: priorities, model overrides, quota overrides ----
for label, path, save_a, save_b, check in (
	("task priorities", D._task_priority_overrides_path(), lambda: D._save_task_priority_override(1, "high"),
	 lambda: D._save_task_priority_override(2, "low"), lambda d: d.get("1") == "high" and d.get("2") == "low"),
	("task model overrides", D._task_model_overrides_path(), lambda: D._save_task_model_override(1, "claude", "m1"),
	 lambda: D._save_task_model_override(2, "gpt", "m2"), lambda d: "1" in d and "2" in d),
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
	mods = [D.P, D.PQ.P] if label == "quota overrides" else [D.P]
	reals = [slow_write(m, "replace_retry") for m in mods]
	try:
		parallel(save_a, save_b)
	finally:
		for m, r in zip(mods, reals):
			m.replace_retry = r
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

# ---- D16: self-test and master_notes share one lock ----
lockdir = os.path.join(F.STATE, "plugins", "master_notes")
os.makedirs(lockdir, exist_ok=True)
held = open(os.path.join(lockdir, "master-notes-ledgers.lock"), "a+")
PCm = load(os.path.join(F.KIT, "platform_compat.py"), "pc_t255")
PCm.lock_ex(held)
code = ("import sys\nsys.path.insert(0, %r)\nimport provider_self_test as T\nT.run_throttled([], [], %r, %r, force=True)\n") % (
	F.KIT, os.path.join(TMP, "n2.jsonl"), F.STATE)
blocked = False
try:
	subprocess.run([sys.executable, "-I", "-c", code], timeout=3, capture_output=True)
except subprocess.TimeoutExpired:
	blocked = True
ok(blocked, "D16 the provider self-test waits for the lock the master_notes plugin holds")
PCm.lock_un(held)
held.close()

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
real_panel, real_snapshot = V2._PANEL_BY_ID["tasks"], V2._snapshot
V2._snapshot = lambda: {"generated_at": "x"}
V2._PANEL_BY_ID["tasks"] = lambda snap, args: 1 // 0
V2._PANEL_BY_ID["locks"] = lambda snap, args: {"rows": []}
try:
	got = V2.get_panels({}, {"ids": ["tasks,locks"]})["panels"]
	ok("error" in got["tasks"] and "data" in got["locks"], "D6 a panel that raises gets an error entry, the other panel still answers")
except Exception as ex:
	ok(False, "D6 a panel that raises gets an error entry (%s)" % ex)
V2._PANEL_BY_ID["tasks"], V2._snapshot = real_panel, real_snapshot

# ---- D24: a read that started before a write does not keep its old snapshot ----
real_snap = D.shared_snapshot
answers = ["old", "new"]


def slow_snapshot():
	"""The next snapshot value after a pause."""
	v = answers.pop(0)
	time.sleep(0.4)
	return v


D.shared_snapshot = slow_snapshot
V2._invalidate()
t = threading.Thread(target=V2._snapshot)
t.start()
time.sleep(0.1)
V2._invalidate()	# the write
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
ok(0 < js.find("await this.load(specs.filter((s) => LIVE.includes(s)), known, seq)") < js.find("&& await this.load(specs.filter((s) => s === 'context' || !LIVE.includes(s))"),
   "T274 the page asks for the live panels first, then for the statistics")
ok("this.online = e.status > 0" in js, "T274 only a missing answer means offline; a failed statistics request shows its error text")

# ---- D25: history of each task, not 200 rows over all tasks ----
c = sqlite3.connect(db, timeout=5, isolation_level=None)
base = time.time() - 5000
for i in range(5):
	c.execute("INSERT INTO task_progress_history (task_id, ts, actor, state, note) VALUES (?, ?, 'x', 'idle', 'old')", (1, base + i))
for i in range(300):
	c.execute("INSERT INTO task_progress_history (task_id, ts, actor, state, note) VALUES (?, ?, 'x', 'idle', 'new')", (7, base + 100 + i))
c.close()
_prog, hist = D._load_task_progress_db()
ok(len(hist.get(7, [])) == 20 and any(r["note"] == "old" for r in hist.get(1, [])), "D25 each task keeps its own newest history rows (T1: %d, T7: %d)" % (len(hist.get(1, [])), len(hist.get(7, []))))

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
ok(good and "forced failure" in json.dumps(payload), "D33 a failed t-status is reported in the start answer")
subprocess.run = failing("t-est")
try:
	good, payload = D._add_task("Added with failing t-est")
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

print("FAILS: %d" % fails)
sys.exit(1 if fails else 0)
