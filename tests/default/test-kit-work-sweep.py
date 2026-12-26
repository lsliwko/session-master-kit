#!/usr/bin/env python3
"""Clean-up of finished agents' work folders and project copies (work_sweep.py): the decision (removed or kept + reason), agent-done,
the master loop step (interval, off switch, delete errors) and the `sweep-work` command with --dry-run. Everything runs in a temporary
project; nothing outside it is touched.
Usage: python3 test-kit-work-sweep.py KIT_FOLDER"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = os.path.realpath(tempfile.mkdtemp(prefix="kitsweep-"))
atexit.register(shutil.rmtree, T, ignore_errors=True)
P = os.path.join(T, "proj")
shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
ROOT = os.path.join(T, "agents")
ST = os.path.join(T, "state")
SRCDIR = os.path.join(T, "source")
TARGET = os.path.join(T, "target")
OUTSIDE = os.path.join(T, "outside")
STATUS = os.path.join(P, "docs", "agent-status")
for d in (STATUS, os.path.join(P, ".claude"), ROOT, SRCDIR, TARGET, OUTSIDE):
	os.makedirs(d, exist_ok=True)
open(os.path.join(SRCDIR, "a.txt"), "w").write("one\n")
open(os.path.join(TARGET, "a.txt"), "w").write("one\n")
open(os.path.join(OUTSIDE, "keep.txt"), "w").write("precious")
CONF = os.path.join(P, ".claude", "session-master-config.json")


def write_config(**sweep):
	"""Write the project config: work root, copies inside the work folder of each job, optional work_sweep block."""
	cfg = {"tooling": {"agent_cache_dir": ROOT}, "copies": {"source": SRCDIR, "dir": os.path.join(ROOT, "{job}", "repo")}}
	if sweep:
		cfg["work_sweep"] = sweep
	json.dump(cfg, open(CONF, "w"))


write_config()
D = os.path.join(P, "docs")
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=ST, SESSION_MASTER_DIR=ST, CLAUDE_SESSION_PID=str(os.getpid()),
           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_TEST_LOAD="1", MASTER_NO_BUILD_CHECK="1", AFTER_DEMO_BUSY="[]",
           MASTER_QUESTIONS_FILE=os.path.join(D, "q.md"), MASTER_TASKS_FILE=os.path.join(D, "t.md"),
           MASTER_LEDGER_FILE=os.path.join(D, "ledger.jsonl"), SESSION_MASTER_KIT_LEDGER_OK="1", PYTHONIOENCODING="utf-8")
M = os.path.join(P, "session-master-kit", "master.py")
NOW = time.time()
DAY = 86400


ok = tkit.ok


def run(*args, py=None):
	"""Run master.py with ARGS (or the python snippet PY with the kit importable); return (exit code, stdout + stderr)."""
	cmd = [sys.executable, "-I", M] + list(args)
	if py:
		cmd = [sys.executable, "-I", "-c", "import sys; sys.path.insert(0, %r); import master as m\n%s" % (os.path.dirname(M), py)]
	r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ENV, cwd=P, timeout=180)
	return r.returncode, r.stdout.decode("utf-8", "replace")


def age(path, days):
	"""Set the mtime of PATH and everything below it (symlinks themselves untouched) to DAYS days ago."""
	t = NOW - days * DAY
	for dp, dn, fn in os.walk(path, topdown=False):
		for n in fn + dn:
			p = os.path.join(dp, n)
			try:
				os.utime(p, (t, t), follow_symlinks=False)
			except (NotImplementedError, OSError):
				pass
	os.utime(path, (t, t))


def agent(job, final="STATUS: DONE", lines=(), tasks=None, files=("x.txt",), work_dir=None, ended_days=3, file_days=4, **extra):
	"""Register agent JOB directly (work folder with FILES, status file) and return its folder. final=None: no STATUS line (running)."""
	wd = work_dir or os.path.join(ROOT, job)
	os.makedirs(wd, exist_ok=True)
	for f in files:
		open(os.path.join(wd, f), "w").write("data " * 100)
	age(wd, file_days)
	sp = os.path.join(STATUS, job + ".md")
	open(sp, "w").write("Hard rules read: docs/hard-rules.md\n" + "".join(l + "\n" for l in lines) + ((final + "\n") if final else ""))
	t = NOW - ended_days * DAY
	os.utime(sp, (t, t))
	entry = {"kind": "agent", "agent": job, "pid": None, "owner": "boss", "what": "x", "status": sp,
	         "added": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t - 3600)), "work_dir": wd}
	if tasks:
		entry["tasks"] = tasks
	entry.update(extra)
	path = os.path.join(ST, "procs.json")
	procs = json.load(open(path)) if os.path.exists(path) else []
	procs.append(entry)
	json.dump(procs, open(path, "w"))
	return wd


def make_copy(job, change=False, merge=None):
	"""`copy JOB` into <root>/JOB/repo (config); optionally change it and record a merge state; return the copy folder."""
	rc, out = run("copy", job)
	cp = os.path.join(ROOT, job, "repo")
	assert rc == 0 and os.path.isdir(cp), out
	if change:
		open(os.path.join(cp, "new.txt"), "w").write("changed\n")
	if merge == "applied":
		rc, out = run("merge-copies", job, "--target", TARGET, "--no-test")
		assert rc == 0, out
	elif merge:
		reg = json.load(open(os.path.join(ST, "copies.json")))
		reg[job]["merge"] = {"state": merge, "target": TARGET, "sha": "x", "conflicts": []}
		json.dump(reg, open(os.path.join(ST, "copies.json"), "w"))
	age(os.path.dirname(cp), 4)
	return cp


def alive(*paths):
	"""True when every path still exists."""
	return all(os.path.lexists(p) for p in paths)


rc, out = run("claim", "boss")
ok(rc == 0, "claim", out)

# --- kept reasons and removals, judged through the dry run first (it must delete nothing) ---
w_done = agent("done-old")
w_running = agent("running-job", final=None)
w_keep = agent("keepme", lines=["- 2026-12-01 waiting for the author"])
w_task = agent("task-open", tasks=[1])
rc, out = run("t-add", "--title", "open task", "something to do")
ok(rc == 0, "t-add for the open-task case", out)
w_recent = agent("recent-change", ended_days=3)
open(os.path.join(w_recent, "late.txt"), "w").write("written after the end")
os.utime(w_recent, None)
w_unmerged = agent("unmerged", files=())
c_unmerged = make_copy("unmerged", change=True)
w_conflict = agent("conflicted", files=())
c_conflict = make_copy("conflicted", change=True, merge="conflict")
w_merged = agent("merged-ok", files=())
c_merged = make_copy("merged-ok", change=True, merge="applied")
w_unchanged = agent("unchanged-copy", files=())
c_unchanged = make_copy("unchanged-copy")
w_orphan = agent("orphaned", final=None, pid=2 ** 22 + 7, lstart="Thu Jan  1 00:00:01 1970")
w_archived = agent("archived-job", archived="2026-12-01 10:00:00")
w_link = os.path.join(ROOT, "linked")
os.symlink(OUTSIDE, w_link)
agent("linked", work_dir=w_link)
stranger = os.path.join(ROOT, "stranger")
os.makedirs(stranger)
open(os.path.join(stranger, "x.txt"), "w").write("not ours")
w_sym = agent("has-symlink-inside", files=("y.txt",))
os.symlink(OUTSIDE, os.path.join(w_sym, "ext"))
age(w_sym, 4)
w_proc = agent("process-inside")
proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
atexit.register(proc.kill)
rc, out = run("proc-add", "--from", "boss", str(proc.pid), "a helper job", "--log", os.path.join(w_proc, "run.log"))
ok(rc == 0, "proc-add of a process logging into the folder", out)
open(os.path.join(w_proc, "run.log"), "w").write("x")
age(w_proc, 4)

before = sorted(os.listdir(ROOT))
rc, dry = run("sweep-work", "--dry-run")
ok(rc == 0 and sorted(os.listdir(ROOT)) == before and alive(w_done, c_merged, c_unmerged), "dry run deletes nothing", dry)


def verdict(job, kind="work"):
	"""Return the dry-run line of JOB (kind work/copy)."""
	return next((l for l in dry.splitlines() if (" %-4s %-40s" % (kind, job)) in l), "")


for job, what in (("done-old", "REMOVE"), ("running-job", "KEEP"), ("keepme", "KEEP"), ("task-open", "KEEP"), ("recent-change", "KEEP"),
                  ("orphaned", "KEEP"), ("archived-job", "KEEP"), ("linked", "KEEP"), ("process-inside", "KEEP"),
                  ("has-symlink-inside", "REMOVE")):
	line = verdict(job)
	# a folder kept without a walk has no size
	ok(line.startswith(what) and (" MB" in line if what == "REMOVE" or job == "recent-change" else " -  " in line),
	   "dry run: %s -> %s (with size and reason)" % (job, what), line or dry)
ok("not finished (UNKNOWN)" in verdict("running-job"), "reason: agent not finished", verdict("running-job"))
ok("keep-list" in verdict("keepme"), "reason: keep-list", verdict("keepme"))
ok("T1" in verdict("task-open"), "reason: linked task open", verdict("task-open"))
ok("changed" in verdict("recent-change") and "grace" in verdict("recent-change"), "reason: changed after completion within grace", verdict("recent-change"))
ok("ORPHANED" in verdict("orphaned"), "reason: orphaned agent", verdict("orphaned"))
ok("archived" in verdict("archived-job"), "reason: archived", verdict("archived-job"))
ok("symlink" in verdict("linked"), "reason: symlink", verdict("linked"))
ok("process" in verdict("process-inside") and "logs" in verdict("process-inside"), "reason: registered process logs into it", verdict("process-inside"))
ok(verdict("unmerged", "copy").startswith("KEEP") and "not merged" in verdict("unmerged", "copy"), "copy with unmerged changes kept", verdict("unmerged", "copy"))
ok(verdict("conflicted", "copy").startswith("KEEP") and "conflict" in verdict("conflicted", "copy"), "copy with unresolved conflict kept", verdict("conflicted", "copy"))
ok(verdict("merged-ok", "copy").startswith("REMOVE"), "merged copy removable", verdict("merged-ok", "copy"))
ok(verdict("unchanged-copy", "copy").startswith("REMOVE"), "unchanged copy removable", verdict("unchanged-copy", "copy"))
ok(verdict("unmerged").startswith("KEEP") and "holds a kept copy" in verdict("unmerged"), "work folder holding a kept copy kept", verdict("unmerged"))
ok("stranger" in dry and "unknown folder" in dry and "KEEP" in next(l for l in dry.splitlines() if "stranger" in l), "unknown folder listed, kept", dry)

# --- the real sweep through the loop step (interval and off switch respected) ---
rc, out = run(py="print(m._submod('work_sweep').loop_step(now=%r))" % NOW)
ok(rc == 0 and "work sweep: removed" in out and "folder(s)" in out and " MB" in out, "loop step: first round sweeps and returns one log line", out)
ok(not alive(w_done, w_sym, c_merged, c_unchanged, os.path.join(ROOT, "merged-ok"), os.path.join(ROOT, "unchanged-copy")),
   "finished + merged + old folders are removed")
ok(alive(w_running, w_keep, w_task, w_recent, w_unmerged, c_unmerged, c_conflict, w_orphan, w_archived, w_link, stranger, w_proc, OUTSIDE,
         os.path.join(OUTSIDE, "keep.txt")), "every kept folder survives, also the symlink target and the unknown folder")
ok(os.path.isfile(os.path.join(OUTSIDE, "keep.txt")), "symlink inside a removed folder: the target survives")
ok(os.path.isfile(os.path.join(STATUS, "done-old.md")) and os.path.isfile(os.path.join(ST, "procs.json")), "status file and registry stay")
reg = json.load(open(os.path.join(ST, "copies.json")))
ok(reg["merged-ok"].get("swept") and not os.path.exists(os.path.join(ST, "copies", "base", "merged-ok.json")),
   "removed copy: registry entry stays with a swept stamp, base data removed", reg.get("merged-ok"))

rc, out = run("t-add", "--title", "second task", "second")
agent("second-old", tasks=[2])
rc, out = run(py="print(m._submod('work_sweep').loop_step(now=%r))" % (NOW + 3600))
ok(rc == 0 and out.strip() == "None" and alive(os.path.join(ROOT, "second-old")), "loop step: a newly finished agent with an open task stays", out)
rc, out = run("t-done", "2", "reviewed")
rc, out = run(py="print(m._submod('work_sweep').loop_step(now=%r))" % (NOW + 7200))
ok(rc == 0 and out.strip() == "None" and alive(os.path.join(ROOT, "second-old")), "loop step inside the interval does nothing", out)
rc, out = run(py="print(m._submod('work_sweep').loop_step(now=%r))" % (NOW + 25 * 3600))
ok("work sweep: removed" in out and not alive(os.path.join(ROOT, "second-old")) and not alive(w_recent),
   "loop step after the interval sweeps again (the grace time of the recent change is over too)", out)
rc, out = run(py="print(m._submod('work_sweep').loop_step(now=%r))" % (NOW + 60 * 3600))
ok(out.strip() == "None", "nothing removed: no log line", out)

# --- the loop notices a finished agent once, without waiting for the interval ---
agent("fresh-done", ended_days=0, file_days=0)
agent("unmerged-20261201", work_dir=w_unmerged, files=())
rc, out = run(py="from unittest.mock import patch\n"
                "s = m._submod('work_sweep')\n"
                "with patch.object(s, 'decide', wraps=s.decide) as calls:\n"
                "\tprint(s.loop_step(now=%r))\n"
                "\tprint([(c.args[1], c.args[2]) for c in calls.call_args_list])" % (NOW + 61 * 3600))
ok("removed 1 folder(s)" in out and not alive(os.path.join(ROOT, "fresh-done")), "loop step removes a newly finished agent's folder at once", out)
expected = [("copy", "unmerged"), ("work", "fresh-done"), ("work", "unmerged"), ("work", "unmerged-20261201")]
ok(rc == 0 and str(expected) in out and alive(c_unmerged), "fresh jobs check only matching copies and work folders, including dated aliases", out)

# --- off switch ---
write_config(enabled=False)
agent("off-job")
rc, out = run(py="print(m._submod('work_sweep').loop_step(now=%r))" % (NOW + 200 * 3600))
ok(out.strip() == "None" and alive(os.path.join(ROOT, "off-job")), "enabled=false: the loop step removes nothing", out)
rc, out = run("agent-done", "off-job")
ok(rc == 0 and alive(os.path.join(ROOT, "off-job")), "enabled=false: agent-done removes nothing", out)
rc, out = run("sweep-work")
ok(rc == 0 and not alive(os.path.join(ROOT, "off-job")), "enabled=false: the command still works by hand", out)
write_config()

# --- agent-done: removed at completion when nothing keeps it, else the reason ---
agent("fin-now", final=None, ended_days=0, file_days=0, pid=None)
rc, out = run("agent-done", "fin-now")
ok(rc == 0 and "work dir removed" in out and not alive(os.path.join(ROOT, "fin-now")), "agent-done removes the folder of the finished agent", out)
agent("fin-task", final=None, tasks=[1], ended_days=0, file_days=0)
rc, out = run("agent-done", "fin-task")
ok(rc == 0 and alive(os.path.join(ROOT, "fin-task")) and "work dir kept" in out and "T1" in out, "agent-done keeps the folder while its task is open, says why", out)
rc, out = run("t-done", "1", "reviewed")
rc, out = run("sweep-work")
ok(rc == 0 and not alive(os.path.join(ROOT, "fin-task")) and "work sweep: removed" in out, "after t-done the sweep removes it", out)

# --- the folder stays for an unfinished job (result, last status, open task, shared folder); last line = the decision ---
rc, out = run("t-add", "--title", "second open task", "work that stays open")
ok(rc == 0, "t-add for the unfinished-job cases", out)
agent("t-part", tasks=[3], ended_days=0, file_days=0, work_dir=os.path.join(ROOT, "other-name-part"))
rc, out = run("agent-done", "t-part", "--tokens", "0", "--model", "m", "--kind", "code", "--result", "partial")
ok(rc == 0 and alive(os.path.join(ROOT, "other-name-part")) and out.strip().splitlines()[-1].startswith("work dir kept: " + os.path.join(ROOT, "other-name-part")),
   "different folder name, open task, partial: kept, decision is the last line", out)
agent("t-res", ended_days=0, file_days=0)
rc, out = run("agent-done", "t-res", "--tokens", "0", "--model", "m", "--kind", "code", "--result", "partial")
last = out.strip().splitlines()[-1]
ok(rc == 0 and alive(os.path.join(ROOT, "t-res")) and last.startswith("work dir kept: ") and "partial" in last, "result partial: kept without any open task", out)
agent("t-bad", ended_days=0, file_days=0)
rc, out = run("agent-done", "t-bad", "--tokens", "0", "--model", "m", "--kind", "code", "--result", "bad")
ok(rc == 0 and alive(os.path.join(ROOT, "t-bad")) and "bad" in out.strip().splitlines()[-1], "result bad: kept", out)
agent("t-over", ended_days=0, file_days=0)
rc, out = run("agent-done", "t-over", "--tokens", "0", "--model", "m", "--kind", "code", "--result", "partial", "--note", "continued by t-over2")
ok(rc == 0 and alive(os.path.join(ROOT, "t-over")) and "handed over" in out.strip().splitlines()[-1], "a handover: kept", out)
agent("t-ho", final="STATUS: HANDOFF", ended_days=0, file_days=0, done="2026-12-17 10:00:00")
rc, out = run("agent-done", "t-ho", "--tokens", "0", "--model", "m", "--kind", "code", "--result", "good")
ok(rc == 0 and alive(os.path.join(ROOT, "t-ho")) and "handed off" in out, "last STATUS is HANDOFF although the entry is closed: kept", out)
agent("t-good", ended_days=0, file_days=0)
rc, out = run("agent-done", "t-good", "--tokens", "0", "--model", "m", "--kind", "code", "--result", "good")
last = out.strip().splitlines()[-1]
ok(rc == 0 and not alive(os.path.join(ROOT, "t-good")) and last.startswith("work dir removed: " + os.path.join(ROOT, "t-good")) and "files" in last,
   "good result, DONE, no open task: removed, decision is the last line", out)
shared = os.path.join(ROOT, "shared-dir")
agent("share-a", work_dir=shared, ended_days=3, file_days=4)
agent("share-b", work_dir=shared, tasks=[3], ended_days=3, file_days=4)
rc, out = run("sweep-work", "--dry-run")
line = next((l for l in out.splitlines() if " share-a " in l), "")
ok(line.startswith("KEEP") and "shared with job share-b" in line and "T3" in line, "folder used by another registered job with an open task: kept", out)
rc, out = run("sweep-work")
ok(alive(shared), "sweep keeps the shared folder", out)
rc, out = run("t-done", "3", "closed")
rc, out = run("sweep-work")
ok(rc == 0 and not alive(shared, os.path.join(ROOT, "other-name-part")), "after t-done the sweep removes the kept folders (also with another folder name)", out)
rc, out = run("sweep-work")
ok(alive(os.path.join(ROOT, "t-ho")), "a last status HANDOFF keeps the folder in the sweep too", out)

# --- delete errors never stop the loop ---
agent("locked-1")
agent("locked-2")
snippet = ("import os\nreal = m.remove_work_dir\n"
           "def bad(path, root=None, job=None, **kw):\n"
           "\tif path.endswith('locked-1'):\n\t\traise PermissionError('file is locked')\n"
           "\treturn real(path, root=root, job=job, **kw)\n"
           "m.remove_work_dir = bad\n"
           "print(m._submod('work_sweep').loop_step(now=%r))\n" % (NOW + 300 * 3600))
rc, out = run(py=snippet)
ok(rc == 0 and "removed 1 folder(s)" in out and "1 delete(s) failed" in out and alive(os.path.join(ROOT, "locked-1"))
   and not alive(os.path.join(ROOT, "locked-2")), "a failing delete keeps that folder, the others go, the loop step returns normally", out)
rc, out = run("sweep-work")
ok(not alive(os.path.join(ROOT, "locked-1")), "the next sweep tries the kept folder again", out)

# --- rounds: at most per_round removals, the others wait ---
write_config(per_round=2)
for n in range(5):
	agent("round-%d" % n)


def rounds(at):
	"""One loop step at AT; return (its output, the number of round-N folders left)."""
	out = run(py="print(m._submod('work_sweep').loop_step(now=%r))" % at)[1]
	return out, sum(alive(os.path.join(ROOT, "round-%d" % n)) for n in range(5))


first = rounds(NOW + 400 * 3600)
ok(first[1] == 3 and "removed 2 folder(s)" in first[0], "a round removes at most per_round folders", first)
rc, out = run(py="print(m._submod('work_sweep').pending())")
ok(out.strip() == "True", "the others wait: pending() is true", out)
later = rounds(NOW + 401 * 3600)
ok(later[1] == 1, "the next round inside the interval goes on", later)
later = rounds(NOW + 402 * 3600)
ok(later[1] == 0, "the last one goes", later)
rc, out = run(py="print(m._submod('work_sweep').pending())")
ok(out.strip() == "False", "nothing waits any more", out)
write_config()

# --- the dry run prints each folder when it is decided ---
rc, out = run(py="s = m._submod('work_sweep')\n"
                "seen = []\n"
                "real = s.decide\n"
                "def spy(*a, **k):\n"
                "\tseen.append('decide'); return real(*a, **k)\n"
                "s.decide = spy\n"
                "s.run(dry=True, out=lambda line: seen.append('line'))\n"
                "print(seen.index('line'), seen.count('decide'))")
first_line, decisions = map(int, out.split()) if rc == 0 else (99, 0)
ok(rc == 0 and decisions > 1 and first_line == 1, "dry run: the first line is out before the second folder is decided", out)

# --- the audit stops at the first unarchived file, in the order of the paths; kept folders are not walked for their size ---
audit_dir = agent("audit-job", files=("x.txt",))
os.makedirs(os.path.join(audit_dir, "a"))
for rel in ("a/z.py", "a.py", "b.py"):
	open(os.path.join(audit_dir, rel), "w").write("unique " + rel)
os.makedirs(os.path.join(audit_dir, "c"))
open(os.path.join(audit_dir, "c", "late.py"), "w").write("unique late")
age(audit_dir, 4)
rc, out = run(py="import os\n"
                "s = m._submod('work_sweep')\n"
                "ctx = s.Context()\n"
                "walked, listed = [], []\n"
                "real_scan, real_list = s._scan, os.scandir\n"
                "def scan(p): walked.append(p); return real_scan(p)\n"
                "def scandir(p='.'): listed.append(str(p)); return real_list(p)\n"
                "s._scan, os.scandir = scan, scandir\n"
                "print(s.decide(ctx, 'work', 'audit-job', %r)[1])\n"
                "print(len(walked), sum(x.endswith(os.sep + 'c') for x in listed))" % audit_dir)
ok(out.splitlines()[0:1] == ["unarchived artifact: a.py"], "audit: the first path in string order is named (a.py before a/z.py)", out)
ok(out.splitlines()[1:] == ["0 0"], "a folder kept by the audit is not walked further", out)

# --- --disposable never touches a folder inside the grace time ---
grace = agent("grace-dispo", ended_days=3, file_days=4)
os.makedirs(os.path.join(grace, "scratch"))
open(os.path.join(grace, "u.py"), "w").write("unique")
open(os.path.join(grace, "scratch", "data.bin"), "w").write("x")
age(grace, 4)
open(os.path.join(grace, "late.txt"), "w").write("later")
json.dump(dict(json.load(open(CONF)), work_sweep={"disposable": ["scratch"]}), open(CONF, "w"))
rc, out = run("sweep-work", "--dry-run", "--disposable")
ok(rc == 0 and "grace-dispo" not in out, "--disposable: a recently changed folder with an unarchived file is left alone", out)
age(grace, 4)
rc, out = run("sweep-work", "--dry-run", "--disposable")
ok(rc == 0 and "would remove " + os.path.join(grace, "scratch") in out, "--disposable: the same folder after the grace time", out)
write_config()

# --- the registry lock is not held while results are saved; what changed meanwhile keeps the folder ---
late = agent("late-change")
rc, out = run(py="import fcntl, json\n"
                "s = m._submod('work_sweep')\n"
                "jr = m._submod('job_results')\n"
                "real = jr.save\n"
                "def save(*a, **k):\n"
                "\twith open(m.GUARD, 'a+') as f:\n"
                "\t\ttry:\n"
                "\t\t\tfcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB); print('lock free'); fcntl.flock(f, fcntl.LOCK_UN)\n"
                "\t\texcept OSError:\n"
                "\t\t\tprint('lock held')\n"
                "\trows = m.read_procs()\n"
                "\tfor e in rows:\n"
                "\t\tif e.get('agent') == 'late-change': e['what'] = 'registered again'\n"
                "\tm.write_procs(rows)\n"
                "\treturn real(*a, **k)\n"
                "jr.save = save\n"
                "print(s._remove_if_finished('late-change', %r))" % late) if os.name == "posix" else (0, "lock free recheck")
ok("lock free" in out, "results are saved without the registry lock", out)
ok("recheck" in out and alive(late), "an entry changed during the save keeps the folder", out)

# --- master only, usage ---
rc, out = run("sweep-work", "--bogus")
ok(rc == 2 and "usage" in out, "usage error", out)
rc, out = run("sweep-work", "--grace-hours", "x")
ok(rc == 2, "bad --grace-hours", out)
agent("grace-zero", ended_days=3, file_days=0)
os.utime(os.path.join(ROOT, "grace-zero"), None)
open(os.path.join(ROOT, "grace-zero", "late.txt"), "w").write("later")
rc, out = run("sweep-work", "--dry-run")
ok("grace-zero" in out and "KEEP" in next(l for l in out.splitlines() if "grace-zero" in l), "recent change keeps the folder (default grace)", out)
rc, out = run("sweep-work", "--dry-run", "--grace-hours", "0")
ok("REMOVE" in next(l for l in out.splitlines() if "grace-zero" in l), "--grace-hours 0 lets it go", out)

print("ALL PASS" if not tkit.failures() else "%d FAILED" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
