#!/usr/bin/env python3
"""File parts of the automatic maintenance (maintenance_files.py): log rotation with and without an open writer, removal of old temp and
state folders with every reason to keep one, stale leases, locks and pid records, registry marks, time limit, dry run. Temp folder, home
folder, state and project are all made here; nothing outside them is touched.
Run via integration/run.py --only live-maintenance-files"""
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

SRC = sys.argv[1]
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
fails = 0


def ok(cond, what, extra=""):
	"""Print a PASS or FAIL line for COND."""
	global fails
	print(("PASS " if cond else "FAIL ") + what + ("" if cond else "\n" + str(extra)))
	fails += 0 if cond else 1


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
# ---- temp: many folders, time limit ----
many = os.path.join(T, "many")
for i in range(3000):
	d = os.path.join(many, OWN + "%08d" % i)
	os.makedirs(d)
	for n in ("a", "b.lock", "c"):
		open(os.path.join(d, n), "w").close()
tempfile.tempdir = many
F.PART_SECONDS = 0
acts, warns = F.part_temp(CONF, False, NOW)
ok(len(os.listdir(many)) == 3000 and any("time limit" in w for w in warns), "temp: the time limit stops the part", (acts, warns))
for seconds in (0.3, 1, 3, 10, 30, 100):	# a busy machine can use up a short limit before the first folder
	F.PART_SECONDS = seconds
	acts, warns = F.part_temp(CONF, False, NOW)
	left = len(os.listdir(many))
	if left < 3000:
		break
ok(left < 3000 and (left == 0 or "%d folder(s) left for the next run" % left in acts[0]), "temp: the rest is left for the next run and counted", (left, acts, warns))
F.PART_SECONDS = 300.0
for i in range(3000):
	os.makedirs(os.path.join(many, OWN + "%08d" % i, "d"), exist_ok=True)
t0 = time.time()
F.part_temp(CONF, False, NOW)
took = time.time() - t0
ok(not os.listdir(many) and took < (120 if WIN else 30), "temp: 3000 folders are removed in one run (%.1f s)" % took, took)
F.PART_SECONDS = 30.0
tempfile.tempdir = TMP
LOG = m.AFTER_LOG
WRITER = """import sys, time
f = open(sys.argv[1], "ab", buffering=0)
n = 0
end = time.time() + float(sys.argv[2])
while time.time() < end:
	for _ in range(int(sys.argv[3])):
		f.write(b"line %06d\\n" % n)
		n += 1
	time.sleep(float(sys.argv[4]))
open(sys.argv[1] + "-end", "w").close()
time.sleep(1)
"""
F.SETTLE_S = 0.5
w = child(WRITER, LOG, "7", "200", "1.1")
deadline = time.time() + 30
rounds = 0
while w.poll() is None and time.time() < deadline:
	time.sleep(0.3)
	n = len(F.part_logs(dict(CONF, log_keep=50), False, REAL)[0])
	rounds += 0 if os.path.exists(LOG + "-end") else n	# the writer marks its end before it closes the file: later rotations say nothing about an open file
w.wait()
F.part_logs(dict(CONF, log_keep=50), False, REAL)
text = b"".join(gzip.open(p).read() for p in sorted(glob.glob(LOG + ".*.gz"), key=lambda p: -int(p.split(".")[-2]))) + open(LOG, "rb").read()
nums = [int(n) for n in re.findall(rb"line (\d{6})\n", text)]
ok(len(nums) >= 400 and nums == list(range(len(nums))) and b"\0" not in text, "an open writer loses no line and no order over %d rotation(s)" % rounds, (len(nums), nums[:5]))
ok(rounds == 0 if WIN else rounds >= 2, "open writer: rotated in place on POSIX, left alone on Windows", rounds)
for p in glob.glob(LOG + "*"):
	os.remove(p)
F.BUSY_S = 1.0
w = child(WRITER, LOG, "6", "50", "0.05")
time.sleep(1.5)
acts, warns = F.part_logs(CONF, False, REAL)
w.kill()
w.wait()
nums = [int(n) for n in re.findall(rb"line (\d{6})\n", open(LOG, "rb").read())]
ok(not acts and any("in use" in x for x in warns) and nums == list(range(len(nums))) and not glob.glob(LOG + ".*"), "a log that is written all the time stays whole, with a warning", (acts, warns))
F.BUSY_S = 5.0
F.SETTLE_S = 0.05

sys.exit(1 if fails else 0)
