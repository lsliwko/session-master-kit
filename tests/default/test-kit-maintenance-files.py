#!/usr/bin/env python3
"""File parts of the automatic maintenance (maintenance_files.py): log rotation with and without an open writer, removal of old temp and
state folders with every reason to keep one, stale leases, locks and pid records, registry marks, time limit, dry run. Temp folder, home
folder, state and project are all made here; nothing outside them is touched.
Usage: python3 test-kit-maintenance-files.py KIT_FOLDER"""
import atexit
import glob
import gzip
import json
import os
import re
import shutil
import stat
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
T = os.path.realpath(tempfile.mkdtemp(prefix="kitmaintfiles-"))
CHILDREN = []


def cleanup():
	"""End the helper processes and remove the test folder."""
	os.chdir(SRC)
	for c in CHILDREN:
		if c.poll() is None:
			c.kill()
		c.wait()
	for shut in glob.glob(os.path.join(T, "tmp", "*noaccess", "sub")):
		os.chmod(shut, 0o700)
	shutil.rmtree(T, ignore_errors=True)


atexit.register(cleanup)
P, HOME, TMP, ST, WORK = (os.path.join(T, n) for n in ("proj", "home", "tmp", "state", "agents"))
shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", ".state", "__pycache__", ".DS_Store", "node_modules"))
for d in (HOME, TMP, ST, WORK, os.path.join(P, ".claude")):
	os.makedirs(d, exist_ok=True)
json.dump({"tooling": {"agent_cache_dir": WORK}}, open(os.path.join(P, ".claude", "session-master-config.json"), "w"))
os.environ.update(CLAUDE_PROJECT_DIR=P, SESSION_MASTER_PROJECT_DIR=P, CLAUDE_MASTER_DIR=ST, SESSION_MASTER_DIR=ST, CLAUDE_SESSION_PID=str(os.getpid()),
                  MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_TEST_LOAD="1", MASTER_NO_BUILD_CHECK="1", HOME=HOME, USERPROFILE=HOME)
sys.dont_write_bytecode = True
tempfile.tempdir = TMP
os.chdir(P)
KIT = os.path.join(P, "session-master-kit")
sys.path.insert(0, KIT)
import master as m	# noqa: E402

F = m._submod("maintenance_files")
F.SETTLE_S = 0.05	# the log cut waits this long for a quiet file; the two tests with a live writer below use the real 0.5 s
PC = m.PC
WIN = PC.is_windows()
ROOT_USER = not WIN and os.geteuid() == 0
DAY = 86400
REAL = time.time()
NOW = REAL + 3 * DAY	# the parts see a clock three days ahead, so everything made here is old unless `fresh` touches it
CONF = {"log_max_mb": 0.001, "log_keep": 3, "temp_days": 2, "state_days": 30}


ok = tkit.ok


def put(path, text="x"):
	"""Write TEXT to PATH (folders are made) and return PATH."""
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "w", encoding="utf-8", newline="") as f:
		f.write(text if isinstance(text, str) else json.dumps(text))
	return path


def folder(name, root=TMP):
	"""Make a folder NAME in ROOT with one file and return its path."""
	put(os.path.join(root, name, "sub", "file.txt"), "data")
	return os.path.join(root, name)


def child(code, *args, **kw):
	"""Start a Python helper process that ends with the test."""
	c = subprocess.Popen([sys.executable, "-I", "-c", code] + list(args), stdin=subprocess.DEVNULL, **kw)
	CHILDREN.append(c)
	return c


def snapshot(root):
	"""Return {path: (mode, change times, content or link target)} of everything below ROOT, without the cache of compiled code."""
	out = {}
	for dp, dn, fn in os.walk(root):
		dn[:] = [n for n in dn if n != "pycache"]
		for n in dn + fn:
			p = os.path.join(dp, n)
			st = os.lstat(p)
			try:
				body = os.readlink(p) if os.path.islink(p) else open(p, "rb").read() if stat.S_ISREG(st.st_mode) else None
			except PermissionError:	# Windows: locked by a helper process
				body = "locked"
			out[p] = (st.st_mode, st.st_mtime_ns, 0 if WIN else st.st_ctime_ns, body)
	return out


def can_link():
	"""Return True when this system lets the test make a symlink."""
	try:
		os.symlink(TMP, os.path.join(T, "probe"))
		os.remove(os.path.join(T, "probe"))
		return True
	except (OSError, NotImplementedError):
		return False


LINKS = can_link()
SLEEP = "import time; time.sleep(600)"
gone = child("pass")
gone.wait()
DEAD = {"pid": gone.pid, "lstart": "Mon Jan  1 00:00:00 2001"}
REUSED = {"pid": os.getpid(), "lstart": "Mon Jan  1 00:00:00 2001"}
ALIVE = {"pid": os.getpid(), "lstart": m.proc_start_time(os.getpid())}

# ---- names ----
OWN = "smk-%s-sweep-" % m.P.project_id(P)	# first part of the temp folder names of this project
OTHER_PROJECT = os.path.join(T, "clients", "proj")	# a second project with the same folder name
OTHER = "smk-%s-sweep-" % m.P.project_id(OTHER_PROJECT)
made = m.P.temp_folder(P, "sweep")
ok(os.path.dirname(made) == os.path.join(os.path.realpath(P), ".smk", "tmp") and re.match(re.escape(OWN) + "[A-Za-z0-9_]{8}$", os.path.basename(made)), "temp_folder names the project in the folder name", made)
os.rmdir(made)
bare = []
for dp, _dn, fn in os.walk(os.path.join(SRC, "session-master-kit")):
	for n in fn:
		if n.endswith(".py"):
			text = open(os.path.join(dp, n), encoding="utf-8", errors="replace").read()
			bare += [n + ": " + x for x in re.findall(r".*(?:mkdtemp|TemporaryDirectory)\(.*", text) if "def temp_folder" not in x]
# platform_compat must stay independent of providers.
restart_call = 'platform_compat.py: \twith tempfile.TemporaryDirectory(prefix="dashboard-restart-", dir=state) as tmp:'
# The gate's export stays in the gate's state folder, where the next export removes what an ended call left.
export_call = 'serve.py: \twith tempfile.TemporaryDirectory(prefix="export-%s." % who, dir=people.folder()) as work:'
ok(bare.count(restart_call) == bare.count(export_call) == 1 and
   sorted(x.split(":")[0] for x in bare if x not in (restart_call, export_call)) == ["folders.py", "folders.py", "git_commit.py", "helper_llm.py"],
   "only the standalone helper, the index copy of a commit, restart handoff and gate export use local temporary folders", bare)

# ---- temp: what goes and what stays ----
goes = [folder(OWN + "abcd1234"), folder(OWN.replace("-sweep-", "-helper-") + "ab_d1234")]
os.makedirs(os.path.join(TMP, OWN + "empty123"))
goes.append(os.path.join(TMP, OWN + "empty123"))
ended = folder(OWN + "ended123")
put(os.path.join(ended, "x.pid.json"), DEAD)
put(os.path.join(ended, "y.pid.json"), REUSED)
put(os.path.join(ended, "free.lock"), "")
goes.append(ended)
ro = folder(OWN + "readonly")
if not WIN:
	os.chmod(os.path.join(ro, "sub", "file.txt"), 0o400)
	os.chmod(os.path.join(ro, "sub"), 0o500)
goes.append(ro)
OUT = put(os.path.join(T, "outside", "precious.txt"), "precious")
if LINKS:
	linked = folder(OWN + "linkinsi")
	os.symlink(os.path.dirname(OUT), os.path.join(linked, "to-outside"))
	os.symlink(OUT, os.path.join(linked, "to-file"))
	goes.append(linked)

stays = {
	"another name": folder("ragtest-abcd1234"),
	"a longer name": folder(OWN + "abcd1234x"),
	"another project of the same name": folder(OTHER + "abcd1234"),
	"a kit name without a project": folder("smk-helper-abcd1234"),
	"a folder of the kit's tests": folder("smkt-%s-abcd1234" % m.P.project_id(P)[-8:]),
	"a default temp name": folder("tmpabcd1234"),
	"a file with a kit name": put(os.path.join(TMP, OWN + "isafile1")),
}
new = folder(OWN + "newfile1")
os.utime(os.path.join(new, "sub", "file.txt"), (NOW - 3600, NOW - 3600))
stays["a new file deep inside"] = new
live = folder(OWN + "liverec1")
put(os.path.join(live, "loop.pid.json"), ALIVE)
stays["a recorded live process"] = live
locked = folder(OWN + "locked12")
lock_path = put(os.path.join(locked, "a.lock"), "")
holder = child("import sys, time; sys.path.insert(0, sys.argv[1]); import platform_compat as p\nf = open(sys.argv[2], 'a+b'); p.lock_ex(f); print('ready', flush=True); time.sleep(600)",
               KIT, lock_path, stdout=subprocess.PIPE)
holder.stdout.readline()
stays["a held lock"] = locked
cwd = folder(OWN + "cwdcwd12")
child("print(1, flush=True);" + SLEEP, cwd=os.path.join(cwd, "sub"), stdout=subprocess.PIPE).stdout.readline()
stays["the working folder of a process"] = cwd
cmdl = folder(OWN + "cmdline1")
child("print(1, flush=True);" + SLEEP, os.path.join(cmdl, "sub", "file.txt"), stdout=subprocess.PIPE).stdout.readline()
stays["a process that names it"] = cmdl
if LINKS:
	os.symlink(os.path.dirname(OUT), os.path.join(TMP, OWN + "toplink1"))
	stays["a symlink with a kit name"] = os.path.join(TMP, OWN + "toplink1")
if not WIN and not ROOT_USER:
	shut = folder(OWN + "noaccess")
	os.chmod(os.path.join(shut, "sub"), 0)
	stays["a folder that cannot be read"] = shut

snap = snapshot(TMP)
acts, warns = F.part_temp(CONF, True, NOW)
ok(snapshot(TMP) == snap, "temp dry run changes nothing")
ok(acts and "would remove %d folder(s)" % (len(goes) + (1 if WIN else 0)) in acts[0] and any(OWN + "abcd1234 " in a for a in acts), "temp dry run names what it would remove", (acts, warns))
mode = os.stat(TMP).st_mode
acts, warns = F.part_temp(CONF, False, NOW)
ok(acts and "temp folders: removed %d folder(s)" % len(goes) in acts[0], "temp: one line with number and size", (acts, warns))
for p in goes:
	ok(not os.path.lexists(p), "temp removed: " + os.path.basename(p), (acts, warns))
for why, p in sorted(stays.items()):
	ok(os.path.lexists(p), "temp kept: " + why, (acts, warns))
ok(open(OUT).read() == "precious", "the targets of symlinks inside a removed folder are untouched")
ok(os.stat(TMP).st_mode == mode, "the mode of the temp folder itself does not change")
ok(not F.part_temp(CONF, False, REAL)[0], "temp: nothing is old by the real clock")
try:
	F._Guard().check(T)
	ok(False, "a folder that holds the project is protected")
except F._Keep as ex:
	ok("project" in str(ex), "a folder that holds the project is protected", ex)
tempfile.tempdir = T	# the project lies in the temp folder: a test project
inside = folder(OWN + "inside12", T)
F.part_temp(CONF, False, NOW)
ok(os.path.isdir(inside), "a project inside the temp folder never cleans the temp folder")
tempfile.tempdir = TMP
blind, m.proc_rows = m.proc_rows, lambda: []
one = folder(OWN + "blind123")
F.part_temp(CONF, False, NOW)
ok(os.path.isdir(one), "temp: nothing is removed when the process table cannot be read")
m.proc_rows = blind
real_remove, F._remove = F._remove, lambda p: (_ for _ in ()).throw(PermissionError(13, "denied"))
acts, warns = F.part_temp(CONF, False, NOW)
ok(os.path.isdir(one) and any("could not be deleted" in w and "denied" in w for w in warns), "temp: a failed delete is one warning", (acts, warns))
F._remove = real_remove

# ---- temp: a dashboard restart interrupted before its handoff ----
restart = child("import os, sys; sys.path.insert(0, sys.argv[1]); import platform_compat as p\n"
                "p.subprocess.Popen = lambda *a, **kw: os._exit(17)\np.start_replacement([], sys.argv[2], 'fixture')", KIT, ST)
ok(restart.wait(50) == 17, "an interrupted restart leaves its temporary folder")
old_restarts = glob.glob(os.path.join(ST, "dashboard-restart-*"))
ok(len(old_restarts) == 1, "the restart handoff was created under project state", old_restarts)
active_restart = folder("dashboard-restart-active12", ST)
os.utime(active_restart, (NOW - 60, NOW - 60))
unrelated = folder("dashboard-restart-not-a-handoff", ST)
acts, warns = F.part_temp(CONF, True, NOW)
ok(len(old_restarts) == 1 and os.path.isdir(old_restarts[0])
   and any(old_restarts[0] in a for a in acts), "restart cleanup names the abandoned handoff in dry run", (acts, warns))
acts, warns = F.part_temp(CONF, False, NOW)
ok(len(old_restarts) == 1 and not any(os.path.lexists(old_restarts[0] + suffix) for suffix in ("", ".del")),
   "maintenance removes the interrupted restart handoff", (acts, warns))
ok(os.path.isdir(active_restart) and os.path.isdir(unrelated), "maintenance preserves recent and unrelated state folders")

limit, F.SCAN_LIMIT = F.SCAN_LIMIT, 3
big = folder(OWN + "bigbig12")
for n in "abc":
	put(os.path.join(big, n))
F.part_temp(CONF, False, NOW)
ok(os.path.isdir(big), "temp: a folder with too many entries is kept")
F.SCAN_LIMIT = limit

# ---- state folders of vanished projects ----
SR = m.P.state_root()
ok(m.PC.path_under(SR, HOME), "the state root of this test lies in its own home folder", SR)
WS = os.path.join(T, "workspace")
put(os.path.join(WS, "other.txt"))
os.makedirs(os.path.join(WS, "living"))
os.makedirs(os.path.join(T, "emptymount"))
LATE = REAL + 31 * DAY


def state(name, path=None, **files):
	"""Make a state folder NAME that belongs to the project folder PATH, with extra JSON files."""
	d = os.path.join(SR, name)
	put(os.path.join(d, "master.json"), DEAD)
	if path:
		put(os.path.join(d, m.P.OWNER_FILE), {"path": path})
	for k, v in files.items():
		put(os.path.join(d, k + ".json"), v)
	return d


gone_dirs = [state("gone", os.path.join(WS, "gone")), state("gone2", os.path.join(WS, "a"), procs=[dict(DEAD, what="x")])]
kept = {
	"no owner file": state("norecord"),
	"the owner file is damaged": state("badowner", project="{"),
	"the project exists": state("living", os.path.join(WS, "living")),
	"the project was the root of a disk": state("disk", project={"path": os.path.join(WS, "gone"), "mount": True}),
	"the parent is missing (disk not connected)": state("unmounted", os.path.join(T, "nodisk", "proj")),
	"the parent is empty (mount point)": state("mountpoint", os.path.join(T, "emptymount", "proj")),
	"a registered process is alive": state("proc", os.path.join(WS, "gone"), procs=[dict(ALIVE, what="x")]),
	"the registry is damaged": state("damaged", os.path.join(WS, "gone"), procs="{"),
	"a relative path is recorded": state("relative", "gone"),
	"the master is alive": state("master", os.path.join(WS, "gone"), master=ALIVE),
}
recent = state("recent", os.path.join(WS, "gone"))
os.utime(os.path.join(recent, "master.json"), (LATE - DAY, LATE - DAY))
kept["it changed in the last days"] = recent
if LINKS:
	os.symlink(gone_dirs[0], os.path.join(SR, "link"))
	kept["a symlink"] = os.path.join(SR, "link")
TMP2 = os.path.join(T, "tmp2")
os.makedirs(TMP2)
tempfile.tempdir = TMP2
snap = snapshot(HOME)
acts, warns = F.part_temp(CONF, True, LATE)
ok(snapshot(HOME) == snap and any("state of vanished projects: would remove 2" in a for a in acts), "state dry run changes nothing and names two folders", (acts, warns))
ok(not any("state of" in a for a in F.part_temp(CONF, False, NOW)[0]) and os.path.isdir(gone_dirs[0]), "state: younger than state_days stays")
acts, warns = F.part_temp(CONF, False, LATE)
ok(not any(os.path.exists(d) for d in gone_dirs), "state removed: the owner is gone", (acts, warns))
for why, p in sorted(kept.items()):
	ok(os.path.lexists(p), "state kept: " + why, (acts, warns))

# ---- stale state from ended test fixtures ----
test_owner = os.path.join(TMP2, "kitwatch-abcd1234", "proj")
runner_owner = os.path.join(WS, "smkt-1234abcd-abcdefgh", "tmp", "smkt-5678abcd-ijklmnop", "wabcdefgh", "kit")
direct_owner = os.path.join(TMP2, "smkt-direct-abcdefgh", "tmp", "proj")
gone_tests = [state(m.P.project_id(owner), owner) for owner in (test_owner, runner_owner, direct_owner)]
active_owner = os.path.join(TMP2, "kitwatch-live1234", "proj")
os.makedirs(active_owner)
live_owner = os.path.join(TMP2, "kitwatch-pid12345", "proj")
recent_owner = os.path.join(TMP2, "kitplug-new12345", "proj")
mount_owner = os.path.join(TMP2, "kitwatch-mnt12345", "proj")
ordinary_owner = os.path.join(WS, "ordinary")
recent_test = state(m.P.project_id(recent_owner), recent_owner)
os.utime(os.path.join(recent_test, "master.json"), (NOW - 60, NOW - 60))
kept_tests = {
	"active fixture": state(m.P.project_id(active_owner), active_owner),
	"live process": state(m.P.project_id(live_owner), live_owner, procs=[ALIVE]),
	"recent state": recent_test,
	"real project": state(m.P.project_id(ordinary_owner), ordinary_owner),
	"no owner record": state("proj-1234abcd"),
	"different state name": state("unrelated", test_owner),
	"mount owner": state(m.P.project_id(mount_owner), project={"path": mount_owner, "mount": True}),
}
if LINKS:
	linked = os.path.join(SR, "kit")
	os.symlink(gone_tests[1], linked)
	kept_tests["symlink"] = linked
	linked_owner = state("proj")
	os.symlink(os.path.join(gone_tests[0], "project.json"), os.path.join(linked_owner, "project.json"))
	kept_tests["symlinked owner record"] = linked_owner
snap = snapshot(HOME)
acts, warns = F.part_temp(CONF, True, NOW)
ok(snapshot(HOME) == snap and any("stale test state: would remove 3 folder(s)" in a for a in acts),
   "test state dry run reports only the three abandoned fixtures", (acts, warns))
acts, warns = F.part_temp(CONF, False, REAL)
ok(all(os.path.isdir(p) for p in gone_tests), "test state younger than temp_days stays", (acts, warns))
acts, warns = F.part_temp(CONF, False, NOW)
ok(all(not os.path.exists(p) for p in gone_tests), "test state of ended fixtures removed after temp_days", (acts, warns))
for why, p in kept_tests.items():
	ok(os.path.lexists(p), "test state kept: " + why, (acts, warns))
tempfile.tempdir = TMP

# ---- the project records its path ----
ENV = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_MASTER_DIR", "SESSION_MASTER_DIR")}
for _ in range(2):
	r = subprocess.run([sys.executable, "-I", tkit.kit_path("master", folder=KIT), "claim", "tester"], env=ENV, cwd=P, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=900)
rec = F._load(os.path.join(SR, "proj", m.P.OWNER_FILE))
ok(rec == {"path": os.path.realpath(P)}, "claim records the project folder in its default state folder", (rec, r.stdout))

# ---- unknown work folders ----
ok(not F.part_temp(CONF, False, REAL)[1], "no warning without unknown work folders")
put(os.path.join(WORK, "job-a", "f"), "1" * 1000)
put(os.path.join(WORK, "job-b", "f"))
put(m.PROCS, [dict(ALIVE, kind="agent", agent="job-b", owner="o", what="w", status=None, added="2020-01-01 00:00:00")])
warns = F.part_temp(CONF, False, REAL)[1]
ok(len(warns) == 1 and warns[0].startswith("1 folder(s)") and os.path.isdir(os.path.join(WORK, "job-a")), "unknown work folders: one warning, nothing deleted", warns)

# ---- logs ----
LOG = m.AFTER_LOG
DATA = [put(os.path.join(ST, n), "x" * 5000) for n in ("token-ledger.jsonl", "inbox.jsonl", "other.log", "session-stats.jsonl")]
PLOG = put(os.path.join(ST, "plugins", "demo", "plugin.log"), "p" * 5000)
SMALL = put(os.path.join(ST, "plugins", "demo", "spawn.log"), "small")
DLOG = put(os.path.join(tkit.kit_state(KIT), "dashboard-8999.log"), "d" * 5000)
put(LOG, "old line\n" * 500)
keep_bytes = {p: open(p, "rb").read() for p in DATA + [SMALL]}
snap = snapshot(T)
acts, warns = F.part_logs(CONF, True, REAL)
ok(snapshot(T) == snap and len(acts) == 3 and all(a.startswith("would rotate") for a in acts), "log dry run changes nothing and names three logs", (acts, warns))
acts, warns = F.part_logs(CONF, False, REAL)
ok(len(acts) == 3 and not warns, "three logs rotated", (acts, warns))
ok(gzip.open(LOG + ".1.gz").read() == b"old line\n" * 500, "the archive holds the old content")
ok("log rotated" in open(LOG).read() and os.path.getsize(LOG) < 200, "the log starts again with a note about the archive", open(LOG).read())
ok(all(open(p, "rb").read() == b for p, b in keep_bytes.items()), "data files, unknown .log files and small logs are untouched")
for i in range(4):
	put(LOG, ("round %d\n" % i) * 500)
	F.part_logs(CONF, False, REAL)
have = sorted(os.path.basename(p) for p in glob.glob(LOG + ".*"))
ok(have == ["after-demo.log.%d.gz" % n for n in (1, 2, 3)] and b"round 3" in gzip.open(LOG + ".1.gz").read() and b"round 1" in gzip.open(LOG + ".3.gz").read(),
   "log_keep generations stay, the newest is .1.gz", have)
with open(os.path.join(ST, "log-rotate.lock"), "a+b") as g:
	put(LOG, "z" * 5000)
	other = child("import sys, time; sys.path.insert(0, sys.argv[1]); import platform_compat as p\nf = open(sys.argv[2], 'a+b'); p.lock_ex(f); print('ready', flush=True); time.sleep(600)",
	              KIT, g.name, stdout=subprocess.PIPE)
	other.stdout.readline()
acts, warns = F.part_logs(CONF, False, REAL)
ok(not acts and len(warns) == 1 and os.path.getsize(LOG) == 5000, "a second run at the same time rotates nothing", (acts, warns))
other.kill()
other.wait()
for p in glob.glob(LOG + "*"):
	os.remove(p)

if not WIN:
	put(LOG, "first\n" * 500)
	os.chmod(LOG, 0o600)
	shift = F._shift

	def late(path, keep):
		"""Append a line after the copy and before the cut."""
		with open(path, "a") as f:
			f.write("last moment\n")
		shift(path, keep)
	F._shift = late
	F.part_logs(CONF, False, REAL)
	F._shift = shift
	ok(gzip.open(LOG + ".1.gz").read().endswith(b"first\nlast moment\n") and b"last moment" not in open(LOG, "rb").read(), "a line written between copy and cut reaches the archive")
	ok(stat.S_IMODE(os.stat(LOG + ".1.gz").st_mode) == 0o600, "the archive has the mode of the log")
	os.remove(LOG)
if LINKS:
	target = put(os.path.join(T, "outside", "big.log"), "o" * 5000)
	os.symlink(target, LOG)
	F.part_logs(CONF, False, REAL)
	ok(os.path.getsize(target) == 5000, "a log that is a symlink is not followed")
	os.remove(LOG)

# ---- stale records ----
LOOP = os.path.join(ST, "plugins", "task_progress", "task-loop.pid.json")
LOOPLEASE = os.path.join(os.path.dirname(LOOP), "task-loop.lease")
AWAKE = os.path.join(ST, "plugins", "keep_awake", "keep-awake.json")
HELPER = os.path.join(ST, "helper-llm.lock")
INDEX = os.path.join(ST, "rag-index-watch.json")
DASH = os.path.join(tkit.kit_state(KIT), "dashboard-8999.pid")
FLEASE = m.FILE_LOCKS + ".lease"


def lease(**who):
	"""Return an old lease record of the process WHO."""
	return dict(who, token="t", heartbeat=REAL - 3600, ttl=15, holder="x")


def records(who, pid):
	"""Write every kind of record for the process WHO / PID."""
	put(LOOP, dict(who, fence_token=1, started=1, beat=1, error=None, skip=None))
	put(LOOPLEASE, lease(**who))
	put(FLEASE, lease(**who))
	put(m.AFTER_WATCH_PID, who)
	put(m.CAFFEINE, {"pid": pid, "until": REAL + 60})
	put(AWAKE, {"pid": pid, "until": REAL + 60})
	put(INDEX, {"pid": pid, "every": 60})
	put(DASH, str(pid))
	put(HELPER, {"pid": pid, "ts": REAL, "max_age": 600, "token": "x"})


ALL = [LOOP, LOOPLEASE, FLEASE, m.AFTER_WATCH_PID, m.CAFFEINE, AWAKE, INDEX, DASH, HELPER]
names = lambda paths: [os.path.basename(p) for p in paths if os.path.exists(p)]
PROCS = [dict(DEAD, what="dead", owner="o"), dict(REUSED, what="reused", owner="o"), dict(ALIVE, what="alive", owner="o"),
         dict(DEAD, kind="agent", agent="lost", owner="o", what="w", status=None, added="2020-01-01 00:00:00"),
         dict(DEAD, kind="agent", agent="new", owner="o", what="w", status=None, added=time.strftime("%Y-%m-%d %H:%M:%S")),
         dict(DEAD, kind="agent", agent="hidden", owner="o", what="w", status=None, archived=True, added="2020-01-01 00:00:00")]
records(DEAD, gone.pid)
put(m.PROCS, PROCS)
snap = snapshot(T)
acts, warns = F.part_stale(CONF, True, NOW)
after = snapshot(T)
ok(after == snap, "stale dry run changes nothing", [k for k in snap if after.get(k) != snap[k]])
ok("would remove %d record(s)" % len(ALL) in acts[0] and "would mark 2" in acts[1], "stale dry run counts the records and the registry entries", (acts, warns))
acts, warns = F.part_stale(CONF, False, REAL)
ok(names([AWAKE, DASH]) == ["keep-awake.json", "dashboard-8999.pid"], "a young pid record without its own lock stays", acts)
ok(len(warns) == 1 and warns[0].startswith("1 agent(s) without a live owner for more than 24 h: lost;"), "one warning names the agent without an owner", warns)
acts, warns = F.part_stale(CONF, False, NOW)
ok(not names(ALL), "records of an ended process are removed", (names(ALL), acts, warns))
reg = json.load(open(m.PROCS))
ok([bool(e.get("ended")) for e in reg] == [True, True, False, False, False, False], "ended processes (also a reused pid) are marked, the live one and agents are not", reg)
ok(F.part_stale(CONF, False, NOW)[0] == [], "a second run has nothing to do")
view = m._submod("ledger").t_path()	# the test runner sets another place
edit, marker = put(view + ".hand-edit.bak", "an edit"), os.path.join(tkit.kit_state(KIT), "install.pending")
F.part_stale(CONF, True, NOW)
ok(os.path.exists(edit), "a dry run moves no side file")
put(marker, "upgrade")
F.part_stale(CONF, False, NOW)
ok(os.path.exists(edit), "no side file moves during an install")
os.remove(marker)
acts, warns = F.part_stale(CONF, False, NOW)
ok(not os.path.exists(edit) and [tkit.read(n) for n in tkit.kept(view)] == ["an edit"] and any("side file" in a for a in acts), "side files of an older kit move out of the project", acts)
records(REUSED, os.getpid())
put(HELPER, {"pid": gone.pid, "ts": REAL, "max_age": 600, "token": "x"})
F.part_stale(CONF, False, NOW)
ok(not names(ALL), "records with a reused pid are removed", names(ALL))
records(ALIVE, os.getpid())
put(LOOPLEASE, lease(**ALIVE))
cmds, PC.command_line_of = PC.command_line_of, lambda pid: "python caffeinate kit-keep-awake index-watch.py dashboard.py " + " ".join(PC.KEEPAWAKE_NAMES)
F.part_stale(CONF, False, NOW)
ok(len(names(ALL)) == len(ALL), "records of a live process stay", names(ALL))
PC.command_line_of = lambda pid: None
put(HELPER, {"pid": os.getpid(), "ts": REAL, "max_age": 600, "token": "x"})
F.part_stale(CONF, False, NOW)
ok(len(names(ALL)) == len(ALL), "records of a process that cannot be identified stay", names(ALL))
PC.command_line_of = cmds
for p in ALL:
	if os.path.exists(p):
		os.remove(p)
put(m.CAFFEINE, {"pid": gone.pid, "until": REAL})
with open(m.CAFFEINE + ".lock", "a+b") as g:
	pass
other = child("import sys, time; sys.path.insert(0, sys.argv[1]); import platform_compat as p\nf = open(sys.argv[2], 'a+b'); p.lock_ex(f); print('ready', flush=True); time.sleep(600)",
              KIT, m.CAFFEINE + ".lock", stdout=subprocess.PIPE)
other.stdout.readline()
F.part_stale(CONF, False, NOW)
ok(os.path.exists(m.CAFFEINE), "a pid record stays while its owners hold their lock")
put(m.PROCS, "{damaged")
acts, warns = F.part_stale(CONF, False, NOW)
ok(open(m.PROCS).read() == "{damaged", "a damaged registry is left as it is", (acts, warns))
os.remove(m.PROCS)
row = {"pid": 999999, "ppid": 1, "cmd": "python3 -I %s run" % tkit.kit_path("index-watch", folder=KIT), "start": "x", "age": 7200}
blind, m.proc_rows = m.proc_rows, lambda: [row, dict(row, pid=999998, age=10), dict(row, pid=999997, cmd=row["cmd"].replace("index-watch", "dashboard")), dict(row, pid=999996, cmd="python3 other.py")]
ok(F._ownerless_processes() == [999999], "a long-running kit script without parent and record is reported; young ones, dashboards and other programs are not", F._ownerless_processes())
put(INDEX, {"pid": 999999})
ok(F._ownerless_processes() == [], "a recorded kit process is not reported")
m.proc_rows = blind

print("ALL PASS" if not tkit.failures() else "%d FAILED" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
