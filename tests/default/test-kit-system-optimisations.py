#!/usr/bin/env python3
"""System optimisations (system_optimisations.py, platform_optimise.py) with fake system calls for macOS, Windows and Linux: apply, second
run does nothing, undo, error, time limit, disabled, forbidden folders refused. Only temporary folders are touched.
Usage: python3 test-kit-system-optimisations.py KIT_FOLDER"""
import atexit
import os
import shutil
import sys
import tempfile
import types
from unittest.mock import Mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

KIT = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
KIT = os.path.join(KIT, "session-master-kit") if os.path.isdir(os.path.join(KIT, "session-master-kit")) else KIT
sys.path.insert(0, KIT)
import kit_loader as KL

T = os.path.realpath(tempfile.mkdtemp(prefix="kitsysopt-"))
atexit.register(shutil.rmtree, T, ignore_errors=True)
PROJECT, STATE, WORK = (os.path.join(T, n) for n in ("project", "state", "agents"))
COPIES = os.path.join(STATE, "copies")
for d in (PROJECT, STATE, WORK, COPIES):
	os.makedirs(d)


class FakeBackend:
	"""Records the calls; SYSTEM picks which per-folder facilities exist."""

	def __init__(self, system):
		"""Remember SYSTEM and start with empty call and flag lists."""
		self.system, self.calls, self.flagged, self.fail = system, [], set(), False

	def backup_supported(self):
		"""Return True on darwin."""
		return self.system == "darwin"

	def index_supported(self):
		"""Return True on win32."""
		return self.system == "win32"

	def backup_excluded(self, p):
		"""Return True when P is flagged."""
		return p in self.flagged

	def backup_exclude(self, p):
		"""Record the call and flag P; raise OSError when FAIL is set."""
		self.calls.append(("tm+", p))
		if self.fail:
			raise OSError("tmutil addexclusion failed: denied")
		self.flagged.add(p)

	def backup_include(self, p):
		"""Record the call and unflag P."""
		self.calls.append(("tm-", p))
		self.flagged.discard(p)

	def index_excluded(self, p):
		"""Return True when P is flagged."""
		return p in self.flagged

	def index_exclude(self, p):
		"""Record the call and flag P."""
		self.calls.append(("ix+", p))
		self.flagged.add(p)

	def index_include(self, p):
		"""Record the call and unflag P."""
		self.calls.append(("ix-", p))
		self.flagged.discard(p)


def load(conf=None):
	"""Load a fresh system_optimisations module bound to a fake kit namespace."""
	m = types.SimpleNamespace(CONFIG={"system_optimisations": conf} if conf is not None else {}, STATE=STATE, PROJECT=PROJECT,
	                          KIT_DIR=KIT, _KL=KL, _work_root=lambda: WORK, master_blocks=lambda pid: None, session_pid=lambda: 1,
	                          PC=KL.load("smk_platform_compat", os.path.join(KIT, "platform_compat.py"), shared=True),
	                          _submod=lambda name: types.SimpleNamespace(copies_dir=lambda: COPIES))
	mod = KL.load("smk_sysopt_test", os.path.join(KIT, "system_optimisations.py"))
	mod.M = m
	return mod


def reset():
	"""Remove the state file and the tag files."""
	for p in (os.path.join(STATE, "system-optimisations.json"), os.path.join(WORK, "CACHEDIR.TAG"), os.path.join(COPIES, "CACHEDIR.TAG")):
		if os.path.exists(p):
			os.unlink(p)


def check(cond, text):
	"""Fail the run with TEXT when COND is false."""
	if not cond:
		sys.exit("FAIL " + text)
	print("ok  " + text)


for system, marker in (("darwin", "tm"), ("win32", "ix"), ("linux", None)):
	reset()
	S = load({"enabled": True})
	be = FakeBackend(system)
	ctx = S.Ctx(be, 1000.0, None)
	lines, changed = S.run_folder_items(ctx, S.targets())
	tags = [os.path.exists(os.path.join(d, "CACHEDIR.TAG")) for d in (WORK, COPIES)]
	check(all(tags) and changed >= 2, system + ": apply writes CACHEDIR.TAG in work and copies folders")
	check(open(os.path.join(WORK, "CACHEDIR.TAG")).read().startswith(S.TAG_SIGNATURE), system + ": tag has the standard signature")
	check(len(be.calls) == (2 if marker else 0), system + ": %d system call(s)" % len(be.calls))
	S._write(ctx.st)
	be.calls.clear()
	ctx2 = S.Ctx(be, 1100.0, None)
	lines, changed = S.run_folder_items(ctx2, S.targets())
	check(changed == 0 and not lines and not be.calls, system + ": second run does nothing")
	ctx3 = S.Ctx(be, 1000.0 + 90000, None)
	lines, changed = S.run_folder_items(ctx3, S.targets())
	check(changed == 0 and not lines, system + ": a recheck after a day finds everything in place")
	ulines = S.undo(ctx3)
	check(not any(os.path.exists(os.path.join(d, "CACHEDIR.TAG")) for d in (WORK, COPIES)), system + ": undo removes the tags")
	check(not be.flagged, system + ": undo takes back the system marks")
	check(not S.undo(ctx3), system + ": second undo has nothing to do")

# a foreign CACHEDIR.TAG stays, an own-looking edit is not deleted by undo
reset()
S = load({"enabled": True})
open(os.path.join(WORK, "CACHEDIR.TAG"), "w").write("mine\n")
ctx = S.Ctx(FakeBackend("linux"), 1.0, None)
lines, changed = S.run_folder_items(ctx, [WORK])
check("left alone" in "".join(lines) and open(os.path.join(WORK, "CACHEDIR.TAG")).read() == "mine\n", "a foreign tag file is left alone")
os.unlink(os.path.join(WORK, "CACHEDIR.TAG"))

# error becomes one line, no raise
reset()
be = FakeBackend("darwin")
be.fail = True
ctx = S.Ctx(be, 1.0, None)
lines, changed = S.run_folder_items(ctx, [WORK])
check(any("tm" in l or "time-machine" in l for l in lines) and "denied" in "".join(lines), "a failing system call gives one line, no exception")

# time limit
reset()
ctx = S.Ctx(FakeBackend("darwin"), 1.0, -1.0)
lines, changed = S.run_folder_items(ctx, [WORK])
check(changed == 0 and "time limit" in "".join(lines), "time limit stops the run")

# disabled item
reset()
S = load({"enabled": True, "disabled": ["cache-tag"]})
ctx = S.Ctx(FakeBackend("linux"), 1.0, None)
S.run_folder_items(ctx, [WORK])
check(not os.path.exists(os.path.join(WORK, "CACHEDIR.TAG")), "a switched-off item does nothing")

# forbidden folders
S = load({"enabled": True})
for path, label in ((PROJECT, "project"), (STATE, "state folder"), (os.path.expanduser("~"), "home folder"), (T, "parent of all")):
	check(S.refuse_reason(path, [WORK, COPIES]) is not None, "refused: " + label)
open(os.path.join(WORK, "ledger.jsonl"), "w").write("{}\n")
check(S.refuse_reason(WORK, [WORK]) is not None, "refused: folder holding a ledger file")
os.unlink(os.path.join(WORK, "ledger.jsonl"))
os.symlink(PROJECT, os.path.join(WORK, "link"))
check(S.refuse_reason(os.path.join(WORK, "link"), [WORK]) == "a link", "refused: a link")
os.unlink(os.path.join(WORK, "link"))

# switch: off without answer; config wins over the setup answer
reset()
S = load()
check(S.session_line() is None and not os.path.exists(os.path.join(WORK, "CACHEDIR.TAG")), "off without any answer: nothing happens")
S.record_choice(STATE, True)
check(S.is_enabled(), "the answer of setup switches it on")
S = load({"enabled": False})
check(not S.is_enabled(), "config enabled=false wins over the answer")

# session line: one line when something changed, none the next time
reset()
S = load({"enabled": True})
os.unlink(os.path.join(STATE, "system-optimisations.json")) if os.path.exists(os.path.join(STATE, "system-optimisations.json")) else None
line = S.session_line(1000.0, FakeBackend("linux"))
check(line and "\n" not in line and "cache-tag set" in line, "session line reports the change in one line")
check(S.session_line(1100.0, FakeBackend("linux")) is None, "session line is silent when nothing changed")

# the command-based item is left to the background child, which then does it
reset()
S = load({"enabled": True})
be = FakeBackend("darwin")
ctx = S.Ctx(be, 1000.0, None)
S.run_folder_items(ctx, S.targets(), quick=True)
check(not be.calls and ctx.deferred == 2, "quick pass runs no external command and counts the deferred ones")
S._write(ctx.st)
ctx = S.Ctx(be, 1001.0, None)
S.run_folder_items(ctx, S.targets())
check(len(be.calls) == 2, "the background pass sets the exclusions")

# disk warning
reset()
S = load({"enabled": True, "disk_warn_pct": 100.0})
ctx = S.Ctx(FakeBackend("linux"), 5.0, None)
w = S.disk_warnings(ctx, scan=True)
check(w and "free" in w[0], "disk warning when under the limit: " + (w[0][:60] if w else ""))
check(not S.disk_warnings(S.Ctx(FakeBackend("linux"), 6.0, None)), "the same warning is not repeated at once")
S = load({"enabled": True, "disk_warn_pct": 0.0, "disk_warn_gb": 0.0})
check(not S.disk_warnings(S.Ctx(FakeBackend("linux"), 5.0, None)), "no warning above the limits")

# list text
out = []
S = load({"enabled": True})
S.cli(["--list"], out.append, FakeBackend("darwin"))
check(any("Defender" in l for l in out) and any(l.startswith("time-machine") for l in out), "--list names every item and the owner-only exclusions")
# command line modes: dry run, apply, undo, background, bad flags
reset()
S = load({"enabled": False})
out, err = [], []
check(S.cli(["--bogus"], out.append, FakeBackend("linux")) == 2 and S.cli(["--list", "--apply"], out.append, FakeBackend("linux")) == 2, "bad flags give exit 2")
be = FakeBackend("darwin")
out = []
check(S.cli(["--dry-run"], out.append, be) == 0 and not be.calls and out[-1] == "dry run: nothing changed", "--dry-run changes nothing")
check(any(l.startswith("would ") for l in out), "--dry-run lists what would be done")
out = []
check(S.cli(["--apply"], out.append, be) == 0 and len(be.calls) == 2 and be.flagged, "--apply works with the switch off")
out = []
check(S.cli(["--apply"], out.append, be) == 0 and out == ["nothing to do"] or "fast copies" in "".join(out), "a second --apply finds it done")
out = []
check(S.cli(["--undo"], out.append, be) == 0 and not be.flagged and any("undone" in l for l in out), "--undo takes the marks back")
out = []
S.cli(["--undo"], out.append, be)
check(out == ["nothing to undo"], "--undo twice: nothing to undo")
check(S.cli(["--background"], out.append, be) == 0, "--background with the switch off does nothing")
S = load({"enabled": True})
out = []
check(S.cli(["--background"], out.append, FakeBackend("linux")) == 0 and S._read().get("pending") is not None, "--background stores its result as pending")
check(S._read().get("child") is None, "--background clears the child marker")

# undo --dry-run and an undo that fails
reset()
S = load({"enabled": True})
be = FakeBackend("darwin")
ctx = S.Ctx(be, 1000.0, None)
S.run_folder_items(ctx, S.targets())
S._write(ctx.st)
ctx = S.Ctx(be, 1001.0, None)
check(any(l.startswith("would undo") for l in S.undo(ctx, dry=True)), "undo --dry-run only lists")
be.backup_include = lambda p: (_ for _ in ()).throw(OSError("busy"))
ul = S.undo(ctx)
check(any("failed: busy" in l for l in ul), "a failing undo is one line and the entry stays")

# version, fast copies line, directory size
check(S._version() and isinstance(S._version(), str), "_version reads the VERSION file or answers ?")
S.M.KIT_DIR = os.path.join(T, "nokit")
check(S._version() == "?", "_version without a file answers ?")
S.M.KIT_DIR = KIT
S.M._submod = lambda name: types.SimpleNamespace(fast_copies=lambda: {"state": "on", "reason": "why"})
check(S.fast_copies_line() == "fast copies: on (why)", "fast copies line with a reason")
S.M._submod = lambda name: types.SimpleNamespace()
check("not present" in S.fast_copies_line(), "fast copies line without the probe")
S.M._submod = lambda name: (_ for _ in ()).throw(RuntimeError("boom"))
check(S.fast_copies_line() == "fast copies: unknown (boom)", "fast copies line on an error")
S.M._submod = lambda name: types.SimpleNamespace(copies_dir=lambda: COPIES)
open(os.path.join(WORK, "blob"), "wb").write(b"x" * 1000)
check(S._dir_size(WORK) >= 1000 and S._dir_size(os.path.join(T, "missing")) == 0, "_dir_size counts bytes and survives a missing folder")

# sweep
class FakeSweep:
	"""Stand-in for work_sweep."""
	def __init__(self):
		"""Start with an empty list of sweep times."""
		self.ran = []

	def settings(self):
		"""Enable hourly sweeps for this test."""
		return {"enabled": True, "interval_hours": 1}

	def _state_path(self):
		"""Return the sweep state file in the temporary project."""
		return os.path.join(STATE, "sweep.json")

	def loop_step(self, now):
		"""Record the simulated sweep time and return its result."""
		self.ran.append(now)
		return "sweep ran"
sw = FakeSweep()
S.M._submod = lambda name: sw if name == "work_sweep" else types.SimpleNamespace(copies_dir=lambda: COPIES)
S.M._read_state_json = lambda path, kind: {"last": 0}
ctx = S.Ctx(FakeBackend("linux"), 100000.0, None)
check(S._sweep_due(ctx) and S.run_sweep(ctx) == "sweep ran", "a due sweep runs")
S.M._read_state_json = lambda path, kind: {"last": 100000.0}
check(not S._sweep_due(ctx) and S.run_sweep(ctx) is None, "a sweep that ran lately does not run")
S.M._read_state_json = lambda path, kind: {"last": 0}
S.M.master_blocks = lambda pid: "other master"
check(S.run_sweep(ctx) is None, "no sweep when another master holds the lock")
S.M._submod = lambda name: (_ for _ in ()).throw(RuntimeError("x"))
check(not S._sweep_due(ctx), "a failing sweep probe means not due")
S.M._submod = lambda name: types.SimpleNamespace(copies_dir=lambda: COPIES)
check(S.targets() and all(os.path.isdir(t) for t in S.targets()), "targets are existing folders")

# refuse_reason: volume root, outside the kit folders, folder holding protected files
check(S.refuse_reason(os.path.abspath(os.sep), [WORK]) is not None, "refused: a volume root")
check(S.refuse_reason(os.path.join(T, "elsewhere"), [WORK]) is not None, "refused: not a kit folder")

# the spawn of the background child is faked
spawned = []
real_spawn = S.M.PC.spawn_detached
S.M.PC.spawn_detached = lambda argv, log: spawned.append(argv)
try:
	S._spawn_child()
	check(spawned and spawned[0][-2:] == ["optimize", "--background"], "the child is started with `optimize --background`")
	S.M.PC.spawn_detached = Mock(side_effect=OSError("no"))
	S._spawn_child()
	check(S.M.PC.spawn_detached.call_count == 1, "a failing spawn is attempted once and ignored")
finally:
	S.M.PC.spawn_detached = real_spawn

# session_line with deferred work spawns once; a stale child marker is dropped
reset()
S = load({"enabled": True})
spawned = []
S.M.PC.spawn_detached = lambda argv, log: spawned.append(argv)
try:
	S.session_line(1000.0, None)
	S.session_line(1100.0, None)
	check(len(spawned) <= 1, "the child starts at most once while its marker is fresh")
	st = S._read()
	st["child"] = 1.0
	S._write(st)
	S.session_line(1.0 + 4000, FakeBackend("linux"))
	check("child" not in S._read() or S._read()["child"] != 1.0, "a stale child marker is dropped")
finally:
	S.M.PC.spawn_detached = real_spawn
S.M.PC.spawn_detached = real_spawn

# an error inside the session line is one line
S = load({"enabled": True})
S.targets = lambda: (_ for _ in ()).throw(RuntimeError("bad"))
check("skipped (bad)" in (S.session_line(1.0, FakeBackend("linux")) or ""), "session line: an error is one line")

print("PASS")
