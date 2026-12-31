#!/usr/bin/env python3
"""agent-done and `outside --apply` delete only what is certainly a closed job's own and holds nothing new.
Usage: python3 test-kit-job-cleanup.py KIT_FOLDER"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
sys.path.pop(0)

SRC = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
T = os.path.realpath(tempfile.mkdtemp(prefix="kitjc-"))
atexit.register(shutil.rmtree, T, ignore_errors=True)
ok = tkit.ok
P, ST, OLD, SOURCE = (os.path.join(T, n) for n in ("proj", "state", "old-agents", "source"))
KIT = os.path.join(P, "session-master-kit")
AGENTS = os.path.join(P, ".smk", "agents")
M = os.path.join(KIT, "master.py")
shutil.copytree(os.path.join(SRC, "session-master-kit"), KIT, ignore=shutil.ignore_patterns("__pycache__"))
for d in (os.path.join(P, "docs", "agent-status"), OLD, AGENTS, os.path.join(SOURCE, "sub")):
	os.makedirs(d)
for name in ("one.txt", os.path.join("sub", "two.txt")):
	with open(os.path.join(SOURCE, name), "w") as f:
		f.write("start\n")
with open(os.path.join(KIT, "session-master-config.json"), "w") as f:
	json.dump({"tooling": {"old_agent_dirs": [OLD]}}, f)
ENV = tkit.fixture_env(T, CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=ST, SESSION_MASTER_PID=str(os.getpid()), SESSION_MASTER_KIT_LEDGER_OK="1",
                       MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", MASTER_NO_BUILD_CHECK="1")
PROCS = os.path.join(ST, "procs.json")


def run(*args, env=None):
	r = subprocess.run([sys.executable, "-I", M, *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env or ENV, cwd=P, timeout=600)
	return r.returncode, r.stdout.decode("utf-8", "replace")


def write(path, text="x", mode="w"):
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, mode) as f:
		f.write(text)


def job(name, root=AGENTS, **fields):
	"""A job with a work folder, a copy of SOURCE and a temporary folder, as its start records them. -> (copy, temporary folder)"""
	place = os.path.join(root, name)
	os.makedirs(place, exist_ok=True)
	run("agent-add", "--from", "boss", name, "what", "--status", os.path.join(P, "docs", "agent-status", name + ".md"))
	copy = os.path.join(place, "copy")
	# where the launcher puts it: the work folder, or a short place in .smk/tmp when that path is too long for a socket
	temp = subprocess.run([sys.executable, "-I", "-c", "import sys\nsys.path.insert(0, %r)\nfrom smk.agents import job_temps\nprint(job_temps.folder(%r, %r, %r))"
	                       % (KIT, place, P, name)], stdout=subprocess.PIPE, env=ENV, cwd=P, check=True).stdout.decode().strip()
	rows = json.load(open(PROCS))
	entry = next(e for e in rows if e.get("agent") == name)
	entry.update({"work_dir": place, "temp": temp, **fields})
	write(PROCS, json.dumps(rows))
	rc, out = run("copy", name, "--source", SOURCE, "--dest", copy)
	if rc or not os.path.isdir(copy):
		ok(False, "%s: fixture copy" % name, out)
	write(os.path.join(temp, "scratch"))
	return copy, temp


def done(name):
	return run("agent-done", name, "--force")


# 1. an unchanged copy and the temporary folder go
copy, temp = job("plain")
rc, out = done("plain")
ok(rc == 0 and not os.path.exists(copy) and not os.path.exists(temp), "an unchanged copy and the temporary folder are deleted", out)

# 2. anything new keeps the copy, and the line says what
CHANGES = {
	"added": (lambda c: write(os.path.join(c, "new.txt")), "added file"),
	"changed": (lambda c: write(os.path.join(c, "one.txt"), "more\n", "a"), "changed file"),
	"deleted": (lambda c: os.remove(os.path.join(c, "one.txt")), "deleted file"),
	"patch": (lambda c: write(os.path.join(c, "my.patch")), "added file"),
	"report": (lambda c: write(os.path.join(c, "docs", "agent-status", "report.md"), "STATUS: DONE\n"), "added file"),
	"ignored": (lambda c: write(os.path.join(c, "x.pyc")), "added file"),
}
if os.name != "nt":
	CHANGES["link"] = (lambda c: os.symlink(SOURCE, os.path.join(c, "way-out")), "a link")
for name, (change, word) in CHANGES.items():
	copy, temp = job(name)
	change(copy)
	rc, out = done(name)
	ok(os.path.isdir(copy) and "copy kept" in out and word in out, "%s: the copy stays and says why" % name, out)

# 3. a running process, a handoff, the temporary folder's content
copy, temp = job("busy")
sleeper = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(60)"], cwd=copy)
try:
	rc, out = done("busy")
	ok(os.path.isdir(copy) and "copy kept" in out, "a process in the copy keeps it", out)
finally:
	sleeper.kill()
	sleeper.wait()
status = os.path.join(P, "docs", "agent-status", "hand.md")
copy, temp = job("hand", status=status)
write(status, "x\nSTATUS: HANDOFF\n")
rc, out = run("agent-done", "hand")
ok(os.path.isdir(copy) and os.path.isdir(temp), "a handoff keeps copy and temporary folder", out)
copy, temp = job("temp-patch")
write(os.path.join(temp, "fix.patch"))
rc, out = done("temp-patch")
ok(os.path.isfile(os.path.join(temp, "fix.patch")) and "temporary folder kept" in out, "a patch keeps the temporary folder", out)
if os.name != "nt":
	copy, temp = job("temp-link")
	os.symlink(SOURCE, os.path.join(temp, "way-out"))
	rc, out = done("temp-link")
	ok(os.path.islink(os.path.join(temp, "way-out")) and "leads outside" in out, "a link to outside keeps the temporary folder", out)

if os.name != "nt":
	# what arrives while the clean-up runs
	def late(name, patch, **env):
		"""agent-done of NAME with PATCH run in its process first. Paths come in ENV: in the command line they would count as use."""
		code = ("import sys, os, runpy, subprocess\nsys.path.insert(0, %r)\nrunpy.run_path(%r, run_name='loaded')\n%s\n"
		        "sys.argv = ['master.py', 'agent-done', %r, '--force']\nrunpy.run_path(%r, run_name='__main__')\n" % (KIT, M, patch, name, M))
		r = subprocess.run([sys.executable, "-I", "-c", code], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env={**ENV, **env}, cwd=P, timeout=600)
		return r.stdout.decode("utf-8", "replace")

	for part in ("copy", "temp"):
		name = "late-" + part
		copy, temp = job(name)
		place = copy if part == "copy" else temp
		out = late(name, "real = os.rename\ndef rename(a, b):\n\tif a == os.environ['LATE']:\n\t\topen(os.path.join(a, 'late.patch'), 'w').write('x')\n\treal(a, b)\nos.rename = rename", LATE=place)
		ok(os.path.isfile(os.path.join(place, "late.patch")), "a file that arrives before the removal keeps the %s folder" % part, out)
	copy, temp = job("again")
	done_file, said = os.path.join(T, "again.rc"), os.path.join(T, "again.out")
	out = late("again", "from smk.base.flat import submod\nc = submod('copies')\nreal = c.base_files\ndef base_files(job):\n"
	           "\tp = subprocess.Popen([sys.executable, '-I', %r, 'copy', job, '--source', os.environ['SRC'], '--dest', os.environ['LATE']], "
	           "stdout=open(os.environ['SAID'], 'w'), stderr=subprocess.STDOUT)\n"
	           "\ttry:\n\t\tp.wait(5)\n\texcept subprocess.TimeoutExpired:\n\t\tpass\n\tglobals()['kid'] = p\n\treturn real(job)\n"
	           "c.base_files = base_files\nimport atexit\natexit.register(lambda: open(os.environ['RC'], 'w').write(str(globals()['kid'].wait(60))))" % M,
	           SRC=SOURCE, LATE=copy, SAID=said, RC=done_file)
	rc, dry = run("merge-copies", "again", "--dry-run")
	ok(os.path.isfile(done_file) and open(done_file).read() == "0" and os.path.isdir(copy) and rc == 0,
	   "a new copy made during the clean-up of the old one keeps its base data", out + (open(said).read() if os.path.exists(said) else '') + dry)
copy, temp = job("temp-report")
write(os.path.join(temp, "report_final.txt"))
rc, out = done("temp-report")
ok(os.path.isfile(os.path.join(temp, "report_final.txt")) and "temporary folder kept" in out, "a report of any name keeps the temporary folder", out)

# 4. old work folders: agent-done leaves them, `outside` plans, --apply deletes
copy, temp = job("elder", root=OLD)
kept_copy, _temp = job("elder-new", root=OLD)
write(os.path.join(OLD, "elder", "report.md"))
write(os.path.join(kept_copy, "new.txt"))
os.makedirs(os.path.join(OLD, "stranger", "copy"))
rc, out = done("elder")
ok(os.path.isdir(copy) and "see `outside`" in out, "agent-done leaves the copy in an old work folder", out)
done("elder-new")
write(os.path.join(temp, "scratch"))
rc, out = run("outside")
ok(rc == 0 and "copy would be removed" in out and "plan only" in out and os.path.isdir(copy), "outside shows the plan and changes nothing", out)
rc, out = run("outside", "--apply")
ok(rc != 0 and os.path.isdir(copy), "outside --apply needs the claim", out)
run("claim", "boss")
rc, out = run("outside", "--apply")
ok(rc == 0 and not os.path.exists(copy) and os.path.isfile(os.path.join(OLD, "elder", "report.md")),
   "outside --apply deletes the unchanged copy, keeps the report", out)
ok(os.path.isdir(kept_copy) and os.path.isdir(os.path.join(OLD, "stranger", "copy")), "a changed copy and a folder without a record stay", out)

# 5. a file that grew in an old folder is measured again
grown = os.path.join(AGENTS, "plain", "grow.log")
write(grown, "x")
old = time.time() - 7200
os.utime(os.path.dirname(grown), (old, old))
first = json.loads(run("disk-use", "--json")[1])["home"]["agents/plain"]
write(grown, "y" * 3000000, "a")
os.utime(os.path.dirname(grown), (old, old))
second = json.loads(run("disk-use", "--json")[1])["home"]["agents/plain"]
ok(second > first + 2000000, "disk-use sees a grown file", "%s %s" % (first, second))

# 6. nothing is deleted at once: the folder waits, and the clean-up looks again before it deletes
WAITING = os.path.join(P, ".smk", "waiting")


def waiting(name):
	"""The files called NAME in the waiting place."""
	return [os.path.join(d, name) for d, _dirs, files in os.walk(WAITING) if name in files]


def purge(hours):
	code = ("import sys, runpy, time\nsys.path.insert(0, %r)\nrunpy.run_path(%r, run_name='loaded')\nfrom smk.upkeep import job_done\n"
	        "print('\\n'.join(job_done.purge_waiting(time.time() + %d * 3600)))" % (KIT, M, hours))
	return subprocess.run([sys.executable, "-I", "-c", code], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ENV, cwd=P,
	                      timeout=600).stdout.decode("utf-8", "replace")


copy, temp = job("waits")
write(os.path.join(copy, "..", "tmp-marker"))
write(os.path.join(temp, "waits-scratch"))
rc, out = done("waits")
ok(rc == 0 and waiting("waits-scratch") and "24 hours" in out, "the temporary folder waits and the line says where", out)
ok(any(f == "waits.lock" for _d, _s, files in os.walk(T) for f in files), "the lock file of a copy stays", out)
before = len(waiting("one.txt"))
out = purge(1)
ok(waiting("waits-scratch") and len(waiting("one.txt")) == before, "nothing is deleted before 24 hours", out)
out = purge(25)
ok(not waiting("waits-scratch") and "waiting folder deleted" in out, "an unchanged folder is deleted after 24 hours", out)

# a later agent-done checks waiting folders
copy, temp = job("swept")
write(os.path.join(temp, "swept-scratch"))
done("swept")
for found in waiting("swept-scratch"):
	record = os.path.dirname(found) + ".json"
	with open(record) as f:
		note = json.load(f)
	write(record, json.dumps(dict(note, moved=note["moved"] - 90000)))
rc, out = done("swept")
ok(rc == 0 and not waiting("swept-scratch") and "waiting folder deleted" in out, "agent-done deletes what has waited long enough", out)

# only a folder with a valid record of the kit goes, and only what the kit wrote is a record
copy, temp = job("damaged")
write(os.path.join(temp, "damaged-scratch"))
done("damaged")
record = next(os.path.dirname(found) + ".json" for found in waiting("damaged-scratch"))
with open(record) as f:
	note = json.load(f)
for lost in ("job", "path", "kind", "moved"):
	write(record, json.dumps({k: v for k, v in note.items() if k != lost}))
	out = purge(25)
	ok(waiting("damaged-scratch") and os.path.isfile(record) and "waiting folder kept" in out and lost in out, "a record without %s deletes nothing" % lost, out)
for name, value in (("moved", False), ("moved", True), ("moved", 0), ("moved", 1), ("moved", float("nan")), ("job", ""), ("path", ""), ("path", "x")):
	write(record, json.dumps(dict(note, **{name: value})))
	out = purge(0)
	ok(waiting("damaged-scratch") and os.path.isfile(record) and "no valid record: " + name in out, "a record with %s = %r deletes nothing" % (name, value), out)
# a record whose fields contradict each other deletes nothing, whatever its kind says
write(os.path.join(os.path.dirname(record), os.path.basename(record)[:-5], "work.py"), "changed")
copy_row = {"kind": "copy", "name": "damaged", "files": {}}
for label, value in (("temp with the fields of a copy", dict(note, name="damaged", files={})), ("temp at the path of a copy", dict(note, path=copy)),
                     ("temp at no temporary place", dict(note, path=os.path.join(T, "x"))), ("copy of an unknown name", dict(note, **dict(copy_row, name="other"))),
                     ("copy at another job's path", dict(note, **dict(copy_row, path=os.path.join(AGENTS, "plain", "copy"))))):
	write(record, json.dumps(value))
	out = purge(25)
	ok(waiting("damaged-scratch") and os.path.isfile(record) and "no valid record" in out, "a record of a %s deletes nothing" % label, out)
write(record, json.dumps(note))
strange, early = (os.path.join(WAITING, name) for name in ("unrelated.json", "77-0123abcd.json"))
write(strange, '{"source": "metadata"}')
write(early, json.dumps({"kind": "temp", "job": "soon", "path": os.path.join(T, "x", "tmp"), "moved": time.time()}))	# written before its folder gets the name
out = purge(1)
ok(os.path.isfile(early), "a record whose folder is not there yet stays", out)
out = purge(25)
ok(not os.path.exists(early) and os.path.isfile(strange), "a file of another name stays, a record without a folder goes later", out)
os.remove(strange)
if os.name != "nt":
	aside, other = WAITING + "-aside", os.path.join(T, "other")
	os.rename(WAITING, aside)
	write(os.path.join(other, "77-0123abcd.json"), json.dumps({"kind": "temp", "job": "x", "path": os.path.join(T, "x", "tmp"), "moved": time.time() - 90000}))
	write(os.path.join(other, "77-0123abcd", "mine"))
	os.symlink(other, WAITING)
	out = purge(25)
	ok(os.path.isfile(os.path.join(other, "77-0123abcd", "mine")), "a waiting place that is a link is left alone", out)
	os.remove(WAITING)
	os.rename(aside, WAITING)

if os.name != "nt":
	for part in ("copy", "temp"):
		name = "open-" + part
		copy, temp = job(name)
		handle = os.open(copy if part == "copy" else temp, os.O_RDONLY)
		rc, out = done(name)
		# a writer that had the folder open writes into it after every check of agent-done
		try:
			with os.fdopen(os.open(name + ".patch", os.O_WRONLY | os.O_CREAT, 0o644, dir_fd=handle), "w") as f:
				f.write("x")
		except OSError:
			pass	# the folder is deleted already: the check below fails
		os.close(handle)
		out += purge(25)
		ok(waiting(name + ".patch") and "waiting folder kept" in out, "a late patch in the %s folder stays" % part, out)
	copy, temp = job("report-link")
	write(os.path.join(temp, "data"))
	os.symlink("data", os.path.join(temp, "final_report.md"))
	rc, out = done("report-link")
	ok(os.path.isfile(os.path.join(temp, "final_report.md")) and "temporary folder kept" in out, "a link named like a report keeps the folder", out)

print("job-cleanup: %s" % ("PASS" if not tkit.failures() else "FAIL %d" % tkit.failures()))
sys.exit(1 if tkit.failures() else 0)
