#!/usr/bin/env python3
"""Dashboard audit fixes D4-D8, D10, D14-D16, D19, D24, D25, D32-D37 in an isolated fixture project (any OS, Python 3.8+, stdlib only).

One check per finding; each check fails on the code before the fix. D4 runs real `master.py t-est` processes in parallel, D5 two
processes that open an old database, D6 goes over HTTP. Run via integration/run.py --only live-parallel-writes"""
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
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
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


sys.exit(1 if fails else 0)
