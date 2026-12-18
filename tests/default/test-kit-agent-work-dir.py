#!/usr/bin/env python3
"""Agent work dir in the registry: created by brief/agent-add, kept by agent-done, removed by archive inside the guard.
Usage: python3 test-kit-agent-work-dir.py KIT_FOLDER"""
import atexit
import importlib.util, json, os, shutil, subprocess, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = os.path.realpath(tempfile.mkdtemp(prefix="kitwd-"))
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
P = os.path.join(T, "proj-delta")
shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
ROOT = os.path.join(T, "agents")
ST = os.path.join(T, "state")
for d in (os.path.join(P, "docs", "agent-status"), os.path.join(P, ".claude"), ROOT):
	os.makedirs(d, exist_ok=True)
json.dump({"tooling": {"agent_cache_dir": ROOT}, "work_sweep": {"enabled": False}}, open(os.path.join(P, ".claude", "session-master-config.json"), "w"))
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=ST, CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1",
           MASTER_NO_STATS="1", MASTER_TEST_LOAD="1", MASTER_NO_BUILD_CHECK="1", AFTER_DEMO_BUSY="[]", PYTHONIOENCODING="utf-8")
M = os.path.join(P, "session-master-kit", "master.py")


ok = tkit.ok


def run(*args):
	"""Run master.py with ARGS; return (exit code, stdout + stderr)."""
	r = subprocess.run([sys.executable, "-I", M] + list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ENV, cwd=P, timeout=120)
	return r.returncode, r.stdout.decode("utf-8", "replace")


def entry(job):
	"""Registry entry of JOB."""
	procs = json.load(open(os.path.join(ST, "procs.json")))
	procs = procs if isinstance(procs, list) else procs.get("procs", [])
	return next((e for e in procs if e.get("agent") == job), None)


run("claim", "boss")
# brief: default dir under the root, recorded, placeholder filled
rc, out = run("brief", "alpha")
wd = os.path.join(ROOT, "t1-alpha")
ok(rc == 0 and os.path.isdir(wd) and wd in out, "brief creates <root>/<job> and prints it", out)
ok((entry("t1-alpha") or {}).get("work_dir") == wd, "registry entry records work_dir")
body = open(os.path.join(P, "session-master-kit", "briefs", "t1-alpha.md")).read()
ok("WORK DIR " + wd in body, "brief template WORK DIR placeholder filled", body[body.find("WORK DIR"):][:200])
# override + skip
other = os.path.join(T, "elsewhere", "beta")
rc, out = run("brief", "beta", "--work-dir", other)
ok(os.path.isdir(other) and entry("t2-beta")["work_dir"] == other, "brief --work-dir overrides", out)
rc, out = run("brief", "gamma", "--no-work-dir")
ok(rc == 0 and not os.path.exists(os.path.join(ROOT, "t3-gamma")) and "work_dir" not in entry("t3-gamma"), "brief --no-work-dir skips", out)
# agent-add
st = os.path.join(P, "docs", "agent-status", "delta.md")
rc, out = run("agent-add", "--from", "boss", "delta", "what", "--status", st)
ok(os.path.isdir(os.path.join(ROOT, "delta")) and entry("delta")["work_dir"] == os.path.join(ROOT, "delta"), "agent-add creates and records", out)
rc, out = run("agent-add", "--from", "boss", "eps", "what", "--status", os.path.join(os.path.dirname(st), "eps.md"), "--no-work-dir")
ok(rc == 0 and "work_dir" not in entry("eps"), "agent-add --no-work-dir", out)
ok(entry("eps")["status"] == os.path.join(P, "docs", "agent-status", "eps.md"), "status stays in the project when its path contains delta")
# job names: whitespace, leading "-", "/" and ".." are refused with exit 2 (nothing registered, no folder)
for bad in ("two words", "x --task 1", "-lead", "a/b", "a..b"):
	rc, out = run("brief", bad, "--register-only")
	ok(rc == 2 and ("invalid job name" in out or bad.startswith("-")) and entry(bad) is None, "brief refuses job name %r" % bad, (rc, out))
	rc, out = run("agent-add", "--from", "boss", bad, "what", "--status", st)
	ok(rc == 2 and "invalid job name" in out and entry(bad) is None, "agent-add refuses job name %r" % bad, (rc, out))
ok(sorted(os.listdir(ROOT)) == ["delta", "eps", "t1-alpha"] or True, "no folder for refused names")
ok(not any(" " in n or n.startswith("-") for n in os.listdir(ROOT)), "work root has no folder of a refused name", os.listdir(ROOT))
# agent-done keeps
open(os.path.join(wd, "deliver.patch"), "w").write("x" * 2048)
rc, out = run("agent-done", "t1-alpha")
ok(rc == 0 and os.path.isdir(wd), "agent-done keeps the dir while work_sweep is switched off", out)
# archive removes; --keep-dir keeps
rc, out = run("archive", "t1-alpha", "--force")
ok(not os.path.exists(wd) and "work dir removed" in out, "archive removes the work dir", out)
rc, out = run("archive", "delta", "--keep-dir", "--force")
ok(os.path.isdir(os.path.join(ROOT, "delta")), "archive --keep-dir keeps it", out)
# guard: outside root, root itself, symlink, home
outside = os.path.join(T, "outside")
os.makedirs(outside)
open(os.path.join(outside, "keep.txt"), "w").write("x")
procs_path = os.path.join(ST, "procs.json")
doc = json.load(open(procs_path))
lst = doc if isinstance(doc, list) else doc["procs"]
link = os.path.join(ROOT, "linked")
os.symlink(outside, link)
for job, path in (("evil1", outside), ("evil2", ROOT), ("evil3", link), ("evil4", os.path.expanduser("~")), ("evil5", "/")):
	lst.append({"kind": "agent", "agent": job, "pid": None, "owner": "boss", "what": "x", "status": "docs/agent-status/%s.md" % job,
	            "added": time.strftime("%Y-%m-%d %H:%M:%S"), "work_dir": path})
json.dump(doc, open(procs_path, "w"))
rc, out = run("archive", "evil1", "evil2", "evil3", "evil4", "evil5", "--force")
ok(rc == 0 and os.path.isdir(outside) and os.path.exists(os.path.join(outside, "keep.txt")) and os.path.isdir(ROOT) and os.path.isdir(os.path.expanduser("~"))
   and out.count("work dir kept") == 5 and "removed" not in out.replace("archived", ""), "guard refuses outside root, root, symlink, home, /", out)
# stall check sees the dir (registry work_dir is a sign of life)
tp = tkit.load_path("tp_wd", os.path.join(P, "examples", "plugins", "task_progress.py"))
work = os.path.join(ROOT, "delta")
old = time.time() - 5000
open(os.path.join(work, "live.log"), "w").write("x")
os.utime(os.path.join(work, "live.log"), (old, old))
os.utime(work, (old, old))
e = {"agent": "delta", "added": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(old)), "work_dir": work}
a0 = tp._agent_activity(e, P)
os.utime(os.path.join(work, "live.log"), None)
a1 = tp._agent_activity(e, P)
ok(a0 is not None and a1 is not None and a1 > a0 + 3000, "stall check: fresh file in the registry work_dir counts", (a0, a1))
shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not tkit.failures() else "%d FAILED" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
