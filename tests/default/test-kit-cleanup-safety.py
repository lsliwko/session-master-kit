#!/usr/bin/env python3
"""Clean-up safety and lock holds: a keep-list that cannot be computed protects everything, a repeated t-done acknowledges the
notice an interrupted one left unread, archive-state takes GUARD only for targets with work due, a work folder is deleted after
GUARD is released (leftovers are purged by the periodic sweep), agent completion confirms a missing process under GUARD, and read
commands leave the shared ledger restore unchanged. Everything runs in a temporary project.
Usage: python3 test-kit-cleanup-safety.py KIT_FOLDER"""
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
T = os.path.realpath(tempfile.mkdtemp(prefix="kitsafety-"))
atexit.register(shutil.rmtree, T, ignore_errors=True)
P = os.path.join(T, "proj")
shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
ROOT = os.path.join(T, "agents")
ST = os.path.join(T, "state")
STATUS = os.path.join(P, "docs", "agent-status")
for d in (STATUS, os.path.join(P, ".claude"), ROOT):
	os.makedirs(d, exist_ok=True)
json.dump({"tooling": {"agent_cache_dir": ROOT}}, open(os.path.join(P, ".claude", "session-master-config.json"), "w"))
D = os.path.join(P, "docs")
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=ST, SESSION_MASTER_DIR=ST, CLAUDE_SESSION_PID=str(os.getpid()),
           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_TEST_LOAD="1", MASTER_NO_BUILD_CHECK="1", AFTER_DEMO_BUSY="[]",
           MASTER_QUESTIONS_FILE=os.path.join(D, "q.md"), MASTER_TASKS_FILE=os.path.join(D, "t.md"),
           MASTER_LEDGER_FILE=os.path.join(D, "ledger.jsonl"), SESSION_MASTER_KIT_LEDGER_OK="1", PYTHONIOENCODING="utf-8")
M = os.path.join(P, "session-master-kit", "master.py")
NOW = time.time()
DAY = 86400
ok = tkit.ok
# Makes every question read fail, as a damaged questions file or ledger would.
FAIL_READ = ("L = m._submod('ledger')\n"
             "def boom(*a, **k):\n\traise OSError('simulated read failure')\n"
             "L.q_load = boom\n")


def run(*args, py=None):
	"""Run master.py with ARGS (or the python snippet PY with the kit importable); return (exit code, stdout + stderr)."""
	cmd = [sys.executable, "-I", M] + list(args)
	if py:
		cmd = [sys.executable, "-I", "-c", "import os, sys; sys.path.insert(0, %r); import master as m\n%s" % (os.path.dirname(M), py)]
	r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ENV, cwd=P, timeout=180)
	return r.returncode, r.stdout.decode("utf-8", "replace")


def agent(job, final="STATUS: DONE", ended_days=3, **extra):
	"""Register agent JOB directly (work folder, status file ending in FINAL) and return (work folder, status file)."""
	wd = os.path.join(ROOT, job)
	os.makedirs(wd, exist_ok=True)
	open(os.path.join(wd, "x.txt"), "w").write("data " * 100)
	sp = os.path.join(STATUS, job + ".md")
	open(sp, "w").write("Hard rules read: docs/hard-rules.md\n- 2026-01-01 10:00 work\n" + ((final + "\n") if final else ""))
	t = NOW - ended_days * DAY
	for p in (sp, os.path.join(wd, "x.txt"), wd):
		os.utime(p, (t - 3600, t - 3600))
	entry = {"kind": "agent", "agent": job, "pid": None, "owner": "boss", "what": "x", "status": sp,
	         "added": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t - 7200)), "work_dir": wd}
	entry.update(extra)
	path = os.path.join(ST, "procs.json")
	procs = json.load(open(path)) if os.path.exists(path) else []
	procs.append(entry)
	json.dump(procs, open(path, "w"))
	return wd, sp


def inbox_rows():
	"""Rows of the inbox file."""
	path = os.path.join(ST, "master-inbox.jsonl")
	return [json.loads(l) for l in open(path, encoding="utf-8") if l.strip()] if os.path.exists(path) else []


rc, out = run("claim", "boss")
ok(rc == 0, "claim", out)

# --- a failed question read never opens the keep-list ---
wd_q, sp_q = agent("asked-about-20260101")
rc, out = run("q-add", "--title", "Review", "Is asked-about-20260101 ready to install?")
ok(rc == 0, "q-add naming the job", out)
rc, out = run("keep-list", "--names")
ok(rc == 0 and "asked-about-20260101" in out, "the open question protects the job", out)
rc, out = run(py=FAIL_READ + "m.keep_list(names_only=True)")
ok(rc != 0 and "keep-list failed" in out and "simulated read failure" in out, "keep-list exits with an error instead of listing nothing", out)
rc, out = run(py=FAIL_READ + "print('reasons', m.keep_match('asked-about-20260101'))")
ok(rc != 0 and "simulated read failure" in out and not any(l.startswith("reasons ") for l in out.splitlines()), "keep_match raises instead of answering 'not kept'", out)	# 3.13+ tracebacks quote the -c line
rc, out = run(py=FAIL_READ + "print(m.keep_jobs())")
ok(rc == 0 and "asked-about-20260101" not in out, "keep_jobs without strict keeps its lenient result for display callers", out)

snippet = (FAIL_READ + "from smk.agents import unregistered\n"
           "unregistered.finished_without_status = lambda *a, **k: {%r: {'agent': 'asked-about-20260101'}}\n"
           "print(m.close_proven_statuses(False))\n" % os.path.join(STATUS, "asked-about-20260101.md"))
open(sp_q, "w").write("Hard rules read: docs/hard-rules.md\n- 2026-01-01 10:00 work\n")
rc, out = run(py=snippet)
ok(rc == 0 and "keep-list failed" in out and "STATUS: DONE" not in open(sp_q).read(),
   "proven reports stay open when the keep-list fails", out)
open(sp_q, "a").write("STATUS: DONE\n")
os.utime(sp_q, (NOW - 40 * DAY, NOW - 40 * DAY))
rc, out = run(py=FAIL_READ + "print(m._submod('archiver')._archive_files(None))")
ok(rc == 0 and "no status/brief file moved" in out and os.path.isfile(sp_q), "archive-state files moves nothing when the keep-list fails", out)
rc, out = run(py=FAIL_READ + "from smk.agents import overview\noverview.archive(['asked-about-20260101'])")
ok(rc == 0 and "keep-list failed" in out and os.path.isdir(wd_q), "archive keeps the work folder when the keep-list fails", out)

# --- an interrupted t-done: the repeat acknowledges the notice ---
rc, out = run("t-add", "--title", "Crash probe", "close me")
n = int(out.split("T", 1)[1].split()[0].rstrip(":")) if rc == 0 else 0
ok(rc == 0 and n, "t-add", out)
rc, out = run(py="m.post('task-loop', 'T%d is ready to close', quiet=True)" % n)
snippet = ("import smk.session.inbox as ib\n"
           "def crash(*a, **k):\n\tos._exit(9)\n"
           "ib.ack_matching = crash\nm.ack_matching = crash\n"
           "m.t_done(%d, 'done')\n" % n)
rc, out = run(py=snippet)
notice = [p for p in inbox_rows() if "T%d is ready" % n in p.get("text", "")]
rc2, out2 = run("t-list", "--all")
ok(rc == 9 and notice and not notice[-1].get("handled") and "T%d " % n in out2, "the crash leaves the task closed and the notice unread", out + out2)
rc, out = run("t-done", str(n), "done")
notice = [p for p in inbox_rows() if "T%d is ready" % n in p.get("text", "")]
ok(rc != 0 and "not open" in out and notice and notice[-1].get("handled"), "repeating t-done reports the closed task and acknowledges its notice", out)

# --- archive-state: GUARD only for the master check and for targets with work due ---
COUNT = ("from smk.session import locking\n"
         "real, holds = locking.master_guard, []\n"
         "def counted(path, dry_run, wait=None):\n\tholds.append(dry_run)\n\treturn real(path, dry_run, wait)\n"
         "locking.master_guard = counted\n")
rc, out = run(py=COUNT + "res = m._submod('archiver').archive_state(30, ('stats', 'procs', 'files'))\nprint('holds', len(holds), res['stats']['archived'])")
ok(rc == 0 and "holds 1 0" in out, "nothing due: one short hold for the master check, previews without GUARD", out)
rc, out = run(py=COUNT + "m._submod('archiver').archive_state(30, ('stats', 'procs'), dry_run=True)\nprint('holds', len(holds))")
ok(rc == 0 and "holds 0" in out, "a dry run takes no GUARD when its previews work", out)
rc, out = run("ack", "999")
ok(rc == 0, "ack all inbox posts", out)
rc, out = run(py=COUNT + "res = m._submod('archiver').archive_state(0, ('inbox', 'stats'))\nprint('holds', len(holds), res['inbox']['archived'] > 0, res['stats']['archived'])")
ok(rc == 0 and "holds 2 True 0" in out, "the due inbox target gets its own GUARD hold", out)
snippet = (COUNT + "A = m._submod('archiver')\nreal_stats = A._archive_stats\n"
           "def flaky(cutoff, dry_run=False):\n\tif dry_run:\n\t\traise OSError('preview failed')\n\treturn real_stats(cutoff, dry_run)\n"
           "A._archive_stats = flaky\nres = A.archive_state(30, ('stats',))\nprint('holds', len(holds), sorted(res['stats']))")
rc, out = run(py=snippet)
ok(rc == 0 and "holds 2" in out and "'archived'" in out, "a failing preview falls back to the guarded run", out)
rc, out = run(py="m.read_lock = lambda: {'pid': 1, 'name': 'other'}\nm.master_blocks = lambda *a, **k: 'other'\n"
                  "m._submod('archiver').archive_state(30, ('stats',))")
ok(rc != 0 and "master-only" in out, "a session that is not master is still refused when nothing is due", out)

# --- a work folder is deleted after GUARD is released; leftovers are purged ---
wd_del, _ = agent("delete-after-guard")
snippet = ("import shutil\nfrom smk.base import platform_compat as PC\nfrom smk.agents import workdirs\n"
           "real, seen = shutil.rmtree, []\n"
           "def watch(path, *a, **k):\n"
           "\tif os.path.basename(str(path)).startswith(workdirs.REMOVING):\n"
           "\t\twith open(m.GUARD, 'a+') as g:\n\t\t\tfree = PC.lock_try(g)\n\t\t\tif free:\n\t\t\t\tPC.lock_un(g)\n"
           "\t\tseen.append(free)\n"
           "\treturn real(path, *a, **k)\n"
           "shutil.rmtree = watch\n"
           "print(m._submod('work_sweep')._remove_if_finished('delete-after-guard', %r))\nprint('free', seen)\n" % wd_del)
rc, out = run(py=snippet)
ok(rc == 0 and "work dir removed" in out and "free [True]" in out and not os.path.lexists(wd_del),
   "the folder is renamed under GUARD and deleted after the lock is released", out)
dead = os.path.join(ROOT, ".smk-removing-%d-0-gone" % (2 ** 22 + 9))
live = os.path.join(ROOT, ".smk-removing-%d-0-busy" % os.getpid())
for p in (dead, live):
	os.makedirs(os.path.join(p, "sub"))
rc, out = run(py="from smk.agents import workdirs\nprint('purged', workdirs.purge_removals([%r]))" % ROOT)
ok(rc == 0 and "purged 1" in out and not os.path.lexists(dead) and os.path.isdir(live),
   "purge_removals deletes the leftover of an ended process and keeps one whose process lives", out)
shutil.rmtree(live)
os.makedirs(dead)
json.dump({"last": 0}, open(os.path.join(ST, "work-sweep.json"), "w"))
rc, out = run(py="print(m._submod('work_sweep').loop_step(now=%r))" % (NOW + 100 * DAY))
ok(rc == 0 and not os.path.lexists(dead), "the periodic sweep purges leftovers", out)

# --- agent completion: a process seen only by the read under GUARD keeps its job ---
wd_live, sp_live = agent("late-process", final="STATUS: DONE", ended_days=2)
snippet = ("from smk.base import platform_compat as PC\n"
           "calls = []\n"
           "def listing():\n\tcalls.append(1)\n\treturn [{'pid': 1, 'cmd': 'init'}] if len(calls) == 1 else [{'pid': 2, 'cmd': 'worker ' + %r}]\n"
           "PC.list_processes = listing\n"
           "from smk.upkeep import agent_completion\n"
           "print(agent_completion.run(m, False, %r), 'reads', len(calls))\n" % (wd_live, NOW))
rc, out = run(py=snippet)
ok(rc == 0 and "close late-process" not in out and "reads 2" in out, "a process found by the second read keeps the job open", out)
snippet = ("from smk.base import platform_compat as PC\n"
           "PC.list_processes = lambda: [{'pid': 1, 'cmd': 'init'}]\n"
           "from smk.upkeep import agent_completion\n"
           "print(agent_completion.run(m, False, %r))\n" % NOW)
rc, out = run(py=snippet)
ok(rc == 0 and "close late-process" in out, "without a process the job is closed after the confirming read", out)

# --- read commands leave the shared restore and its facts unchanged ---
snippet = ("import hashlib, io, contextlib\n"
           "from smk.ledger import revisions, store, places\n"
           "from smk.agents import overview\n"
           "def digest():\n"
           "\tstate = revisions.load(places.ledger_path())\n"
           "\tvalues = {k: state.values[k] for k in state.values}\n"
           "\tfacts = store.ledger_events(False)\n"
           "\treturn state, hashlib.sha256(json.dumps([state.n, values, facts], sort_keys=True, default=repr).encode()).hexdigest()\n"
           "import json\nfirst, before = digest()\n"
           "with contextlib.redirect_stdout(io.StringIO()):\n"
           "\tm.t_list(show_all=True, full=True)\n\tm.q_list()\n\toverview.status_all()\n\tm.keep_list()\n"
           "again, after = digest()\n"
           "print('same', again is first, 'unchanged', before == after)\n")
rc, out = run(py=snippet)
ok(rc == 0 and "same True unchanged True" in out, "t-list, q-list, status-all and keep-list share one restore and leave it unchanged", out)

# --- status-file milestones are parsed again only after the file changed ---
wd_t, sp_t = agent("timed-job")
snippet = ("import builtins\nm._submod('ledger')\nfrom smk.ledger import timing\n"
           "real, opened = builtins.open, []\n"
           "def watch(path, *a, **k):\n\topened.append(str(path))\n\treturn real(path, *a, **k)\n"
           "builtins.open = watch\n"
           "one = timing.status_activity('timed-job')\ntwo = timing.status_activity('timed-job')\n"
           "reads = opened.count(%r)\n"
           "with real(%r, 'a') as f:\n\tf.write('- 2026-01-02 11:00 more\\n')\n"
           "three = timing.status_activity('timed-job')\n"
           "print(len(one), len(two), reads, len(three), opened.count(%r))\n" % (sp_t, sp_t, sp_t))
rc, out = run(py=snippet)
ok(rc == 0 and out.strip().endswith("1 1 1 2 2"), "an unchanged status file is read once; a change is read again", out)

print("ALL PASS" if not tkit.failures() else "%d FAILED" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
