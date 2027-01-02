#!/usr/bin/env python3
"""Work folders in .smk: new jobs, temporary folders, the work zone of agents and master, shared copies, disk use.
Usage: python3 test-kit-work-folders.py KIT_FOLDER"""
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
T = os.path.realpath(tempfile.mkdtemp(prefix="kitwf-"))
atexit.register(shutil.rmtree, T, ignore_errors=True)
P = os.path.join(T, "proj")
shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", ".smk"))
ST, OLD = os.path.join(T, "state"), os.path.join(T, "old-agents")
for d in (os.path.join(P, "docs", "agent-status"), os.path.join(P, ".claude"), OLD):
	os.makedirs(d, exist_ok=True)
CONFIG = os.path.join(P, "session-master-kit", "session-master-config.json")
json.dump({"tooling": {"old_agent_dirs": [OLD]}}, open(CONFIG, "w"))
ENV = tkit.clean_env(CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=ST, SESSION_MASTER_KIT_LEDGER_OK="1", MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1",
                     MASTER_TEST_LOAD="1", MASTER_NO_BUILD_CHECK="1", AFTER_DEMO_BUSY="[]", PYTHONIOENCODING="utf-8")
ENV.pop("SESSION_MASTER_WORK_ZONE", None)
ENV["SESSION_MASTER_PID"] = str(os.getpid())	# the session where no agent session is above the test
M = os.path.join(P, "session-master-kit", "master.py")
KIT = os.path.join(P, "session-master-kit")
AGENTS = os.path.join(P, ".smk", "agents")
ok = tkit.ok


def run(*args, env=None):
	r = subprocess.run([sys.executable, "-I", M, *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env or ENV, cwd=P, timeout=600)
	return r.returncode, r.stdout.decode("utf-8", "replace")


def py(code, env=None):
	head = "import sys, os, json, runpy\nsys.path.insert(0, %r)\nrunpy.run_path(%r, run_name=\"loaded\")\n" % (KIT, M)
	r = subprocess.run([sys.executable, "-I", "-c", head + code], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env or ENV, cwd=P, timeout=300)
	return r.stdout.decode("utf-8", "replace")


def hook(tool, tool_input, env=None, session="s-other", **extra):
	"""The pre-tool hook's answer for a call."""
	data = dict({"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input, "cwd": P, "session_id": session}, **extra)
	r = subprocess.run([sys.executable, "-I", M, "hook"], input=json.dumps(data).encode(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
	                   env=env or ENV, cwd=P, timeout=300)
	return r.stdout.decode("utf-8", "replace")


def blocked(text, who="BLOCKED"):
	return who in text


# 1. new jobs go to .smk/agents; an old folder stays in use
rc, out = run("brief", "alpha")
wd = os.path.join(AGENTS, "t1-alpha")
ok(rc == 0 and os.path.isdir(wd), "brief makes .smk/agents/JOB", out)
ok(os.path.isfile(os.path.join(P, ".smk", ".gitignore")), ".smk is hidden")
os.makedirs(os.path.join(OLD, "delta"))
st = os.path.join(P, "docs", "agent-status", "delta.md")
rc, out = run("agent-add", "--from", "boss", "delta", "what", "--status", st)
ok(rc == 0 and not os.path.exists(os.path.join(AGENTS, "delta")), "a job with an old folder keeps it", out)
rc, out = run("brief", "beta", "--work-dir", os.path.join(T, "elsewhere"))
ok(rc != 0 and "outside .smk" in out, "--work-dir outside .smk is refused", out)
rc, out = run("copy", "gamma", "--dest", os.path.join(T, "copy-out"))
ok(rc != 0 and "outside .smk" in out and not os.path.exists(os.path.join(T, "copy-out")), "copy --dest outside .smk is refused", out)
os.makedirs(os.path.join(P, ".smk", "agents", "other"), exist_ok=True)
rc, out = run("copy", "gamma")
dest = os.path.join(AGENTS, "gamma", "copy")
ok(rc == 0 and os.path.isdir(dest), "copy goes to .smk/agents/JOB/copy", out)
ok(not os.path.exists(os.path.join(dest, ".smk")), "a copy has no .smk")

# 2. temporary folder of a job
work = os.path.join(AGENTS, "t1-alpha")
got = py("from smk.agents import job_temps\nprint(json.dumps(job_temps.environment(%r, %r, 't1-alpha', {'JAVA_TOOL_OPTIONS': '-Xmx1g'})))" % (work, P))
env = json.loads(got) if got.startswith("{") else {}
ok(env.get("TMPDIR") and env["TMPDIR"] == env["TEMP"] == env["TMP"] and env["TMPDIR"].startswith(os.path.join(P, ".smk")), "temp variables inside .smk", got)
ok("-Xmx1g" in env.get("JAVA_TOOL_OPTIONS", "") and "java.io.tmpdir" in env.get("JAVA_TOOL_OPTIONS", ""), "Java temp folder added to the options", got)
got = py("from smk.agents import job_temps\nprint(job_temps.environment(%r, %r, 't1-alpha', {'JAVA_TOOL_OPTIONS': "
         "'-Djava.io.tmpdir=\"/old path\" -Da=\"b c\" -Xmx1g'})['JAVA_TOOL_OPTIONS'])" % (work, P)).strip()
ok(got.startswith('-Da="b c" -Xmx1g ') and "old path" not in got and got.count("java.io.tmpdir") == 1, "a quoted Java temp folder is replaced whole", got)
PROCS = os.path.join(ST, "procs.json")


def job(name, noted=True, **fields):
	"""A job with a work folder, a report and a temporary folder; NOTED: its record says that the launcher made the folder. -> temporary folder"""
	place = os.path.join(AGENTS, name)
	os.makedirs(place, exist_ok=True)
	run("agent-add", "--from", "boss", name, "what", "--status", os.path.join(P, "docs", "agent-status", name + ".md"))
	temp = py("from smk.agents import job_temps\nprint(job_temps.folder(%r, %r, %r))" % (place, P, name)).strip()
	for path in (os.path.join(place, "report.md"), os.path.join(temp, "x")):
		open(path, "w").write("x")
	rows = json.load(open(PROCS))
	entry = next(e for e in rows if e.get("agent") == name)
	entry.update({"work_dir": place, **({"temp": temp} if noted else {}), **fields})
	json.dump(rows, open(PROCS, "w"))
	return temp


tmp = job("j-plain")
rc, out = run("agent-done", "j-plain")
ok(rc == 0 and not os.path.exists(tmp) and os.path.isfile(os.path.join(AGENTS, "j-plain", "report.md")), "agent-done deletes the noted temporary folder, keeps the report", out)
tmp = job("j-own", noted=False)
rc, out = run("agent-done", "j-own")
ok(rc == 0 and os.path.isfile(os.path.join(tmp, "x")), "a temporary folder that the launcher did not make stays", out)
foreign = os.path.join(T, "foreign", ".smk", "tmp", "other-job")
os.makedirs(foreign)
job("j-foreign", temp=foreign)
open(os.path.join(AGENTS, "j-foreign", "temp-place"), "w").write(foreign)
rc, out = run("agent-done", "j-foreign")
ok(rc == 0 and os.path.isdir(foreign) and "not certain" in out, "a folder of another project is never deleted", out)
sibling = os.path.join(AGENTS, "j-sibling", "notes")
os.makedirs(sibling)
job("j-sibling", temp=sibling)
rc, out = run("agent-done", "j-sibling")
ok(rc == 0 and os.path.isdir(sibling) and "not certain" in out, "another folder of the job is not its temporary folder", out)
tmp = job("j-run", launcher_pid=os.getpid())
rc, out = run("agent-done", "j-run")
ok(os.path.isfile(os.path.join(tmp, "x")), "the launcher still runs: the temporary folder stays", out)
tmp = job("j-hand")
status = os.path.join(P, "docs", "agent-status", "j-hand.md")
open(status, "w").write("x\nSTATUS: HANDOFF\n")
rows = json.load(open(PROCS))
next(e for e in rows if e.get("agent") == "j-hand")["status"] = status
json.dump(rows, open(PROCS, "w"))
rc, out = run("agent-done", "j-hand")
ok("handed off" in out and os.path.isfile(os.path.join(tmp, "x")), "a handoff keeps the temporary folder", out)
tmp = job("j-next")
got = py("""from smk.agents import job_temps
from smk.upkeep import job_done
from smk.session import running
rows = running.read_procs()
entry = next(e for e in rows if e.get("agent") == "j-next")
entry["done"] = "now"
running.write_procs(rows)
from smk.base.flat import submod
guard = submod("maintenance_files")._Guard
def check(self, path):	# meanwhile a new run takes the name
	del entry["done"]
	running.write_procs(rows)
guard.check = check
print(job_done.finish("j-next"))
""")
ok("the job changed" in got and os.path.isfile(os.path.join(tmp, "x")), "a run that starts meanwhile keeps the folder", got)

# 3. work zone of an agent
status = os.path.join(P, "docs", "agent-status", "a.md")
named = os.path.join(P, "docs", "named.md")
agent_env = dict(ENV, SESSION_MASTER_WORK=wd, SESSION_MASTER_MAY_WRITE=os.pathsep.join([status, named]), AGENT_NAME="t1-alpha")
for path, allowed in ((os.path.join(wd, "p.patch"), True), (status, True), (named, True), (os.path.join(P, "docs", "other.md"), False),
                      (os.path.join(T, "x"), False), (os.path.join(T, "nul"), os.name == "nt")):
	out = hook("Write", {"file_path": path, "content": "c"}, env=agent_env, agent_id="a1")
	ok(blocked(out) != allowed, "agent %s %s" % ("may write" if allowed else "may not write", os.path.relpath(path, T)), out)
out = hook("Bash", {"command": "echo x > %s" % os.path.join(T, "y")}, env=agent_env, agent_id="a1")
ok(blocked(out), "agent redirect outside is refused", out)

# master zone
rc, out = run("claim", "boss")
lock = json.load(open(os.path.join(ST, "master.json"))) if os.path.isfile(os.path.join(ST, "master.json")) else {}
lock["session_id"] = "s-master"
json.dump(lock, open(os.path.join(ST, "master.json"), "w"))
src = os.path.join(P, "docs", "index.md")
mine = os.path.join(P, ".smk", "master", "n.txt")
for cmd, allowed in (("cp %s %s" % (src, mine), True), ("cp %s %s" % (src, os.path.join(T, "o")), False), ("echo x > %s" % os.path.join(T, "o"), False),
                     ("rsync -a %s/ %s/" % (P, os.path.join(T, "r")), False), ("tar -xf a.tar -C %s" % T, False),
                     ("git clone https://example.org/r.git %s" % os.path.join(T, "g"), False), ("mktemp -d", False),
                     ("mktemp -p %s" % os.path.join(P, ".smk", "master", "tmp"), True), ("echo x | tee %s" % os.path.join(T, "t"), False),
                     ("curl -o %s https://example.org/f" % os.path.join(T, "d"), False), ("ls %s > /dev/null" % T, True),
                     ("echo x > %s" % os.path.join(P, "docs", "n.md"), True)):
	out = hook("Bash", {"command": cmd}, session="s-master")
	ok(blocked(out, "BLOCKED (master)") != allowed, "master %s: %s" % ("may" if allowed else "may not", cmd.split()[0] + (" ok" if allowed else "")), out)
out = hook("Write", {"file_path": os.path.join(T, "w"), "content": "c"}, session="s-master")
ok(blocked(out, "BLOCKED (master)"), "master Write outside is refused", out)
out = hook("Write", {"file_path": os.path.join(T, "w"), "content": "c"})
ok(not blocked(out, "BLOCKED (master)"), "a plain session is not checked", out)
# shared copies
for who, extra, e in (("master", {"session": "s-master"}, None), ("agent", {"agent_id": "a1"}, agent_env)):
	for cmd in ("cp -c %s %s" % (src, os.path.join(P, "docs", "c.md")), "cp --reflink=always %s %s" % (src, os.path.join(P, "docs", "c.md"))):
		out = hook("Bash", {"command": cmd}, env=e, **extra)
		ok(blocked(out) and "share" in out, "%s: shared copy outside .smk refused (%s)" % (who, cmd.split()[1]), out)
out = hook("Bash", {"command": "cp -c %s %s" % (src, mine)}, session="s-master")
ok(not blocked(out), "shared copy into .smk is allowed", out)

# 4. disk use and what lies outside
rc, out = run("disk-use")
ok(rc == 0 and "agents/gamma" in out, "disk-use lists job folders", out)
os.makedirs(os.path.join(OLD, "epsilon"), exist_ok=True)
open(os.path.join(OLD, "epsilon", "f"), "w").write("x" * 5000)
rc, out = run("outside")
ok(rc == 0 and os.path.join(OLD, "epsilon") in out, "outside lists old work folders", out)
many = os.path.join(T, "many")
for i in range(1000):
	os.makedirs(os.path.join(many, "j%d" % i))
	open(os.path.join(many, "j%d" % i, "f"), "w").write("x")
out = py("import time\nfrom smk.upkeep import disk_use\nnew={}\nt=time.time()\ndisk_use.folder_bytes(%r, {}, new, t)\nprint(len(new), time.time()-t < 600)" % many)
ok("1001 True" in out, "a scan of 1,000 folders", out)

grown = os.path.join(P, ".smk", "agents", "gamma", "log")
os.makedirs(grown)
open(os.path.join(grown, "f"), "w").write("x")
os.utime(grown, (time.time() - 9000,) * 2)
run("disk-use")
before = json.loads(run("disk-use", "--json")[1])["home"]["agents/gamma"]
with open(os.path.join(grown, "f"), "ab") as f:
	f.write(os.urandom(300000))
after = json.loads(run("disk-use", "--json")[1])["home"]["agents/gamma"]
ok(after > before, "disk-use sees a file that grew in an old folder", (before, after))
got = py("""from smk.upkeep import disk_use
disk_use.scan()
data = disk_use.read()
data["folders"] = {k: [v[0], 7, v[2]] for k, v in data["folders"].items()}
disk_use.locking.write_json(os.path.join(disk_use.home.STATE, disk_use.CACHE), data)
print(disk_use.scan()["projects"]["home"]["agents/gamma"])
data["full"] -= 90000
disk_use.locking.write_json(os.path.join(disk_use.home.STATE, disk_use.CACHE), data)
print(disk_use.scan()["projects"]["home"]["agents/gamma"])
""").split()
ok(len(got) == 2 and int(got[0]) < int(got[1]) == after, "the background scan reads all again after a day", got)

# 5. links and folders of older jobs
link_project = os.path.join(T, "linked")
os.makedirs(os.path.join(T, "far", "agents"))
os.makedirs(link_project)
os.symlink(os.path.join(T, "far"), os.path.join(link_project, ".smk"))
code = """from smk.agents import workdirs
from smk.session import home, work_zone
from smk.upkeep import disk_use
home.REPO = home.PROJECT = %r
home.PROJECTS = None
print(disk_use.smk_folders(), work_zone.in_smk(%r))
try:
    print(workdirs.make_work_dir("lnk"))
except Exception as ex:
    print("REFUSED", ex)
"""
got = py(code % (link_project, os.path.join(link_project, ".smk", "agents", "a")))
ok("[] False" in got and "REFUSED" in got and not os.path.exists(os.path.join(T, "far", "agents", "lnk")), "a .smk behind a link is not used", got)
os.unlink(os.path.join(link_project, ".smk"))
os.makedirs(os.path.join(link_project, ".smk"))
os.symlink(os.path.join(T, "far", "agents"), os.path.join(link_project, ".smk", "agents"))
got = py(code % (link_project, os.path.join(link_project, ".smk", "agents", "a")))
ok(".smk'] False" in got and "REFUSED" in got and not os.path.exists(os.path.join(T, "far", "agents", "lnk")), "an .smk/agents behind a link is not used", got)
got = py("""from smk.agents import workdirs
print(workdirs._root_of(%r))
print(workdirs.remove_work_dir(%r))
print(workdirs.make_work_dir("epsilon", %r))
""" % ((os.path.join(OLD, "epsilon"),) * 3))
ok(got.startswith("None\nwork dir kept") and os.path.isfile(os.path.join(OLD, "epsilon", "f")), "nothing is deleted in tooling.old_agent_dirs", got)
ok(got.rstrip().endswith("\n" + os.path.join(OLD, "epsilon")), "a job of before keeps its folder there", got)

rc, out = run("copy", "epsilon", "--dest", os.path.join(OLD, "epsilon", "copy"))
again = run("copy", "epsilon", "--dest", os.path.join(OLD, "epsilon", "copy"))
ok(rc == 0 and again[0] == 0 and "exists:" in again[1], "a job of before can have its copy there", (out, again))
rc, out = run("copy", "eta", "--dest", os.path.join(OLD, "eta"))
ok(rc != 0 and "outside .smk" in out, "a new folder there is refused", out)
inner = os.path.join(OLD, "epsilon", "inner")
for args in (("copy", "eta", "--dest", inner), ("brief", "eta", "--work-dir", inner)):
	rc, out = run(*args)
	ok(rc != 0 and "outside .smk" in out and not os.path.exists(inner), "%s: no place in the folder of another job" % args[0], out)
got = py("""from smk.agents import workdirs
from smk.session import home
kept = os.path.join(home.STATE, "agents", "older")
os.makedirs(kept)
print(workdirs.remove_work_dir(kept), workdirs.job_folder("older") == kept)
home.TOOLING.update(agent_cache_dir=os.path.dirname(kept))
print(workdirs._root_of(kept) == os.path.dirname(kept))
home.TOOLING.update(old_agent_dirs=[os.path.dirname(kept)])
print(workdirs._root_of(kept), os.path.isdir(kept))
""")
ok(got.startswith("work dir kept") and got.split()[-4:] == ["True", "True", "None", "True"], "old work folders in the state folder stay", got)

# files that a brief names
os.makedirs(os.path.join(P, "src"))
for name in ("a.py", "b.py", "c.py", "d.py", "f.py", "../README.md", "../compare.py", "changes.md", "edit-me.py"):
	open(os.path.join(P, "src", name), "w").write("")
text = """Change src/a.py and `src/new.py`, do not touch src/b.py.
Read-only: %s
Read `docs/index.md` first. Read src/c.py and repair it.
Read src/changes.md and src/edit-me.py. Read src/b.py and edit src/d.py. Edit README.md.
Read/write src/f.py.
Edit src/a.py and compare.py.
Use either/or; write no-folder/x.py, ../up.py and %s/*.txt.
Update README.md and read %s first. Nothing for missing.md.
""" % (os.path.join(P, "docs", "tools.md"), P, os.path.join(P, "docs", "index.md"))
got = json.loads(py("from smk.jobqueue import starts\nprint(json.dumps(starts.writable_files(%r, %r, %r, 'j')))" % (text, P, wd)))
ok([os.path.relpath(f, P) for f in got] == ["src/a.py", "src/new.py", "src/c.py", "src/d.py", "README.md", "src/f.py", "compare.py"], "a brief grants the files it wants changed", got)

# the 14-day clean-up is gone
old_file = os.path.join(P, ".smk", "tmp", "keep-me")
os.makedirs(os.path.dirname(old_file), exist_ok=True)
open(old_file, "w").write("x")
os.utime(old_file, (time.time() - 40 * 86400,) * 2)
rc, out = run("maintenance", "--run", "--part", "temp")
ok(os.path.isfile(old_file), "an old file in .smk/tmp stays", out)
# 6. targets of commands, shared copies from Python and plain cp on Linux
home_file = os.path.abspath(os.path.join(os.sep, "smk-no-such-folder", "x"))	# outside every temporary folder; nothing is written
off = dict(ENV, SESSION_MASTER_WORK_ZONE="off")
got = py("from smk.session import home, work_zone\nprint(work_zone.enabled())\nhome.REPO = %r\nprint(work_zone.enabled())" % home_file, env=off)
ok(got.split() == ["False", "True"], "the variable switches the check off in a temporary project only", got)
got = py("from smk.session import work_zone\nwork_zone.require(%r, 'x')\nprint('passed')" % home_file, env=off)
ok("outside .smk" in got and "passed" not in got, "with the variable a target outside temporary folders is still refused", got)
got = py("from smk.session import home, work_zone\nwork_zone.require(%r, 'x')\nprint('passed')\nhome.REPO = %r\nwork_zone.require(%r, 'x')\nprint('again')"
         % (os.path.join(T, "q"), home_file, os.path.join(T, "q")), env=off)
ok("passed" in got and "outside .smk" in got and "again" not in got, "the variable counts in no command of a real project", got)
rc, out = run("agent-run", "loose", os.path.join(P, "docs", "index.md"), "--provider", "claude", "--work-dir", os.path.join(T, "loose"))
ok(rc != 0 and "outside .smk" in out and not os.path.exists(os.path.join(T, "loose")), "agent-run --work-dir outside is refused", out)
os.makedirs(os.path.join(T, "aim"))
os.symlink(os.path.join(T, "aim"), os.path.join(AGENTS, "tied"))
rc, out = run("agent-run", "tied", os.path.join(P, "docs", "index.md"), "--provider", "claude")
ok(rc != 0 and "outside .smk" in out and not os.listdir(os.path.join(T, "aim")), "agent-run does not follow a link in the place of the job folder", out)
nowhere = os.path.join(T, "nowhere")
os.makedirs(nowhere)
open(os.path.join(T, "a.patch"), "w").write("--- /dev/null\n+++ b/n.txt\n@@ -0,0 +1 @@\n+n\n")
rc, out = run("merge-patches", nowhere, os.path.join(T, "a.patch"))
ok(rc != 0 and "outside .smk" in out and not os.path.exists(os.path.join(nowhere, "n.txt")), "patch install outside .smk and the projects is refused", out)
rc, out = run("merge-patches", os.path.join(P, "docs"), os.path.join(T, "a.patch"))
ok(rc == 0 and os.path.isfile(os.path.join(P, "docs", "n.txt")), "patch install into a project works", out)
rc, out = run("merge-copies", "gamma", "--target", nowhere, "--no-test")
ok(rc != 0 and "outside .smk" in out, "merge-copies --target outside is refused", out)
rc, out = run("brief", "zeta", "--write", os.path.join(T, "zeta.md"))
ok(rc != 0 and "outside .smk" in out and not os.path.exists(os.path.join(T, "zeta.md")), "brief --write outside is refused", out)
rc, out = run("state-rebuild", "--to", os.path.join(T, "rebuilt"))
ok(rc != 0 and "outside .smk" in out and not os.path.exists(os.path.join(T, "rebuilt")), "state-rebuild --to outside is refused", out)
got = py("""from smk.cli import item_commands
from smk.upkeep import facts
facts.rebuild = lambda state, out: print("TO", out) or []
item_commands.cmd_state_rebuild("state-rebuild", ["--to", "~/proj/docs/rebuilt"])
""", env=dict(ENV, HOME=T, USERPROFILE=T))
ok("TO %s\n" % os.path.join(P, "docs", "rebuilt") in got, "state-rebuild --to writes where it was checked", got)
for cmd in ("python3 -c \"import ctypes; ctypes.CDLL(None).clonefile(b'a', b'b', 0)\"",
            "python3 - <<'E'\nimport fcntl\nfcntl.ioctl(1, fcntl.FICLONE, 0)\nE",
            "python3 -c \"import subprocess; subprocess.run(['cp', '-c', 'a', 'b'])\""):
	out = hook("Bash", {"command": cmd}, session="s-master")
	ok(blocked(out) and "share" in out, "a shared copy from Python code is refused: " + cmd.split("\n")[-1][:40], out)
out = hook("Bash", {"command": "python3 -c \"print('a clone of the repository')\""}, session="s-master")
ok(not blocked(out), "other Python code passes", out)
mounts = os.path.join(T, "mounts")
open(mounts, "w").write("d / ext4 rw 0 0\nd %s btrfs rw 0 0\n" % os.path.join(T, "bt"))
got = py("""from smk.session import shell_commands, work_zone
work_zone.MOUNTS = %r
work_zone.PC = type('S', (), {'PLATFORM': 'linux'})
for cmd in ('cp a %s/b', 'cp --reflink=never a %s/b', 'cp a /x/b'):
    print(len(work_zone.shared_copies(shell_commands.read(cmd, '/', {}))))
""" % (mounts, os.path.join(T, "bt"), os.path.join(T, "bt")))
ok(got.split() == ["1", "0", "0"], "Linux: a plain cp shares blocks on btrfs only", got)


# 7. agent-done and the copy of a job
def copied(job, change):
	"""The copy of a new job JOB after agent-done; CHANGE: a file is added to it first."""
	rc, out = run("brief", job)
	job = next((d for d in os.listdir(AGENTS) if d.endswith("-" + job)), job)	# the brief puts the task number in front
	rc, out = run("copy", job)
	path = os.path.join(AGENTS, job, "copy")
	if change:
		open(os.path.join(path, "new.txt"), "w").write("n")
	there = os.path.isdir(path)
	rc, out = run("agent-done", job)
	return there, os.path.isdir(path), out


for name, change in (("eta", False), ("theta", True)):
	there, after, out = copied(name, change)
	ok(there and after == change and ("copy kept (an added file: new.txt): " if change else "copy removed: ") in out,
	   "agent-done %s copy" % ("keeps and names a changed" if change else "removes an unchanged"), out)
sys.exit(1 if tkit.failures() else 0)
