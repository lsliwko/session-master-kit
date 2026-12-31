#!/usr/bin/env python3
"""Dashboard audit fixes D4, D5, D7 and D8 in an isolated fixture project (any OS, Python 3.12+, stdlib only).

Run concurrent progress writers, legacy ledger upgrades and settings saves.
Run via integration/run.py --only live-dashboard-concurrent-settings-and-progress."""
import atexit
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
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
sys.path.insert(0, F.KIT)
TMP = tempfile.mkdtemp(prefix="kitt255-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
D = load(F.DASH, "dash_t255")
TP = D.TP
from smk.ledger import progress, revisions

ledger = Path(F.ENV["MASTER_LEDGER_FILE"])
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
	"""Start staggered writers and propagate every result or exception."""
	with ThreadPoolExecutor(max_workers=len(fns)) as pool:
		jobs = []
		for fn in fns:
			jobs.append(pool.submit(fn))
			time.sleep(0.1)
		return [job.result() for job in jobs]


# ---- D4: lost update of the progress row (real t-est processes) ----
tids = [1, 7]
for i in range(14):
	_, out = F.cli("t-add", "--title", "Race task %d" % i, "race text", check=True)
	tids.append(int(out.split("T")[1].split()[0].strip(":.,")))
procs = []
registry = os.path.join(F.STATE, "procs.json")
with open(registry, encoding="utf-8") as f:
	entries = json.load(f)
for entry in entries:
	# As in dashfix.cli, run estimates outside the simulated worker's ancestry.
	entry.pop("worker_pid", None)
	entry.pop("worker_lstart", None)
before = revisions.load(ledger).n
errors = []
with F.changed_files({registry: json.dumps(entries)}):
	try:
		for t in tids:
			for extra in (["--pct", "70", "--by", "agent"], ["--importance", "high", "--by", "master"]):
				procs.append(subprocess.Popen([sys.executable, "-I", F.MASTER, "t-est", str(t), "--state", "in_progress"] + extra,
				                              env=F.ENV, cwd=F.PROJ, stdout=subprocess.PIPE, stderr=subprocess.STDOUT))
		for p in procs:
			out, _ = p.communicate(timeout=600)
			if p.returncode:
				errors.append(out.decode("utf-8", "replace"))
	finally:
		for p in procs:
			if p.poll() is None:
				p.kill()
				p.wait()
snapshot = revisions.load(ledger)
rows = {r["task_id"]: (r["progress_pct"], r["importance"]) for r in progress.rows(snapshot)}
lost = [t for t in tids if rows.get(t) != (70, "high")]
ok(len(set(tids)) == 16 and not lost and not errors and snapshot.n == before + len(procs),
   "D4 %d pairs of parallel t-est keep both changes (lost: %s; errors: %s)" % (len(tids), lost, errors))

# Deterministic variant: delay the read so an unlocked read/modify/write loses an update.
TP._save_updates([(1, dict(state="in_progress", est_seconds=3600, progress_pct=10, importance="medium"))])
real_get = progress.row


def slow_get(values, tid):
	"""Wait after reading the progress from the current revision."""
	r = real_get(values, tid)
	time.sleep(SLOW)
	return r


before = revisions.load(ledger).n
progress.row = slow_get
try:
	results = parallel(lambda: TP._save_updates([(1, dict(progress_pct=70))]),
	                   lambda: TP._save_updates([(1, dict(importance="high"))]))
finally:
	progress.row = real_get
snapshot = revisions.load(ledger)
row = real_get(snapshot.values, 1)
ok(all(results) and snapshot.n == before + 2 and row["progress_pct"] == 70 and row["importance"] == "high" and row["est_seconds"] == 3600,
   "D4 two writers with a slow read keep both changes (pct %s, importance %s)" % (row["progress_pct"], row["importance"]))

# ---- D5: two processes converting an old progress database to the same ledger ----
worker = """import sys, time
from contextlib import ExitStack
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import master
master._submod('ledger')
from smk.install.ledger_upgrade import Upgrade
root = Path(sys.argv[2])
config = {'tooling': {'ledger_file': 'ledger.jsonl'}}
upgrade = Upgrade(root, root / 'session-master-kit', config, root / 'state')
time.sleep(max(0, float(sys.argv[3]) - time.time()))
with ExitStack() as stack:
    upgrade.lock(stack)
    if upgrade.needed():
        upgrade.apply()
        upgrade.discard()
        print('CONVERTED')
    else:
        print('ALREADY CONVERTED')
"""
bad = []
for rnd in range(6):
	root = Path(TMP) / ("old%d" % rnd)
	old = root / "state" / "plugins" / "task_progress" / "task_progress.db"
	old.parent.mkdir(parents=True)
	target = root / "ledger.jsonl"
	F.write_jsonl(str(target), [{"kind": "t", "event": "add", "id": 1, "title": "Old task", "text": "Old description"}])
	c = sqlite3.connect(old)
	c.execute("CREATE TABLE task_progress (task_id INTEGER PRIMARY KEY, state TEXT NOT NULL DEFAULT 'idle', progress_pct INTEGER, "
	          "est_seconds INTEGER, initial_est_seconds INTEGER, accumulated_seconds REAL NOT NULL DEFAULT 0.0, started_at REAL, "
	          "completed_at REAL, eta_epoch REAL, updated_at REAL NOT NULL, updated_by TEXT NOT NULL DEFAULT 'master', note TEXT NOT NULL DEFAULT '')")
	c.execute("CREATE TABLE task_progress_history (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER NOT NULL, ts REAL NOT NULL, "
	          "actor TEXT NOT NULL, state TEXT NOT NULL, progress_pct INTEGER, est_seconds INTEGER, remaining_seconds INTEGER, note TEXT NOT NULL DEFAULT '')")
	c.execute("INSERT INTO task_progress (task_id, state, progress_pct, est_seconds, initial_est_seconds, accumulated_seconds, "
	          "started_at, eta_epoch, updated_at) VALUES (1, 'review', 40, 600, 600, 300, 400, 700, 400)")
	c.executemany("INSERT INTO task_progress_history (task_id, ts, actor, state, progress_pct, est_seconds, remaining_seconds) "
	              "VALUES (1, ?, 'worker', ?, ?, 600, ?)",
	              [(100, "in_progress", 10, 600), (150, "review", 20, 550),
	               (350, "in_progress", 20, 550), (400, "review", 40, 500)])
	c.commit()
	c.close()
	source = old.read_bytes()
	t0 = str(time.time() + 0.5)
	ps = []
	try:
		for _ in range(2):
			ps.append(subprocess.Popen([sys.executable, "-I", "-c", worker, F.KIT, str(root), t0],
			                           env=F.ENV, cwd=str(root), stdout=subprocess.PIPE, stderr=subprocess.STDOUT))
		outs = [p.communicate(timeout=150)[0].decode("utf-8", "replace") for p in ps]
	finally:
		for p in ps:
			if p.poll() is None:
				p.kill()
				p.wait()
	if any(p.returncode for p in ps) or sorted(o.splitlines()[-1:] for o in outs) != [["ALREADY CONVERTED"], ["CONVERTED"]]:
		bad.append((rnd, outs))
		continue
	snapshot = revisions.load(target)
	current = progress.row(snapshot.values, 1)
	history = [r["put"]["T1/progress"] for r in revisions.history(target, "T1/progress") if r["op"] == "progress"]
	if (snapshot.n != 6 or current["state"] != "review" or current["progress_pct"] != 40 or current["importance"] != "medium"
	        or current["accumulated_seconds"] != 100 or current["est_seconds"] != 600 or current["started_at"] is not None
	        or current["eta_epoch"] is not None or [r["progress_pct"] for r in history] != [10, 20, 20, 40]
	        or old.read_bytes() != source):
		bad.append((rnd, current, history))
ok(not bad, "D5 two processes upgrading an old database preserve its progress in 6 rounds (failures: %s)" % bad)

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
for field, values, key in (("--importance", ("low", "critical"), "importance"), ("--pref-model", ("m1", "m2"), "pref_model")):
	def save(tid, value):
		"""Set a task preference via the same command used by dashboard edits."""
		args = ["--pref-provider", "claude" if tid == 1 else "gpt"] if field == "--pref-model" else []
		return F.cli("t-set", tid, field, value, *args)

	before = ledger.read_text(encoding="utf-8")
	damaged = before + '{"v":2\n'	# a whole damaged line (a last line without its end is a write cut off by a crash: moved aside)
	with F.changed_files({str(ledger): damaged}):
		ok(save(1, values[0])[0] != 0 and ledger.read_text(encoding="utf-8") == damaged,
		   "D8 damaged ledger preserved for " + key)
	cut = '{"v":2,"cut":"%s' % key	# no line end: a write cut off by a crash, never saved; kept aside, the save goes on
	with F.changed_files({str(ledger): before + cut}):
		rc = save(1, values[0])[0]
		after = ledger.read_text(encoding="utf-8")
		kept = [p.read_text(encoding="utf-8") for p in Path(F.STATE, "ledger-store").glob("*.cut-*")]
		ok(rc == 0 and after.startswith(before) and cut not in after and kept.count(cut) == 1,
		   "D8 cut-off last line kept aside, every saved line preserved for " + key)
	n = revisions.load(ledger).n
	results = parallel(lambda: save(1, values[0]), lambda: save(2, values[1]))
	snapshot = revisions.load(ledger)
	ok(all(rc == 0 for rc, _ in results) and snapshot.n == n + 2
	   and tuple(snapshot.values[f"T{tid}"].get(key) for tid in (1, 2)) == values,
	   "D8 two parallel saves retain both " + key + " values")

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
	mods = [D.P, D.PQ.P] if label == "quota overrides" else [D.P]
	reals = [slow_write(m, "replace_retry") for m in mods]
	try:
		parallel(save_a, save_b)
	finally:
		for m, r in zip(mods, reals):
			m.replace_retry = r
	with open(path, encoding="utf-8") as f:
		ok(check(json.load(f)), "D8 %s: two parallel saves keep both entries" % label)


sys.exit(1 if tkit.failures() else 0)
