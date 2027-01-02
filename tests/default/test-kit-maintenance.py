#!/usr/bin/env python3
"""Periodic maintenance (maintenance.py): settings, the task-loop step (interval, new fence, off switches, repeated warnings, a failing
part), the `maintenance` command with --dry-run and --part, and the parts hooks, archive and health. Everything runs in a temporary
project; nothing outside it is touched.
Usage: python3 test-kit-maintenance.py KIT_FOLDER"""
import atexit
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fixture_cli

SRC = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = os.path.realpath(tempfile.mkdtemp(prefix="kitmaint-"))
atexit.register(shutil.rmtree, T, ignore_errors=True)
P = os.path.join(T, "proj")
shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
ST, HOME, TR, ROOT = (os.path.join(T, n) for n in ("state", "home", "transcripts", "agents"))
KIT = os.path.join(P, "session-master-kit")
D = os.path.join(P, "docs")
for d in (os.path.join(P, ".claude"), D, ST, HOME, TR, ROOT):
	os.makedirs(d, exist_ok=True)
CONF = os.path.join(P, ".claude", "session-master-config.json")
SETTINGS = os.path.join(P, ".claude", "settings.json")
LEDGER = os.path.join(D, "ledger.jsonl")
FILE_PARTS = tkit.kit_path("maintenance_files", folder=KIT)
SID = "11111111-2222-3333-4444-555555555555"
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "SESSION_MASTER", "CODE_SEARCH"))}
ENV.update(HOME=HOME, USERPROFILE=HOME, CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=ST, SESSION_MASTER_DIR=ST, CLAUDE_TRANSCRIPTS_DIR=TR,
           CLAUDE_SESSION_PID=str(os.getppid()), SESSION_MASTER_PROVIDER="claude", SESSION_MASTER_SESSION_ID=SID,
           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_TEST_LOAD="1", MASTER_NO_BUILD_CHECK="1", AFTER_DEMO_BUSY="[]",
           MASTER_QUESTIONS_FILE=os.path.join(D, "q.md"), MASTER_TASKS_FILE=os.path.join(D, "t.md"), MASTER_LEDGER_FILE=LEDGER,
           SESSION_MASTER_KIT_LEDGER_OK="1", SESSION_MASTER_NO_TASK_LOOP="1", PYTHONIOENCODING="utf-8")
M = tkit.kit_path("master", folder=KIT)
NOW = time.time()
DAY = 86400


ok = tkit.ok


def run(*args, py=None, data=None):
	"""Run master.py with ARGS (or the python snippet PY with the kit importable as m); return (exit code, stdout + stderr)."""
	cmd = [sys.executable, "-I", M] + list(args)
	if py:
		cmd = [sys.executable, "-I", "-c", "import sys; sys.path.insert(0, %r); import master as m\n%s" % (KIT, py)]
	r = fixture_cli.run(cmd, input=data, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ENV, cwd=P, timeout=900)
	return r.returncode, r.stdout.decode("utf-8", "replace").strip()


def config(**block):
	"""Write the project config with the maintenance BLOCK (the disk limit is off unless given)."""
	block.setdefault("disk_min_gb", 0)
	with open(CONF, "w") as f:
		json.dump({"tooling": {"agent_cache_dir": ROOT}, "maintenance": block}, f)


def only(*names):
	"""Return a `parts` block with just the parts NAMES switched on."""
	return {p: p in names for p in ("hooks", "agents", "archive", "logs", "temp", "stale", "health")}


def step(now, before=""):
	"""One loop step at the time NOW after the snippet BEFORE; return its printed result."""
	return run(py="%s\nprint(m._submod('maintenance').loop_step(now=%r))" % (before, now))[1]


def stand_in(body):
	"""Write a maintenance_files.py whose three parts run the statements BODY (NAME = part name)."""
	with open(FILE_PARTS, "w") as f:
		f.write("".join("def part_%s(conf, dry, now):\n\tNAME = %r\n\t%s\n\n" % (n, n, body) for n in ("logs", "temp", "stale")))


def snapshot():
	"""Return {path: (mtime, sha1)} of every file of the project and the state folder, without the cache of compiled code."""
	out = {}
	for root in (P, ST):
		for dp, _, fn in os.walk(root):
			if os.path.basename(dp) == "pycache":
				continue
			for n in fn:
				p = os.path.join(dp, n)
				with open(p, "rb") as f:
					out[p] = (os.stat(p).st_mtime_ns, hashlib.sha1(f.read()).hexdigest())
	return out


def stamp(days):
	"""Return the local timestamp of DAYS days ago."""
	return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(NOW - days * DAY))


def write_jsonl(path, rows):
	"""Write ROWS as JSON lines to PATH."""
	with open(path, "w", encoding="utf-8") as f:
		f.write("".join(json.dumps(r) + "\n" for r in rows))


# ---- compression: outside macOS a dictionary stands for the attributes of the file
COMPRESSION = """
import contextlib, json, os, pathlib, struct, types
from smk.base import decmpfs as D, platform_compat as PC
from smk.cli import compression
kept, D.PIECE, path, text = {}, 512, pathlib.Path(%r, "a.log").resolve(), (b"a line of an ended job\\n" * 9000)[:3 * D.BLOCK]	# whole blocks: an append makes a new one
def store(fd, name, value, at=0):
	if not at and name in kept: raise FileExistsError
	kept[name] = kept.get(name, b"")[:at] + value
	os.utime(fd)
def finish(fd, times): os.utime(fd, ns=struct.unpack("<qq32x", times))
mac = dict(store=store, read=lambda fd, name, at=0, length=4096: kept[name][at:at + length] if name in kept else None, remove=lambda fd, name: kept.pop(name, 0), sync=os.fsync,
           times=lambda fd: struct.pack("<qq32x", os.fstat(fd).st_atime_ns, os.fstat(fd).st_mtime_ns), finish=finish)
mac, PC.mac_files = vars(PC.mac_files()) if PC.platform_name() == "darwin" else mac, lambda: types.SimpleNamespace(**mac)
def attempt(shared=False, free=lambda: True, tick=lambda: None, sync=None):
	path.write_bytes(text)
	os.utime(path, (10**9, 10**9))
	turn, calls = compression.Round(), PC.mac_files()
	turn.tick, turn.mac, calls.sync, calls.may_share = tick, calls, sync or calls.sync, lambda fd: shared
	return turn.file(os.open(path.parent, os.O_RDONLY), path.name, path.stat(), free)
def holds(now=text):
	return path.read_bytes() == now and not kept and (path.stat().st_mtime == 10**9) == (now is text)
def late(calls, at, mode):	# another program appends (ab) or writes over the start (r+b) at the call number AT
	calls.append(1)
	return len(calls) != at or path.open(mode).write(b"late")
print("shared", attempt(shared=True) == "shares_space" and holds())
print("written", attempt() == "compressed" and holds() and all(attempt(**{n: lambda *_, c=[]: late(c, at, mode)}) == "in_use"
      and holds(text + b"late" if mode == "ab" else b"late" + text[4:]) for n, at, mode in (("tick", 2, "ab"), ("free", 2, "ab"), ("sync", 1, "ab"), ("sync", 1, "r+b"), ("free", 3, "ab"))))
def left(call="read"):
	with path.open("r+b") as f: return [mac[call](f.fileno(), n) for n in (D.FORK, D.HEAD)]
def stopped(name):	# nothing runs after the call NAME; what is left then stays, and the next round leaves the file alone
	good, dead = dict(mac), []
	def call(n, *a):
		if dead or n == name and (good[n](*a) or True): raise dead.append(1) or KeyboardInterrupt
		return good[n](*a)
	mac.update({n: lambda *a, n=n: call(n, *a) for n in good})
	with contextlib.suppress(KeyboardInterrupt): attempt()
	whole, was = mac.update(good) or dead and path.read_bytes() == text, path.write_bytes(text) and left()
	return whole and (attempt() == "in_use") == any(was) and (not any(was) or left() == was) and path.read_bytes() == text and path.write_bytes(text) and left("remove")
with contextlib.suppress(OSError): attempt(sync=lambda fd: mac["store"](fd, D.FORK, b"theirs", 1))	# another program writes into the fork: it stays
print("stopped", left()[0][1:7] == b"theirs" and left("remove") and all([stopped(n) for n in ("store", "sync", "read", "finish")])
      and not mac["store"](os.open(path, os.O_RDWR), D.FORK, b"\\0") and (attempt(), left()) == ("in_use", [b"\\0", None]))	# a fork from before, which could be the beginning of ours
top, enter, seen, procs, D.try_out = str(path.parent / "p/.smk"), compression._enter, [], path.parent / "procs", lambda mac: None
class Turn(compression.Round): tick = wait = mac = lambda self: None; folder = lambda self, top, job, agents, known: seen.append(job) or known.update(agents={})
compression.running.PROCS, compression._enter = str(procs), lambda f: enter(f) or f == "state" and os.symlink(path, "compression.jsonl")	# a link at the last moment
for done, place in os.makedirs(top + "/agents/j") or pathlib.Path(top, ".gitignore").write_text("*\\n") and (("false", top), (True, top + "2"), (True, top)):
	with contextlib.suppress(OSError): procs.write_text(json.dumps([dict(agent="j", work_dir=place + "/agents/j", done=done)])) and Turn().project(top) or seen.append("left out")
print("ended", seen == ["left out", "left out", "j"] and os.path.islink(top + "/state/compression.jsonl") and path.read_bytes() == text)
"""
if os.name == "posix":
	said = run(py=COMPRESSION % tempfile.mkdtemp(dir=T))[1]
	for word, what in (("shared", "leaves a file alone that shares its space"), ("written", "keeps what is written during the work"), ("stopped", "loses nothing when it is stopped"), ("ended", "takes only the recorded folder of an ended job and writes over no link")):
		ok(word + " True" in said, "compression " + what + ": " + said[-300:])


# ---- settings
config(interval_hours=-1, archive_days="x", log_keep=2, parts={"temp": False, "logs": "no"}, temp_days=True)
rc, out = run(py="import json; print(json.dumps(m._submod('maintenance').settings()))")
got = json.loads(out)
ok(got["interval_hours"] == 24 and got["archive_days"] == 30 and got["temp_days"] == 2 and got["log_keep"] == 2 and got["log_max_mb"] == 5
   and got["parts"]["temp"] is False and got["parts"]["logs"] is True and got["enabled"] is True, "settings: defaults, invalid values fall back", out)

# ---- core: the three file parts, missing and as stand-ins
rc, out = run("maintenance", "--dry-run", "--part", "agents,archive")
ok(rc == 0 and "failed" not in out and not os.path.exists(os.path.join(ST, "master.json.flock")), "a preview creates no master guard", out)
rc, out = run("claim", "boss")
ok(rc == 0 and "MASTER = boss" in out, "claim", out)
if os.path.exists(FILE_PARTS):
	os.remove(FILE_PARTS)
config(parts=only("logs", "temp", "stale"))
rc, out = run("maintenance")
ok(rc == 0 and out == "", "a missing maintenance_files.py is skipped silently", out)

stand_in("return [NAME + ' done'], []")
ok(step(NOW) == "maintenance: logs done; temp done; stale done", "first loop round runs, fixed order", step(NOW))
ok(step(NOW + 3600) == "None", "not again within the interval")
ok("logs done" in step(NOW + 25 * 3600), "again after the interval")
ok(step(NOW + 26 * 3600) == "None", "the interval starts again")
run("claim", "boss")
ok("logs done" in step(NOW + 27 * 3600), "a new fence runs at once")
ok(step(NOW + 27 * 3600 + 60) == "None", "only once per fence")

config(parts=only("temp"))
ok(step(NOW + 60 * 3600) == "maintenance: temp done", "off switch per part")
config(enabled=False)
ok(step(NOW + 100 * 3600) == "None", "enabled: false switches the loop step off")
rc, out = run("maintenance", "--part", "stale")
ok(rc == 0 and "stale done" in out and "temp" not in out, "the command runs a chosen part also when switched off", out)

config(parts=only("logs", "temp", "stale"))
stand_in("assert NAME != 'temp', 'broken'\n\treturn [NAME + ' done'], []")
out = step(NOW + 200 * 3600)
ok("logs done; stale done" in out and "WARNING: part temp failed: broken" in out, "a failing part is one warning, the others run", out)

stand_in("return [], ['%s: %d files in /x/7' % (NAME, now)] if NAME == 'logs' else []")
T0 = NOW + 300 * 3600
ok("WARNING: logs" in step(T0), "a new warning is returned")
ok(step(T0 + 2 * DAY) == "None", "the same warning with another number is not repeated")
ok(step(T0 + 6 * DAY) == "None", "not within 7 days")
ok("WARNING: logs" in step(T0 + 8 * DAY), "repeated after 7 days")
stand_in("return [], ['%s: 1 files in /x/8' % NAME] if NAME == 'logs' else []")
ok("/x/8" in step(T0 + 10 * DAY), "a warning about another path is new")

rc, out = run("maintenance", "--part", "bogus")
ok(rc == 2 and "usage" in out, "unknown part: usage", out)
rc, out = run("maintenance", "--bogus")
ok(rc == 2, "unknown option: usage", out)

# ---- archive
write_jsonl(os.path.join(ST, "master-inbox.jsonl"), [{"ts": stamp(60), "from": "a", "text": "old"}, {"ts": stamp(1), "from": "a", "text": "new"}])
with open(os.path.join(ST, "master-inbox.cursor"), "w") as f:
	f.write("1")
write_jsonl(os.path.join(ST, "session-stats.jsonl"), [{"provider": "claude", "start": stamp(60), "requests": 1}, {"provider": "claude", "start": stamp(1), "requests": 1}])
os.makedirs(os.path.join(ROOT, "kept"))
procs = [{"kind": "agent", "agent": n, "pid": None, "ended": stamp(60), "done": stamp(60), "added": stamp(61)} for n in ("gone", "kept")]
with open(os.path.join(ST, "procs.json"), "w") as f:
	json.dump(procs, f)
lf.append(LEDGER, {"kind": "t", "id": 1, "event": "add", "ts": stamp(61), "title": "x", "text": "x"}, {"kind": "t", "id": 1, "event": "done", "ts": stamp(60)})
ledger = open(LEDGER, "rb").read()
config()
os.remove(FILE_PARTS)
conn = sqlite3.connect(os.path.join(ST, "good.db"))
conn.execute("PRAGMA journal_mode=WAL")
conn.execute("CREATE TABLE t(a)")
conn.commit()
conn.close()
before = snapshot()
rc, out = run("maintenance", "--dry-run")
ok(rc == 0 and "would archive 1 statistics row(s)" in out and "would archive 1 registry" in out and "inbox" not in out, "dry run says what would be archived", out)
after = snapshot()
ok(after == before, "dry run changes no byte", sorted(p for p in before.keys() | after.keys() if before.get(p) != after.get(p)))
pending = os.path.join(ST, "master-inbox.jsonl.pending")
with open(pending, "w") as f:
	f.write("{}")
before = snapshot()
rc, out = run("maintenance", "--dry-run", "--part", "archive")
ok("Inbox archive recovery is pending" in out and snapshot() == before, "a preview leaves inbox recovery pending", out)
os.remove(pending)

hold = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
atexit.register(hold.kill)
lock_path = os.path.join(ST, "master.json")
own_lock = open(lock_path).read()
rc, out = run(py="lk = m.read_lock(); lk.update(pid=%d, lstart=m.proc_start_time(%d)); m.write_lock(lk); print(lk['fence_token'])" % (hold.pid, hold.pid))
FENCE = int(out)
rc, out = run("maintenance", "--dry-run")
ok(rc == 0 and "would archive" in out, "another session may do a dry run", out)
rc, out = run("maintenance")
ok(rc == 1 and "BLOCKED (master lock)" in out and "boss" in out, "another session may not do a real run", out)
config(parts=only("archive"))
LOOP = ("import json, os\nd = os.path.join(m.STATE, 'plugins', 'task_progress'); os.makedirs(d, exist_ok=True)\n"
        "json.dump({'pid': os.getpid(), 'lstart': m.proc_start_time(os.getpid()), 'fence_token': %d}, open(os.path.join(d, 'task-loop.pid.json'), 'w'))")
T1 = NOW + 1000 * DAY
out = step(T1)
ok("part archive failed: BLOCKED" in out and "statistics" not in out, "a process that is not the task loop cannot archive", out)
out = step(T1 + 2 * DAY, LOOP % (FENCE - 1))
ok("archived" not in out, "a task loop of an older fence cannot archive", out)
out = step(T1 + 20 * DAY, LOOP % FENCE)
ok("archived 1 statistics row(s)" in out and "archived 1 registry entries" in out and "inbox" not in out, "the task loop of the live master archives", out)
ok("1 closed ledger item(s)" in out and "archive-state --older-than 30 --only ledger,files" in out, "due ledger items are named", out)
ok(b"".join(l for l in open(LEDGER, "rb").read().splitlines(True) if b'"op":"fact"' not in l) == ledger, "the ledger is not changed, recorded facts aside")
ok([e["agent"] for e in json.load(open(os.path.join(ST, "procs.json")))] == ["kept"], "the entry of an agent whose folder exists stays")
with open(os.path.join(ST, "master-inbox.cursor"), "w") as f:
	f.write("2")
out = step(T1 + 22 * DAY, LOOP % FENCE)
ok(out == "maintenance: archived 1 inbox post(s)", "the inbox is archived when nothing is unread", out)
ok(len(open(os.path.join(ST, "master-inbox.jsonl")).read().splitlines()) == 1, "the newer post stays")
hold.kill()
hold.wait()
out = step(T1 + 24 * DAY, LOOP % FENCE)
ok("archived" not in out, "a dead master: nothing is archived", out)
with open(lock_path, "w") as f:
	f.write(own_lock)

# ---- hooks: heartbeat files
BEATS = os.path.join(ST, "hook-beats")
BEAT = os.path.join(BEATS, SID)
PROMPT = json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": SID, "prompt": "hi"}).encode()
POST = json.dumps({"hook_event_name": "PostToolUse", "session_id": SID, "tool_name": "Bash", "tool_input": {}, "tool_response": "x"}).encode()
run("prompt-hook", data=PROMPT)
ok(os.path.isfile(BEAT), "prompt-hook leaves a heartbeat")
os.utime(BEAT, (NOW - 30, NOW - 30))
first = os.path.getmtime(BEAT)
rc, out = run(py="import time; time.time = lambda: %r; m._hook_beat(%r)" % (first + 30, SID))
ok(rc == 0, "heartbeat check ran", out)
ok(os.path.getmtime(BEAT) == first, "a heartbeat younger than a minute is not written again")
os.utime(BEAT, (NOW - 300, NOW - 300))
run("post-hook", data=POST)
ok(os.path.getmtime(BEAT) > NOW - 10, "post-hook refreshes an older heartbeat")
run("post-hook", data=POST.replace(SID.encode(), b"../../evil"))
ok(sorted(os.listdir(BEATS)) == sorted([SID, "______evil"]) and not os.path.exists(os.path.join(T, "evil")), "a session id cannot leave the folder", os.listdir(BEATS))


# ---- hooks: silence
def hook_settings(matcher="Bash"):
	"""Write project settings with the kit's prompt and post hook; they count as old (changed an hour ago)."""
	group = {"hooks": [{"type": "command", "command": "python3 -I \"$CLAUDE_PROJECT_DIR/session-master-kit/master.py\" post-hook"}], "matcher": matcher}
	prompt = {"hooks": [{"type": "command", "command": "python3 -I session-master-kit/master.py prompt-hook"}]}
	with open(SETTINGS, "w") as f:
		json.dump({"hooks": {"PostToolUse": [group], "UserPromptSubmit": [prompt]}}, f)
	os.utime(SETTINGS, (NOW - 3600, NOW - 3600))


def transcript(start, calls, gap=90, tool="Bash", error=False):
	"""Write the master's transcript: CALLS tool calls, GAP seconds apart, from the epoch START on."""
	rows = []
	for i in range(calls):
		ts = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(start + i * gap))
		rows.append({"type": "assistant", "timestamp": ts, "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "t%d" % i, "name": tool, "input": {}}]}})
		rows.append({"type": "user", "timestamp": ts, "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t%d" % i, "is_error": error, "content": "x"}]}})
	write_jsonl(os.path.join(TR, SID + ".jsonl"), rows)


config()
LATER = time.time() + 600	# the kit was copied just now: only calls after that count
hook_settings()
transcript(LATER, 10)
SILENT = "hooks of the master session do not run: 10 call(s)"
rc, out = run("status")
ok("WARNING: " + SILENT in out and ".claude/settings.json" in out, "active session, old heartbeat: status warns", out)
os.remove(BEAT)
rc, out = run("status")
ok(SILENT in out and "last heartbeat: never" in out, "configured hooks that never left a heartbeat: status warns", out)
rc, out = run("claim", "boss")
ok(SILENT in out, "claim warns too", out)
rc, out = run("maintenance", "--dry-run", "--part", "hooks")
ok("WARNING: " + SILENT in out, "part hooks warns", out)
config(parts=only("hooks"))
ok("WARNING: " + SILENT in step(NOW + 3000 * DAY), "the loop step warns")
config(parts=only("health"))
ok("WARNING" not in run("status")[1], "parts.hooks off: status is silent")
config()
run("post-hook", data=POST)
os.utime(BEAT, (LATER + 900, LATER + 900))
ok("WARNING" not in run("status")[1], "fresh heartbeat: no warning")
os.remove(BEAT)
transcript(LATER, 2)
ok("WARNING" not in run("status")[1], "two calls prove nothing")
transcript(LATER, 10, gap=5)
ok("WARNING" not in run("status")[1], "a short burst proves nothing")
transcript(NOW - 7200, 30)
ok("WARNING" not in run("status")[1], "calls before a kit update or an idle session: no warning")
transcript(LATER, 10, tool="Read")
ok("WARNING" not in run("status")[1], "calls the matcher does not select: no warning")
transcript(LATER, 10, error=True)
ok("WARNING" not in run("status")[1], "failed calls run no post hook: no warning")
transcript(LATER, 10)
os.remove(SETTINGS)
ok("WARNING" not in run("status")[1], "no configured hooks: no warning")
hook_settings("")
ok(SILENT in run("status")[1], "an empty matcher selects every tool")
run(py="lk = m.read_lock(); lk['provider'] = 'gemini'; m.write_lock(lk)")
ok("WARNING" not in run("status")[1], "a provider that cannot tell: no warning")
os.remove(SETTINGS)
run("claim", "boss")

old = os.path.join(BEATS, "old")
for p, days in ((old, 40), (BEAT, 1)):
	open(p, "w").close()
	os.utime(p, (NOW - days * DAY, NOW - days * DAY))
rc, out = run("maintenance", "--part", "hooks")
ok("removed 1 old hook heartbeat file(s)" in out and not os.path.exists(old) and os.path.exists(BEAT), "old heartbeat files are removed", out)

# ---- health
config()
rc, out = run("maintenance", "--part", "health")
ok(rc == 0 and out == "health   nothing to do", "a healthy state gives no warning", out)
with open(LEDGER, "ab") as f:
	f.write(b"{broken\n")
rc, out = run("maintenance", "--part", "health")
ok(LEDGER in out and "1 damaged line(s)" in out, "a damaged ledger line is counted", out)
ledger = open(LEDGER, "rb").read().replace(b"{broken\n", b"")	# the task loop rounds above recorded facts in it
with open(LEDGER, "wb") as f:
	f.write(b"\xff\n" + ledger + b"{}\n")
before = snapshot()
rc, out = run("maintenance", "--dry-run", "--part", "health")
ok(LEDGER in out and "2 damaged line(s), first at line 1" in out and snapshot() == before,
   "health diagnoses invalid bytes and invalid revisions without changing the ledger", out)
with open(LEDGER, "wb") as f:
	f.write(ledger + ledger)
rc, out = run("maintenance", "--part", "health")
ok(LEDGER in out and "Expected v2 sequence" in out and open(LEDGER, "rb").read() == ledger + ledger,
   "health preserves the sequence error and the original bytes", out)
with open(LEDGER, "wb") as f:
	f.write(ledger)
plug = os.path.join(ST, "plugins", "demo")
os.makedirs(plug)
conn = sqlite3.connect(os.path.join(plug, "bad.db"))
conn.execute("CREATE TABLE t(a)")
conn.executemany("INSERT INTO t VALUES (?)", [("x" * 500,)] * 200)
conn.commit()
conn.close()
with open(os.path.join(plug, "bad.db"), "r+b") as f:
	f.seek(8192)
	f.write(b"\xff" * 8192)
with open(os.path.join(ST, "text.sqlite"), "w") as f:
	f.write("this is no database " * 100)
damaged = open(os.path.join(plug, "bad.db"), "rb").read()
for args in (("--dry-run",), ()):
	rc, out = run("maintenance", "--part", "health", *args)
	ok("bad.db fails its check" in out and "text.sqlite fails its check" in out and "good.db" not in out, "damaged databases are named %s" % (args,), out)
ok(open(os.path.join(plug, "bad.db"), "rb").read() == damaged, "a damaged database is not changed")
os.remove(os.path.join(plug, "bad.db"))
os.remove(os.path.join(ST, "text.sqlite"))
writer = sqlite3.connect(os.path.join(ST, "good.db"), isolation_level=None)
writer.execute("INSERT INTO t VALUES (1)")
writer.execute("BEGIN IMMEDIATE")
rc, out = run("maintenance", "--part", "health")
ok(out == "health   nothing to do", "a database in use gives no warning", out)
writer.close()
config(disk_min_gb=10)
FAKE = "import shutil, types; shutil.disk_usage = lambda p: types.SimpleNamespace(free=%d * 1024 ** 3)\nprint(m._submod('maintenance').part_health(m._submod('maintenance').settings(), True, 0))"
rc, out = run(py=FAKE % 2)
ok("only 2.0 GB free" in out and out.count("GB free") == 1, "low disk space warns once per disk", out)
rc, out = run(py=FAKE % 50)
ok("GB free" not in out, "enough disk space: no warning", out)
rc, out = run(py="import tempfile\ndef no(**k): raise OSError(28, 'No space left on device')\ntempfile.TemporaryFile = no\n"
                 "print(m._submod('maintenance').part_health(dict(m._submod('maintenance').settings(), disk_min_gb=0), False, 0))")
ok("is not writable (No space left on device)" in out, "a state folder that cannot be written is named", out)

# ---- health: search indexes
config()
# Rebuilding the damaged database only needs a known set of symbols, independent of the size of the checkout.
sample = os.path.join(P, "sample")
os.makedirs(sample)
with open(os.path.join(sample, "fixture.py"), "w") as f:
	for i in range(120):
		f.write("def sample_%d(): pass\n" % i)
with open(CONF) as f:
	settings = json.load(f)
with open(CONF, "w") as f:
	json.dump(dict(settings, code_search={"roots": ["sample"]}), f)
RAG = os.path.join(P, ".smk", "db")
CODE, DOCS = (os.path.join(RAG, n) for n in ("code.sqlite", "docs.sqlite"))


def search(script, *args):
	"""Run the search SCRIPT of the project's kit with ARGS; return (exit code, output)."""
	r = subprocess.run([sys.executable, "-I", os.path.join(KIT, script)] + list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ENV, cwd=P, timeout=900)
	return r.returncode, r.stdout.decode("utf-8", "replace")


def sql(path, text, *args):
	"""Run one statement on the database PATH, commit, close (this empties its log); return the first row."""
	c = sqlite3.connect(path)
	row = c.execute(text, args).fetchone()
	c.commit()
	c.close()
	return row


def damage(path):
	"""Overwrite the second half of the database PATH; its first pages with the list of the tables and `meta` stay readable."""
	size = os.path.getsize(path)
	with open(path, "r+b") as f:
		head = f.read(112)
		listed = int.from_bytes(head[108:112], "big") if head[100] == 5 else 1	# a long list goes on in a later page
		f.seek(max(size // 2 // 4096, listed) * 4096)
		f.write(b"\xff" * (size - f.tell()))


def content(path):
	"""Return the bytes of the file PATH."""
	with open(path, "rb") as f:
		return f.read()


def health(*args):
	"""Run the part health and return its output."""
	return run("maintenance", "--part", "health", *args)[1]


ok(search("doc-search.py", "index", "--glob", "INSTRUCTIONS.md")[0] == 0 and search("code-search.py", "index")[0] == 0, "indexes built")
ok(health() == "health   nothing to do", "healthy indexes give no line", health())
sql(DOCS, "SELECT 1")
damage(DOCS)
with open(CODE, "wb") as f:
	f.write(b"this is no database " * 1000)
before = snapshot()
out = health("--dry-run")
ok("would rebuild the search index %s" % DOCS in out and "would rebuild the search index %s" % CODE in out and "WARNING" not in out, "dry run names both damaged indexes", out)
ok(snapshot() == before, "dry run changes no byte")
out = health()
ok("rebuilt the search index %s" % DOCS in out and "rebuilt the search index %s" % CODE in out and "WARNING" not in out, "damaged indexes are rebuilt", out)
ok(not [n for n in os.listdir(RAG) if "damaged" in n], "the damaged files are gone after the rebuild", os.listdir(RAG))
ok(sql(DOCS, "SELECT v FROM meta WHERE k = 'globs'")[0] == '["INSTRUCTIONS.md"]' and sql(CODE, "SELECT count(*) FROM sym")[0] > 100, "the rebuilt indexes have their content and globs")
ok(health() == "health   nothing to do", "nothing left to do", health())

sql(DOCS, "SELECT 1")
holder = sqlite3.connect(DOCS, isolation_level=None)
holder.execute("BEGIN IMMEDIATE")
ok(health() == "health   nothing to do", "a locked index is not damaged")
damage(DOCS)
damaged = content(DOCS)
out = health()
ok("rebuilt" not in out and content(DOCS) == damaged, "a damaged index that is being written is not moved", out)
holder.close()
script = tkit.kit_path("doc-search", folder=KIT)
good_script = content(script)
with open(script, "w") as f:
	f.write("import sys\nsys.exit('no index today')\n")
out = health()
ok("WARNING" in out and "its rebuild failed (exit 1: no index today)" in out and "the old file is %s.damaged" % DOCS in out, "a failed rebuild names the old file", out)
ok(content(DOCS + ".damaged") == damaged and not os.path.exists(DOCS), "a failed rebuild keeps the old file")
ok("would rebuild" in health("--dry-run"), "the next run tries again")
with open(script, "wb") as f:
	f.write(good_script)
out = health()
ok("rebuilt the search index %s" % DOCS in out and not os.path.exists(DOCS + ".damaged"), "the second try succeeds", out)
ok(sql(DOCS, "SELECT v FROM meta WHERE k = 'globs'")[0] == '["INSTRUCTIONS.md"]', "the globs come from the old file")
shutil.copy(DOCS, DOCS + ".damaged")
ok("removed the old damaged copy" in health() and not os.path.exists(DOCS + ".damaged"), "a copy left by an interrupted run is removed")

sql(CODE, "DELETE FROM meta WHERE k = 'config'")
damage(CODE)
damaged = content(CODE)
out = health()
ok("is not rebuilt: it was built by another tool" in out and content(CODE) == damaged, "a code index of another tool is not replaced", out)
os.remove(CODE)
sql(DOCS, "UPDATE meta SET v = ? WHERE k = 'root'", os.path.join(T, "other"))
damage(DOCS)
damaged = content(DOCS)
out = health()
ok("is not rebuilt: it belongs to %s" % os.path.join(T, "other") in out and content(DOCS) == damaged, "the index of another root is not replaced", out)
os.remove(DOCS)
ENV["CODE_SEARCH_DB"] = os.path.join(T, "own.db")
with open(ENV["CODE_SEARCH_DB"], "w") as f:
	f.write("this is no database " * 100)
damaged = content(ENV["CODE_SEARCH_DB"])
out = health()
ok("outside the state folder" in out and content(ENV["CODE_SEARCH_DB"]) == damaged, "a file outside the state folder without a readable root is not replaced", out)
del ENV["CODE_SEARCH_DB"]

# ---- health: index watcher
WSTATE = os.path.join(ST, "rag-index-watch.json")
watchers = set()


def watcher(**change):
	"""Write CHANGE into the watcher's state file (when given); return its record."""
	rec = {}
	if os.path.exists(WSTATE):
		with open(WSTATE) as f:
			rec = json.load(f)
	if change:
		rec.update(change)
		with open(WSTATE, "w") as f:
			json.dump(rec, f)
	if rec.get("pid") and rec["pid"] != os.getpid():
		watchers.add(rec["pid"])
	return rec


ok(health() == "health   nothing to do" and not os.path.exists(WSTATE), "no watcher is started in a project that uses none")
watcher(pid=os.getpid(), every=3600, started=NOW - 60)
ok(health() == "health   nothing to do" and watcher()["pid"] == os.getpid(), "the state of another tool's watcher starts nothing")
watcher(mono=time.monotonic())
before = snapshot()
out = health("--dry-run")
ok("health   nothing to do" in out and snapshot() == before, "a recent watcher with unknown ownership is left alone", out)
watcher(pid=None, stopped=False)
before = snapshot()
out = health("--dry-run")
ok("would start the index watcher (it was not running)" in out and snapshot() == before, "dead watcher, dry run", out)
# ---- the task loop computes the recommended limits (context_tuning.enabled), also when maintenance itself is off
with open(CONF, "w") as f:
	json.dump({"maintenance": {"enabled": False}, "context_tuning": True}, f)
write_jsonl(os.path.join(ST, "session-stats.jsonl"), [{"session": "s", "provider": "claude"}])
TUNED = os.path.join(ST, "context-limits.json")
ok(not os.path.exists(TUNED), "no recommendations before the round")
out = step(NOW)
ok(os.path.isfile(TUNED), "a loop round computes the recommendations", out)
print("ALL PASS" if not tkit.failures() else "%d FAILED" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
