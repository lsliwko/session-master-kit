"""Queue for one heavy job at a time on a shared machine (session-master kit; this file is self-contained, standard library only).

The same file is the client and the code that runs on the machine: with --host HOST it sends its own source through
`ssh HOST python3 -c BOOT` and runs there, so the machine needs only sh, ssh and python3. Without --host it works on a local folder.

State: DIR/queue.json, changed only under an exclusive lock of DIR/queue.lock: the holder, the waiting jobs and a reservation. Every
entry is a process on the machine (the remote half of the ssh call), so a dead owner is a local check there (pid gone, or a new
process under the same pid); the next caller drops it. A live holder is never released by time.

Order when the machine is free:
  1. a job that waited longer than max_wait minutes (default 120, --max-wait sets it for the queue): the longest waiting first;
  2. a reservation of a job between two runs (hold --keep MIN): until its next hold with the same NAME (at most MIN minutes) only jobs
     announcing at most --let-in minutes go first (together no more than --let-in minutes), then that job;
  3. otherwise the shortest announced job first, then the longest waiting.

Legacy folder lock (--legacy DIR, a lock taken with `mkdir DIR`): the queue grants only when `mkdir DIR` succeeds, writes DIR/owner
"NAME pid PID host HOST DATE shared-queue ID" and removes DIR on release; scripts that still use the folder lock wait for queue holders
and the queue waits for them. Another folder lock is removed only when its owner line proves a dead process of this machine
("pid PID" and "host HOST" with this machine's name, PID not running); otherwise the queue keeps it and says so once.

Usage (exit 75 = not granted within --wait, 2 = usage):
  shared-queue.py [--host HOST] [--dir DIR] hold NAME --minutes M [--owner TEXT] [--wait SECONDS] [--until-pid PID]
                  [--keep MIN [--let-in MIN]] [--legacy DIR] [--max-wait MIN]
      prints the entry id once granted, then holds until stdin ends (or SIGTERM/SIGHUP/SIGINT, or `release ID`);
      --until-pid: returns right after the grant and holds in the background until process PID (on this side) ends.
  shared-queue.py [--host HOST] [--dir DIR] run NAME --minutes M [same options] -- COMMAND...   holds while COMMAND runs (on the machine)
  shared-queue.py [--host HOST] [--dir DIR] release ID|NAME     ends a hold or leaves the queue
  shared-queue.py [--host HOST] [--dir DIR] status [--json]
"""
import argparse
import json
import os
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid

DEFAULT_DIR = "~/.cache/smk-queue/default"
MAX_WAIT = 120	# minutes after which a waiting job goes first
EXIT_BUSY = 75
POLL = 0.5	# seconds between two looks of a waiting or holding process
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=30"]
BOOT = ("import sys;b=sys.stdin.buffer;n=int(b.readline());s=b.read(n);g={'__name__':'shared_queue'};"
        "exec(compile(s,'shared-queue.py','exec'),g);sys.exit(g['main'](sys.argv[1:]))")


# ---- state file ----

def _take(f):
	"""Wait indefinitely. Windows retries a blocking one-byte lock after each OS timeout."""
	try:
		import fcntl
		fcntl.flock(f.fileno(), fcntl.LOCK_EX)
	except ImportError:	# Windows
		import msvcrt
		while True:
			try:
				f.seek(0)
				msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
				break
			except OSError:
				time.sleep(0.1)


if "__file__" in globals() and (globals().get("__package__") or "smk.base" in sys.modules):
	# The package import and the entry script both have the kit loader.
	from smk.base import state_files

	class Locked(state_files.blocking_lock):
		"""Exclusive lock of DIR/queue.lock."""

		def __init__(self, folder):
			super().__init__(folder, "queue.lock", _take)

	def _read(path):
		return state_files.read_text_json(path, lambda p: open(p, encoding="utf-8"), retries=4, pause=0.1)

	def _damaged(path):
		state_files.set_aside(path, os.replace, epoch=True)

	_write = state_files.write_text_if_changed
else:
	# SSH sends this file alone. The receiver has only the standard library.
	class Locked:
		def __init__(self, folder):
			os.makedirs(folder, exist_ok=True)
			self.path = os.path.join(folder, "queue.lock")

		def __enter__(self):
			self.f = open(self.path, "a+b")
			_take(self.f)
			return self

		def __exit__(self, *exc):
			self.f.close()

	def _read(path):
		for again in range(4, -1, -1):
			try:
				with open(path, encoding="utf-8") as f:
					return json.load(f)
			except FileNotFoundError:
				raise
			except OSError:
				if not again:
					raise
				time.sleep(0.1)

	def _damaged(path):
		os.replace(path, path + ".damaged-%d" % int(time.time()))

	def _write(path, text, tmp, replace):
		try:
			with open(path, encoding="utf-8") as f:
				if f.read() == text:
					return
		except (OSError, ValueError):
			pass
		with open(tmp, "w", encoding="utf-8") as f:
			f.write(text)
		replace(tmp, path)


def load(folder):
	"""Return the queue state of FOLDER; a damaged file is moved aside and the queue starts empty."""
	path = os.path.join(folder, "queue.json")
	try:
		st = _read(path)
		if not isinstance(st, dict) or not isinstance(st.get("waiting", []), list):
			raise ValueError("not a queue")
	except FileNotFoundError:
		st = {}
	except ValueError:
		_damaged(path)
		st = {}
	st.setdefault("holder", None)
	st.setdefault("waiting", [])
	st.setdefault("reserved", None)
	st.setdefault("max_wait", MAX_WAIT)
	return st


def save(folder, st):
	"""Write the state atomically (temporary file + rename), only when the file holds another one: a waiting job looks every POLL seconds."""
	path = os.path.join(folder, "queue.json")
	_write(path, json.dumps(st, indent=1), "%s.%d.tmp" % (path, os.getpid()), os.replace)


# ---- processes ----

def _process(pid):
	"""(start time, True for a zombie) of process PID from Linux /proc or the macOS kernel; None = the system does not say (no such
	process, one of another user on macOS, another system)."""
	try:
		if sys.platform == "darwin":
			import ctypes
			buf = ctypes.create_string_buffer(136)	# struct proc_bsdinfo: status at 4, pid at 12, start in seconds at 120
			ask = ctypes.CDLL(None).proc_pidinfo
			ask.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int)
			if ask(pid, 3, 1, buf, 136) != 136:	# PROC_PIDTBSDINFO; 1 = a zombie too
				return None
			num = lambda at, length: int.from_bytes(buf.raw[at:at + length], sys.byteorder)
			return (str(num(120, 8)), num(4, 4) == 5) if num(12, 4) == pid else None
		with open("/proc/%d/stat" % pid, encoding="ascii", errors="replace") as f:
			row = f.read().rsplit(")", 1)[1].split()
		return row[19], row[0] == "Z"
	except (OSError, IndexError, AttributeError):
		return None


def start_time(pid):
	"""Start time of process PID, or None where the system does not say."""
	return (_process(pid) or (None,))[0]


def _alive_windows(pid):
	"""True while process PID runs, also when the system does not say (Win32 API; this file has no kit imports)."""
	import ctypes
	k = ctypes.WinDLL("kernel32", use_last_error=True)
	k.OpenProcess.restype = ctypes.c_void_p
	k.WaitForSingleObject.argtypes, k.CloseHandle.argtypes = [ctypes.c_void_p, ctypes.c_uint32], [ctypes.c_void_p]
	handle = k.OpenProcess(0x00100000, False, pid)	# SYNCHRONIZE
	if not handle:
		return ctypes.get_last_error() != 87	# 87 invalid parameter: no such process
	try:
		return k.WaitForSingleObject(handle, 0) != 0	# 0: the process object is signalled, it ended
	finally:
		k.CloseHandle(handle)


def alive(entry):
	"""True while the process of ENTRY runs (same pid and, where known, the same start time); a zombie has ended."""
	pid = entry.get("pid")
	if not isinstance(pid, int) or pid <= 0:
		return False
	if os.name == "nt":	# never os.kill(pid, 0) there: signal 0 is Ctrl+C for a whole console
		return _alive_windows(pid)
	try:
		os.kill(pid, 0)
	except ProcessLookupError:
		return False
	except OSError:
		pass
	now = _process(pid)
	return now is None or not now[1] and entry.get("start") in (None, now[0])


def legacy_owner(legacy):
	"""The owner line of the legacy folder lock, '' when the folder has no owner file, None when there is no lock."""
	if not legacy or not os.path.isdir(legacy):
		return None
	try:
		with open(os.path.join(legacy, "owner"), encoding="utf-8", errors="replace") as f:
			return f.read().strip()
	except OSError:
		return ""


def drop_legacy(legacy, entry_id):
	"""Remove the legacy folder lock when its owner line names the queue entry ENTRY_ID."""
	owner = legacy_owner(legacy)
	if owner and owner.endswith("shared-queue " + entry_id):
		try:
			os.remove(os.path.join(legacy, "owner"))
			os.rmdir(legacy)
		except OSError:
			pass


def dead_owner(owner):
	"""The pid of OWNER (a folder lock's owner line) when it names a dead process of this machine, else None.

	A pid alone proves nothing: a script may write the pid of the computer that sent the ssh command."""
	words = (owner or "").split()
	pairs = dict(zip(words, words[1:]))
	host = pairs.get("host", "").lower()
	if not pairs.get("pid", "").isdigit() or not host or host not in {socket.gethostname().lower(), socket.gethostname().split(".")[0].lower()}:
		return None
	pid = int(pairs["pid"])
	return None if alive({"pid": pid}) else pid


def take_legacy(legacy, entry):
	"""Take the legacy folder lock for ENTRY (True), or False while somebody else holds it; removes a lock of a dead local process."""
	if not legacy:
		return True
	os.makedirs(os.path.dirname(legacy) or ".", exist_ok=True)
	for _ in range(2):
		try:
			os.mkdir(legacy)
			break
		except FileExistsError:
			owner = legacy_owner(legacy)
			pid = dead_owner(owner)
			if pid is None:
				if entry.get("kept") != owner:
					entry["kept"] = owner
					_say("folder lock %s kept: its owner is not proven dead on this machine (%s)" % (legacy, owner or "no owner line"))
				return False
			_say("removed the folder lock %s of dead process %d (%s)" % (legacy, pid, owner))
			try:
				os.remove(os.path.join(legacy, "owner"))
				os.rmdir(legacy)
			except OSError:
				return False
	else:
		return False
	with open(os.path.join(legacy, "owner"), "w", encoding="utf-8") as f:
		f.write("%s pid %d host %s %s shared-queue %s\n" % (entry["name"], entry["pid"], socket.gethostname(), time.strftime("%Y-%m-%d %H:%M:%S"),
		                                                  entry["id"]))
	return True


# ---- order ----

def clean(st, now):
	"""Drop dead holders and waiters (with the legacy lock of a dead holder) and an expired reservation."""
	h = st["holder"]
	if h and not alive(h):
		drop_legacy(h.get("legacy"), h["id"])
		st["holder"] = None
	st["waiting"] = [w for w in st["waiting"] if alive(w)]
	r = st["reserved"]
	if r and r.get("until", 0) <= now:
		st["reserved"] = None


def pick(st, now):
	"""The waiting entry that gets the free machine now, or None (reserved for a job between two runs)."""
	waiting = sorted(st["waiting"], key=lambda w: w["since"])
	if not waiting:
		return None
	late = [w for w in waiting if now - w["since"] >= float(st["max_wait"]) * 60]
	if late:
		return late[0]
	r = st["reserved"]
	if r:
		short = [w for w in waiting if w["minutes"] <= r["let_in"]]
		if short:
			return min(short, key=lambda w: (w["minutes"], w["since"]))
		return next((w for w in waiting if w["name"] == r["name"]), None)
	return min(waiting, key=lambda w: (w["minutes"], w["since"]))


def grant(st, me):
	"""Make ME the holder and settle the reservation it uses."""
	st["waiting"] = [w for w in st["waiting"] if w["id"] != me["id"]]
	me.pop("kept", None)
	me["granted"] = time.time()
	st["holder"] = me
	_settle(st, me)


def _settle(st, me):
	"""The reservation of ST after ME got the machine: used up by its own job, else less time for others."""
	r = st["reserved"]
	if r:
		if r["name"] == me["name"]:
			st["reserved"] = None
		elif me["minutes"] <= r["let_in"]:
			r["let_in"] -= me["minutes"]


def release(folder, entry_id, keep=0.0, let_in=0.0):
	"""End the hold of ENTRY_ID (with its legacy lock); KEEP > 0 reserves the machine for its next hold."""
	with Locked(folder):
		st = load(folder)
		_drop(st, entry_id, keep, let_in)
		save(folder, st)


def _drop(st, entry_id, keep=0.0, let_in=0.0):
	"""The change of release() in the state ST; the caller holds the lock."""
	h = st["holder"]
	if h and h["id"] == entry_id:
		drop_legacy(h.get("legacy"), entry_id)
		st["holder"] = None
		if keep > 0:
			st["reserved"] = {"name": h["name"], "let_in": let_in, "until": time.time() + keep * 60}
	st["waiting"] = [w for w in st["waiting"] if w["id"] != entry_id]


# ---- machine side ----

def _say(text):
	"""Print one progress line on stderr."""
	print("shared-queue: " + text, file=sys.stderr, flush=True)


def suspended():
	"""On the remote machine the forwarding process signals the stop by closing stdin."""
	if "__file__" not in globals():
		return False
	from smk.base import suspension
	return suspension.active()


def wait_turn(folder, a, ev):
	"""Queue an entry for A.name, wait for its turn and return it as holder, or None when --wait ran out or EV is set."""
	pid = os.getpid()
	me = {"id": uuid.uuid4().hex[:12], "name": a.name, "owner": a.owner or "", "minutes": float(a.minutes), "since": time.time(),
	      "pid": pid, "start": start_time(pid), "legacy": os.path.expanduser(a.legacy) if a.legacy else None}
	with Locked(folder):
		st = load(folder)
		if a.max_wait is not None:
			st["max_wait"] = a.max_wait
		st["waiting"].append(me)
		save(folder, st)
	end = None if a.wait is None else me["since"] + a.wait
	told = 0.0
	while True:
		if suspended():
			ev.set()
		now = time.time()
		with Locked(folder):
			st = load(folder)
			clean(st, now)
			if not any(w["id"] == me["id"] for w in st["waiting"]):	# released from outside
				save(folder, st)
				return None
			first = pick(st, now) if st["holder"] is None and not ev.is_set() else None	# a cancelled waiter gets no slot
			if first is not None and first["id"] == me["id"] and take_legacy(me["legacy"], me):
				grant(st, me)
				save(folder, st)
				return me
			if ev.is_set() or (end is not None and now >= end):
				st["waiting"] = [w for w in st["waiting"] if w["id"] != me["id"]]
				save(folder, st)
				_say("left the queue" if ev.is_set() else "not granted within %d s" % a.wait)
				return None
			save(folder, st)
		if now - told >= 60:
			told = now
			h = st["holder"]
			lo = legacy_owner(me["legacy"])
			_say("waiting (%d in the queue%s%s)" % (len(st["waiting"]), ", holder %s since %s" % (h["name"], _clock(h["granted"])) if h else "",
			                                          ", folder lock: " + lo if lo is not None and not h else ""))
		ev.wait(POLL)


def holding(folder, entry_id):
	"""True while ENTRY_ID is still the holder and `release` from elsewhere has not ended it."""
	with Locked(folder):
		h = load(folder)["holder"]
	return bool(h) and h["id"] == entry_id and not h.get("cancel")


def stop_event(watch_stdin):
	"""An event set by SIGTERM/SIGHUP/SIGINT and, with WATCH_STDIN, by the end of stdin."""
	ev = threading.Event()

	def on_signal(*_):
		"""Ask the waiting loop to stop."""
		ev.set()

	for name in ("SIGTERM", "SIGHUP", "SIGINT"):
		if hasattr(signal, name):
			signal.signal(getattr(signal, name), on_signal)
	if watch_stdin:
		def read():	# the raw fd: a daemon thread blocked in the buffered sys.stdin aborts the interpreter at exit
			"""Wait for the end of stdin, then ask the holder to stop."""
			try:
				while os.read(sys.stdin.fileno(), 4096):
					pass
			except (OSError, ValueError):
				pass
			ev.set()
		threading.Thread(target=read, daemon=True).start()
	return ev


def cmd_hold(folder, a):
	"""hold on the machine: print the id once granted, hold until stdin ends, a signal, `release` or the --until-pid process ends."""
	ev = stop_event(watch_stdin=a.until_pid is None)
	until = None if a.until_pid is None else {"pid": a.until_pid, "start": start_time(a.until_pid)}	# the number can go to another process later
	me = wait_turn(folder, a, ev)
	if me is None:
		return EXIT_BUSY
	print(me["id"], flush=True)
	try:
		if a.until_pid is not None and _background(lambda: adopt(folder, me)):
			return 0
	except RuntimeError:
		release(folder, me["id"])
		raise
	try:
		while not ev.wait(POLL) and not suspended():
			if not holding(folder, me["id"]) or (a.until_pid is not None and not alive(until)):
				break
	finally:
		release(folder, me["id"], a.keep, a.let_in)
	return 0


def _end_command(child):
	"""Keep the slot and leader until the final signal reaches the whole private group."""
	if os.name == "nt":
		subprocess.run(["taskkill", "/T", "/F", "/PID", str(child.pid)], check=True,
		               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
	else:
		try:
			os.killpg(child.pid, signal.SIGTERM)
			# Do not reap the leader before escalation. It pins the group number.
			if hasattr(os, "waitid") and hasattr(os, "WNOWAIT"):
				end = time.monotonic() + 30
				while time.monotonic() < end and not os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT):
					time.sleep(.05)
			os.killpg(child.pid, signal.SIGKILL)
		except ProcessLookupError:
			pass
	child.wait()


def cmd_run(folder, a):
	"""run on the machine: hold while COMMAND runs; returns its exit code."""
	ev = stop_event(watch_stdin="__file__" not in globals())
	me = wait_turn(folder, a, ev)
	if me is None:
		return EXIT_BUSY
	_say("granted %s" % me["id"])
	child = None
	try:
		with Locked(folder):
			st = load(folder)
			if st["holder"] and st["holder"]["id"] == me["id"]:
				st["holder"]["run"] = True	# `release` only marks it: the slot stays taken until the child has ended
				save(folder, st)
		if ev.is_set() or suspended() or not holding(folder, me["id"]):
			return EXIT_BUSY
		child = subprocess.Popen(a.command, stdin=subprocess.DEVNULL, start_new_session=os.name == "posix")
		while child.poll() is None:
			if ev.wait(0.5) or suspended() or not holding(folder, me["id"]):
				_end_command(child)
				break
		return child.wait()
	finally:
		if child and child.poll() is None:	# a fault here: the slot is not freed under a running child
			_end_command(child)
		release(folder, me["id"], a.keep, a.let_in)


def cmd_release(folder, a):
	"""Release the hold or the waiting entry named by id or job name."""
	with Locked(folder):
		st = load(folder)
	ids = [e["id"] for e in ([st["holder"]] if st["holder"] else []) + st["waiting"] if a.target in (e["id"], e["name"])]
	for i in ids:
		with Locked(folder):
			st = load(folder)
			h = st["holder"]
			if h and h["id"] == i and h.get("run") and alive(h):
				h["cancel"] = True
			else:	# decided and released under one lock: the holder cannot start its command in between
				_drop(st, i)
			save(folder, st)
	print("released %d" % len(ids))
	return 0 if ids else 1


def _clock(t):
	"""Return time T as HH:MM."""
	return time.strftime("%H:%M", time.localtime(t))


def snapshot(folder, legacy=None):
	"""The cleaned queue state as a dict (holder, waiting in grant order, reserved, max_wait, legacy owner)."""
	now = time.time()
	with Locked(folder):
		st = load(folder)
		clean(st, now)
		save(folder, st)
	order, rest = [], dict(st, waiting=list(st["waiting"]), holder=None, reserved=st["reserved"] and dict(st["reserved"]))
	while rest["waiting"]:
		w = pick(rest, now) or sorted(rest["waiting"], key=lambda e: e["since"])[0]
		order.append(w)
		rest["waiting"] = [e for e in rest["waiting"] if e["id"] != w["id"]]
		_settle(rest, w)
	st["waiting"] = order
	st["now"] = now
	st["legacy_owner"] = legacy_owner(os.path.expanduser(legacy)) if legacy else None
	return st


def describe(st):
	"""Short lines of a snapshot: holder, reservation, waiting jobs in grant order."""
	now = st.get("now") or time.time()
	h = st.get("holder")
	lines = ["holder: %s (%s) %g min announced, since %s" % (h["name"], h.get("owner") or "-", h["minutes"], _clock(h["granted"]))
	         if h else "holder: none" + (" (folder lock: %s)" % st["legacy_owner"] if st.get("legacy_owner") is not None else "")]
	r = st.get("reserved")
	if r:
		lines.append("reserved for %s until %s (lets in %g min)" % (r["name"], _clock(r["until"]), r["let_in"]))
	for n, w in enumerate(st.get("waiting") or [], 1):
		lines.append("waiting %d: %s (%s) %g min, since %s (%d min)" % (n, w["name"], w.get("owner") or "-", w["minutes"], _clock(w["since"]),
		                                                                 (now - w["since"]) // 60))
	return lines


def cmd_status(folder, a):
	"""Print the holder, the reservation and the waiting jobs."""
	st = snapshot(folder, a.legacy)
	if a.json:
		print(json.dumps(st, indent=1))
	else:
		print("\n".join(describe(st)))
	return 0


def adopt(folder, me):
	"""Make this process (the background half of --until-pid) the owner of the hold ME, so the exit of the first half does not end it."""
	pid = os.getpid()
	me["pid"], me["start"] = pid, start_time(pid)
	with Locked(folder):
		st = load(folder)
		if st["holder"] and st["holder"]["id"] == me["id"]:
			st["holder"].update(pid=me["pid"], start=me["start"])
			save(folder, st)


def _background(first=None):
	"""Fork: the child runs FIRST, then the parent returns True (its caller exits); the child returns False with stdin/stdout/stderr on
	the null device."""
	r, w = os.pipe()
	if os.fork():
		os.close(w)
		ready = os.read(r, 1)
		os.close(r)
		if not ready:
			raise RuntimeError("the background process did not start")
		return True
	os.close(r)
	os.setsid()
	null = os.open(os.devnull, os.O_RDWR)
	for fd in (0, 1, 2):
		os.dup2(null, fd)
	if first:
		try:
			first()
		except BaseException:
			os._exit(1)	# the parent sees the closed pipe
	os.write(w, b"1")
	os.close(w)
	return False


# ---- client side (--host) ----

def _pass_stderr(p, timeout):
	"""Copy what ssh wrote to its stderr pipe to this side's stderr (the null device once in the background); wait at most TIMEOUT."""
	import select
	if p.stderr.closed:
		time.sleep(timeout)
		return
	if select.select([p.stderr], [], [], timeout)[0]:
		data = os.read(p.stderr.fileno(), 4096)
		if not data:
			p.stderr.close()
			return
		try:
			os.write(2, data)
		except OSError:
			pass


def _first_line(p, ev):
	"""The first stdout line of ssh (the granted id, b'' at its end or on a stop) while its stderr is passed on, when it is a pipe."""
	if p.stderr is None:	# a thread reads: Windows cannot select on a pipe
		got = []
		reader = threading.Thread(target=lambda: got.append(p.stdout.readline()), daemon=True)
		reader.start()
		while reader.is_alive() and not ev.is_set() and not suspended():
			reader.join(0.5)
		return got[0] if got else b""
	import select
	while not ev.is_set() and not suspended():
		ready = select.select([p.stdout] + ([] if p.stderr.closed else [p.stderr]), [], [], 0.5)[0]
		if p.stdout in ready:
			return p.stdout.readline()
		if ready:
			_pass_stderr(p, 0)
	return b""


def _without(argv, option):
	"""ARGV without OPTION and its value, in every form the parser takes (`--host X`, `--host=X`, a shortened name); the command after
	the first -- stays as it is."""
	cut = argv.index("--") if "--" in argv else len(argv)
	out, i = [], 0
	while i < cut:
		name, given, _ = argv[i].partition("=")
		if len(name) > 2 and option.startswith(name):
			i += 1 if given else 2
			continue
		out.append(argv[i])
		i += 1
	return out + argv[cut:]


def remote(a, argv):
	"""Run ARGV (without --host) on A.host through ssh, sending this file as the program; returns the exit code."""
	with open(os.path.abspath(__file__), "rb") as f:
		src = f.read()
	until = a.until_pid if a.cmd == "hold" else None
	if until is not None:	# the machine side holds until the ssh connection ends; this side watches the process
		until = {"pid": until, "start": start_time(until)}
		argv = _without(argv, "--until-pid")
	cmd = SSH + [a.host, " ".join(shlex.quote(x) for x in ["python3", "-c", BOOT] + argv)]
	hold = a.cmd == "hold"
	# with --until-pid this side goes to the background, so ssh must not keep the caller's stderr: it is piped and passed on here
	p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE if hold else None,
	                     stderr=subprocess.PIPE if until is not None else None)
	p.stdin.write(b"%d\n" % len(src) + src)
	p.stdin.flush()
	if a.cmd == "run":
		while p.poll() is None and not suspended():
			time.sleep(POLL)
	if not hold:
		p.stdin.close()
		return p.wait()
	ev = stop_event(watch_stdin=until is None)
	line = _first_line(p, ev).decode("utf-8", "replace").strip()
	if not line:
		p.stdin.close()
		return p.wait() or EXIT_BUSY
	print(line, flush=True)
	if until is not None and _background():
		return 0
	# the background half is not the parent of ssh (its parent has exited), so it checks the pid instead of p.poll()
	running = (lambda: p.poll() is None) if until is None else (lambda: alive({"pid": p.pid}))
	while not ev.is_set() and running() and not suspended():
		if until is None:
			ev.wait(POLL)
		elif not alive(until):
			break
		else:
			_pass_stderr(p, POLL)
	try:
		p.stdin.close()
	except OSError:
		pass
	p.wait()
	return 0


def parse(argv):
	"""Parse the command line."""
	ap = argparse.ArgumentParser(prog="shared-queue.py", description=__doc__.split("\n\n")[0])
	ap.add_argument("--host", help="ssh host of the shared machine (default: this machine)")
	ap.add_argument("--dir", default=DEFAULT_DIR, help="queue folder on the machine (default %(default)s)")
	sp = ap.add_subparsers(dest="cmd", required=True)
	for name in ("hold", "run"):
		p = sp.add_parser(name)
		p.add_argument("name")
		p.add_argument("--minutes", type=float, required=True, help="expected run time")
		p.add_argument("--owner", default="")
		p.add_argument("--wait", type=float, help="give up after SECONDS (exit 75)")
		p.add_argument("--keep", type=float, default=0.0, help="after release, reserve the machine for the next hold of NAME (minutes)")
		p.add_argument("--let-in", type=float, default=0.0, help="during --keep, shorter jobs of together at most MIN minutes may go first")
		p.add_argument("--legacy", help="also take this folder lock (mkdir)")
		p.add_argument("--max-wait", type=float, help="set the queue's max_wait (minutes)")
		if name == "hold":
			p.add_argument("--until-pid", type=int, help="return after the grant; hold until process PID on this side ends")
	p = sp.add_parser("release")
	p.add_argument("target")
	p = sp.add_parser("status")
	p.add_argument("--json", action="store_true")
	p.add_argument("--legacy", help="also show the owner of this folder lock")
	cut = argv.index("--") if "--" in argv else len(argv)	# run: COMMAND follows the first --
	a = ap.parse_args(argv[:cut])
	a.command = argv[cut + 1:]
	if a.cmd == "run" and not a.command:
		ap.error("run: COMMAND missing after --")
	if getattr(a, "until_pid", None) is not None and not hasattr(os, "fork"):
		ap.exit(2, "shared-queue: --until-pid needs a POSIX system (Linux, macOS); on Windows use hold (ends with stdin) or run -- COMMAND\n")
	return a


def main(argv=None):
	"""Run the command here or on --host; return the exit code."""
	argv = list(sys.argv[1:] if argv is None else argv)
	a = parse(argv)
	if a.cmd in ("hold", "run") and suspended():
		return EXIT_BUSY
	if a.host:
		return remote(a, _without(argv, "--host"))
	folder = os.path.expanduser(a.dir)
	return {"hold": cmd_hold, "run": cmd_run, "release": cmd_release, "status": cmd_status}[a.cmd](folder, a)


# ---- status-all ----

def status_lines(queues, timeout=6.0):
	"""One line per configured queue {"NAME": {"ssh": HOST or absent, "dir": DIR, "legacy": DIR}} for `status-all`."""
	out = []
	for name, q in sorted((queues or {}).items()):
		if not isinstance(q, dict):
			continue
		argv = ["--dir", q.get("dir") or DEFAULT_DIR, "status", "--json"] + (["--legacy", q["legacy"]] if q.get("legacy") else [])
		try:
			if q.get("ssh"):
				with open(os.path.abspath(__file__), "rb") as f:
					src = f.read()
				cmd = SSH[:3] + ["-o", "ConnectTimeout=3", q["ssh"], " ".join(shlex.quote(x) for x in ["python3", "-c", BOOT] + argv)]
				r = subprocess.run(cmd, input=b"%d\n" % len(src) + src, capture_output=True, timeout=timeout)
				st = json.loads(r.stdout or b"null")
			else:
				st = snapshot(os.path.expanduser(argv[1]), q.get("legacy"))
		except (OSError, ValueError, subprocess.SubprocessError):
			st = None
		if not isinstance(st, dict):
			out.append("shared queue %s: not reachable" % name)
			continue
		lines = describe(st)
		out.append("shared queue %s: %s" % (name, "; ".join(lines)))
	return out
